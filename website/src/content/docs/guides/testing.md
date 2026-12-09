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

Give `TestClient` a test database. It connects, checks every query, and raises `ValueError` if one is wrong:

```python
import os

def test_comment():
    with TestClient(app, database=os.environ["TEST_DATABASE_URL"]) as client:
        comment = client.post("/posts/1/comments", json_body={"name": "Ada", "content": "Hi"}).json()
        assert comment in client.get("/posts/1").json()["comments"]
```

Everything inside the `with` is one transaction that is rolled back at the end, so a test sees its own writes and needs no cleanup. That makes a few things differ from production:

- Sequences are not rolled back, so ids differ from run to run. Use the id from a response, never `1`.
- `now()` is the same for the whole `with`.
- Deferred constraints are checked at the end of each handler, not at a commit, and stay immediate for the rest of the `with`. So a handler that relies on deferring, like one that swaps two unique values, fails on its second call in the same `with`.
- Other connections do not see the writes, so deadlocks and races cannot be tested.
