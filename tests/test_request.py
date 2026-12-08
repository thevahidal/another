import asyncio

from another import Another, Request, Response, Status
from another.testclient import TestClient


def build_app():
    app = Another()

    @app.get("/echo-query")
    def echo_query(req: Request):
        return Response(req.query, status=Status.HTTP_200_OK)

    @app.post("/echo-body")
    def echo_body(req: Request):
        return Response(req.body, status=Status.HTTP_200_OK)

    return app


def test_query_string_is_decoded_and_supports_special_chars():
    client = TestClient(build_app())
    response = client.get("/echo-query", query={"name": "Mads Mikkelsen", "tag": "a=b"})

    assert response.json() == {"name": "Mads Mikkelsen", "tag": "a=b"}


def test_empty_query_string_returns_empty_dict():
    client = TestClient(build_app())
    response = client.get("/echo-query")

    assert response.json() == {}


def test_json_body_is_parsed():
    client = TestClient(build_app())
    response = client.post("/echo-body", json_body={"hello": "world"})

    assert response.status_code == Status.HTTP_200_OK
    assert response.json() == {"hello": "world"}


def test_empty_body_defaults_to_empty_dict():
    client = TestClient(build_app())
    response = client.post("/echo-body")

    assert response.json() == {}


def test_malformed_json_body_returns_400():
    # TestClient.request always sends valid JSON, so drive the ASGI app directly
    # to simulate a client sending a malformed body.
    app = build_app()

    async def receive():
        return {"type": "http.request", "body": b"{not-json", "more_body": False}

    messages = []

    async def send(message):
        messages.append(message)

    scope = {
        "type": "http",
        "method": "POST",
        "path": "/echo-body",
        "query_string": b"",
        "headers": [[b"content-type", b"application/json"]],
    }

    asyncio.run(app(scope, receive, send))

    start = next(m for m in messages if m["type"] == "http.response.start")
    assert start["status"] == Status.HTTP_400_BAD_REQUEST


def test_body_sent_in_several_messages_is_read_completely():
    incoming = iter([
        {"type": "http.request", "body": b'{"hello": ', "more_body": True},
        {"type": "http.request", "more_body": True},
        {"type": "http.request", "body": b'"world"}'},
    ])

    async def receive():
        return next(incoming)

    messages = []

    async def send(message):
        messages.append(message)

    scope = {
        "type": "http",
        "method": "POST",
        "path": "/echo-body",
        "query_string": b"",
        "headers": [[b"content-type", b"application/json"]],
    }

    asyncio.run(build_app()(scope, receive, send))

    assert messages[0]["status"] == Status.HTTP_200_OK
    assert messages[1]["body"] == b'{"hello": "world"}'


def test_very_deeply_nested_json_body_returns_400():
    depth = 200_000
    body = b"[" * depth + b"]" * depth

    async def receive():
        return {"type": "http.request", "body": body}

    messages = []

    async def send(message):
        messages.append(message)

    scope = {
        "type": "http",
        "method": "POST",
        "path": "/echo-body",
        "query_string": b"",
        "headers": [[b"content-type", b"application/json"]],
    }

    asyncio.run(build_app()(scope, receive, send))

    assert messages[0]["status"] == Status.HTTP_400_BAD_REQUEST
    assert messages[1]["body"] == b'{"error": "Invalid JSON body"}'
