import asyncio
import json
from contextlib import asynccontextmanager
from dataclasses import dataclass

import pytest

from another import Another

JSON = (b"content-type", b"application/json")


@dataclass
class Note:
    text: str


@dataclass
class Hello:
    name: str
    page: int


def build_app():
    app = Another()

    @app.get("/hello/{name}", headers={"X-Version": 2})
    def hello(name: str, page: int = 1) -> Hello:
        return Hello(name, page)

    @app.post("/notes", status=201)
    def create_note(note: Note) -> Note:
        return note

    return app


@asynccontextmanager
async def started(app):
    incoming, outgoing = asyncio.Queue(), asyncio.Queue()
    task = asyncio.create_task(app({"type": "lifespan"}, incoming.get, outgoing.put))
    await incoming.put({"type": "lifespan.startup"})
    assert await asyncio.wait_for(outgoing.get(), 10) == {"type": "lifespan.startup.complete"}
    yield
    await incoming.put({"type": "lifespan.shutdown"})
    assert await asyncio.wait_for(outgoing.get(), 10) == {"type": "lifespan.shutdown.complete"}
    await asyncio.wait_for(task, 10)


async def call(app, method, path, query=b"", headers=(), messages=({"type": "http.request"},)):
    incoming = iter(messages)
    sent = []

    async def receive():
        return next(incoming)

    async def send(message):
        sent.append(message)

    scope = {"type": "http", "method": method, "path": path, "query_string": query, "headers": headers}
    await app(scope, receive, send)
    return sent


def ask(*args, **kwargs):
    async def run():
        app = build_app()
        async with started(app):
            start, body = await call(app, *args, **kwargs)
            return start["status"], dict(start["headers"]), json.loads(body["body"])

    return asyncio.run(run())


def chunks(*parts):
    return [{"type": "http.request", "body": part, "more_body": True} for part in parts] + [{"type": "http.request"}]


def test_request():
    status, headers, data = ask("GET", "/hello/a b?é\n", b"page=2", [(b"host", b"example.com"), (b"x-other", b"1")])

    assert (status, data) == (200, {"name": "a b?é\n", "page": 2})
    assert headers == {
        b"content-type": b"application/json", b"x-version": b"2", b"content-length": b"%d" % len('{"name":"a b?é\\n","page":2}'.encode()),
    }


def test_long_path_is_not_made_longer():
    name = "a-._~:@!$&'()*+,;=" * 800

    status, _, data = ask("GET", f"/hello/{name}")
    assert (status, data["name"]) == (200, name)


def test_chunked_body():
    headers = [JSON, (b"transfer-encoding", b"chunked"), (b"expect", b"100-continue")]

    assert ask("POST", "/notes", headers=headers, messages=chunks(b'{"text": ', b"", b'"hi"}'))[::2] == (201, {"text": "hi"})


def test_body_over_the_limit_is_not_read_to_the_end():
    messages = chunks(*[b"x" * 600_000] * 2)[:2]

    assert ask("POST", "/notes", headers=[JSON], messages=messages)[0] == 413


def test_client_that_leaves_gets_no_response():
    async def run():
        app = build_app()
        async with started(app):
            return await call(app, "POST", "/notes", messages=[*chunks(b"{")[:1], {"type": "http.disconnect"}])

    assert asyncio.run(run()) == []


@pytest.mark.parametrize("request_parts", [
    {"method": "GET / HTTP/1.1\r\n\r\n"},
    {"query": b"page=1\nx"},
    {"headers": [(b"x", b"1\r\ncontent-length: 5")]},
])
def test_line_breaks_are_refused(request_parts):
    with pytest.raises(ValueError, match="line break"):
        ask(**{"method": "GET", "path": "/hello/a", **request_parts})


def test_many_requests_at_once():
    async def run():
        app = build_app()
        async with started(app):
            return await asyncio.gather(*[call(app, "GET", f"/hello/{i}") for i in range(200)])

    names = [json.loads(body["body"])["name"] for _, body in asyncio.run(run())]
    assert names == [str(i) for i in range(200)]


def test_request_before_startup():
    with pytest.raises(RuntimeError, match="lifespan"):
        asyncio.run(call(build_app(), "GET", "/hello/a"))


def test_app_can_start_again():
    async def run():
        app = build_app()
        for _ in range(2):
            async with started(app):
                assert (await call(app, "GET", "/hello/a"))[0]["status"] == 200

    asyncio.run(run())


def test_compile_error_stops_the_startup():
    app = Another()

    @app.get("/")
    def handler() -> int:
        return {}

    sent = []

    async def receive():
        return {"type": "lifespan.startup"}

    async def send(message):
        sent.append(message)

    asyncio.run(app({"type": "lifespan"}, receive, send))

    assert [message["type"] for message in sent] == ["lifespan.startup.failed"]
    assert f"{__file__}:{handler.__code__.co_firstlineno + 2}: a dict has no type" in sent[0]["message"]
