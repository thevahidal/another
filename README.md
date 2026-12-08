# Another
"Another" Python backend framework, for fun.

[![justforfunnoreally.dev badge](https://img.shields.io/badge/justforfunnoreally-dev-9ff)](https://justforfunnoreally.dev)

## Installation

```bash
pip install another
```

There are two ways to run an app:

- **On an ASGI server.** Any Python works in your handlers.
- **On the [native engine](#native-engine).** Handlers are compiled to machine code at startup and served by Rust, without running Python per request. Only a small subset of Python compiles.

For the first one you need an ASGI server, such as [Uvicorn](https://github.com/encode/uvicorn) or [Granian](https://github.com/emmett-framework/granian).

```bash
pip install uvicorn
# or
pip install granian
```

## Usage

Create a `main.py` file and copy-paste the following snippet into it.

```python
from another import Another, Status, Request, Response


app = Another()

@app.get("/hello")
def hellow_another(req: Request):
    return Response({
        "message": "Hello!",
        "extra": req.query
    }, status=Status.HTTP_200_OK)
```

And then run the server:

```bash
uvicorn main:app
```

Now open this link [localhost:8000/hello?first_name=Mads&last_name=Mikkelsen](http://localhost:8000/hello?first_name=Mads&last_name=Mikkelsen) in your browser.

## Path parameters

Use `{name}` segments in a route to capture path parameters; they show up in `req.params`.

```python
@app.get("/users/{id}")
def get_user(req: Request):
    return Response({"id": req.params["id"]}, status=Status.HTTP_200_OK)
```

Requests to an unregistered path return `404`, and requests to a known path with the wrong HTTP method return `405`.

## Typed inputs

Arguments after the request are read from it and checked against their type hints.

```python
from dataclasses import dataclass

@dataclass
class NewPost:
    title: str
    note: str | None = None

@app.post("/users/{id}/posts")
def create_post(req: Request, id: int, body: NewPost, draft: bool = False):
    return Response({"user": id, "title": body.title, "draft": draft}, status=Status.HTTP_201_CREATED)
```

- A name that is in the path is a path parameter, a dataclass is the JSON body, and anything else is a query parameter.
- Types are `str`, `int` (64-bit) and `bool`. Body fields can also be `T | None`, and so can query parameters whose default is `None`.
- A default makes a query parameter or body field optional.

A missing or wrong value returns `422`, such as `{"error": "path.id: expected int"}`. Malformed JSON returns `400`.

## Middleware

A middleware is a function that receives the current `Request` and either returns it (possibly modified) to continue processing, or returns a `Response` to short-circuit the chain (e.g. an auth guard). Middlewares run in registration order, before the route handler. Both sync and async middleware are supported.

```python
@app.use()
def auth_guard(req: Request):
    if req.headers.get("authorization") != "secret":
        return Response({"error": "unauthorized"}, status=Status.HTTP_401_UNAUTHORIZED)
    return req
```

## Error handling

Raise `HTTPException(status, message)` from a handler or middleware to return a specific error response. Any other unhandled exception is logged and results in a `500`.

```python
from another import HTTPException

@app.get("/users/{id}")
def get_user(req: Request):
    if req.params["id"] == "0":
        raise HTTPException(Status.HTTP_404_NOT_FOUND, "User not found")
    return Response({"id": req.params["id"]}, status=Status.HTTP_200_OK)
```

## Async handlers

Handlers (and middleware) can be `async def` as well as regular functions — `another` awaits them automatically.

## Testing your app

Use `TestClient` to call your app in-process, without running a real server.

```python
from another.testclient import TestClient
from main import app

client = TestClient(app)
response = client.get("/hello", query={"first_name": "Mads"})

assert response.status_code == 200
assert response.json() == {"message": "Hello!", "extra": {"first_name": "Mads"}}
```

## Native engine

The engine reads your handlers once, at startup, and compiles them. If a handler uses anything it does not support, the server refuses to start and names the file and line. It never falls back to Python.

### Install

```bash
pip install "another[native]"
```

This needs version 0.4 or later, on Linux or macOS. To use it from a clone of this repository, install [Rust](https://rustup.rs) and [uv](https://github.com/astral-sh/uv), then:

```bash
uv sync --extra native
```

### Run

Save this as `main.py`:

```python
from another import Another, HTTPException, Response

app = Another()

@app.get("/hello/{name}")
def hello(req, name: str, loud: bool = False):
    if name == "nobody":
        raise HTTPException(404, "Nobody is here")
    if loud:
        return Response({"message": "HELLO!", "name": name})
    return Response({"message": "Hello!", "name": name})
```

```bash
python -m another run main:app
curl "localhost:8000/hello/Mads?loud=true"
```

Options are `--host` (127.0.0.1), `--port` (8000) and `--workers` (one per core).

### What compiles

A handler is a plain `def` with an optional docstring, then:

1. Database queries, if any.
2. `if`, `elif` and `else`, where a condition is one of:
   - `==` or `!=` between inputs, `req.params["name"]` and `str`, `int` or `bool` literals of the same type
   - `flag` or `not flag`, for a `bool` input
   - `is None` or `is not None`, for a `T | None` input or a `db.one` result
3. `return Response(data, status=..., headers=...)` or `raise HTTPException(status, message)` at the end of every path.

`data` is made of literals, inputs, `req.params["name"]` and whole query results. Status, headers and error messages must be constants.

Everything else is an error at startup, including middleware, `async def`, other variables, function calls, f-strings, loops, arithmetic, `<` and `>`, and reading `req.query`, `req.body` or `req.headers`. The first example in this README uses `req.query`, so it runs on an ASGI server but not on the engine:

```text
Cannot compile main:app
/path/to/main.py:8: response data must be a literal that JSON can represent
```

### Database

`db` reads from Postgres. Set `DATABASE_URL` before starting the server.

```python
from another import db

@app.get("/users/{id}")
def get_user(req, id: int):
    user = db.one("SELECT id, name FROM users WHERE id = $1", id)
    posts = db.all("SELECT id, title FROM posts WHERE user_id = $1", id)
    if user is None:
        raise HTTPException(404, "User not found")
    return Response({"user": user, "posts": posts})
```

- `db.one` gives a row or `None`, and `db.all` gives a list of rows.
- Queries come first in the handler, and one query cannot use the result of another.
- SQL is a literal string. Arguments are inputs, `req.params["name"]` or string literals, and are never pasted into the SQL.
- Every query is checked against the database at startup, so a typo in a column name stops the server.

### Example

[examples/blog](examples/blog) is a small read-only API with filters, paging and joins. From a clone, with an empty Postgres database:

```bash
export DATABASE_URL=postgres://user:password@localhost:5432/blog
psql "$DATABASE_URL" -f examples/blog/schema.sql
cd examples/blog
uv run --extra native python -m another run app:app
```

```bash
curl "localhost:8000/posts?search=engine&limit=5"
curl localhost:8000/posts/1
```

### Limits

This is an early version of a project made for fun. Before you use the engine, know that:

- Columns can be `bool`, `int2`, `int4`, `int8`, `text` or `varchar`. Cast anything else, for example `created_at::text`.
- Queries in one handler do not share a transaction. Writes such as `INSERT ... RETURNING` are possible, but a handler with two of them can save only one.
- There is no TLS, neither for clients nor for the database connection. Only HTTP/1.1 and 1.0 are supported, and chunked request bodies are rejected.
- There is no authentication, rate limiting, CORS, access log or metrics yet. [docs/goals.md](docs/goals.md) has the plan.
- `TestClient` and ASGI servers cannot run handlers that use `db`; it raises `RuntimeError` there.
- Request bodies can be up to 1 MiB, and a query is stopped after 5 seconds. [engine/README.md](engine/README.md) lists all limits.

## Running the tests

This project uses [uv](https://github.com/astral-sh/uv) for dependency management.

```bash
uv sync
uv run pytest
```

Tests for the native engine are skipped unless it is installed, and database tests also need Postgres. Set `PG_BIN` to the directory that contains `initdb`:

```bash
PG_BIN=/usr/lib/postgresql/17/bin uv run --extra native pytest
```
