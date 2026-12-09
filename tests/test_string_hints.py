from __future__ import annotations

from another import Another, Request, Response
from another.testclient import TestClient


def test_string_hints():
    app = Another()

    @app.get("/both")
    def both(request: Request) -> Response:
        return Response("both")

    @app.get("/argument")
    def argument(request: Request):
        return Response("argument")

    @app.get("/result")
    def result(req) -> Response:
        return Response("result")

    @app.get("/typed")
    def typed(name: str = "typed") -> str:
        return name

    client = TestClient(app)
    for name in ("both", "argument", "result", "typed"):
        assert client.get(f"/{name}").json() == name
