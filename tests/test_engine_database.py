import json
import os
import signal
import socket
import subprocess
import threading
import time
from concurrent.futures import Future, ThreadPoolExecutor
from contextlib import suppress
from pathlib import Path
from urllib.parse import quote

import pytest

pytest.importorskip("another_engine")

import another_engine
from test_engine import (
    Client, dump, free_port, give, handler, lit, make_ir, route, start_engine, texts, typed, value,
)

POSTGRES = Path(os.environ.get("PG_BIN", "/opt/homebrew/opt/postgresql@17/bin"))
if not (POSTGRES / "initdb").exists():
    pytest.skip("Postgres 17 is not installed", allow_module_level=True)

CLEAN_ENV = {key: value for key, value in os.environ.items() if not key.startswith(("PG", "DATABASE_"))}
CLEAN_ENV["LC_ALL"] = "C"

SCHEMA = """
CREATE TABLE users (id int PRIMARY KEY, name text, email varchar(50), small int2, big int8, active bool);
INSERT INTO users VALUES
    (1, E'Zo\\u00eb "Z" \\\\ \\U0001f600\\n', 'zoe@example.com', -32768, 9223372036854775807, true),
    (2, NULL, NULL, NULL, NULL, NULL),
    (3, '', 'c@example.com', 0, -1, false);
CREATE TABLE odd (id uuid, price numeric);
CREATE TABLE changing (id int NOT NULL, value int NOT NULL);
INSERT INTO changing VALUES (1, 7);
CREATE TABLE saved (value int NOT NULL);
CREATE ROLE limited LOGIN CONNECTION LIMIT 1;
GRANT SELECT ON users TO limited;
"""

USERS = [
    {"id": 1, "name": 'Zoë "Z" \\ \U0001f600\n', "email": "zoe@example.com",
     "small": -32768, "big": 9223372036854775807, "active": True},
    {"id": 2, "name": None, "email": None, "small": None, "big": None, "active": None},
    {"id": 3, "name": "", "email": "c@example.com", "small": 0, "big": -1, "active": False},
]


class Database:
    def __init__(self, directory):
        self.data = directory / "data"
        self.log = directory / "log"
        self.port = free_port()
        self.url = f"postgres://test@127.0.0.1:{self.port}/postgres"
        self.command("initdb", "-D", self.data, "-U", "test", "-A", "trust", "-E", "UTF8", "--no-sync")

    def command(self, name, *args):
        return subprocess.run(
            [POSTGRES / name, *map(str, args)], env=CLEAN_ENV, check=True, stdout=subprocess.PIPE, text=True,
        ).stdout

    def start(self):
        options = f"-p {self.port} -c listen_addresses=127.0.0.1 -c unix_socket_directories='' -c fsync=off"
        # pg_ctl's output must not be a pipe, because Postgres would keep it open.
        subprocess.run(
            [POSTGRES / "pg_ctl", "-D", self.data, "-l", self.log, "-o", options, "-w", "start"],
            env=CLEAN_ENV, check=True, stdout=subprocess.DEVNULL,
        )

    def stop(self):
        self.command("pg_ctl", "-D", self.data, "-m", "immediate", "-w", "stop")

    def sql(self, sql):
        return self.command("psql", self.url, "-X", "-At", "-v", "ON_ERROR_STOP=1", "-c", sql)


@pytest.fixture(scope="module")
def database(tmp_path_factory):
    database = Database(tmp_path_factory.mktemp("postgres"))
    database.start()
    try:
        database.sql(SCHEMA)
        yield database
    finally:
        database.stop()


def optional(kind):
    return {"optional": kind}


def dataclass(name, *fields):
    return {"name": name, "fields": [list(field) for field in fields]}


TYPES = [
    dataclass("User", ("id", "int"), ("name", optional("str")), ("email", optional("str")),
              ("small", optional("int")), ("big", optional("int")), ("active", optional("bool"))),
    dataclass("Id", ("id", "int")),
    dataclass("X", ("x", "int")),
    dataclass("Text", ("v", "str")),
    dataclass("Flag", ("v", "bool")),
    dataclass("Number", ("v", "int")),
    dataclass("Large", ("n", "int"), ("t", "str")),
    dataclass("Typed", ("small", optional("int")), ("big", optional("int")), ("flag", optional("bool")),
              ("text", optional("str")), ("number", optional("int"))),
    dataclass("Saved", ("value", "int")),
    dataclass("Changing", ("id", "int"), ("value", "int")),
    dataclass("N", ("n", "int")),
    dataclass("Profile", ("user", {"type": 0}), ("all", {"list": {"type": 0}}), ("id", "str")),
]
USER, ID, X, TEXT, FLAG, NUMBER, LARGE, TYPED, SAVED, CHANGING, N = ({"type": n} for n in range(11))


def query(sql, *args, row=X, mode="maybe", local=0, missing=None):
    """`args` are values, sent as text."""
    fetch = {"local": local, "mode": mode, "row": row, "sql": sql, "at": None,
             "args": [{"value": argument, "type": "str"} for argument in args]}
    if missing:
        fetch["missing"] = {"status": missing[0], "message": missing[1]}
    return fetch


def reads(method, path, *queries, inputs=(), status=200):
    """Runs the queries one after another and returns the last result."""
    code = [{"fetch": [query]} for query in queries]
    return handler(method, path, *code, give({"local": len(queries) - 1}),
                   inputs=list(inputs), locals=len(queries), status=status)


def sleep(seconds, local=0):
    return query(f"SELECT 1 AS x FROM pg_sleep({seconds})", local=local)


def typed_optional(name, kind):
    return typed("query", name, optional(kind), default=None)


ALL_USERS = "SELECT * FROM users ORDER BY id"
BY_ID = "SELECT id FROM users WHERE id = $1"
ROUTES = [
    route("GET", "/hello", "hello"),
    handler(
        "GET", "/users/{id}",
        {"fetch": [
            query("SELECT * FROM users WHERE id = $1", value(0), row=USER, missing=(404, "User not found")),
            query(ALL_USERS, row=USER, mode="many", local=1),
        ]},
        give({"new": {"type": 11, "values": [{"local": 0}, {"local": 1}, value(0)]}}),
        inputs=texts("id"), locals=2,
    ),
    reads("HEAD", "/all", query(ALL_USERS, row=USER, mode="many")),
    reads("GET", "/all", query(ALL_USERS, row=USER, mode="many")),
    reads("GET", "/first", query(ALL_USERS, row=USER)),
    reads("GET", "/one/{id}", query(BY_ID, value(0), row=ID), inputs=texts("id")),
    reads("GET", "/list/{id}", query(BY_ID, value(0), row=ID, mode="many"), inputs=texts("id")),
    reads("GET", "/text/{v}", query("SELECT $1::text AS v", value(0), row=TEXT), inputs=texts("v")),
    reads("GET", "/bool/{v}", query("SELECT $1::bool AS v", value(0), row=FLAG), inputs=texts("v")),
    reads("GET", "/big/{v}", query("SELECT $1::int8 AS v", value(0), row=NUMBER), inputs=texts("v")),
    reads("GET", "/divide/{v}", query("SELECT 1 / $1::int4 AS v", value(0), row=NUMBER), inputs=texts("v")),
    reads("GET", "/changing", query("SELECT * FROM changing", row=CHANGING)),
    reads("GET", "/large", query(
        "SELECT n, repeat('x', 1000) AS t FROM generate_series(1, 5000) AS n", row=LARGE, mode="many",
    )),
    reads("GET", "/sleep", sleep(0.5)),
    reads("GET", "/sleep-twice", sleep(0.5), sleep(0.5, local=1)),
    reads("GET", "/sleep-long-twice", sleep(3.5), sleep(3.5, local=1)),
    reads("GET", "/sleep-long", sleep(1.8)),
    reads("GET", "/sleep-forever", sleep(60)),
    reads(
        "GET", "/typed",
        query(
            "SELECT $1::int2 AS small, $2::int8 AS big, $3::bool AS flag, $4::text AS text, $5::int4 AS number",
            *[value(n) for n in range(5)], row=TYPED,
        ),
        inputs=[
            typed_optional("small", "int"), typed_optional("big", "int"),
            typed_optional("flag", "bool"), typed_optional("text", "str"), typed_optional("number", "str"),
        ],
    ),
    reads(
        "POST", "/saved", query("INSERT INTO saved VALUES ($1) RETURNING value", value(0), row=SAVED),
        inputs=[typed("body", "value", "int")], status=201,
    ),
    reads("GET", "/many", *[query(f"SELECT {n} AS n", row=N, local=n) for n in range(16)]),
]
for number, route_ir in enumerate(ROUTES):
    for statement in route_ir["code"]:
        for fetch in statement.get("fetch", []):
            fetch["at"] = f"{route_ir['method']} {route_ir['path']}"
IR = make_ir(*ROUTES, types=TYPES)


def get(path):
    return f"GET {path} HTTP/1.1\r\nHost: a\r\n\r\n".encode()


class Engine:
    def __init__(self, database, pool=2, role="test", port=None):
        url = f"postgres://{role}@127.0.0.1:{port or database.port}/postgres"
        env = CLEAN_ENV | {"DATABASE_URL": url, "DATABASE_POOL": str(pool)}
        self.process, self.port = start_engine(workers=1, ir=IR, env=env)

    def get(self, path):
        with Client(self.port) as client:
            client.socket.settimeout(15)
            status, _, body = client.request(get(path))
            return status, body

    def timed_get(self, path):
        start = time.monotonic()
        return *self.get(path), time.monotonic() - start

    def stop(self):
        self.process.terminate()
        return self.process.communicate(timeout=10)[1]


@pytest.fixture
def start(database):
    engines = []

    def start(**options):
        engines.append(Engine(database, **options))
        return engines[-1]

    yield start
    for engine in engines:
        engine.process.kill()
        engine.process.communicate()


@pytest.fixture(scope="module")
def engine(database):
    engine = Engine(database)
    yield engine
    engine.process.kill()
    engine.process.communicate()


@pytest.mark.parametrize("path, status, data", [
    ("/users/1", 200, {"user": USERS[0], "all": USERS, "id": "1"}),
    ("/users/9", 404, {"error": "User not found"}),
    ("/all", 200, USERS),
    ("/first", 500, {"error": "Internal Server Error"}),
    ("/one/1", 200, {"id": 1}),
    ("/one/9", 200, None),
    ("/list/1", 200, [{"id": 1}]),
    ("/list/9", 200, []),
    ("/many", 200, {"n": 15}),
])
def test_results(engine, path, status, data):
    assert engine.get(path) == (status, dump(data))


def test_head_runs_the_query_without_a_body(engine):
    with Client(engine.port) as client:
        client.send(b"HEAD /all HTTP/1.1\r\nHost: a\r\n\r\n")
        _, headers, _ = client.receive(head_only=True)
        assert int(headers["content-length"]) == len(dump(USERS).encode())
        assert client.request(get("/hello"))[2] == '"hello"'


def test_large_results(engine):
    expected = [{"n": n, "t": "x" * 1000} for n in range(1, 5001)]

    assert engine.get("/large") == (200, dump(expected))


@pytest.mark.parametrize("value", [
    "'; DROP TABLE users; --", "$1", "\\", "%", "é\U0001f600", "\x01\x7f\n", "null", "x" * 10_000,
])
def test_hostile_text_is_only_a_value(engine, value):
    assert engine.get("/text/" + quote(value, safe="")) == (200, dump({"v": value}))
    assert engine.get("/one/1") == (200, '{"id":1}')


@pytest.mark.parametrize("path", [
    "/one/1%20OR%201=1", "/one/2147483648", "/one/1.0", "/one/0x1", "/one/%D9%A1", "/one/%FF", "/one/-",
    "/text/a%00b", "/bool/maybe", "/big/9223372036854775808", "/users/null",
])
def test_invalid_parameters(engine, path):
    assert engine.get(path) == (422, '{"error":"Invalid parameter"}')


@pytest.mark.parametrize("path, value", [
    ("/bool/true", True), ("/bool/F", False), ("/big/-9223372036854775808", -(2 ** 63)), ("/big/+7", 7),
])
def test_converted_parameters(engine, path, value):
    assert engine.get(path) == (200, dump({"v": value}))


def test_queries_of_a_request_share_one_connection(engine):
    status, _, seconds = engine.timed_get("/sleep-twice")

    assert status == 200
    assert 1.0 <= seconds < 1.4


def test_other_connections_are_served_while_one_waits(engine):
    with Client(engine.port) as slow, Client(engine.port) as fast:
        slow.send(get("/sleep"))
        start = time.monotonic()
        for _ in range(20):
            assert fast.request(get("/hello"))[2] == '"hello"'
            assert fast.request(get("/one/1"))[2] == '{"id":1}'
        assert time.monotonic() - start < 0.4
        assert slow.receive()[2] == '{"x":1}'


def test_pipelined_requests_stay_in_order(engine):
    with Client(engine.port) as client:
        start = time.monotonic()
        client.send(get("/hello") + get("/sleep") + get("/one/3") + get("/one/x") + get("/hello"))
        assert client.receive()[2] == '"hello"'
        assert time.monotonic() - start < 0.4
        assert client.receive()[2] == '{"x":1}'
        assert client.receive()[2] == '{"id":3}'
        assert client.receive()[0] == 422
        assert client.receive()[2] == '"hello"'


def test_query_waits_for_the_whole_request(database, engine):
    count = "SELECT calls FROM (SELECT count(*) AS calls FROM pg_stat_activity WHERE query LIKE '%pg_sleep(0.5)%' AND state = 'active' AND pid <> pg_backend_pid()) AS c"
    with Client(engine.port) as client:
        client.send(b"GET /sleep HTTP/1.1\r\nHost: a\r\nContent-Length: 2\r\n\r\n1")
        time.sleep(0.2)
        assert database.sql(count).strip() == "0"
        client.send(b"2")
        assert client.receive()[2] == '{"x":1}'


def test_busy_pool_is_503_after_a_second(start):
    engine = start(pool=1)
    assert engine.get("/one/1")[0] == 200

    with ThreadPoolExecutor(10) as threads:
        answers = list(threads.map(engine.timed_get, ["/sleep-long"] * 10))

    assert sorted(status for status, _, _ in answers) == [200] + [503] * 9
    for status, body, seconds in answers:
        if status == 503:
            assert body == '{"error":"Service Unavailable"}'
            assert 0.9 < seconds < 1.6
    assert engine.get("/one/1")[0] == 200


def test_queries_share_the_only_connection(start):
    engine = start(pool=1)

    assert engine.get("/many") == (200, '{"n":15}')
    with ThreadPoolExecutor(20) as threads:
        answers = list(threads.map(engine.get, [f"/text/{n}" for n in range(500)]))
    assert answers == [(200, dump({"v": str(n)})) for n in range(500)]


def test_role_with_one_connection(start):
    engine = start(pool=2, role="limited")

    begin = time.monotonic()
    for _ in range(5):
        assert engine.get("/users/1")[0] == 200
    assert time.monotonic() - begin < 0.9
    with ThreadPoolExecutor(8) as threads:
        answers = list(threads.map(engine.get, ["/users/1"] * 100))
    assert {status for status, _ in answers} == {200}


def test_time_limit_is_per_query(start):
    engine = start(pool=1)
    status, _, seconds = engine.timed_get("/sleep-long-twice")

    assert status == 200
    assert 7 <= seconds < 8


def test_slow_query_is_a_logged_500(database, start):
    engine = start(pool=1)
    status, body, seconds = engine.timed_get("/sleep-forever")

    assert (status, body) == (500, '{"error":"Internal Server Error"}')
    assert 4.9 < seconds < 5.8
    assert engine.get("/one/1")[0] == 200
    assert "GET /sleep-forever: ERROR: canceling statement due to statement timeout" in engine.stop()


def test_failing_query_is_a_logged_500(start):
    engine = start(pool=1)

    assert engine.get("/divide/0") == (500, '{"error":"Internal Server Error"}')
    assert engine.get("/divide/1") == (200, '{"v":1}')
    assert engine.stop() == "GET /divide/{v}: ERROR: division by zero\n"


def test_frozen_connection_is_replaced(database, start):
    engine = start(pool=1)
    assert engine.get("/one/1")[0] == 200
    pid = int(database.sql("SELECT pid FROM pg_stat_activity WHERE query LIKE 'SELECT id FROM users%' ORDER BY backend_start DESC LIMIT 1"))

    os.kill(pid, signal.SIGSTOP)
    try:
        status, _, seconds = engine.timed_get("/one/1")
        assert status == 500
        assert 5.9 < seconds < 6.8
        assert engine.get("/one/1") == (200, '{"id":1}')
    finally:
        os.kill(pid, signal.SIGCONT)
    assert "did not answer in time" in engine.stop()


def test_changed_table_recovers_at_once(database, start):
    engine = start(pool=1)
    assert engine.get("/changing") == (200, '{"id":1,"value":7}')

    database.sql("ALTER TABLE changing ALTER COLUMN value TYPE int8")
    assert engine.get("/changing") == (200, '{"id":1,"value":7}')
    database.sql("ALTER TABLE changing ALTER COLUMN value TYPE text")
    assert engine.get("/changing") == (500, '{"error":"Internal Server Error"}')
    database.sql("ALTER TABLE changing ALTER COLUMN value TYPE int USING value::int")
    assert engine.get("/changing") == (200, '{"id":1,"value":7}')
    assert 'Changing.value is int, but column "value" is text' in engine.stop()


def test_reconnects_after_a_drop(database, start):
    engine = start()
    assert engine.get("/users/1")[0] == 200

    database.sql("SELECT pg_terminate_backend(pid) FROM pg_stat_activity WHERE pid <> pg_backend_pid() AND backend_type = 'client backend'")
    time.sleep(0.2)
    assert engine.get("/users/1")[0] == 200

    database.stop()
    try:
        status, body, seconds = engine.timed_get("/users/1")
        assert (status, body) == (503, '{"error":"Service Unavailable"}')
        assert seconds < 1.6
        assert engine.get("/hello")[0] == 200
    finally:
        database.start()
    assert engine.get("/users/1")[0] == 200
    assert "cannot connect to the database" in engine.stop()


def test_connection_lost_during_a_query(database, start):
    engine = start()
    with Client(engine.port) as client:
        client.send(get("/sleep-long"))
        time.sleep(0.5)
        database.sql("SELECT pg_terminate_backend(pid) FROM pg_stat_activity WHERE query LIKE '%pg_sleep(1.8)%' AND pid <> pg_backend_pid()")
        assert client.receive()[0] == 500
        assert client.request(get("/one/1"))[0] == 200


def test_killed_connection_that_closes_late_is_not_reused(database, start):
    # Postgres reports the kill before it closes the socket. This proxy delays the close.
    def forward(source, target):
        with suppress(OSError):
            while data := source.recv(65536):
                target.sendall(data)
        time.sleep(1)
        with suppress(OSError):
            target.shutdown(socket.SHUT_RDWR)

    def accept():
        while True:
            near, _ = proxy.accept()
            far = socket.create_connection(("127.0.0.1", database.port))
            for pair in [(near, far), (far, near)]:
                threading.Thread(target=forward, args=pair, daemon=True).start()

    proxy = socket.create_server(("127.0.0.1", 0))
    threading.Thread(target=accept, daemon=True).start()
    engine = start(pool=1, port=proxy.getsockname()[1])
    with Client(engine.port) as client:
        client.send(get("/sleep-long"))
        time.sleep(0.5)
        database.sql("SELECT pg_terminate_backend(pid) FROM pg_stat_activity WHERE query LIKE '%pg_sleep(1.8)%' AND pid <> pg_backend_pid()")
        assert client.receive()[0] == 500
        assert client.request(get("/one/1"))[0] == 200


def test_in_process_engine(database, monkeypatch):
    monkeypatch.setenv("DATABASE_URL", database.url)
    monkeypatch.setenv("DATABASE_POOL", "2")

    def submit(path):
        future = Future()
        future.set_running_or_notify_cancel()
        engine.submit(get(path), future.set_result)
        return future

    engine = another_engine.Engine(json.dumps(IR))
    try:
        start = time.monotonic()
        responses = [future.result(5) for future in [submit("/sleep"), submit("/sleep")]]
        assert 0.5 <= time.monotonic() - start < 0.9
        assert all(response.endswith(b'{"x":1}') for response in responses)

        running, abandoned = submit("/sleep"), submit("/sleep-long-twice")
        time.sleep(0.1)
        start = time.monotonic()
    finally:
        engine.close()
    assert time.monotonic() - start < 6
    assert running.result(0).endswith(b'{"x":1}')
    assert abandoned.result(0) == b""


def test_typed_arguments(engine):
    empty = {"small": None, "big": None, "flag": None, "text": None, "number": None}

    def ask(query):
        status, body = engine.get(f"/typed?{query}")
        return status, json.loads(body)

    assert ask("") == (200, empty)
    assert ask(f"small=-32768&big={2**63 - 1}&flag=false&text=%C3%A9+%27&number=12") == (
        200, {"small": -32768, "big": 2**63 - 1, "flag": False, "text": "é '", "number": 12},
    )
    assert ask("text=") == (200, empty | {"text": ""})
    for query in ("small=32768", "text=%00", "number=x", "number="):
        assert ask(query) == (422, {"error": "Invalid parameter"})
    assert ask("small=x") == (422, {"error": "query.small: expected int"})


def test_invalid_input_runs_no_query(database, engine):
    def post(body):
        head = f"POST /saved HTTP/1.1\r\nHost: a\r\nContent-Type: application/json\r\nContent-Length: {len(body)}\r\n\r\n"
        return (head + body).encode()

    with Client(engine.port) as client:
        client.send(post('{"value":"1"}') + post("{") + post('{"value":5}'))
        assert [client.receive()[::2] for _ in range(3)] == [
            (422, '{"error":"body.value: expected int"}'),
            (400, '{"error":"Invalid JSON body"}'),
            (201, '{"value":5}'),
        ]
    assert database.sql("SELECT value FROM saved") == "5\n"


@pytest.mark.parametrize("kind, sql, message", [
    ("int", "SELECT 1 AS x WHERE $1::text IS NOT NULL", r"\$1 is text, but the value is int"),
    ("int", "SELECT 1 AS x WHERE $1::bool", r"\$1 is bool, but the value is int"),
    ("bool", "SELECT 1 AS x WHERE $1::int4 > 0", r"\$1 is int4, but the value is bool"),
])
def test_input_of_the_wrong_type_stops_the_server(database, monkeypatch, kind, sql, message):
    monkeypatch.setenv("DATABASE_URL", database.url)
    broken = reads("GET", "/broken", query(sql, value(0)), inputs=[typed("query", "x", kind)])
    broken["code"][0]["fetch"][0]["args"][0]["type"] = kind
    broken["code"][0]["fetch"][0]["at"] = "GET /broken"

    with pytest.raises(ValueError, match=f"GET /broken: .*{message}"):
        another_engine.serve(json.dumps(make_ir(broken, types=TYPES)), "127.0.0.1", free_port())


@pytest.mark.parametrize("broken, message", [
    (query("SELEC 1"), "syntax error"),
    (query("SELECT * FROM missing"), 'relation "missing" does not exist'),
    (query("SELECT id FROM odd", row=ID), 'Id.id is int, but column "id" is uuid'),
    (query("SELECT 1 AS x FROM odd WHERE price = $1", lit("1")), r"unsupported type numeric for \$1"),
    (query("SELECT 1 AS x WHERE 1 = $1"), "expected 1 arguments, got 0"),
    (query("SELECT 1 AS x", lit("1")), "expected 0 arguments, got 1"),
    (query("SELECT 1 AS x, 2 AS x"), "X.x has more than one column"),
    (query("SELECT 1 AS x; DROP TABLE users"), "multiple commands"),
])
def test_bad_queries_stop_the_server(database, monkeypatch, broken, message):
    monkeypatch.setenv("DATABASE_URL", database.url)
    broken["at"] = "GET /broken"
    ir = make_ir(reads("GET", "/broken", broken), types=TYPES)

    with pytest.raises(ValueError, match=f"GET /broken: .*{message}"):
        another_engine.serve(json.dumps(ir), "127.0.0.1", free_port())


@pytest.mark.parametrize("url, pool, message", [
    (None, None, "DATABASE_URL must be set"),
    ("nonsense", None, "DATABASE_URL"),
    ("postgres://test@127.0.0.1:1/postgres", None, "cannot connect to the database"),
    ("postgres://test@127.0.0.1:1/postgres", "0", "DATABASE_POOL"),
])
def test_bad_settings_stop_the_server(monkeypatch, url, pool, message):
    for name, value in [("DATABASE_URL", url), ("DATABASE_POOL", pool)]:
        if value is None:
            monkeypatch.delenv(name, raising=False)
        else:
            monkeypatch.setenv(name, value)

    with pytest.raises(ValueError, match=message):
        another_engine.serve(json.dumps(IR), "127.0.0.1", free_port())


def test_shutdown_under_load_answers_every_request(start):
    engine = start(pool=4)

    def request_until_closed(path):
        with Client(engine.port) as client:
            while True:
                status, headers, _ = client.request(get(path))
                if status != 200 or "connection" in headers:
                    return status, headers.get("connection")

    with Client(engine.port) as idle, ThreadPoolExecutor(16) as threads:
        idle.request(get("/hello"))
        clients = [threads.submit(request_until_closed, path) for path in ["/hello", "/one/1", "/sleep"] * 4]
        time.sleep(0.7)
        begin = time.monotonic()
        engine.process.terminate()
        assert idle.is_closed()
        assert {client.result() for client in clients} == {(200, "close")}
        engine.process.wait(timeout=5)
        assert time.monotonic() - begin < 2.5
