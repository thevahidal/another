import json
from concurrent.futures import Future

import pytest

from test_engine import give, handler, make_ir, typed, value
from test_engine_database import Database, database  # noqa: F401
from test_engine_write import local, query

import another_engine

SCHEMA = """
CREATE TABLE floats (id int PRIMARY KEY, single float4, double float8);
INSERT INTO floats VALUES (1, 0.1, 0.1), (2, NULL, -0.0), (3, 'NaN', 'Infinity');
"""

TYPES = [
    {"name": "Floats", "fields": [["single", {"optional": "float"}], ["double", {"optional": "float"}]]},
    {"name": "Point", "fields": [["x", "float"], ["y", "float", 1]]},
]


def echo(path, kind, source="query"):
    return handler("POST", path, give(value(0)), inputs=[typed(source, "x", kind)])


ROUTES = [
    echo("/path/{x}", "float", "path"),
    echo("/query", "float"),
    echo("/body", "float", "body"),
    echo("/points", {"list": {"type": 1}}, "body"),
    handler(
        "GET", "/floats/{x}",
        query(0, "SELECT single, double FROM floats WHERE id = $1", value(0), mode="maybe", row={"type": 0}, kind="int"),
        give(local(0)), inputs=[typed("path", "x", "int")], locals=1,
    ),
    handler(
        "POST", "/floats/{x}",
        query(0, "UPDATE floats SET single = $1, double = $2 WHERE id = 2 RETURNING double", value(0), value(0),
              mode="maybe", row="float", kind="float"),
        give(local(0)), inputs=[typed("path", "x", "float")], locals=1,
    ),
]


@pytest.fixture(scope="module")
def engine(database, tmp_path_factory):  # noqa: F811
    database.sql(SCHEMA)
    engine = another_engine.Engine(json.dumps(make_ir(*ROUTES, types=TYPES)), database=database.url)
    yield engine
    engine.close()


def send(engine, path, body=None, method="POST"):
    data = b"" if body is None else body.encode()
    head = f"{method} {path} HTTP/1.1\r\nHost: a\r\nContent-Type: application/json\r\nContent-Length: {len(data)}\r\n\r\n"
    future = Future()
    engine.submit(head.encode() + data, future.set_result)
    head, _, body = future.result(20).partition(b"\r\n\r\n")
    return int(head[9:12]), body.decode()


@pytest.mark.parametrize("text, expected", [
    ("1.5", "1.5"), ("-2", "-2.0"), ("1e3", "1000.0"), (".5", "0.5"), ("1e-7", "1e-07"), ("-0", "-0.0"),
])
def test_a_float_is_read_from_text(engine, text, expected):
    assert send(engine, f"/path/{text}") == (200, expected)
    assert send(engine, f"/query?x={text}") == (200, expected)


@pytest.mark.parametrize("text", ["nan", "inf", "-Infinity", "1e999", "1_0", "0x10", "", "1.5.5"])
def test_nan_and_infinity_are_refused(engine, text):
    assert send(engine, f"/query?x={text}") == (422, '{"error":"query.x: expected float"}')


@pytest.mark.parametrize("body, expected", [
    ('{"x": 1.5}', (200, "1.5")),
    ('{"x": 2}', (200, "2.0")),
    ('{"x": 9007199254740993}', (200, "9007199254740992.0")),
    ('{"x": 1e999}', (422, '{"error":"body.x: expected float"}')),
    ('{"x": "1.5"}', (422, '{"error":"body.x: expected float"}')),
    ('{"x": true}', (422, '{"error":"body.x: expected float"}')),
])
def test_a_float_is_read_from_json(engine, body, expected):
    assert send(engine, "/body", body) == expected


def test_nested_floats_take_ints_and_defaults(engine):
    body = '{"x": [{"x": 1, "y": 2.5}, {"x": -0.0}]}'
    assert send(engine, "/points", body) == (200, '[{"x":1.0,"y":2.5},{"x":-0.0,"y":1.0}]')
    assert send(engine, "/points", '{"x": [{"x": "a"}]}') == (422, '{"error":"body.x[0].x: expected float"}')


def test_float_columns_read_like_python(engine):
    # float4 0.1 is a different number from float8 0.1, as asyncpg reads it too.
    assert send(engine, "/floats/1", method="GET") == (200, '{"single":0.10000000149011612,"double":0.1}')
    assert send(engine, "/floats/3", method="GET") == (500, '{"error":"Internal Server Error"}')


def test_floats_are_written(engine, database):  # noqa: F811
    assert send(engine, "/floats/0.25") == (200, "0.25")
    assert database.sql("SELECT single, double FROM floats WHERE id = 2").strip() == "0.25|0.25"
    assert send(engine, "/floats/1e300") == (422, '{"error":"Invalid parameter"}')
