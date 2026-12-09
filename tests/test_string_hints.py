from __future__ import annotations

from another import Another, Request, Response
from another.testclient import TestClient


def test_string_hints():
    app = Another()

    @app.post("/both")
    def both(request: Request) -> Response:
        return Response("both")

    @app.post("/argument")
    def argument(request: Request):
        return Response("argument")

    @app.post("/result")
    def result(req) -> Response:
        return Response("result")

    @app.get("/typed")
    def typed(name: str = "typed") -> str:
        return name

    client = TestClient(app)
    for name in ("both", "argument", "result"):
        assert client.post(f"/{name}").json() == name
    assert client.get("/typed").json() == "typed"
