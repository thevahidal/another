# Engine contract

Python reads the app once at startup and compiles it to JSON. Rust serves every request. There is no fallback to Python.
This describes 0.5 and IR version 5. The handler syntax and the IR itself are in [syntax.md](syntax.md).

## Layout and ownership

| Path | Owner |
|---|---|
| `another/`, `examples/`, tests other than the engine's | compiler |
| `engine/` (Cargo + maturin, module `another_engine`), `tests/test_engine*.py` | server |
| `bench/` | benchmark |

## Interface

- `another.compiler.compile_app(app) -> str` returns the IR as JSON. `CompileError` names the file and line.
- `another_engine.serve(ir, host, port, workers=0, database=None, pool=None)` blocks until SIGINT or SIGTERM. `0` workers means one per core.
- `another_engine.Engine(ir, database=None, pool=None, rollback=False)` runs in the process, for `TestClient` and ASGI. `database` is
  the Postgres url and `pool` the connections, and `rollback=True` keeps one connection in a transaction that `close()` rolls back. `submit(request, done)` takes the bytes of
  one HTTP request and calls `done` with the response bytes, or empty bytes if it closed. `close()` stops it.
- `python -m another run module:app [--host 127.0.0.1] [--port 8000] [--workers 0]`

## Routing

- `{name}` matches one non-empty segment. The first match in registration order wins.
- The path is percent-decoded and the query string ignored when matching.
- Unknown path: 404 `{"error": "Not Found"}`. Known path, wrong method: 405 `{"error": "Method Not Allowed"}`.
- `headers` in the IR are complete except for `content-length`, `date` and `connection`.

## Reading input

- Path and query `int` is `-?[0-9]+`, at most 4000 characters, and fits in 64 bits. `bool` is `true` or `false`. `str` is
  any text.
- The query string is read like `parse_qsl(query, keep_blank_values=True)`; the last value wins.
- JSON values are never converted: `"1"`, `1.0` and `true` are not an `int`. `null` needs `T | None`.
- A body that is empty, or whose `content-type` does not contain `application/json` (lowercase), counts as `{}`.
- Unknown JSON fields are ignored, and the last duplicate wins. A JSON string with a lone surrogate is not a `str`.

- A header input is found by its lower-case name, ignoring case, and the first one wins. A cookie input is found in the `cookie` header by its name, without quotes. A `bearer` input is the token of `authorization: Bearer <token>`. A header value that is not UTF-8 is a type error.
- A `check` on an input or a type's field is applied after the type: lengths count characters or items, and a `null` is not checked.

Input is checked before the handler runs. The first problem is the response: JSON syntax, then path, query, header, cookie and body
inputs, each in declared order. A missing `bearer` is a 401 `Bearer token required` instead.

| Problem | Response |
|---|---|
| Malformed JSON, including `NaN` and `Infinity` (handlers with a body input only) | 400 `{"error": "Invalid JSON body"}` |
| JSON body is not an object | 422 `{"error": "body: expected object"}` |
| A nested value of the wrong kind | 422 `{"error": "body.lines[2].quantity: expected int"}`, or `expected object`, `expected list` |
| A list with more than 10,000 items | 422 `{"error": "body.lines: at most 10000 items"}` |
| Missing value | 422 `{"error": "query.page: required"}` |
| Wrong type or out of range | 422 `{"error": "body.title: expected str"}` |

## Native database

`database="native:<path>"` selects it (`native::memory:` keeps nothing). A call on a `Model` carries a `plan` next to its `sql`, and the IR has a top-level `schema` with the tables of the models. The engine runs the plan, or the `sql` on Postgres, so the compiler does not know which. A query without a plan is refused on the native database.

- A plan is `{"op": "select" | "count" | "insert" | "update" | "delete", "table", ...}` with a condition tree `{"c": "and" | "or" | "not" | "cmp" | "null" | "flag" | "argnull", ...}`. `arg` is a position in the query's `args`.
- The file is a log: a header line naming the tables, then one JSON line for each committed transaction, which is synced before the answer. A last line that is cut off is dropped when the file is opened, and the file is locked.

## Postgres

- `database` (a url, no TLS yet), needed only if some route has queries; without it the engine refuses to start. Each
  worker has a pool of 2 connections unless `pool` says otherwise, and reconnects after a drop. The engine reads no
  environment variables.
- At startup every query is prepared and its columns are checked against the row type. Bad SQL, a missing column or an
  unsupported type stops the server, naming the query's `at`.
- A `str` argument that Postgres cannot convert, like `"x"` for an `int` parameter, is 422 `{"error": "Invalid parameter"}`.
- A handler has 10 seconds for the database, waiting for a connection included. No free connection in time is 503
  `{"error": "Service Unavailable"}`. Any other failure is a logged 500 `{"error": "Internal Server Error"}`.
- GET and HEAD handlers use read-only connections. Every other handler with queries is one transaction: it commits after the
  response is built and before it is sent, and an `abort`, a `missing` answer or any failure rolls it back.
- A unique, foreign key or exclusion violation, also at commit, is 409 `{"error": "Conflict"}`. `not null`, a check, or text
  too long for its column is 422 `{"error": "Invalid input"}`. A deadlock or a connection lost during commit is a logged
  500 and never retried. Only a table that changed under a prepared query before commit rolls back and runs the handler
  once more.
- Tests start a throwaway Postgres with `initdb` in a temporary directory on a free port, and skip if there is none.
  Never use a server that is already running.
