import json
import time
from concurrent.futures import Future

import pytest

from test_engine import abort, give, handler, lit, make_ir, typed, value, when
from test_engine_database import Database, database  # noqa: F401

import another_engine

SCHEMA = """
CREATE TABLE posts (id int PRIMARY KEY, author int NOT NULL, title text NOT NULL, tag text, secret uuid);
INSERT INTO posts VALUES (1, 1, 'Zoë', 'a', NULL), (2, 1, 'Again', NULL, NULL), (3, 3, '', 'a', NULL);
CREATE TABLE moving (id int, value int);
INSERT INTO moving VALUES (1, 7);
"""

POST = {"name": "Post", "fields": [["id", "int"], ["author", "int"], ["title", "str"], ["tag", {"optional": "str"}]]}
TYPES = [
    POST,
    {"name": "Loose", "fields": [["title", "str"], ["tag", "str"]]},
    {"name": "Moving", "fields": [["value", "int"]]},
]
LOCAL = {"local": 0}
ID = typed("path", "id", "int")


def fetch(mode, row, sql, *args, local=0):
    arguments = [{"value": argument, "type": kind} for argument, kind in args]
    return {"fetch": [{"local": local, "mode": mode, "row": row, "sql": sql, "args": arguments, "at": "/app.py:9"}]}


def reader(path, *code, inputs=(), locals=1):
    return handler("GET", path, *code, inputs=list(inputs), locals=locals)


ROUTES = [
    reader(
        "/posts/{id}",
        fetch("maybe", {"type": 0}, "SELECT * FROM posts WHERE id = $1", (value(0), "int")),
        when({"is_none": LOCAL}, abort(404, "Post not found")),
        give(LOCAL),
        inputs=[ID],
    ),
    reader(
        "/authors/{id}",
        fetch("many", {"type": 0}, "SELECT * FROM posts WHERE author = $1 ORDER BY id", (value(0), "int")),
        give(LOCAL),
        inputs=[ID],
    ),
    reader("/count", fetch("maybe", "int", "SELECT count(*) FROM posts"), give(LOCAL)),
    reader(
        "/tagged",
        fetch(
            "many", "int", "SELECT id FROM posts WHERE $1 IS NULL OR tag = $2 ORDER BY id",
            (value(0), {"optional": "str"}), (value(0), {"optional": "str"}),
        ),
        give(LOCAL),
        inputs=[typed("query", "tag", {"optional": "str"}, default=None)],
    ),
    reader(
        "/title/{id}",
        fetch("maybe", {"type": 0}, "SELECT * FROM posts WHERE id = $1", (value(0), "int")),
        give({"if": [{"is_none": LOCAL}, lit("none"), {"len": {"field": [LOCAL, 2]}}]}),
        inputs=[ID],
    ),
    reader("/null", fetch("maybe", {"type": 1}, "SELECT title, tag FROM posts WHERE id = 2"), give(LOCAL)),
    reader("/two", fetch("maybe", {"type": 0}, "SELECT * FROM posts"), give(LOCAL)),
    reader(
        "/divide",
        when({"==": [value(0), lit(0)]}, abort(422, "n: not 0")),
        fetch("maybe", "int", "SELECT 1 / $1::int4 AS x", (value(0), "int")),
        give(LOCAL),
        inputs=[typed("query", "n", "int")],
    ),
    reader("/moving", fetch("maybe", {"type": 2}, "SELECT * FROM moving"), give(LOCAL)),
]


@pytest.fixture(scope="module")
def url(database):  # noqa: F811
    database.sql(SCHEMA)
    return database.url


@pytest.fixture
def engine(url, monkeypatch):
    monkeypatch.setenv("DATABASE_URL", url)
    engine = another_engine.Engine(json.dumps(make_ir(*ROUTES, types=TYPES)))
    yield engine
    engine.close()


def ask(engine, path):
    future = Future()
    engine.submit(f"GET {path} HTTP/1.1\r\nHost: a\r\n\r\n".encode(), future.set_result)
    head, _, body = future.result(20).partition(b"\r\n\r\n")
    return int(head[9:12]), body.decode()


ERROR = '{"error":"Internal Server Error"}'


@pytest.mark.parametrize("path, status, body", [
    ("/posts/1", 200, '{"id":1,"author":1,"title":"Zoë","tag":"a"}'),
    ("/posts/2", 200, '{"id":2,"author":1,"title":"Again","tag":null}'),
    ("/posts/9", 404, '{"error":"Post not found"}'),
    ("/authors/1", 200, '[{"id":1,"author":1,"title":"Zoë","tag":"a"},{"id":2,"author":1,"title":"Again","tag":null}]'),
    ("/authors/9", 200, "[]"),
    ("/count", 200, "3"),
    ("/tagged", 200, "[1,2,3]"),
    ("/tagged?tag=a", 200, "[1,3]"),
    ("/tagged?tag=b", 200, "[]"),
    ("/title/1", 200, "3"),
    ("/title/9", 200, '"none"'),
    ("/divide?n=1", 200, "1"),
    ("/divide?n=0", 422, '{"error":"n: not 0"}'),
    ("/null", 500, ERROR),
    ("/two", 500, ERROR),
])
def test_reads_typed_rows(engine, path, status, body):
    assert ask(engine, path) == (status, body)


def test_problems_are_logged(engine, capfd):
    capfd.readouterr()
    assert ask(engine, "/null")[0] == ask(engine, "/two")[0] == 500
    assert ask(engine, "/divide?n=0")[0] == 422

    # The abort comes first, so the query is never sent.
    assert capfd.readouterr().err.splitlines() == [
        "/app.py:9: Loose.tag is null",
        "/app.py:9: more than one row",
    ]


def test_startup_warns_about_nullable_columns(url, monkeypatch, capfd):
    monkeypatch.setenv("DATABASE_URL", url)
    capfd.readouterr()
    another_engine.Engine(json.dumps(make_ir(*ROUTES, types=TYPES))).close()

    assert capfd.readouterr().err.splitlines() == [
        '/app.py:9: warning: Loose.tag is not optional, but column "tag" can be null',
        '/app.py:9: warning: Moving.value is not optional, but column "value" can be null',
    ]


def test_changed_table_is_checked_again(url, database, engine, capfd):  # noqa: F811
    assert ask(engine, "/moving") == (200, '{"value":7}')
    database.sql("ALTER TABLE moving ALTER COLUMN value TYPE text")
    capfd.readouterr()
    assert ask(engine, "/moving") == (500, ERROR)
    assert 'Moving.value is int, but column "value" is text' in capfd.readouterr().err

    database.sql("ALTER TABLE moving ALTER COLUMN value TYPE int8 USING value::int8")
    assert ask(engine, "/moving") == (200, '{"value":7}')


OTHER = {"name": "Other", "fields": [["id", "int"], ["secret", "str"], ["posts", {"list": {"type": 0}}]]}


@pytest.mark.parametrize("row, sql, message", [
    ({"type": 1}, "SELECT title FROM posts", "Loose.tag has no column"),
    ({"type": 1}, "SELECT title, tag, tag FROM posts", "Loose.tag has more than one column"),
    ({"type": 1}, "SELECT id AS title, tag FROM posts", 'Loose.title is str, but column "title" is int4'),
    ("int", "SELECT id, author FROM posts", "expected one column, got 2"),
    ("str", "SELECT secret FROM posts", 'the result is str, but column "secret" is uuid'),
    ({"type": 3}, "SELECT * FROM posts", "Other.posts: a row can only have str, int and bool fields"),
    ({"list": "int"}, "SELECT id FROM posts", "a row must be a dataclass, str, int or bool"),
])
def test_rows_that_do_not_fit_stop_startup(url, monkeypatch, row, sql, message):
    monkeypatch.setenv("DATABASE_URL", url)
    ir = make_ir(reader("/x", fetch("maybe", row, sql), give(LOCAL)), types=[*TYPES, OTHER])

    with pytest.raises(ValueError, match=f"/app.py:9: {message}$"):
        another_engine.Engine(json.dumps(ir))


def test_queries_are_only_read_in_get(url, monkeypatch):
    monkeypatch.setenv("DATABASE_URL", url)
    route = handler("POST", "/x", fetch("maybe", "int", "SELECT 1"), give(LOCAL), locals=1)

    with pytest.raises(ValueError, match="only in GET handlers"):
        another_engine.Engine(json.dumps(make_ir(route)))


DEPENDENT_SCHEMA = """
CREATE TABLE people (id int PRIMARY KEY, name text NOT NULL, friend int);
INSERT INTO people VALUES (1, 'Ada', 2), (2, 'Bo', 3), (3, 'Cy', NULL);
CREATE SEQUENCE counter;
"""
PERSON = {"name": "Person", "fields": [["id", "int"], ["name", "str"], ["friend", {"optional": "int"}]]}
PAIR = {"name": "Pair", "fields": [["person", {"type": 0}], ["friend", {"optional": {"type": 0}}]]}


def local(number):
    return {"local": number}


def query(number, sql, *args, mode="maybe", row=None, missing=None):
    arguments = [{"value": argument, "type": kind} for argument, kind in args]
    row = row or {"type": 0}
    fetch = {"local": number, "mode": mode, "row": row, "sql": sql, "args": arguments, "at": f"/app.py:{number}"}
    if missing:
        fetch["missing"] = {"status": missing[0], "message": missing[1]}
    return fetch


def one(number, what):
    return when({"is_none": local(number)}, abort(404, f"{what} not found"))


PERSON_BY_ID = "SELECT * FROM people WHERE id = $1"
FRIEND = {"field": [local(0), 2]}
DEPENDENT_ROUTES = [
    reader(
        "/pair/{id}",
        {"fetch": [query(0, PERSON_BY_ID, (value(0), "int"))]},
        one(0, "Person"),
        {"fetch": [query(1, PERSON_BY_ID, (FRIEND, {"optional": "int"}))]},
        give({"new": {"type": 1, "values": [local(0), local(1)]}}),
        inputs=[ID], locals=2,
    ),
    reader(
        "/chain/{id}",
        {"fetch": [query(0, PERSON_BY_ID, (value(0), "int"))]},
        one(0, "Person"),
        {"fetch": [query(1, PERSON_BY_ID, (FRIEND, {"optional": "int"}))]},
        one(1, "Friend"),
        {"fetch": [query(2, PERSON_BY_ID, ({"field": [local(1), 2]}, {"optional": "int"}))]},
        one(2, "Friend of a friend"),
        give({"list": [{"field": [local(n), 1]} for n in range(3)]}),
        inputs=[ID], locals=3,
    ),
    reader(
        "/both/{id}/{other}",
        {"fetch": [query(0, PERSON_BY_ID, (value(0), "int")), query(1, PERSON_BY_ID, (value(1), "int"))]},
        one(0, "Person"),
        one(1, "Other"),
        give({"list": [{"field": [local(0), 1]}, {"field": [local(1), 1]}]}),
        inputs=[ID, typed("path", "other", "int")], locals=2,
    ),
    reader(
        "/count/{flag}",
        when(
            {"==": [value(0), lit("yes")]},
            {"fetch": [query(0, "SELECT nextval('counter') AS n", row="int")]},
            give(local(0)),
        ),
        {"fetch": [query(1, "SELECT last_value AS n FROM counter", row="int")]},
        give(local(1)),
        inputs=[typed("path", "flag", "str")], locals=2,
    ),
    reader(
        "/next/{id}",
        {"fetch": [query(0, PERSON_BY_ID, ({"+": [value(0), lit(1)]}, "int"))]},
        give(local(0)),
        inputs=[ID],
    ),
    reader(
        "/order/{a}/{b}",
        {"fetch": [
            query(0, PERSON_BY_ID, (value(0), "int"), missing=(404, "A not found")),
            query(1, "SELECT 1 / $1::int4 AS x", (value(1), "int"), row="int"),
        ]},
        give(local(1)),
        inputs=[typed("path", "a", "int"), typed("path", "b", "int")], locals=2,
    ),
    reader(
        "/order-many/{b}",
        {"fetch": [
            query(0, "SELECT * FROM people WHERE id < 0", mode="many", missing=(410, "Gone")),
            query(1, "SELECT 1 / $1::int4 AS x", (value(0), "int"), row="int"),
        ]},
        give(local(1)),
        inputs=[typed("path", "b", "int")], locals=2,
    ),
    reader(
        "/limit",
        when({">": [value(0), lit(100)]}, abort(400, "n: at most 100")),
        {"fetch": [query(0, "SELECT $1::int4 AS x", (value(0), "int"), row="int")]},
        give(local(0)),
        inputs=[typed("query", "n", "int")],
    ),
    reader(
        "/slow",
        *[{"fetch": [query(n, "SELECT 1 AS x FROM pg_sleep(4)", row="int")]} for n in range(3)],
        give(local(2)),
        locals=3,
    ),
]


@pytest.fixture(scope="module")
def dependent_url(url, database):  # noqa: F811
    database.sql(DEPENDENT_SCHEMA)
    return url


def dependent_engine(url, monkeypatch, pool=2):
    monkeypatch.setenv("DATABASE_URL", url)
    monkeypatch.setenv("DATABASE_POOL", str(pool))
    return another_engine.Engine(json.dumps(make_ir(*DEPENDENT_ROUTES, types=[PERSON, PAIR])))


ADA, BO, CY = ('{"id":%d,"name":"%s","friend":%s}' % person for person in [(1, "Ada", 2), (2, "Bo", 3), (3, "Cy", "null")])


@pytest.mark.parametrize("path, status, body", [
    ("/pair/1", 200, f'{{"person":{ADA},"friend":{BO}}}'),
    ("/pair/3", 200, f'{{"person":{CY},"friend":null}}'),
    ("/pair/9", 404, '{"error":"Person not found"}'),
    ("/chain/1", 200, '["Ada","Bo","Cy"]'),
    ("/chain/2", 404, '{"error":"Friend of a friend not found"}'),
    ("/both/1/3", 200, '["Ada","Cy"]'),
    ("/both/9/8", 404, '{"error":"Person not found"}'),
    ("/both/1/8", 404, '{"error":"Other not found"}'),
    ("/next/1", 200, BO),
    ("/next/9223372036854775807", 500, ERROR),
])
def test_queries_use_earlier_results(dependent_url, monkeypatch, path, status, body):
    engine = dependent_engine(dependent_url, monkeypatch)
    try:
        assert ask(engine, path) == (status, body)
    finally:
        engine.close()


BIG = 2**40


@pytest.mark.parametrize("path, status, body", [
    ("/order/1/1", 200, "1"),
    ("/order/1/0", 500, ERROR),
    ("/order/9/0", 404, '{"error":"A not found"}'),
    (f"/order/9/{BIG}", 404, '{"error":"A not found"}'),
    (f"/order/1/{BIG}", 422, '{"error":"Invalid parameter"}'),
    ("/order-many/0", 410, '{"error":"Gone"}'),
    ("/limit?n=5", 200, "5"),
    (f"/limit?n={BIG}", 400, '{"error":"n: at most 100"}'),
])
def test_a_group_answers_in_source_order(dependent_url, monkeypatch, path, status, body):
    engine = dependent_engine(dependent_url, monkeypatch)
    try:
        assert ask(engine, path) == (status, body)
    finally:
        engine.close()


def test_missing_needs_an_error_status(dependent_url, monkeypatch):
    monkeypatch.setenv("DATABASE_URL", dependent_url)
    code = [{"fetch": [query(0, PERSON_BY_ID, (lit(1), "int"), missing=(200, "fine"))]}, give(local(0))]
    with pytest.raises(ValueError, match="/app.py:0: missing with status 200"):
        another_engine.Engine(json.dumps(make_ir(reader("/x", *code), types=[PERSON])))


def test_a_query_runs_only_when_reached(dependent_url, monkeypatch):
    engine = dependent_engine(dependent_url, monkeypatch)
    try:
        counted = ask(engine, "/count/yes")
        assert ask(engine, "/count/no") == counted
        assert ask(engine, "/count/yes")[1] == str(int(counted[1]) + 1)
    finally:
        engine.close()


def test_one_connection_serves_many_dependent_requests(dependent_url, monkeypatch):
    engine = dependent_engine(dependent_url, monkeypatch, pool=1)
    try:
        futures = []
        for _ in range(200):
            futures.append(Future())
            engine.submit(b"GET /chain/1 HTTP/1.1\r\nHost: a\r\n\r\n", futures[-1].set_result)
        assert all(future.result(20).endswith(b'["Ada","Bo","Cy"]') for future in futures)
    finally:
        engine.close()


def test_a_handler_has_ten_seconds_in_total(dependent_url, monkeypatch, capfd):
    engine = dependent_engine(dependent_url, monkeypatch)
    try:
        start = time.monotonic()
        assert ask(engine, "/slow") == (500, ERROR)
        assert 9.5 < time.monotonic() - start < 11
        assert "Postgres did not answer in time" in capfd.readouterr().err
        assert ask(engine, "/pair/1")[0] == 200
    finally:
        engine.close()


def test_at_most_sixteen_queries(dependent_url, monkeypatch):
    monkeypatch.setenv("DATABASE_URL", dependent_url)
    code = [{"fetch": [query(0, "SELECT 1 AS x", row="int")]}] * 17
    with pytest.raises(ValueError, match="more than 16 queries"):
        another_engine.Engine(json.dumps(make_ir(reader("/x", *code, give(local(0))))))
