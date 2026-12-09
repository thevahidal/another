---
title: Testing your app
description: Send requests to your app with TestClient, without starting a server.
---

## Without a server

`TestClient` sends requests to the engine in the same process, without a port. With the `main.py` from [Getting started](/another/getting-started/#write-an-app):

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

Your handlers are compiled and run by the engine, as in production. If one does not compile, `TestClient(app)` raises `CompileError` with the file and line.

A breakpoint in a handler is never hit, because the handler never runs as Python.

## Routes with queries

Set `DATABASE_URL` to a test database before creating the `TestClient`. It connects and checks every query, and raises `ValueError` if one is wrong.

```bash
DATABASE_URL=postgres://localhost/blog_test pytest
```

Writes are not rolled back, so use a database you can throw away.
