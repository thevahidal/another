import json
import random
import re
import time
from urllib.parse import parse_qsl, quote

import pytest

pytest.importorskip("another_engine")

from test_engine import Client, dump, give, handler, make_ir, new, start_engine, typed, value

JSON_TYPE = "application/json"
TYPES = {"str": str, "int": int, "bool": bool}


INPUTS = [
    typed("path", "id", "int"),
    typed("query", "q", "str", default="none"),
    typed("query", "page", "int", default=1),
    typed("query", "exact", {"optional": "bool"}, default=None),
    typed("body", "title", "str"),
    typed("body", "views", "int", default=0),
    typed("body", "pinned", "bool", default=False),
    typed("body", "note", {"optional": "str"}, default=None),
]
NAMES = [item["name"] for item in INPUTS]

IR = make_ir(
    handler("POST", "/all/{id}", give(new(0, *map(value, range(len(INPUTS))))), inputs=INPUTS),
    handler("GET", "/required", give(value(0)), inputs=[typed("query", "page", "int")]),
    handler("POST", "/required", give(value(0)), inputs=[typed("body", "note", {"optional": "str"})]),
    types=[{"name": "All", "fields": [[item["name"], item["type"]] for item in INPUTS]}],
)


@pytest.fixture(scope="module")
def port():
    process, port = start_engine(workers=1, ir=IR)
    yield port
    process.kill()
    process.communicate()


@pytest.fixture
def client(port):
    with Client(port) as client:
        yield client


def encode(target, body=b"", content_types=(JSON_TYPE,)):
    headers = "".join(f"Content-Type: {value}\r\n" for value in content_types)
    return f"POST {target} HTTP/1.1\r\nHost: a\r\n{headers}Content-Length: {len(body)}\r\n\r\n".encode() + body


def reject(constant):
    raise ValueError(constant)


def parse_text(text, kind):
    if kind == "int" and re.fullmatch("-?[0-9]+", text) and len(text) <= 4000:
        return int(text)
    return {"true": True, "false": False}.get(text, text) if kind == "bool" else text


def is_valid(value, kind, nullable):
    if value is None:
        return nullable
    if type(value) is not TYPES[kind]:
        return False
    return not re.search("[\ud800-\udfff]", value) if type(value) is str else -2**63 <= value < 2**63


def expected(id, query, body, content_types):
    """The rules of the contract, on Python's own JSON and query string parsers."""
    has_json = body and content_types and JSON_TYPE in content_types[-1]
    try:
        data = json.loads(body.decode(), parse_constant=reject) if has_json else {}
    except ValueError:
        return 400, {"error": "Invalid JSON body"}

    sources = {"path": {"id": id}, "query": dict(parse_qsl(query, keep_blank_values=True)), "body": data}
    values = []
    for item in INPUTS:
        source, name, kind = item["in"], item["name"], item["type"]
        nullable = isinstance(kind, dict)
        kind = kind["optional"] if nullable else kind
        if not isinstance(sources[source], dict):
            return 422, {"error": "body: expected object"}
        if name not in sources[source]:
            if "default" not in item:
                return 422, {"error": f"{source}.{name}: required"}
            values.append(item["default"])
            continue
        value = sources[source][name]
        if source != "body":
            value = parse_text(value, kind)
        if not is_valid(value, kind, nullable):
            return 422, {"error": f"{source}.{name}: expected {kind}"}
        values.append(value)
    return 200, dict(zip(NAMES, values))


def check(client, body=b'{"title": "a"}', query="", id="7", content_types=(JSON_TYPE,)):
    """Returns the engine's status and data, checking them against `expected`."""
    status, _, text = client.request(encode(f"/all/{quote(id)}?{query}", body, content_types))
    status_and_data = expected(id, query, body, content_types)
    assert (status, text) == (status_and_data[0], dump(status_and_data[1])), (body[:200], query[:200])
    return status_and_data


@pytest.mark.parametrize("body, query, values", [
    (b'{"title": "a"}', "", [7, "none", 1, None, "a", 0, False, None]),
    (b'{"title": "", "views": -5, "pinned": true, "note": "n", "x": [1]}', "q=a+b%21&page=0&exact=false",
     [7, "a b!", 0, False, "", -5, True, "n"]),
    (b'{"title": "a", "views": 9223372036854775807, "note": null}', "q=1&q=&page=-9223372036854775808",
     [7, "", -2**63, None, "a", 2**63 - 1, False, None]),
])
def test_values(client, body, query, values):
    assert check(client, body, query) == (200, dict(zip(NAMES, values)))


@pytest.mark.parametrize("body, query, id, status, error", [
    (b"{", "page=x", "x", 400, "Invalid JSON body"),
    (b'{"title": "a", "x": -Infinity}', "", "1", 400, "Invalid JSON body"),
    (b"\xff", "", "1", 400, "Invalid JSON body"),
    (b"[]", "page=x", "x", 422, "path.id: expected int"),
    (b"[]", "page=x", "1", 422, "query.page: expected int"),
    (b"[]", "", "1", 422, "body: expected object"),
    (b"null", "", "1", 422, "body: expected object"),
    (b"", "", "1", 422, "body.title: required"),
    (b'{"title": null}', "", "1", 422, "body.title: expected str"),
    (b'{"title": 1, "views": "x"}', "", "1", 422, "body.title: expected str"),
    (b'{"title": "a", "views": 1.0}', "", "1", 422, "body.views: expected int"),
    (b'{"title": "a", "views": true}', "", "1", 422, "body.views: expected int"),
    (b'{"title": "a", "views": 9223372036854775808}', "", "1", 422, "body.views: expected int"),
    (b'{"title": "a", "pinned": 1}', "", "1", 422, "body.pinned: expected bool"),
])
def test_invalid_values(client, body, query, id, status, error):
    assert check(client, body, query, id) == (status, {"error": error})


@pytest.mark.parametrize("value", ["", "1.0", "+1", "1_0", " 1", "١", "0x1", "9223372036854775808", "9" * 5000])
def test_invalid_int_text(client, value):
    assert check(client, query=f"page={quote(value)}") == (422, {"error": "query.page: expected int"})


@pytest.mark.parametrize("value", ["", "True", "1", "null"])
def test_invalid_bool_text(client, value):
    assert check(client, query=f"exact={value}") == (422, {"error": "query.exact: expected bool"})


def test_long_int_text(client):
    for value, status in [("0" * 3999 + "1", 200), ("0" * 4000 + "1", 422), ("-" + "0" * 3999 + "1", 422)]:
        assert check(client, query=f"page={value}")[0] == status
        assert check(client, id=value)[0] == status


def test_missing_query(client):
    client.send(b"GET /required HTTP/1.1\r\nHost: a\r\n\r\n")
    assert client.receive()[::2] == (422, '{"error":"query.page: required"}')


def test_optional_without_default_is_required(client):
    assert client.request(encode("/required", b"{}"))[::2] == (422, '{"error":"body.note: required"}')
    assert client.request(encode("/required", b'{"note": null}'))[::2] == (200, "null")


@pytest.mark.parametrize("content_types, is_read", [
    ([JSON_TYPE], True),
    (["application/json; charset=utf-8"], True),
    (["text/plain"], False),
    (["Application/JSON"], False),
    ([], False),
    (["text/plain", JSON_TYPE], True),
    ([JSON_TYPE, "text/plain"], False),
])
def test_content_type(client, content_types, is_read):
    assert check(client, content_types=content_types)[0] == (200 if is_read else 422)


def test_huge_numbers(client):
    for number in ("1" * 4300, "-" + "1" * 4300, "1" * 5000 + ".0", "1" * 5000 + "e1", "1e999"):
        assert check(client, b'{"title": "a", "x": %s}' % number.encode())[0] == 200
        assert check(client, b'{"title": "a", "views": %s}' % number.encode())[0] == 422
    for number in ("1" * 4301, "-" + "1" * 4301):
        assert check(client, b'{"title": "a", "x": %s}' % number.encode())[0] == 400


def test_deep_nesting(client):
    # Python gives up somewhere below this depth.
    lists = b"[" * 500_000 + b"]" * 500_000
    objects = b'{"a":' * 150_000 + b"1" + b"}" * 150_000
    for nested in (lists, objects):
        assert client.request(encode("/all/7", b'{"title": "a", "x": %s}' % nested))[0] == 200
    assert client.request(encode("/all/7", lists))[::2] == (422, '{"error":"body: expected object"}')
    assert client.request(encode("/all/7", lists[:-1]))[::2] == (400, '{"error":"Invalid JSON body"}')


def test_body_in_pieces(client):
    title = "é" * 20
    request = encode("/all/7", json.dumps({"title": title}).encode())
    start = request.index(b"\r\n\r\n") + 4
    for split in range(start - 2, len(request), 7):
        client.send(request[:split])
        time.sleep(0.005)
        client.send(request[split:] + request)
        for _ in range(2):
            assert json.loads(client.receive()[2])["title"] == title


def test_large_body_then_small_one(client):
    title = "x" * 1_000_000
    assert check(client, json.dumps({"title": title}).encode())[1]["title"] == title
    assert check(client)[1]["title"] == "a"


def test_expect_continue(client):
    request = encode("/all/7", b'{"title": "a"}').replace(b"Host: a\r\n", b"Host: a\r\nExpect: 100-continue\r\n")
    head, body = request.split(b"\r\n\r\n")
    client.send(head + b"\r\n\r\n")
    assert client.file.readline() + client.file.readline() == b"HTTP/1.1 100 Continue\r\n\r\n"
    assert client.request(body)[0] == 200


def test_random_bodies(client):
    source = random.Random(1)
    seeds = [
        rb'{"title": "a\"\\\/\b\f\n\r\tz", "views": -12, "pinned": true, "note": null}',
        rb'{"title": "\ud83d\ude00\u00e9", "x": [1, {"a": [], "b": {}}, -0.5e+3], "note": "\ud800\u0041"}',
        rb' { "title" : "a" , "t\u0069tle" : "b" , "\ud800" : 1, "views": 0, "pinned": false } ',
    ]
    pieces = [*b'{}[]:,"\\ \t\n\r\x00\x0b\x7f0123456789-+.eEtrufalsn/\xc3\xa9\xff', *range(256)]
    seen = set()
    for _ in range(4000):
        body = bytearray(source.choice(seeds))
        for _ in range(source.randint(0, 3)):
            start = source.randrange(len(body))
            new = source.choice([b"", bytes([source.choice(pieces)]), rb"\ud83d", rb"\ude00", b"NaN", b"01", b"1e5", b"null"])
            body[start:start + source.randint(0, 2)] = new
        seen.add(check(client, bytes(body))[0])
    assert seen == {200, 400, 422}


def test_random_queries(client):
    source = random.Random(2)
    pieces = ["q", "page", "exact", "=", "=", "&", "&", "+", "%", "%20", "%C3", "%A9", "%71", "%00", ";", "?", "1", "-", "0", "true", "a"]
    seen = {check(client, query="".join(source.choices(pieces, k=source.randint(0, 12))))[0] for _ in range(4000)}
    assert seen == {200, 422}
