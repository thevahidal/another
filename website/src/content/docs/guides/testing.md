---
title: Testing your app
description: Call handlers in-process with TestClient, and test routes with queries over HTTP.
---

## Without a server

`TestClient` calls your app in-process, as Python. With the `main.py` from [Getting started](/another/getting-started/#write-an-app):

```python title="test_main.py"
from another.testclient import TestClient
from main import app

client = TestClient(app)

def test_hello():
    response = client.get("/hello", query={"name": "Mads"})
    assert response.status_code == 200
    assert response.json() == {"message": "Hello.", "name": "Mads"}

def test_name_is_required():
    assert client.get("/hello").status_code == 422
```

`client.post`, `put` and `patch` also take `json_body`, and every method takes `headers`.

This does not use the engine, so it can't tell you whether a handler compiles. Add one test that does:

```python title="test_compiles.py"
from another.compiler import compile_app
from main import app

def test_app_compiles():
    compile_app(app)
```

It raises `CompileError` with the file and line. It doesn't connect to a database, so it does not check your SQL.

## Routes with queries

`db` only works on the engine. In `TestClient` it raises `RuntimeError`, which becomes a `500` response. To test these routes, start the server against a test database and send real requests. [The engine's own tests](https://github.com/thevahidal/another/blob/main/tests/test_engine_database.py) do that with a temporary Postgres.
