import importlib.util
import json
import subprocess
import sys
import time
from contextlib import contextmanager
from pathlib import Path

import pytest

import database_app
from another.databases.postgres import Postgres
from another.testclient import TestClient

# Importing these skips this file too when Postgres is missing.
from test_engine_database import CLEAN_ENV, USERS, database, get
from test_engine import Client, free_port


TESTS = Path(__file__).parent
BLOG = TESTS.parent / "examples" / "blog"


@contextmanager
def run_app(app, directory, database):
    port = free_port()
    process = subprocess.Popen(
        [sys.executable, "-m", "another", "run", app, "--port", str(port), "--workers", "1"],
        cwd=directory, env=CLEAN_ENV | {"DATABASE_URL": database.url},
    )
    try:
        for _ in range(200):
            assert process.poll() is None, "the server stopped during startup"
            try:
                with Client(port):
                    break
            except ConnectionRefusedError:
                time.sleep(0.05)
        yield port
    finally:
        process.kill()
        process.wait()


@pytest.fixture(scope="module")
def port(database):
    with run_app("database_app:app", TESTS, database) as port:
        yield port


@pytest.fixture(scope="module")
def blog_port(database):
    database.sql((BLOG / "schema.sql").read_text())
    with run_app("app:app", BLOG, database) as port:
        yield port


NAME = USERS[0]["name"]


@pytest.mark.parametrize("path, status, data", [
    ("/users/1", 200, {"user": {"id": 1, "name": NAME, "active": True}, "others": [2, 3]}),
    ("/users/2", 200, {"user": {"id": 2, "name": None, "active": None}, "others": [1, 3]}),
    ("/users/9", 404, {"error": "User not found"}),
    ("/users/abc", 422, {"error": "path.id: expected int"}),
    ("/maybe/3", 200, {"id": 3, "name": "", "active": False}),
    ("/maybe/9", 200, None),
    ("/named/1", 200, {"id": 1, "name": NAME}),
    ("/named/2", 500, {"error": "Internal Server Error"}),
    ("/named/9", 404, {"error": "No such user"}),
    ("/count", 200, 3),
    ("/count?active=true", 200, 1),
    ("/count?active=false", 200, 1),
    ("/first/1", 200, NAME),
    ("/first/2", 200, "-- {id}"),
    ("/first/3", 200, "empty"),
    ("/first/9", 404, {"error": "Not Found"}),
    ("/first/-1", 422, {"error": "id must not be negative"}),
    ("/any", 500, {"error": "Internal Server Error"}),
    ("/after/1", 200, [3]),
    ("/after/2", 200, [1]),
    ("/after/3", 200, []),
    ("/after/9", 404, {"error": "User not found"}),
    ("/missing-first/9", 404, {"error": "Not Found"}),
    ("/branch/1", 200, 1),
    ("/branch/-1", 404, {"error": "Not Found"}),
    ("/either/1", 200, -1),
    ("/either/9", 404, {"error": "Not Found"}),
    ("/missing-first/1", 500, {"error": "Internal Server Error"}),
    ("/failure-first/9", 500, {"error": "Internal Server Error"}),
])
def test_handlers_with_queries(port, path, status, data):
    with Client(port) as client:
        response = client.request(get(path))

    assert (response[0], response[2]) == (status, json.dumps(data, ensure_ascii=False, separators=(",", ":")))


def test_client_with_queries(monkeypatch, database):
    monkeypatch.setattr(database_app.app, "database", Postgres(database.url))
    client = TestClient(database_app.app)

    assert client.get("/maybe/1").json() == {"id": 1, "name": USERS[0]["name"], "active": True}


POSTS = [
    {"id": 3, "author_id": 2, "title": "Reading from Postgres", "published_on": "2026-03-15"},
    {"id": 2, "author_id": 1, "title": "Why 100% compiled?", "published_on": "2026-02-10"},
    {"id": 1, "author_id": 1, "title": "Hello, engine", "published_on": "2026-01-05"},
]


@pytest.mark.parametrize("path, status, data", [
    ("/health", 200, "ok"),
    ("/posts", 200, {"posts": POSTS, "limit": 20, "offset": 0}),
    ("/posts?author=1", 200, {"posts": POSTS[1:], "limit": 20, "offset": 0}),
    ("/posts?search=ENGINE", 200, {"posts": POSTS[2:], "limit": 20, "offset": 0}),
    ("/posts?search=0%25+c&author=1", 200, {"posts": POSTS[1:2], "limit": 20, "offset": 0}),
    ("/posts?limit=1&offset=1", 200, {"posts": POSTS[1:2], "limit": 1, "offset": 1}),
    ("/posts?limit=-1&offset=-1", 200, {"posts": [], "limit": -1, "offset": -1}),
    ("/posts?limit=many", 422, {"error": "query.limit: expected int"}),
    ("/posts?since=2026-02-10", 200, {"posts": POSTS[:2], "limit": 20, "offset": 0}),
    ("/posts?since=2026-02-30", 422, {"error": "query.since: expected date"}),
    ("/posts/1", 200, {
        "post": {
            "id": 1, "title": "Hello, engine", "content": "The first post.", "published_on": "2026-01-05",
            "author_id": 1, "author_name": "Ada",
        },
        "comments": [
            {"id": 1, "name": "Grace", "content": "Nice start!"},
            {"id": 2, "name": "Alan", "content": "Does it halt?"},
        ],
    }),
    ("/posts/4", 404, {"error": "Post not found"}),
    ("/posts/abc", 422, {"error": "path.id: expected int"}),
    ("/posts/9999999999", 422, {"error": "Invalid parameter"}),
    ("/authors/2", 200, {"author": {"id": 2, "name": "Linus", "bio": None}, "posts": POSTS[:1]}),
    ("/authors/9", 404, {"error": "Author not found"}),
])
def test_blog_example(blog_port, path, status, data):
    with Client(blog_port) as client:
        response = client.request(get(path))

    assert (response[0], response[2]) == (status, json.dumps(data, ensure_ascii=False, separators=(",", ":")))


def test_blog_writes(blog_port):
    def ask(method, path, body=None):
        data = json.dumps(body).encode() if body is not None else b""
        request = (
            f"{method} {path} HTTP/1.1\r\nHost: a\r\ncontent-type: application/json\r\n"
            f"content-length: {len(data)}\r\n\r\n"
        ).encode() + data
        with Client(blog_port) as client:
            status, _, body = client.request(request)
        return status, json.loads(body) if body else None

    status, comment = ask("POST", "/posts/3/comments", {"name": "Edsger", "content": "Go to considered harmful?"})
    assert (status, comment["name"], comment["content"]) == (201, "Edsger", "Go to considered harmful?")
    assert ask("POST", "/posts/4/comments", {"name": "Edsger", "content": "Hi"}) == (404, {"error": "Post not found"})
    assert ask("POST", "/posts/3/comments", {"name": "Edsger", "content": ""}) == (422, {"error": "Invalid input"})
    assert ask("DELETE", f"/comments/{comment['id']}") == (204, None)
    assert ask("DELETE", f"/comments/{comment['id']}") == (404, {"error": "Comment not found"})


def load_blog():
    spec = importlib.util.spec_from_file_location("blog_app", BLOG / "app.py")
    blog = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(blog)
    return blog


def test_test_client_rolls_back(blog_port, database):
    blog = load_blog()
    with TestClient(blog.app, database=database.url) as client:
        comments = client.get("/posts/1").json()["comments"]

    with TestClient(blog.app, database=database.url) as client:
        response = client.post("/posts/1/comments", json_body={"name": "Edsger", "content": "Hi"})
        assert response.status_code == 201
        assert client.post("/posts/1/comments", json_body={"name": "Edsger", "content": ""}).status_code == 422
        assert client.get("/posts/1").json()["comments"] == [*comments, response.json()]

    with TestClient(blog.app, database=database.url) as client:
        assert client.get("/posts/1").json()["comments"] == comments


def test_blog_nested_input(blog_port, database):
    with TestClient(load_blog().app, database=database.url) as client:
        post = {"author_id": 1, "title": "New", "content": "Text", "comments": [{"content": "First"}, {"name": "Grace", "content": "Hi"}]}
        response = client.post("/posts", json_body=post)
        assert response.status_code == 201
        created = response.json()
        assert created["comments"] == 2
        page = client.get(f"/posts/{created['id']}").json()
        assert [(c["name"], c["content"]) for c in page["comments"]] == [("Anonymous", "First"), ("Grace", "Hi")]

        def error(body):
            response = client.post("/posts", json_body=body)
            return response.status_code, response.json()

        assert error({**post, "comments": [{"content": 1}]}) == (422, {"error": "body.comments[0].content: expected str"})
        assert error({**post, "comments": [{}]}) == (422, {"error": "body.comments[0].content: required"})
        assert error({**post, "comments": {}}) == (422, {"error": "body.comments: expected list"})
        assert error({**post, "comments": [{"content": ""}]}) == (422, {"error": "Invalid input"})
        assert error({**post, "author_id": 9}) == (409, {"error": "Conflict"})
        assert error({**post, "comments": [{"content": "x"}] * 10001}) == (422, {"error": "body.comments: at most 10000 items"})
        assert client.post("/posts", json_body={**post, "comments": []}).json()["comments"] == 0


def test_deferred_constraints_stay_deferred_in_tests(database):
    database.sql("""
        create table tags (id int, name text, unique (id) deferrable initially deferred);
        insert into tags values (1, 'a');
    """)
    import deferred_app

    with TestClient(deferred_app.app, database=database.url) as client:
        assert client.put("/tags/1", query={"name": "b"}).status_code == 204
        assert client.put("/tags/1", query={"name": "c"}).status_code == 204

    # Same as production, where the check waits for each commit.
    with run_app("deferred_app:app", TESTS, database) as port:
        for name in "bc":
            with Client(port) as client:
                status, _, _ = client.request(f"PUT /tags/1?name={name} HTTP/1.1\r\nHost: a\r\ncontent-length: 0\r\n\r\n".encode())
            assert status == 204
