import json
import subprocess
import sys
import time
from contextlib import contextmanager
from pathlib import Path

import pytest

# Importing these skips this file too when the engine or Postgres is missing.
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


@pytest.mark.parametrize("path, status, data", [
    ("/users/1", 200, {
        "user": {"id": 1, "name": USERS[0]["name"], "active": True},
        "others": [{"id": 2}, {"id": 3}],
    }),
    ("/users/9", 404, {"error": "User not found"}),
    ("/users/abc", 400, {"error": "Invalid parameter"}),
    ("/one/1", 200, {"id": 1}),
    ("/one/9", 200, {}),
    ("/all/1", 200, [{"id": 1}]),
    ("/all/9", 200, {}),
])
def test_handlers_with_queries(port, path, status, data):
    with Client(port) as client:
        response = client.request(get(path))

    assert (response[0], response[2]) == (status, json.dumps(data))


POSTS = [
    {"id": 3, "author_id": 2, "title": "Reading from Postgres", "published_on": "2026-03-15"},
    {"id": 2, "author_id": 1, "title": "Why 100% compiled?", "published_on": "2026-02-10"},
    {"id": 1, "author_id": 1, "title": "Hello, engine", "published_on": "2026-01-05"},
]


@pytest.mark.parametrize("path, status, data", [
    ("/health", 200, {"status": "ok"}),
    ("/posts", 200, {"posts": POSTS, "limit": 20, "offset": 0}),
    ("/posts?author=1", 200, {"posts": POSTS[1:], "limit": 20, "offset": 0}),
    ("/posts?search=ENGINE", 200, {"posts": POSTS[2:], "limit": 20, "offset": 0}),
    ("/posts?search=0%25+c&author=1", 200, {"posts": POSTS[1:2], "limit": 20, "offset": 0}),
    ("/posts?limit=1&offset=1", 200, {"posts": POSTS[1:2], "limit": 1, "offset": 1}),
    ("/posts?limit=-1&offset=-1", 200, {"posts": [], "limit": -1, "offset": -1}),
    ("/posts?limit=many", 422, {"error": "query.limit: expected int"}),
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
    ("/authors/2", 200, {"id": 2, "name": "Linus", "bio": None}),
    ("/authors/9", 404, {"error": "Author not found"}),
])
def test_blog_example(blog_port, path, status, data):
    with Client(blog_port) as client:
        response = client.request(get(path))

    assert (response[0], response[2]) == (status, json.dumps(data))
