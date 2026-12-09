> This describes 0.4 and its IR up to version 4. Version 5 and the new handler syntax are in [syntax.md](syntax.md).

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
- `db` only works in handlers the engine runs; calling it from Python raises `RuntimeError`.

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

# Step 4: typed input

Adds to step 3. IR version 4.

## Handler syntax

```python
from dataclasses import dataclass

@dataclass
class NewPost:
    title: str
    views: int = 0
    note: str | None = None

@app.post("/users/{id}/posts")
def create_post(req, id: int, body: NewPost, draft: bool = False):
    post = db.one("INSERT INTO posts (user_id, title) VALUES ($1, $2) RETURNING id", id, body.title)
    if draft:
        return Response({"draft": body.title})
    return Response({"post": post, "note": body.note}, status=201)
```

Arguments after `req` with a type hint are inputs:

- A name that is in the path is a path param. It has no default.
- A dataclass is the JSON body. At most one, with any name and no default. It must not define `__init__`,
  `__post_init__` or other code that runs when it is created or read, because the engine would skip it.
- Anything else is a query param. Without a default it is required.

Types are `str`, `int` (64-bit) and `bool`. A body field, or a query param whose default is `None`,
may also be `T | None`. Nested objects, lists, floats and custom validation come later.

An argument without a hint is ignored if it has a default, and so is one bound with `functools.partial`.
Anything else that is not supported is a `CompileError` when the route is registered, also without the engine.

An input is written `id` or `body.title`, and can be used as:

- a query argument or a value in the response data (`body` itself cannot);
- one side of `==` or `!=`, against an input or literal of the same type;
- `if flag:` or `if not flag:` for a `bool`, and `is None` / `is not None` for a `T | None`.

`req.params["name"]` still works and is still text.

## Reading values

- Path and query `int` is `-?[0-9]+`, at most 4000 characters, and fits in 64 bits. `bool` is `true` or `false`. `str` is any text.
- The query string is read like `parse_qsl(query, keep_blank_values=True)`; the last value wins.
- JSON values are never converted: `"1"`, `1.0` and `true` are not an `int`. `null` needs `T | None`.
- A body that is empty, or whose `content-type` does not contain `application/json` (lowercase), counts as `{}`.
- Unknown JSON fields are ignored, and the last duplicate wins.
- A JSON string with a lone surrogate is not a `str`.

## Errors

Input is checked before any query runs. The first problem is the response, in this order: JSON syntax,
then path, query and body inputs, each in declared order.

| Problem | Response |
|---|---|
| Malformed JSON, including `NaN` and `Infinity` (handlers with a body input only) | 400 `{"error": "Invalid JSON body"}` |
| JSON body is not an object | 422 `{"error": "body: expected object"}` |
| Missing value | 422 `{"error": "query.page: required"}` |
| Wrong type or out of range | 422 `{"error": "body.title: expected str"}` |

The prefix is always `path`, `query` or `body`. Only handlers with a body input read the body.

## IR

A route gains `inputs`, in the order they are checked (the list may be empty, at most 32):

```json
"inputs": [
  {"in": "path", "name": "id", "type": "int", "nullable": false, "required": true},
  {"in": "query", "name": "draft", "type": "bool", "nullable": false, "required": false, "default": false},
  {"in": "body", "name": "title", "type": "str", "nullable": false, "required": true},
  {"in": "body", "name": "views", "type": "int", "nullable": false, "required": false, "default": 0},
  {"in": "body", "name": "note", "type": "str", "nullable": true, "required": false, "default": null}
]
```

- `{"input": 0}` is a new operand, query argument and body part. Literal query arguments are still strings.
- An operand `lit` may now be a string, an integer or a boolean. Both sides of an `if` have the same type,
  but a nullable input may be null, which equals only null.
- `is_none` becomes `{"query": 0}` or `{"input": 4}` instead of a number.
- `if flag:` is sent as `flag == true`, and `if not flag:` as `flag != true`.

## Engine

- An `input` body part is written as `json.dumps` would. If the whole response data is one input that is
  `null`, `false`, `0` or `""`, the body is `{}`.
- A `str` query argument is converted from text as in step 3. An `int` needs an int2, int4 or int8 parameter
  and a `bool` needs bool, checked at startup. Null is NULL.
- An argument that does not convert is `{"error": "Invalid parameter"}`: 422 if it came from an input,
  otherwise 400 as in step 3.

## Python framework

It follows the same rules, so `TestClient` works for typed handlers without queries and the compiler can be
tested against it. The signature is read in one new module, `another/inputs.py`, used by both.

## Open

- Queries in one handler do not share a transaction, so a handler with two writes can save only one of them.
