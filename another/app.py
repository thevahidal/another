from typing import Protocol

from . import asgi
from .routing import Route


class Decorator(Protocol):
    def __call__[Handler](self, handler: Handler, /) -> Handler: ...


class Another:
    def __init__(self, *, database=None) -> None:
        self.database = database
        self.routes = []
        self.engine = None

    def route(self, method: str, path: str, status: int | None, headers: dict | None) -> Decorator:
        def register[Handler](handler: Handler) -> Handler:
            self.routes.append(Route(method, path, handler, status, headers))
            return handler

        return register

    def get(self, path: str, *, status: int | None = None, headers: dict | None = None) -> Decorator:
        return self.route("GET", path, status, headers)

    def post(self, path: str, *, status: int | None = None, headers: dict | None = None) -> Decorator:
        return self.route("POST", path, status, headers)

    def put(self, path: str, *, status: int | None = None, headers: dict | None = None) -> Decorator:
        return self.route("PUT", path, status, headers)

    def patch(self, path: str, *, status: int | None = None, headers: dict | None = None) -> Decorator:
        return self.route("PATCH", path, status, headers)

    def delete(self, path: str, *, status: int | None = None, headers: dict | None = None) -> Decorator:
        return self.route("DELETE", path, status, headers)

    def options(self, path: str, *, status: int | None = None, headers: dict | None = None) -> Decorator:
        return self.route("OPTIONS", path, status, headers)

    def head(self, path: str, *, status: int | None = None, headers: dict | None = None) -> Decorator:
        return self.route("HEAD", path, status, headers)

    async def __call__(self, scope, receive, send) -> None:
        if scope["type"] == "lifespan":
            await asgi.run_lifespan(self, receive, send)
        elif scope["type"] == "http":
            await asgi.answer(self.engine, scope, receive, send)
        else:
            raise RuntimeError(f"{scope['type']} is not supported")
