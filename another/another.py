import inspect
import json
import logging
from enum import Enum

from .exceptions import HTTPException
from .request import Request
from .response import Response
from .routing import Router
from .status import Status


class Verb(Enum):
    GET = "GET"
    POST = "POST"
    PUT = "PUT"
    PATCH = "PATCH"
    DELETE = "DELETE"
    OPTIONS = "OPTIONS"
    HEAD = "HEAD"


class Another():
    def __init__(self) -> None:
        self.router = Router()
        self.middlewares = []
        self.logger = logging.getLogger("another")

    async def __call__(self, scope, receive, send):
        if scope['type'] == 'lifespan':
            await self.handle_lifespan(receive=receive, send=send)
            return

        assert scope['type'] == 'http'

        try:
            route, params = self.router.match(scope['method'], scope['path'])

            body = await self.read_body(receive)
            request = Request(scope=scope, message={'body': body}, strict_json=route.inputs.body_class is not None)
            request.params = params

            request = await self.run_middlewares(request)
            if isinstance(request, Response):
                await self.handle_response(send=send, response=request)
                return

            response = await self.call_maybe_async(route.handler, request, **route.inputs.read(request))
        except HTTPException as e:
            response = Response({"error": e.message}, status=e.status)
        except Exception:
            self.logger.exception("Unhandled exception while handling %s %s", scope['method'], scope['path'])
            response = Response({"error": "Internal Server Error"}, status=Status.HTTP_500_INTERNAL_SERVER_ERROR)

        await self.handle_response(send=send, response=response)

    @staticmethod
    async def read_body(receive) -> bytes:
        chunks = []
        more_body = True
        while more_body:
            message = await receive()
            chunks.append(message.get('body', b''))
            more_body = message.get('more_body', False)
        return b''.join(chunks)

    async def handle_lifespan(self, receive, send):
        while True:
            message = await receive()

            if message['type'] == 'lifespan.startup':
                await send({'type': 'lifespan.startup.complete'})
            elif message['type'] == 'lifespan.shutdown':
                await send({'type': 'lifespan.shutdown.complete'})
                return

    async def run_middlewares(self, request: Request):
        for middleware in self.middlewares:
            request = await self.call_maybe_async(middleware, request)
            if isinstance(request, Response):
                return request

        return request

    @staticmethod
    async def call_maybe_async(callback, /, *args, **kwargs):
        result = callback(*args, **kwargs)
        if inspect.isawaitable(result):
            result = await result
        return result

    def use(self):
        def wrapped(callback):
            self.middlewares.append(callback)
            return callback

        return wrapped

    def _route(self, verb: Verb, route: str):
        def wrapped(callback):
            self.router.add(verb.value, route, callback)
            return callback

        return wrapped

    def get(self, route):
        return self._route(Verb.GET, route)

    def post(self, route):
        return self._route(Verb.POST, route)

    def put(self, route):
        return self._route(Verb.PUT, route)

    def patch(self, route):
        return self._route(Verb.PATCH, route)

    def delete(self, route):
        return self._route(Verb.DELETE, route)

    def options(self, route):
        return self._route(Verb.OPTIONS, route)

    def head(self, route):
        return self._route(Verb.HEAD, route)

    async def handle_response(self, send, response: Response):
        headers = [[b'content-type', b'application/json']]
        for key, value in response.headers.items():
            headers.append([key.encode(), str(value).encode()])

        await send({
            'type': 'http.response.start',
            'status': int(response.status),
            'headers': headers,
        })
        await send({
            'type': 'http.response.body',
            'body': json.dumps(response.data or {}).encode(),
        })
