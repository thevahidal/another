from . import asgi
from .routing import Route


class Another:
    def __init__(self) -> None:
        self.routes = []
        self.engine = None

    def route(self, method: str, path: str):
        def register(handler):
            self.routes.append(Route(method, path, handler))
            return handler

        return register

    def get(self, path: str):
        return self.route("GET", path)

    def post(self, path: str):
        return self.route("POST", path)

    def put(self, path: str):
        return self.route("PUT", path)

    def patch(self, path: str):
        return self.route("PATCH", path)

    def delete(self, path: str):
        return self.route("DELETE", path)

    def options(self, path: str):
        return self.route("OPTIONS", path)

    def head(self, path: str):
        return self.route("HEAD", path)

    async def __call__(self, scope, receive, send) -> None:
        if scope["type"] == "lifespan":
            await asgi.run_lifespan(self, receive, send)
        elif scope["type"] == "http":
            await asgi.answer(self.engine, scope, receive, send)
        else:
            raise RuntimeError(f"{scope['type']} is not supported")
