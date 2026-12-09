import json
import time
from concurrent.futures import Future

import pytest

from test_engine import abort, give, handler, lit, make_ir, typed, value
from test_engine_database import Database, database  # noqa: F401

import another_engine

SCHEMA = """
CREATE TABLE accounts (
    id serial PRIMARY KEY, name varchar(10) NOT NULL UNIQUE, balance int NOT NULL DEFAULT 0 CHECK (balance >= 0)
);
CREATE TABLE notes (
    account int NOT NULL REFERENCES accounts DEFERRABLE INITIALLY DEFERRED, text text NOT NULL
);
CREATE TABLE numbers (n int4 NOT NULL);
CREATE TABLE stale (id int NOT NULL);
INSERT INTO stale VALUES (1);
"""

ERROR = '{"error":"Internal Server Error"}'
NAME = typed("path", "name", {"optional": "str"})
N = typed("query", "n", "int", default=0)


def query(local, sql, *args, mode="execute", row=None, missing=None, kind="str"):
    fetch = {"local": local, "mode": mode, "sql": sql, "at": f"/app.py:{local}",
             "args": [{"value": argument, "type": kind} for argument in args]}
    if row:
        fetch["row"] = row
    if missing:
        fetch["missing"] = {"status": missing[0], "message": missing[1]}
    return {"fetch": [fetch]}


def each(statement, items, item):
    statement["fetch"][0]["each"] = {"list": items, "local": item}
    return statement


def local(number):
    return {"local": number}


def insert(local=0, name=value(0)):
    return query(local, "INSERT INTO accounts (name) VALUES ($1)", name)


def writer(path, *code, method="POST", inputs=(NAME,), locals=3):
    return handler(method, path, *code, inputs=list(inputs), locals=locals)


ROUTES = [
    writer("/accounts/{name}", insert(), give(local(0))),
    writer("/twice/{name}", insert(), insert(1), give(local(1))),
    writer("/abort/{name}", insert(), abort(400, "No")),
    writer(
        "/missing/{name}", insert(),
        query(1, "SELECT id FROM accounts WHERE name = 'nobody'", mode="maybe", row="int", missing=(404, "Nobody")),
        give(local(0)),
    ),
    writer("/fail/{name}", insert(), query(1, "SELECT 1 / 0 AS x", mode="maybe", row="int"), give(local(0))),
    writer("/late/{name}", insert(), give({"//": [local(0), lit(0)]})),
    writer(
        "/pay/{name}", query(0, "UPDATE accounts SET balance = balance - $1::int4 WHERE name = $2", value(1), value(0)),
        give(local(0)), inputs=[NAME, N],
    ),
    writer(
        "/note/{name}",
        query(0, "INSERT INTO notes VALUES ($1::int4, 'hi')", {"+": [value(1), lit(1000)]}),
        give(local(0)), inputs=[NAME, N],
    ),
    writer(
        "/stale/{name}",
        query(0, "SELECT * FROM stale", mode="maybe", row={"type": 0}),
        insert(1), give(local(0)),
    ),
    writer("/delete/{name}", query(0, "DELETE FROM accounts WHERE name = $1", value(0), missing=(404, "No such account")),
           give(local(0))),
    writer(
        "/slow/{name}", insert(),
        *[query(n, "SELECT 1 AS x FROM pg_sleep(4)", mode="maybe", row="int") for n in (1, 2, 3)],
        give(local(0)), locals=4,
    ),
    writer("/count", query(0, "SELECT count(*) FROM accounts", mode="maybe", row="int"), give(local(0)),
           method="GET", inputs=()),
    writer("/zero", query(0, "SELECT 0 AS n", mode="maybe", row="int", missing=(404, "None")), give(local(0)),
           method="GET", inputs=()),
    writer("/sneaky/{name}", query(0, "SELECT 1 AS x FROM (SELECT set_config('x.y', $1, false)) AS s", value(0),
                                   mode="maybe", row="int"),
           query(1, "INSERT INTO accounts (name) VALUES ($1) RETURNING id", value(0), mode="maybe", row="int"),
           give(local(1)), method="GET"),
]
NUMBERS = "SELECT n FROM generate_series(1, $1::int4) AS n"
ROUTES += [
    writer(
        "/numbers", query(0, NUMBERS, value(0), mode="many", row="int"),
        each(query(1, "INSERT INTO numbers VALUES ($1)", local(2), kind="int"), local(0), 2),
        give(local(1)), inputs=[N],
    ),
    writer(
        "/big", each(query(0, "INSERT INTO numbers VALUES ($1)", local(1), kind="int"), {"list": [lit(1), lit(2**40)]}, 1),
        give(local(0)), inputs=(),
    ),
    writer(
        "/names/{name}",
        each(insert(name=local(1)), {"list": [lit("a"), value(0), lit("c")]}, 1),
        give(local(0)),
    ),
    writer("/none", each(insert(name=local(1)), {"list": []}, 1), give(local(0)), inputs=()),
    writer("/scalar", each(insert(name=local(1)), lit(3), 1), give(local(0)), inputs=()),
]
ROUTES.append(writer(
    "/bulk", each(insert(name={"field": [local(1), 0]}), value(0), 1), give(local(0)),
    inputs=[typed("body", "people", {"list": {"type": 1}})],
))
TYPES = [{"name": "Stale", "fields": [["id", "int"]]}, {"name": "Person", "fields": [["name", "str"]]}]


@pytest.fixture(scope="module")
def url(database):  # noqa: F811
    database.sql(SCHEMA)
    return database.url


@pytest.fixture
def engine(url, monkeypatch):
    monkeypatch.setenv("DATABASE_URL", url)
    monkeypatch.setenv("DATABASE_POOL", "1")
    engine = another_engine.Engine(json.dumps(make_ir(*ROUTES, types=TYPES)))
    yield engine
    engine.close()


def ask(engine, path, method="POST"):
    future = Future()
    engine.submit(f"{method} {path} HTTP/1.1\r\nHost: a\r\nContent-Length: 0\r\n\r\n".encode(), future.set_result)
    head, _, body = future.result(20).partition(b"\r\n\r\n")
    return int(head[9:12]), body.decode()


def names(database):  # noqa: F811
    return database.sql("SELECT name FROM accounts ORDER BY id").split()


def test_a_write_is_committed(engine, database):  # noqa: F811
    assert ask(engine, "/accounts/ada") == (200, "1")
    assert ask(engine, "/twice/bo") == (409, '{"error":"Conflict"}')
    assert ask(engine, "/count", "GET") == (200, "1")
    assert names(database) == ["ada"]


@pytest.mark.parametrize("path, status, body", [
    ("/abort/x", 400, '{"error":"No"}'),
    ("/missing/x", 404, '{"error":"Nobody"}'),
    ("/fail/x", 500, ERROR),
    ("/late/x", 500, ERROR),
    ("/accounts/ada", 409, '{"error":"Conflict"}'),
    ("/accounts/null", 200, "1"),
    ("/accounts/toolongforit", 422, '{"error":"Invalid input"}'),
    ("/pay/ada?n=1", 422, '{"error":"Invalid input"}'),
    ("/note/x?n=1", 409, '{"error":"Conflict"}'),
    ("/delete/nobody", 404, '{"error":"No such account"}'),
])
def test_everything_but_a_success_rolls_back(engine, database, path, status, body):  # noqa: F811
    database.sql("TRUNCATE accounts RESTART IDENTITY CASCADE; INSERT INTO accounts (name) VALUES ('ada')")
    assert ask(engine, path) == (status, body)
    expected = ["ada", "null"] if path == "/accounts/null" else ["ada"]
    assert names(database) == expected
    assert ask(engine, "/accounts/bo") == (200, "1")


def test_null_is_invalid_input(url, monkeypatch, database):  # noqa: F811
    monkeypatch.setenv("DATABASE_URL", url)
    route = writer("/x", insert(name=lit(None)), give(local(0)), inputs=())
    engine = another_engine.Engine(json.dumps(make_ir(route)))
    try:
        assert ask(engine, "/x") == (422, '{"error":"Invalid input"}')
    finally:
        engine.close()


def test_problems_are_logged(engine, capfd):
    assert ask(engine, "/fail/x")[0] == 500
    assert ask(engine, "/accounts/toolongforit")[0] == 422
    assert capfd.readouterr().err == "/app.py:1: ERROR: division by zero\n"


def test_zero_is_a_row(engine):
    assert ask(engine, "/zero", "GET") == (200, "0")


def test_a_get_handler_cannot_write(engine, capfd):
    assert ask(engine, "/sneaky/eve", "GET") == (500, ERROR)
    assert "cannot execute INSERT in a read-only transaction" in capfd.readouterr().err


def test_execute_is_refused_in_a_get_handler(url, monkeypatch):
    monkeypatch.setenv("DATABASE_URL", url)
    route = writer("/x", insert(name=lit("a")), give(local(0)), method="GET", inputs=())
    with pytest.raises(ValueError, match="/app.py:0: execute in a GET handler"):
        another_engine.Engine(json.dumps(make_ir(route)))


def test_a_changed_table_runs_the_handler_again(engine, database, capfd):  # noqa: F811
    database.sql("TRUNCATE accounts RESTART IDENTITY CASCADE")
    assert ask(engine, "/stale/a") == (200, '{"id":1}')
    database.sql("ALTER TABLE stale ALTER COLUMN id TYPE int8")
    assert ask(engine, "/stale/b") == (200, '{"id":1}')
    assert names(database) == ["a", "b"]
    assert "/app.py" not in capfd.readouterr().err


def test_a_handler_out_of_time_rolls_back(engine, database):  # noqa: F811
    database.sql("TRUNCATE accounts RESTART IDENTITY CASCADE")
    start = time.monotonic()
    assert ask(engine, "/slow/x") == (500, ERROR)
    assert time.monotonic() - start < 11
    assert ask(engine, "/accounts/y") == (200, "1")
    assert names(database) == ["y"]


@pytest.mark.parametrize("path, status, body, count", [
    ("/numbers?n=3", 200, "3", 3),
    ("/numbers?n=0", 200, "0", 0),
    ("/numbers?n=10000", 200, "10000", 10000),
    ("/numbers?n=10001", 422, '{"error":"At most 10000 items"}', 0),
    ("/big", 422, '{"error":"Invalid parameter"}', 0),
])
def test_execute_over_a_list(engine, database, path, status, body, count):  # noqa: F811
    database.sql("TRUNCATE numbers")
    assert ask(engine, path) == (status, body)
    assert database.sql("SELECT count(*), coalesce(sum(n), 0) FROM numbers") == f"{count}|{count * (count + 1) // 2}\n"


def test_a_failed_item_rolls_back_the_list(engine, database, capfd):  # noqa: F811
    database.sql("TRUNCATE accounts RESTART IDENTITY CASCADE")
    assert ask(engine, "/names/b") == (200, "3")
    assert ask(engine, "/names/c") == (409, '{"error":"Conflict"}')
    # The first item that fails decides.
    assert ask(engine, "/names/toolongforit") == (409, '{"error":"Conflict"}')
    assert ask(engine, "/none") == (200, "0")
    assert names(database) == ["a", "b", "c"]
    assert ask(engine, "/scalar") == (500, ERROR)
    assert capfd.readouterr().err.endswith("POST /scalar: execute over a value that is not a list\n")


def test_rollback_mode_keeps_nothing(url, database, monkeypatch, capfd):  # noqa: F811
    database.sql("TRUNCATE accounts RESTART IDENTITY CASCADE; INSERT INTO accounts (name) VALUES ('ada')")
    monkeypatch.delenv("DATABASE_URL", raising=False)
    engine = another_engine.Engine(json.dumps(make_ir(*ROUTES, types=TYPES)), database=url, rollback=True)
    try:
        assert ask(engine, "/accounts/bo") == (200, "1")
        for path, status in [("/abort/x", 400), ("/fail/x", 500), ("/twice/cy", 409), ("/note/x?n=1", 409)]:
            assert ask(engine, path)[0] == status
        assert ask(engine, "/sneaky/eve", "GET") == (500, ERROR)
        assert ask(engine, "/count", "GET") == (200, "2")
        assert ask(engine, "/names/z") == (200, "3")
        # Other connections never see the writes.
        assert names(database) == ["ada"]
    finally:
        engine.close()
    assert names(database) == ["ada"]
    assert "cannot execute INSERT in a read-only transaction" in capfd.readouterr().err


def test_each_rollback_engine_has_its_own_transaction(url, database):  # noqa: F811
    database.sql("TRUNCATE accounts RESTART IDENTITY CASCADE")
    ir = json.dumps(make_ir(*ROUTES, types=TYPES))
    first = another_engine.Engine(ir, database=url, rollback=True)
    second = another_engine.Engine(ir, database=url, rollback=True)
    try:
        assert ask(first, "/accounts/a") == (200, "1")
        assert ask(second, "/count", "GET") == (200, "0")
    finally:
        first.close()
        second.close()


def test_execute_over_a_list_from_the_body(engine, database):  # noqa: F811
    database.sql("TRUNCATE accounts RESTART IDENTITY CASCADE")
    body = json.dumps({"people": [{"name": "a"}, {"name": "b"}]})
    future = Future()
    head = f"POST /bulk HTTP/1.1\r\nHost: a\r\nContent-Type: application/json\r\nContent-Length: {len(body)}\r\n\r\n"
    engine.submit((head + body).encode(), future.set_result)
    assert future.result(10).endswith(b"\r\n\r\n2")
    assert names(database) == ["a", "b"]
