import asyncio
import json
import random
import time
from urllib.parse import quote

import pytest

pytest.importorskip("another_engine")

import test_inputs
from another.compiler import compile_app
from test_engine import Client, start_engine

JSON_TYPE = "application/json"


@pytest.fixture(scope="module")
def port():
    process, port = start_engine(workers=1, ir=json.loads(compile_app(test_inputs.app)))
    yield port
    process.kill()
    process.communicate()


@pytest.fixture
def client(port):
    with Client(port) as client:
        yield client


def encode(method, target, body=b"", content_types=(JSON_TYPE,)):
    headers = "".join(f"Content-Type: {value}\r\n" for value in content_types)
    return f"{method} {target} HTTP/1.1\r\nHost: a\r\n{headers}Content-Length: {len(body)}\r\n\r\n".encode() + body


def ask_python(method, path, body=b"", query="", content_types=(JSON_TYPE,)):
    messages = []

    async def receive():
        return {"type": "http.request", "body": body, "more_body": False}

    async def send(message):
        messages.append(message)

    scope = {
        "type": "http", "method": method, "path": path, "query_string": query.encode(),
        "headers": [[b"content-type", value.encode()] for value in content_types],
    }
    asyncio.run(test_inputs.app(scope, receive, send))
    return messages[0]["status"], messages[1]["body"].decode()


def check(client, method, path, body=b"", query="", content_types=(JSON_TYPE,)):
    """Returns the engine's status and body, checking that Python gives the same."""
    status, _, text = client.request(encode(method, f"{path}?{query}", body, content_types))
    assert (status, text) == ask_python(method, path, body, query, content_types), (body[:200], query[:200])
    return status, json.loads(text)


def cases(test):
    return pytest.mark.parametrize(*test.pytestmark[0].args)


@cases(test_inputs.test_body)
def test_body(client, body, query, status, data):
    assert check(client, "POST", "/users/007/posts", json.dumps(body).encode(), query) == (status, data)


@cases(test_inputs.test_query)
def test_query(client, query, data):
    assert check(client, "GET", "/search/x", query=query) == (200, data)


@cases(test_inputs.test_invalid_body_and_path)
def test_invalid_body_and_path(client, body, query, path_id, status, error):
    assert check(client, "POST", f"/users/{path_id}/posts", body, query) == (status, {"error": error})


@cases(test_inputs.test_invalid_int_text)
def test_invalid_int_text(client, value):
    assert check(client, "GET", "/search/x", query=f"q=a&page={quote(value)}") == (422, {"error": "query.page: expected int"})


def test_long_int_text(client):
    for value, status in [("0" * 3999 + "1", 200), ("0" * 4000 + "1", 422), ("-" + "0" * 3999 + "1", 422)]:
        assert check(client, "GET", "/search/x", query=f"q=a&page={value}")[0] == status
        assert check(client, "POST", f"/users/{value}/posts", b'{"title": "a"}')[0] == (201 if status == 200 else 422)


@cases(test_inputs.test_invalid_bool_text)
def test_invalid_bool_text(client, value):
    assert check(client, "GET", "/search/x", query=f"q=a&exact={value}") == (422, {"error": "query.exact: expected bool"})


def test_missing_query(client):
    assert check(client, "GET", "/search/x") == (422, {"error": "query.q: required"})


@pytest.mark.parametrize("content_types, theme", [
    ([JSON_TYPE], "dark"),
    (["application/json; charset=utf-8"], "dark"),
    (["text/plain"], "light"),
    (["Application/JSON"], "light"),
    ([], "light"),
    (["text/plain", JSON_TYPE], "dark"),
    ([JSON_TYPE, "text/plain"], "light"),
])
def test_content_type(client, content_types, theme):
    assert check(client, "PUT", "/settings", b'{"theme": "dark"}', content_types=content_types) == (200, theme)


def test_huge_numbers(client):
    for number in ("1" * 4300, "-" + "1" * 4300, "1" * 5000 + ".0", "1" * 5000 + "e1", "1e999"):
        assert check(client, "PUT", "/settings", b'{"x": %s}' % number.encode()) == (200, "light")
        assert check(client, "POST", "/users/1/posts", b'{"title": "a", "views": %s}' % number.encode())[0] == 422
    for number in ("1" * 4301, "-" + "1" * 4301):
        assert check(client, "PUT", "/settings", b'{"x": %s}' % number.encode())[0] == 400


def test_deep_nesting(client):
    assert check(client, "PUT", "/settings", b'{"x": %s}' % (b"[" * 500 + b"]" * 500)) == (200, "light")

    # Python gives up somewhere below this depth.
    lists = b"[" * 500_000 + b"]" * 500_000
    assert client.request(encode("PUT", "/settings", b'{"x": %s}' % lists))[::2] == (200, '"light"')
    assert client.request(encode("PUT", "/settings", lists))[::2] == (422, '{"error": "body: expected object"}')
    assert client.request(encode("PUT", "/settings", lists[:-1]))[::2] == (400, '{"error": "Invalid JSON body"}')
    objects = b'{"a":' * 150_000 + b"1" + b"}" * 150_000
    assert client.request(encode("PUT", "/settings", objects))[::2] == (200, '"light"')


def test_body_in_pieces(client):
    request = encode("PUT", "/settings", json.dumps({"theme": "é" * 20}).encode())
    start = request.index(b"\r\n\r\n") + 4
    for split in range(start - 2, len(request), 7):
        client.send(request[:split])
        time.sleep(0.005)
        client.send(request[split:] + request)
        for _ in range(2):
            assert json.loads(client.receive()[2]) == "é" * 20


def test_large_body_then_small_one(client):
    theme = "x" * 1_000_000
    assert check(client, "PUT", "/settings", json.dumps({"theme": theme}).encode()) == (200, theme)
    assert check(client, "PUT", "/settings", b"{}") == (200, "light")


def test_expect_continue(client):
    request = encode("PUT", "/settings", b'{"theme": "dark"}').replace(b"Host: a\r\n", b"Host: a\r\nExpect: 100-continue\r\n")
    head, body = request.split(b"\r\n\r\n")
    client.send(head + b"\r\n\r\n")
    assert client.file.readline() + client.file.readline() == b"HTTP/1.1 100 Continue\r\n\r\n"
    assert client.request(body)[2] == '"dark"'


def test_random_bodies_match_python(client):
    source = random.Random(1)
    seeds = [
        rb'{"title": "a\"\\\/\b\f\n\r\tz", "views": -12, "pinned": true, "note": null}',
        rb'{"title": "\ud83d\ude00\u00e9", "x": [1, {"a": [], "b": {}}, -0.5e+3], "note": "\ud800\u0041"}',
        rb' { "title" : "a" , "t\u0069tle" : "b" , "\ud800" : 1, "views": 0, "pinned": false } ',
    ]
    pieces = [*b'{}[]:,"\\ \t\n\r\x00\x0b\x7f0123456789-+.eEtrufalsn/\xc3\xa9\xff', *range(256)]
    for _ in range(4000):
        body = bytearray(source.choice(seeds))
        for _ in range(source.randint(0, 3)):
            start = source.randrange(len(body))
            new = source.choice([b"", bytes([source.choice(pieces)]), rb"\ud83d", rb"\ude00", b"NaN", b"01", b"1e5", b"null"])
            body[start:start + source.randint(0, 2)] = new
        check(client, "POST", "/users/7/posts", bytes(body), source.choice(["", "draft=true"]))


def test_random_queries_match_python(client):
    source = random.Random(2)
    pieces = ["q", "page", "tag", "exact", "=", "=", "&", "&", "+", "%", "%20", "%C3", "%A9", "%71", "%00", ";", "?", "1", "-", "0", "true", "a"]
    for _ in range(4000):
        query = source.choice(["", "q=a&"]) + "".join(source.choices(pieces, k=source.randint(0, 12)))
        check(client, "GET", "/search/x", query=query)
