# Syntax for 0.5

A proposal, partly approved. Nothing here is built yet. It replaces the handler syntax of 0.4 and needs Python 3.14.

```python
from dataclasses import dataclass

from another import Another, many, one

app = Another()

@dataclass
class User:
    id: int
    name: str
    bio: str | None

@dataclass
class Post:
    id: int
    author: int
    title: str

@dataclass
class Profile:
    user: User
    posts: list[Post]

@app.get("/users/{id}")
def profile(id: int) -> Profile:
    user = one(User, t"select * from users where id = {id}")
    posts = many(Post, t"select * from posts where author = {user.id} limit 10")
    return Profile(user, posts)
```

A handler is a typed function from inputs to output. It has no request, no response object and no
numbered SQL parameters. An unknown user is a 404 without writing anything.

## Decisions

1. **The engine runs every handler; uvicorn and granian stay as optional servers in front of it.**
   Pending: the user decides. See [Servers](#servers).
2. **`one` answers 404 when there is no row**, and `maybe` returns `None` instead. Approved.
3. **A handler that is not GET is one transaction**, and `abort` rolls it back. GET is read-only. Approved.

## Inputs

As in 0.4, without `req`: a name in the path is a path param, a dataclass is the JSON body, and anything else
is a query param. Every argument needs a type hint, and a default makes it optional.

New in 0.5: body fields can be dataclasses and lists, at any depth. Errors name the place:
`{"error": "body.lines[2].quantity: expected int"}`.

## Output

The return type is required, and the returned value is the JSON body.

| Return type | Response |
|---|---|
| dataclass | object, fields in order |
| `list[T]` | array; an empty one is `[]`, no longer `{}` |
| `str`, `int`, `bool`, ... | that JSON value |
| `T \| None` | the value or `null` |
| `None` | 204 without a body |

JSON is compact UTF-8: `{"name":"Zoë"}`. Without Python's `json.dumps` to match, spaces and `\u` escapes have no purpose.

Status and headers belong to the route, because they are part of its contract:

```python
@app.post("/users/{id}/posts", status=201)
@app.get("/posts", headers={"cache-control": "max-age=10"})
```

The status is 200 unless given, or 204 for `-> None`. One route has one success status.

## Errors

`abort(status, message)` ends the handler with `{"error": message}`. Without a message it is the standard phrase,
such as `Not Found`. Its type is `NoReturn`, so type checkers know that nothing follows:

```python
if limit > MAX_PAGE:
    abort(422, "limit: at most 100")

post = maybe(Post, t"select * from posts where id = {id}") or abort(404, "No such post")
```

`abort` is a function because `raise` cannot follow `or`.

## Queries

| Call | Type | Rows |
|---|---|---|
| `one(T, t"...")` | `T` | exactly one; none is 404 `User not found` |
| `maybe(T, t"...")` | `T \| None` | one or none |
| `many(T, t"...")` | `list[T]` | any number |
| `execute(t"...")` | `int` | the number of changed rows |

- `T` is a dataclass, or a scalar such as `int` for a single column: `total = one(int, t"select count(*) from posts")`.
- `one` and `maybe` with more than one row is a logged 500. Write `limit 1` if you mean the first.
- `{...}` is always a value sent beside the SQL, never text in it. An f-string is a type error.
  The same expression used twice is one parameter.
- `!r` and `:format` in a t-string are errors.

### Checked at startup

Each query is prepared before the server accepts requests. Startup fails, naming the file and line, if:

- the SQL is wrong, or a parameter has the wrong type;
- a field of `T` has no column with its name, or one of another type;
- a parameter is inside quotes, as in `'%{search}%'`, because Postgres then reports fewer parameters.

Columns that `T` does not have are ignored, so `select *` keeps working after a migration.

Postgres does not say whether a result can be null. For a plain column we look up `not null` in its table, and
**warn** if a field without `| None` reads a nullable one. It cannot be an error: `where published is not null`
makes it safe. A null that does arrive there is a logged 500, also after an outer join.

## Writes

```python
@app.post("/orders", status=201)
def create_order(body: NewOrder) -> Order:
    if not body.lines:
        abort(422, "body.lines: expected at least one")
    order = one(Order, t"insert into orders (customer) values ({body.customer}) returning *")
    execute(
        t"insert into lines (orders, product, quantity) values ({order.id}, {line.product}, {line.quantity})"
        for line in body.lines
    )
    return order

@app.delete("/posts/{id}")
def delete_post(id: int) -> None:
    if not execute(t"delete from posts where id = {id}"):
        abort(404)
```

- `execute` also takes a generator of one t-string over a list. The engine sends all rows in one batch, so there
  are no loops in the language and no round trip per row.
- **Transactions.** A GET handler is read-only. `execute`, or SQL that starts with a write, is an error at startup,
  and Postgres refuses any other write with a logged 500. Any other handler is one
  transaction: it commits before the response is sent, and `abort`, a missing row or a failure rolls it back.
  The engine leaves out `BEGIN` when a single statement is enough, which cannot be observed.
- **Constraints.** A unique, foreign key or exclusion violation is 409 `Conflict`. A `not null` or check violation
  is 422 `Invalid input`. For your own message, let SQL decide:

```python
@app.post("/users", status=201)
def sign_up(name: str) -> User:
    return maybe(User, t"""
        insert into users (name) values ({name}) on conflict (name) do nothing returning *
    """) or abort(409, "Name is taken")
```

## Inside a handler

Statements: `name = expression` (each name once), `if`/`elif`/`else`, `return`, `abort(...)` and `execute(...)`.

Expressions:

- inputs, names, fields at any depth, literals, and calls to a dataclass with positional or keyword arguments;
- `==`, `!=`, `<`, `<=`, `>`, `>=`, `is None`, `and`, `or`, `not`, and `a if condition else b`;
- `+`, `-`, `*`, `//` and `%` on numbers, with Python's rounding; `min`, `max` and `len`;
- module-level constants such as `MAX_PAGE = 100`, read once at startup.

Truth works as in Python: `None`, `0`, `""` and an empty list are false. `maybe(int, ...) or abort(404)` is an
error, because a stored `0` would be a 404. Integers have 64 bits; overflow is a logged 500.

Anything else is a `CompileError` with the file, the line and what to write instead. Not in 0.5: loops,
f-strings, string methods, comprehensions (except in `execute`), your own functions, and `try`.

## Types

| Python | Postgres | JSON |
|---|---|---|
| `int` | int2, int4, int8 | number |
| `float` | float4, float8 | number; NaN and infinity are a 500 |
| `str` | text, varchar | string |
| `bool` | bool | boolean |
| `Decimal` | numeric | string |
| `datetime` | timestamptz | `"2026-03-15T10:00:00Z"`, always UTC |
| `date` | date | `"2026-03-15"` |
| `UUID` | uuid | string |
| `Literal["a", "b"]` | text, or an enum | string, checked on input |
| `list[T]` of these | array | array |

A `timestamp` without time zone is refused at startup, with a hint to use `timestamptz`.

## Testing

Handlers never run as Python. `TestClient` compiles the app and calls the engine in the same process, without a port:

```python
with TestClient(app, database=url) as client:
    assert client.post("/users", query={"name": "Ada"}).status == 201
    assert client.get("/users/1").json()["user"]["name"] == "Ada"
```

- A test gets exactly what production does: the same validation, SQL checks, errors and bytes.
- Everything inside the `with` is one database transaction that is rolled back at the end. Tests need no cleanup
  and see their own writes. A handler's own transaction becomes a savepoint.
- `database` is only needed if the app has queries.
- A breakpoint inside a handler is never hit, and calling `profile(1)` yourself raises `RuntimeError` at the first query.

## Servers

Proposed, pending the user.

| Command | HTTP | Handlers |
|---|---|---|
| `python -m another run main:app` | engine | engine |
| `uvicorn main:app`, `granian --interface asgi main:app` | that server | engine |

The app stays an ASGI app. For each request it passes the method, path, query, headers and body to the same
in-process call that `TestClient` uses, and sends back the result. That keeps these servers for what they are good
at, such as TLS or an existing deployment, without a second implementation of the rules.

- It is slower than the engine's own server, because Python handles each request.
- The call needs an async form, so that waiting for Postgres does not block the server's event loop.
- The app is compiled and the queries are checked in the ASGI lifespan startup, so a mistake still stops the server.
- The engine is a normal dependency of `another`. Platforms without a wheel, such as Windows, must build it or cannot
  run an app.
- ASGI middleware can wrap the app from outside. `@app.use()` goes, until 0.6 covers the common cases.

What goes is running handlers as Python, with `async` and arbitrary code. The idea of the project is that Python
describes the app and never runs it. Today's ASGI mode is a second implementation of every rule, and several bugs
found in review of 0.4 were differences between the two. With `one`, transactions and typed rows it would also need
its own Postgres driver and type conversions. If the user wants to keep it, that is the price.

We also lose Python as the reference to test against. Handlers stay valid Python, so our own tests can still call
them with fake `one`, `maybe`, `many`, `execute` and `abort`, and compare with the engine.

## Changes to the first sketch

| Sketch | Here | Why |
|---|---|---|
| `one(User, ...) or abort(404)` | `one(User, ...)` | It is by far the most common case. With `one` returning `T \| None`, `insert ... returning` and `count(*)` also need an `or` that never happens. |
| | `maybe(...) or abort(403, "...")` | Keeps the explicit form when the answer is not a plain 404. |
| `execute(...) or abort(404)` | `if not execute(...): abort(404)` | Pyright reports the first as an unused expression. |

Considered and rejected:

- **A `Model` base class** instead of `@dataclass`: no shorter, and a new thing to learn.
- **`return post, 201`** or `Created(post)`: the return type no longer says what the body is.
- **`with transaction():`**: easy to forget, and the safe behaviour should be the default.
- **`many[Post](t"...")`**: Python cannot subscript a function.

One idea for later: `t"select {User} from users"`, where a class stands for its columns. It avoids reading columns
that are not used, but the SQL can no longer be pasted into `psql`.

## What was checked

A prototype of the API with typed signatures, and an app using the main forms above. `TestClient`, the ASGI adapter, the engine and the IR were not prototyped.

- Python 3.14 accepts it.
- Pyright 1.1.414 (strict), mypy 2.4.1 (strict) and ty 1.3.0 report nothing.
- All three reject a `maybe` result used without a check, `many(User, ...)` where `list[Post]` is expected,
  a misspelled `{user.idd}` inside a t-string, and an f-string instead of a t-string.
- Postgres 17 prepares all its queries, rendered as described here, and infers every parameter type.
  For `'%{search}%'` it reports no parameters.

Type checkers do not read SQL, so columns are only checked at startup.

## IR version 5

Values become expression trees, and rows have types.

```json
{"version": 5,
 "types": {"User": [["id", "int"], ["name", "str"], ["bio", {"optional": "str"}]]},
 "routes": [{"method": "GET", "path": "/users/{id}", "status": 200, "headers": [], "write": false,
  "inputs": [{"in": "path", "name": "id", "type": "int"}],
  "code": [
    {"fetch": [{"local": 0, "mode": "one", "row": "User", "sql": "select * from users where id = $1",
                "args": [{"input": 0}], "at": "app.py:27"}]},
    {"fetch": [{"local": 1, "mode": "many", "row": "Post", "sql": "select * from posts where author = $1 limit 10",
                "args": [{"field": [{"local": 0}, "id"]}], "at": "app.py:28"}]},
    {"return": {"new": "Profile", "values": [{"local": 0}, {"local": 1}]}}]}]}
```

- Statements: `fetch`, `let`, `if` with `else`, `return` and `abort`.
- `fetch` is the only place where a handler waits. The compiler, not the engine, decides what is fetched together.
- `at` lets the engine's startup errors name the file and line.

### Dependent queries

In a GET handler, queries that do not need each other are fetched together, even if an `abort` stands between them:
reads have no effects, so an unused result is dropped. A failed query only counts if the code reaches it.
Queries inside an `if` are not moved out of it. In other handlers the order is kept.

So `where author = {user.id}` costs a second round trip, and `where author = {id}` does not.

## Engine

- **Resumable handlers.** Today all queries run before the compiled code. Now the code is split at each `fetch`.
  A compiled function returns "respond" or "fetch n", and the engine calls the next part when the rows are there.
  Values that outlive a fetch are kept in a frame that the connection reuses.
- **Typed rows.** A result is now JSON text. Fields that the code reads must be decoded as values. A result that is
  only returned can still go straight from Postgres to JSON, which should stay the fast path.
- **One connection per write handler**, with `BEGIN` sent along with the first query. `COMMIT` can go along with the
  last one if nothing after it can abort.
- **Startup checks** on columns, types and `not null`.
- **Nested input**: read JSON into lists and objects, with the path for errors.
- **An in-process call** for `TestClient` and the ASGI adapter, sharing everything behind the HTTP parser. It has a
  blocking and an async form.

## Steps

Each can be merged by itself, with tests and the blog example updated. The 0.4 handler syntax keeps working on the
engine until step 8. Only step 2 takes something away before its replacement exists: `@app.use()`, `async` and
handlers that run as Python.

1. **Engine call for tests.** `TestClient` runs on the engine. Waits for decision 1.
2. **Python 3.14 only**, the engine as a normal dependency, and the ASGI app as an adapter on the engine call.
   Waits for decision 1.
3. **Typed output.** No `req` and `Response`: return types, nested dataclasses, `status=`, `abort`. IR version 5.
4. **`one`, `maybe` and `many`** with t-strings, independent queries only, checked against dataclasses at startup.
5. **Dependent queries.** Resumable handlers and fetching together. The largest engine step.
6. **Expressions.** Comparisons, `and`/`or`/`not`, arithmetic, names, constants, `min`, `max`, `len`.
7. **Writes.** `execute`, transactions, constraint errors, rollback in `TestClient`.
8. **Remove the 0.4 syntax**, and rewrite the README and `engine-contract.md`.
9. **Nested and list input**, and `execute` over a list.
10. **More types.** Dates, `UUID`, `Decimal`, `float`, `Literal`, arrays.
11. **Measure** against the same app on another stack, with dependent queries and writes, then release.

## Open

- Serializable transactions. Handlers have no effects outside the database, so the engine could retry them safely
  after a conflict. That is rare among frameworks and worth a step after 0.5.
- Headers and cookies as inputs: decide with auth in 0.6.
- Splitting an app over files works by importing `app`; prefixes and groups are not designed.
- Rows that contain lists, such as posts with their comments in one query.
