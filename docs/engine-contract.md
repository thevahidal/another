# Native engine, step 1: constant responses

Python reads the app once at startup. Rust serves every request.

## Layout and ownership

| Path | Owner |
|---|---|
| `another/compiler.py`, `another/__main__.py`, `tests/test_compiler.py` | compiler |
| `engine/` (Cargo + maturin, module `another_engine`), `tests/test_engine.py` | server |
| `bench/` | benchmark |

## Interface

- `another.compiler.compile_app(app) -> str` returns the IR as JSON.
- `another.compiler.CompileError` names the file and line.
- `another_engine.serve(ir: str, host: str, port: int, workers: int = 0) -> None`
  blocks until SIGINT or SIGTERM. `0` workers means one per core.
- `python -m another run module:app [--host 127.0.0.1] [--port 8000] [--workers 0]`

## IR

```json
{
  "version": 1,
  "routes": [
    {
      "method": "GET",
      "path": "/users/{id}",
      "response": {"status": 200, "headers": [["content-type", "application/json"]], "body": "{\"a\": 1}"}
    }
  ]
}
```

Routes keep registration order. `headers` is complete except for what the server
adds itself (`content-length`, `date`, `connection`).

## Behavior

Must match the current Python framework (`another/another.py`, `another/routing.py`):

- Body bytes equal `json.dumps(data or {})`.
- `{name}` matches one non-empty segment. The first match in order wins.
- The path is percent-decoded and the query string ignored when matching.
- Unknown path: 404 `{"error": "Not Found"}`. Known path, wrong method:
  405 `{"error": "Method Not Allowed"}`.

## Accepted handlers

A sync function whose body is an optional docstring and one
`return Response(<literal>, status=<int or Status.X>, headers=<literal dict>)`,
where `status` and `headers` are optional. Everything else, including any
middleware, is a `CompileError`. There is no fallback to Python.

# Step 2: path params, `if`, errors

Replaces IR version 1 and "Accepted handlers" above.

## IR version 2

A route has `method`, `path` and `code`, a list of statements that always ends in a `return`.

```json
{"version": 2, "routes": [{"method": "GET", "path": "/users/{id}", "code": [
  {"if": {"left": {"param": "id"}, "op": "==", "right": {"lit": "0"}, "then": [
    {"return": {"status": 404, "headers": [["content-type", "application/json"]],
                "body": [{"lit": "{\"error\": \"User not found\"}"}]}}]}},
  {"return": {"status": 200, "headers": [["content-type", "application/json"]],
              "body": [{"lit": "{\"id\": "}, {"param": "id"}, {"lit": "}"}]}}
]}]}
```

- `op` is `==` or `!=`, comparing the decoded text of two operands, each a `param` or `lit`.
- A `param` body part is written as a quoted JSON string, byte for byte as `json.dumps` would.

## Accepted handlers

A sync function with an optional docstring, then:

- `if a == b:` or `!=`, where each side is `req.params["name"]` or a string literal.
  `elif` and `else` are allowed. Every path must end in `return` or `raise`.
- `return Response(...)` as in step 1, where `req.params["name"]` may be any value
  (not a key) inside the data.
- `raise HTTPException(status, message)` with literals, `message` optional.

An unknown param name is a `CompileError`.

## Engine

Each route's `code` is compiled to machine code with Cranelift at startup.
No heap allocation per request on the hot path.

A `then` list may end without a `return`; execution then continues after the `if`.

# Step 3: database

Adds to step 2. IR version 3.

## Handler syntax

```python
from another import db

@app.get("/users/{id}")
def get_user(req):
    user = db.one("SELECT id, name FROM users WHERE id = $1", req.params["id"])
    posts = db.all("SELECT title FROM posts WHERE user_id = $1", req.params["id"])
    if user is None:
        raise HTTPException(404, "User not found")
    return Response({"user": user, "posts": posts})
```

- Queries come first, before any other statement: `name = db.one|db.all("literal SQL", ...)`.
  Arguments are `req.params["name"]` or string literals.
- Then step 2 statements, plus `if name is None` / `is not None` (`db.one` results only),
  and `name` as a value anywhere in the response data.
- Because no query depends on another, the engine sends them all at once.
- `db` only works under the engine; calling it from Python raises `RuntimeError`.

## IR

A route gains `"queries": [{"sql": "...", "mode": "one", "args": [{"param": "id"}]}]` (`mode` is
`one` or `all`; the list may be empty). New condition: `{"if": {"is_none": 0, "negate": false, "then": [...]}}`.
New body part: `{"query": 0}`.

## Engine

- `DATABASE_URL` (no TLS yet). Needed only if some route has queries.
- Every query is prepared at startup; bad SQL or an unsupported type stops the server with a message
  naming the route.
- Types: bool, int2, int4, int8, text, varchar, and NULL. Arguments are converted from text to
  the type Postgres expects; a value that does not convert is 400 `{"error": "Invalid parameter"}`.
- A row is a JSON object in column order, formatted as `json.dumps` would. `one` with no row is
  `null`, `all` is a list. If the whole response data is `null` or `[]`, the body is `{}`, like the
  Python framework.
- Pooled connections, 2 per worker unless `DATABASE_POOL` says otherwise, reconnecting after a drop.
- Backpressure: waiting over 1 s for the database to accept the work is 503
  `{"error": "Service Unavailable"}`; a query over 5 s or failing is a logged 500
  `{"error": "Internal Server Error"}`.
- Tests start a throwaway Postgres with `initdb` in a temp directory (`/opt/homebrew/opt/postgresql@17/bin`)
  on a free port, and skip if there is none. Never use a server that is already running.
