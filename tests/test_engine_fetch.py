import json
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
    head, _, body = future.result(10).partition(b"\r\n\r\n")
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

    lines = capfd.readouterr().err.splitlines()
    assert lines[0] == "/app.py:9: Loose.tag is null"
    assert lines[1] == "/app.py:9: more than one row"
    assert lines[2] == "/app.py:9: ERROR: division by zero"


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
