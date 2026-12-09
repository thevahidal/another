import json
import random
from concurrent.futures import Future
from decimal import Decimal
from urllib.parse import quote

import pytest

from test_engine import give, handler, make_ir, typed, value
from test_engine_database import Database, database  # noqa: F401
from test_engine_write import local, query

import another_engine

SCHEMA = """
CREATE TABLE floats (id int PRIMARY KEY, single float4, double float8);
INSERT INTO floats VALUES (1, 0.1, 0.1), (2, NULL, -0.0), (3, 'NaN', 'Infinity');
CREATE TABLE things (id int PRIMARY KEY, day date, moment timestamptz, key uuid, price numeric, naive timestamp);
INSERT INTO things VALUES
    (1, '2026-03-15', '2026-03-15 10:00:00.5+01', 'A0EEBC99-9C0B-4EF8-BB6D-6BB9BD380A11', 1.50, NULL),
    (2, NULL, NULL, NULL, 0.0000001, NULL),
    (3, 'infinity', NULL, NULL, NULL, NULL),
    (4, '0001-01-01 BC', NULL, NULL, NULL, NULL),
    (5, NULL, '-infinity', NULL, NULL, NULL),
    (6, NULL, NULL, NULL, 'NaN', NULL),
    (7, '0001-01-01', '9999-12-31 23:59:59.999999+00', NULL, 123456789012345678901234567890.000, NULL);
"""
THING = "day, moment, key, price"

TYPES = [
    {"name": "Floats", "fields": [["single", {"optional": "float"}], ["double", {"optional": "float"}]]},
    {"name": "Point", "fields": [["x", "float"], ["y", "float", 1]]},
    {"name": "Thing", "fields": [
        ["day", {"optional": "date"}], ["moment", {"optional": "datetime"}],
        ["key", {"optional": "uuid"}], ["price", {"optional": "decimal"}],
    ]},
]


def echo(path, kind, source="query"):
    return handler("POST", path, give(value(0)), inputs=[typed(source, "x", kind)])


ROUTES = [
    echo("/path/{x}", "float", "path"),
    echo("/query", "float"),
    echo("/body", "float", "body"),
    echo("/points", {"list": {"type": 1}}, "body"),
    echo("/date", "date"),
    echo("/datetime", "datetime"),
    echo("/uuid", "uuid"),
    echo("/decimal", "decimal"),
    echo("/decimals", {"list": "decimal"}, "body"),
    handler(
        "GET", "/things/{x}",
        query(0, f"SELECT {THING} FROM things WHERE id = $1", value(0), mode="maybe", row={"type": 2}, kind="int"),
        give(local(0)), inputs=[typed("path", "x", "int")], locals=1,
    ),
    handler(
        "POST", "/things",
        query(0, f"INSERT INTO things VALUES (100 + $1, $2, $3, $4, $5) RETURNING {THING}",
              {"len": value(4)}, value(0), value(1), value(2), value(3), mode="maybe", row={"type": 2}),
        give(local(0)), locals=1,
        inputs=[typed("body", "day", "date"), typed("body", "moment", "datetime"), typed("body", "key", "uuid"),
                typed("body", "price", "decimal"), typed("query", "n", "str")],
    ),
    handler(
        "POST", "/compare",
        give({"list": [
            {"<": [value(0), value(1)]}, {"==": [value(2), value(3)]}, {"==": [value(4), value(5)]},
            {"not": value(5)}, {">=": [value(6), value(7)]},
        ]}),
        inputs=[typed("body", "a", "date"), typed("body", "b", "date"), typed("body", "c", "uuid"),
                typed("body", "d", "uuid"), typed("body", "e", "decimal"), typed("body", "f", "decimal"),
                typed("body", "g", "datetime"), typed("body", "h", "datetime")],
    ),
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


@pytest.mark.parametrize("path, text, expected", [
    ("/date", "2026-03-15", '"2026-03-15"'),
    ("/date", "2024-02-29", '"2024-02-29"'),
    ("/datetime", "2026-03-15T10:00:00Z", '"2026-03-15T10:00:00Z"'),
    ("/datetime", "2026-03-15 10:00:00.25+01:00", '"2026-03-15T09:00:00.250000Z"'),
    ("/uuid", "A0EEBC99-9C0B-4EF8-BB6D-6BB9BD380A11", '"a0eebc99-9c0b-4ef8-bb6d-6bb9bd380a11"'),
    ("/uuid", "a0eebc999c0b4ef8bb6d6bb9bd380a11", '"a0eebc99-9c0b-4ef8-bb6d-6bb9bd380a11"'),
    ("/decimal", "1.50", '"1.50"'),
    ("/decimal", "1e2", '"1E+2"'),
])
def test_text_kinds_are_read_and_written(engine, path, text, expected):
    assert send(engine, f"{path}?x={quote(text)}") == (200, expected)


@pytest.mark.parametrize("path, text, kind", [
    ("/date", "2026-02-29", "date"),
    ("/date", "20260315", "date"),
    ("/datetime", "2026-03-15T10:00:00", "datetime with a time zone"),
    ("/uuid", "{a0eebc99-9c0b-4ef8-bb6d-6bb9bd380a11}", "uuid"),
    ("/decimal", "NaN", "decimal"),
    ("/decimal", "1_000", "decimal"),
])
def test_wrong_text_kinds_are_refused(engine, path, text, kind):
    assert send(engine, f"{path}?x={quote(text)}") == (422, json.dumps({"error": f"query.x: expected {kind}"}, separators=(",", ":")))


def test_decimals_come_from_json_strings_only(engine):
    assert send(engine, "/decimals", '{"x": ["0.10", "-0", "1E-7"]}') == (200, '["0.10","-0","1E-7"]')
    assert send(engine, "/decimals", '{"x": [1.5]}') == (422, '{"error":"body.x[0]: expected decimal"}')


def test_decimals_are_written_like_python():
    rng = random.Random(3)
    texts = []
    for _ in range(3000):
        digits = "".join(rng.choice("0123456789") for _ in range(rng.randint(1, 12)))
        point = rng.randint(0, len(digits))
        text = rng.choice(["", "-"]) + digits[:point] + "." + digits[point:]
        texts.append(text.rstrip(".") if rng.random() < 0.3 else text + rng.choice(["", f"e{rng.randint(-12, 12)}"]))
    engine = another_engine.Engine(json.dumps(make_ir(echo("/", "decimal", "body"))))
    responses = [send(engine, "/", json.dumps({"x": text})) for text in texts]
    engine.close()
    for text, response in zip(texts, responses):
        assert response == (200, json.dumps(str(Decimal(text)))), text


def test_text_kinds_compare_like_python(engine):
    data = {"a": "2026-01-01", "b": "2026-01-02", "c": "A" * 32, "d": "a" * 32, "e": "1.0", "f": "1.00",
            "g": "2026-01-01T00:00:00+01:00", "h": "2025-12-31T23:00:00Z"}
    assert send(engine, "/compare", json.dumps(data)) == (200, "[true,true,true,false,true]")
    data |= {"f": "0.000"}
    assert send(engine, "/compare", json.dumps(data)) == (200, "[true,true,false,true,true]")


@pytest.mark.parametrize("id, expected", [
    (1, {"day": "2026-03-15", "moment": "2026-03-15T09:00:00.500000Z",
         "key": "a0eebc99-9c0b-4ef8-bb6d-6bb9bd380a11", "price": "1.50"}),
    (2, {"day": None, "moment": None, "key": None, "price": "1E-7"}),
    (7, {"day": "0001-01-01", "moment": "9999-12-31T23:59:59.999999Z", "key": None,
         "price": "123456789012345678901234567890.000"}),
])
def test_text_kind_columns_are_read(engine, id, expected):
    assert send(engine, f"/things/{id}", method="GET") == (200, json.dumps(expected, separators=(",", ":")))


@pytest.mark.parametrize("id", [3, 4, 5, 6])
def test_values_python_cannot_have_are_a_500(engine, id, capfd):
    assert send(engine, f"/things/{id}", method="GET") == (500, '{"error":"Internal Server Error"}')
    assert "/app.py:0" in capfd.readouterr().err


def test_text_kinds_are_written(engine, database):  # noqa: F811
    body = {"day": "2026-03-15", "moment": "2026-03-15T10:00:00.5+01:00", "key": "A" * 32, "price": "-0.0010"}
    expected = {"day": "2026-03-15", "moment": "2026-03-15T09:00:00.500000Z",
                "key": "aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa", "price": "-0.0010"}
    assert send(engine, "/things?n=a", json.dumps(body)) == (200, json.dumps(expected, separators=(",", ":")))
    row = database.sql("SET TIME ZONE 'UTC'; SELECT day, moment, key, price FROM things WHERE id = 101")
    assert row.splitlines()[-1] == "2026-03-15|2026-03-15 09:00:00.5+00|aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa|-0.0010"
    body["price"] = "1e200000"
    assert send(engine, "/things?n=b", json.dumps(body)) == (422, '{"error":"Invalid parameter"}')


def test_a_timestamp_column_is_refused_with_a_hint(database):  # noqa: F811
    route = handler(
        "GET", "/naive", query(0, "SELECT naive FROM things LIMIT 1", mode="maybe", row="datetime"),
        give(local(0)), locals=1,
    )
    with pytest.raises(ValueError, match="is timestamp; use timestamptz"):
        another_engine.Engine(json.dumps(make_ir(route)), database=database.url)
