import json
import subprocess
import sys
import time
from pathlib import Path

import pytest

# Importing these skips this file too when the engine or Postgres is missing.
from test_engine_database import CLEAN_ENV, USERS, database, get
from test_engine import Client, free_port


@pytest.fixture(scope="module")
def port(database):
    port = free_port()
    process = subprocess.Popen(
        [sys.executable, "-m", "another", "run", "database_app:app", "--port", str(port), "--workers", "1"],
        cwd=Path(__file__).parent, env=CLEAN_ENV | {"DATABASE_URL": database.url},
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
