import json
import os
from decimal import Decimal
import signal
import subprocess
import sys
import textwrap
import threading
from concurrent.futures import ThreadPoolExecutor
from typing import Annotated

import pytest

from another import Another
from another.databases.native import Native
from another.db import Create, Model, desc, many
from another.engine import InProcessEngine
from another.errors import Conflict, NotFound
from another.testclient import TestClient
from another.validate import Length, Range


class Note(Model):
    id: int
    title: Annotated[str, Length(1, 50)]
    done: bool
    tag: str | None = None


class Other(Model, table="notes"):
    id: int
    text: str


class Product(Model):
    id: int
    price: Decimal


class Coupon(Model, key="code"):
    code: Decimal


class Keyed(Model):
    id: Annotated[int, Range(1, None)]
    total: int


class Tag(Model, key="name"):
    name: str
    uses: int


def build(database=None) -> Another:
    app = Another(database=database)

    @app.post("/notes", status=201)
    def add(note: Create[Note]) -> Note:
        return Note.create(note)

    @app.get("/notes")
    def notes(done: bool | None = None, tag: str | None = None, limit: int = 10, offset: int = 0) -> list[Note]:
        return Note.filter(Note.done == done, Note.tag == tag).order_by(desc(Note.id)).limit(limit).offset(offset).all()

    @app.post("/after/{id}", status=201)
    def after(id: int, note: Create[Note]) -> Note:
        before = Note.get(id)
        return Note.create(note)

    @app.get("/titles")
    def titles() -> list[Note]:
        return Note.order_by(Note.title).all()

    @app.get("/notes/{id}")
    def one(id: int) -> Note:
        return Note.get(id)

    @app.get("/first")
    def first() -> Note | None:
        return Note.order_by(desc(Note.title)).first()

    @app.put("/notes/{id}/done")
    def finish(id: int) -> None:
        changed = Note.filter(Note.id == id).update(done=True)
        if not changed:
            raise NotFound("No such note")

    @app.put("/notes/{id}/tag/{tag}")
    def retag(id: int, tag: str) -> None:
        Note.filter(Note.id == id).update(tag=tag)

    @app.delete("/notes/{id}")
    def remove(id: int) -> None:
        Note.filter(Note.id == id).delete()

    @app.get("/count")
    def count(done: bool | None = None) -> int:
        return Note.count(Note.done == done)

    @app.post("/lost")
    def lost(note: Create[Note]) -> Note:
        created = Note.create(note)
        raise Conflict("changed my mind")

    @app.post("/tags/{name}", status=201)
    def tag(name: str) -> Tag:
        return Tag.create(name=name, uses=1)

    return app


def note(title="milk", done=False, **more):
    return {"title": title, "done": done} | more


def titles_of(response):
    return [item["title"] for item in response.json()]


@pytest.fixture
def client():
    with TestClient(build()) as client:
        yield client


def test_an_app_with_only_models_needs_no_database(client):
    created = client.post("/notes", json_body=note()).json()
    assert created == {"id": 1, "title": "milk", "done": False, "tag": None}
    assert client.post("/notes", json_body=note("eggs")).json()["id"] == 2
    assert titles_of(client.get("/notes")) == ["eggs", "milk"]
    assert client.get("/notes/1").json()["title"] == "milk"
    assert client.get("/notes/9").json() == {"error": "Note not found"}
    assert client.get("/count").json() == 2


def test_a_write_sent_with_a_read_that_misses_is_undone(client):
    assert client.post("/after/9", json_body=note("ghost")).json() == {"error": "Note not found"}
    assert client.get("/count").json() == 0
    id = client.post("/notes", json_body=note("milk")).json()["id"]
    assert client.post(f"/after/{id}", json_body=note("eggs")).json()["title"] == "eggs"
    assert client.get("/count").json() == 2


def test_a_get_nobody_uses_reads_only_its_key():
    from another.compiler import compile_app

    routes = {(route["method"], route["path"]): route for route in json.loads(compile_app(build()))["routes"]}
    [group] = routes["POST", "/after/{id}"]["code"][:1]
    unused = group["fetch"][0]
    assert unused["sql"].startswith('select "id" from ') and unused["plan"]["columns"] == ["id"]
    used = routes["GET", "/notes/{id}"]["code"][0]["fetch"][0]
    assert used["sql"].startswith('select "id", "title"')


def test_filters_order_limit_offset(client):
    for title, done, tag in [("b", True, "x"), ("a", False, "x"), ("c", True, None), ("d", False, "y")]:
        client.post("/notes", json_body=note(title, done, tag=tag))
    assert titles_of(client.get("/notes", query={"done": "true"})) == ["c", "b"]
    assert titles_of(client.get("/notes", query={"done": "false", "tag": "y"})) == ["d"]
    assert titles_of(client.get("/notes", query={"limit": 2, "offset": 1})) == ["c", "a"]
    assert titles_of(client.get("/titles")) == ["a", "b", "c", "d"]
    assert client.get("/first").json()["title"] == "d"
    assert client.get("/count", query={"done": "true"}).json() == 2


def test_update_delete_and_missing_rows(client):
    client.post("/notes", json_body=note())
    assert client.put("/notes/1/done").status_code == 204
    assert client.get("/notes/1").json()["done"] is True
    assert client.put("/notes/7/done").json() == {"error": "No such note"}
    assert client.delete("/notes/1").status_code == 204
    assert client.get("/count").json() == 0
    assert client.get("/first").body == b"null"


def test_a_failed_handler_leaves_nothing(client):
    assert client.post("/lost", json_body=note()).status_code == 409
    assert client.get("/count").json() == 0
    assert client.post("/notes", json_body=note()).json()["id"] == 2


def test_a_key_that_exists_is_a_conflict(client):
    assert client.post("/tags/a").status_code == 201
    assert client.post("/tags/a").status_code == 409
    assert client.post("/tags/b").status_code == 201


def test_checks_come_from_the_model(client):
    assert client.post("/notes", json_body=note("")).json() == {"error": "body.title: length must be 1 to 50"}


def call(engine, method, path, body=None):
    data = json.dumps(body).encode() if body is not None else b""
    headers = [(b"content-type", b"application/json")] if body is not None else []
    path, _, query = path.partition("?")
    status, _, content = engine.send(method, path, query.encode(), headers, data).result(timeout=30)
    return status, json.loads(content) if content else None


def test_data_survives_a_restart(tmp_path):
    path = str(tmp_path / "notes.data")
    first = InProcessEngine(build(Native(path)))
    assert call(first, "POST", "/notes", note("milk"))[0] == 201
    assert call(first, "POST", "/notes", note("eggs"))[0] == 201
    call(first, "PUT", "/notes/1/done")
    call(first, "DELETE", "/notes/2")
    first.close()

    second = InProcessEngine(build(Native(path)))
    assert call(second, "GET", "/notes")[1] == [{"id": 1, "title": "milk", "done": True, "tag": None}]
    assert call(second, "POST", "/notes", note("tea"))[1]["id"] == 3
    second.close()


def test_a_half_written_commit_is_dropped(tmp_path):
    path = tmp_path / "notes.data"
    engine = InProcessEngine(build(Native(str(path))))
    call(engine, "POST", "/notes", note("milk"))
    engine.close()
    size = path.stat().st_size
    with open(path, "ab") as file:
        file.write(b'{"changes":[{"Insert":{"table":"notes","row":[2,"ha')

    engine = InProcessEngine(build(Native(str(path))))
    assert titles_of_status(call(engine, "GET", "/notes")) == ["milk"]
    assert path.stat().st_size == size
    assert call(engine, "POST", "/notes", note("tea"))[1]["id"] == 2
    engine.close()


def titles_of_status(result):
    return [item["title"] for item in result[1]]


def test_a_damaged_log_is_refused(tmp_path):
    path = tmp_path / "notes.data"
    engine = InProcessEngine(build(Native(str(path))))
    for title in ("a", "b", "c"):
        call(engine, "POST", "/notes", note(title))
    engine.close()
    lines = path.read_text().splitlines(keepends=True)
    lines[2] = "not json\n"
    path.write_text("".join(lines))
    with pytest.raises(ValueError, match="damaged at commit 2"):
        InProcessEngine(build(Native(str(path))))


def test_a_file_of_other_tables_is_refused(tmp_path):
    path = str(tmp_path / "notes.data")
    InProcessEngine(build(Native(path))).close()

    app = Another(database=Native(path))

    @app.get("/other")
    def other() -> list[Other]:
        return Other.all()

    with pytest.raises(ValueError, match="does not have what the models say"):
        InProcessEngine(app)


def test_writers_take_turns(tmp_path):
    engine = InProcessEngine(build(Native(str(tmp_path / "notes.data"))))
    with ThreadPoolExecutor(8) as pool:
        statuses = list(pool.map(lambda number: call(engine, "POST", "/notes", note(f"n{number}"))[0], range(40)))
    assert statuses == [201] * 40
    ids = [item["id"] for item in call(engine, "GET", "/titles")[1]]
    assert sorted(ids) == list(range(1, 41))
    engine.close()


WRITER = textwrap.dedent("""
    import sys
    from test_native import build, call, note
    from another.databases.native import Native
    from another.engine import InProcessEngine

    engine = InProcessEngine(build(Native(sys.argv[1])))
    for number in range(100000):
        status, body = call(engine, "POST", "/notes", note(f"n{number}"))
        print(body["id"], flush=True)
""")


def test_what_was_answered_survives_a_kill(tmp_path):
    path = tmp_path / "notes.data"
    here = os.path.dirname(__file__)
    process = subprocess.Popen(
        [sys.executable, "-c", WRITER, str(path)], stdout=subprocess.PIPE, text=True,
        env={**os.environ, "PYTHONPATH": here},
    )
    answered = []
    for line in process.stdout:
        answered.append(int(line))
        if len(answered) == 200:
            break
    process.send_signal(signal.SIGKILL)
    answered.extend(int(line) for line in process.stdout if line.strip())
    process.wait()

    engine = InProcessEngine(build(Native(str(path))))
    stored = call(engine, "GET", "/count")[1]
    assert stored >= max(answered) >= 200
    first = call(engine, "GET", "/notes/1")
    assert first[1]["title"] == "n0"
    engine.close()


def test_sql_is_not_run_by_the_native_database():
    app = Another(database=Native(":memory:"))

    @app.get("/raw")
    def raw() -> list[int]:
        return many(int, t"select 1")

    with pytest.raises(ValueError, match="not SQL"):
        InProcessEngine(app)


def test_sql_without_a_database_asks_for_one():
    app = Another()

    @app.get("/raw")
    def raw() -> list[int]:
        return many(int, t"select 1")

    with pytest.raises(ValueError, match="no database"):
        InProcessEngine(app)


def test_the_path_must_be_text():
    with pytest.raises(ValueError):
        Native("")


def test_one_process_at_a_time_has_the_file(tmp_path):
    path = str(tmp_path / "notes.data")
    first = InProcessEngine(build(Native(path)))
    with pytest.raises(ValueError, match="open in another process"):
        InProcessEngine(build(Native(path)))
    first.close()


def test_a_decimal_cannot_be_sorted_or_be_the_key_yet():
    app = Another(database=Native(":memory:"))

    @app.get("/products")
    def products() -> list[Product]:
        return Product.order_by(desc(Product.price)).all()

    with pytest.raises(ValueError, match="cannot sort by"):
        InProcessEngine(app)

    other = Another(database=Native(":memory:"))

    @other.get("/coupons")
    def coupons() -> list[Coupon]:
        return Coupon.all()

    with pytest.raises(ValueError, match="cannot be the key"):
        InProcessEngine(other)


def test_create_drops_an_annotated_int_key():
    import dataclasses

    assert [field.name for field in dataclasses.fields(Create[Keyed])] == ["total"]


def test_a_text_cut_in_the_middle_of_a_character_is_dropped(tmp_path):
    path = tmp_path / "notes.data"
    engine = InProcessEngine(build(Native(str(path))))
    call(engine, "POST", "/notes", note("milk"))
    call(engine, "POST", "/notes", note("caf\u00e9 \U0001f600"))
    engine.close()
    data = path.read_bytes()
    path.write_bytes(data[: data.rindex("\u00e9".encode()) + 1])

    engine = InProcessEngine(build(Native(str(path))))
    assert titles_of_status(call(engine, "GET", "/notes")) == ["milk"]
    engine.close()


def test_removing_a_route_does_not_lock_the_data_out(tmp_path):
    path = str(tmp_path / "notes.data")
    first = InProcessEngine(build(Native(path)))
    call(first, "POST", "/tags/a")
    first.close()

    app = Another(database=Native(path))

    @app.get("/notes")
    def notes() -> list[Note]:
        return Note.all()

    second = InProcessEngine(app)
    assert call(second, "GET", "/notes")[0] == 200
    second.close()


FULL_DISK = textwrap.dedent("""
    import resource, signal, sys
    from test_native import build, call, note
    from another.databases.native import Native
    from another.engine import InProcessEngine

    signal.signal(signal.SIGXFSZ, signal.SIG_IGN)
    path = sys.argv[1]
    engine = InProcessEngine(build(Native(path)))
    print(call(engine, "POST", "/notes", note("first"))[0])
    import os
    size = os.path.getsize(path)
    soft, hard = resource.getrlimit(resource.RLIMIT_FSIZE)
    resource.setrlimit(resource.RLIMIT_FSIZE, (size, hard))
    print(call(engine, "POST", "/notes", note("second"))[0])
    resource.setrlimit(resource.RLIMIT_FSIZE, (soft, hard))
    print(call(engine, "POST", "/notes", note("third"))[0])
    engine.close()
""")


@pytest.mark.skipif(sys.platform == "win32", reason="needs a file size limit")
def test_a_failed_write_leaves_the_log_whole(tmp_path):
    path = tmp_path / "notes.data"
    done = subprocess.run(
        [sys.executable, "-c", FULL_DISK, str(path)], capture_output=True, text=True,
        env={**os.environ, "PYTHONPATH": os.path.dirname(__file__)},
    )
    assert done.stdout.split() == ["201", "500", "201"], done.stderr

    engine = InProcessEngine(build(Native(str(path))))
    assert sorted(titles_of_status(call(engine, "GET", "/notes"))) == ["first", "third"]
    engine.close()


def test_a_lookup_by_an_indexed_column_matches_a_scan(tmp_path):
    import random

    path = str(tmp_path / "indexed.data")
    rng = random.Random(7)
    tags = ["a", "b", "c", None]
    expected = {}

    def check(engine):
        for tag in ("a", "b", "c"):
            got = call(engine, "GET", f"/notes?tag={tag}&limit=500")[1]
            assert [item["id"] for item in got] == sorted((i for i, t in expected.items() if t == tag), reverse=True), tag
        assert len(call(engine, "GET", "/notes?limit=500")[1]) == len(expected)
        ids = sorted((i for i, t in expected.items() if t == "a"), reverse=True)
        assert [item["id"] for item in call(engine, "GET", "/notes?tag=a&limit=3&offset=2")[1]] == ids[2:5]
        assert [item["id"] for item in call(engine, "GET", "/notes?tag=a&done=false&limit=500")[1]] == ids
        assert call(engine, "GET", "/notes?tag=a&done=true&limit=500")[1] == []
        assert [item["id"] for item in call(engine, "GET", "/notes?limit=4&offset=1")[1]] == sorted(expected, reverse=True)[1:5]

    engine = InProcessEngine(build(Native(path)))
    for step in range(300):
        action = rng.choice(["add", "add", "retag", "delete", "lost"])
        if action == "add":
            tag = rng.choice(tags)
            status, created = call(engine, "POST", "/notes", note(f"n{step}", **({"tag": tag} if tag else {})))
            expected[created["id"]] = tag
        elif action == "retag" and expected:
            id = rng.choice(list(expected))
            tag = rng.choice(["a", "b", "c"])
            call(engine, "PUT", f"/notes/{id}/tag/{tag}")
            expected[id] = tag
        elif action == "delete" and expected:
            id = rng.choice(list(expected))
            call(engine, "DELETE", f"/notes/{id}")
            del expected[id]
        elif action == "lost":
            call(engine, "POST", "/lost", note("x", tag="a"))
        if step % 25 == 0:
            check(engine)
    check(engine)
    engine.close()

    engine = InProcessEngine(build(Native(path)))
    check(engine)
    engine.close()
