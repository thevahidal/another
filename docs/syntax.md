# Syntax for 0.5

The syntax of 0.5, with the redesign that follows it: errors are raised, queries live in `another.db`, inputs say where they come from, constraints go in `Annotated`, and tables can be `Model` classes. It needs Python 3.14.

```python
from dataclasses import dataclass

from another import Another
from another.db import many, one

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

1. **The engine runs every handler; uvicorn and granian stay as optional servers in front of it.** Approved.
   Pending: the user decides. See [Servers](#servers).
2. **`one` answers 404 when there is no row**, and `maybe` returns `None` instead. Approved.
3. **A handler that is not GET or HEAD is one transaction**, and a `raise` rolls it back. GET and HEAD are read-only. Approved.

## Inputs

A name in the path is a path param, a dataclass is the JSON body, and anything else is a query param. Every argument needs a type hint, and a default makes it optional. To say where a value comes from, wrap its type, with the names from `another.http`:

```python
from another.http import Bearer, Cookie, Header, Name, Query

def handler(token: Bearer, user_agent: Header[str], theme: Cookie[str] = "light", page: Query[int] = 1,
            key: Header[Annotated[str, Name("X-Api-Key")]] = ...) -> ...
```

- `Header[T]` reads the header named like the argument, with `_` as `-`, in lower case. `Name("...")` gives another name. The first header with a name wins.
- `Cookie[T]` reads one cookie of the `cookie` header by the argument's name.
- `Bearer` is a `str` from `Authorization: Bearer <token>`. A missing or malformed header is a 401 `Bearer token required`.
- Headers and cookies are one value, as query params are, with the same rules for defaults and `None`. `Query[T]` and `Body[T]` say the same as the rules above, and `Body` needs a dataclass.
- Not yet: lists and dataclasses as headers, a `Headers` mapping, a `Request` object, and the response side (`Set-Cookie`, `Location`, `ETag`).

Body fields can be dataclasses and lists. A dataclass that contains itself is refused. Errors name the place:
`{"error": "body.lines[2].quantity: expected int"}`.

## Validation

`Annotated` carries constraints from `another.validate`, which the engine checks after the type, on body fields at any depth and on every other input:

| Constraint | Applies to | Error |
|---|---|---|
| `Length(min, max)` | `str` (characters), `list` (items) | `length must be 1 to 80`, `must have at most 10 items` |
| `Range(min, max)` | `int`, `float` | `must be at least 13`, `must be at most 120` |
| `Pattern(regex)` | `str` | `must match ^[A-Z]{2}$` |
| `Email` | `str` | `not a valid email` |

`None` is not checked. A constraint on the wrong type, a bad regex or a default that breaks its own constraint stops startup. `Pattern` uses Rust's `regex` syntax. Not yet: cross-field rules, constraints inside `list[...]`, `Decimal` and date ranges, and all problems at once instead of the first.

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

`raise NotFound("message")` ends the handler with `{"error": message}`. Without a message it is the standard phrase, such as `Not Found`. The classes are in `another.errors`: `BadRequest`, `Unauthorized`, `Forbidden`, `NotFound`, `Conflict`, `Unprocessable` and `TooManyRequests`, which are 400, 401, 403, 404, 409, 422 and 429. For another status, write `HTTPError(418, "message")`, or a subclass with `status = 418`. The message must be a constant, and `raise ... from` is refused.

```python
if limit > MAX_PAGE:
    raise Unprocessable("limit: at most 100")

post = maybe(Post, t"select * from posts where id = {id}")
if post is None:
    raise NotFound("No such post")
```

A `maybe` followed at once by `if x is None: raise ...`, or a `many` or `execute` followed by `if not x: raise ...`, is one query with a `missing` answer, so it still runs together with the queries around it. Any other `if` ends the group.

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
- A query stands alone after `=` or `return`, or as a statement for `execute`. Nothing may be combined with it.
- `!r` and `:format` in a t-string are errors.

### Optional filters

```python
@app.get("/posts")
def list_posts(tag: str | None = None) -> list[Post]:
    return many(Post, t"select * from posts where {tag} is null or tag = {tag}")
```

Each `{...}` is its own parameter, also if the expression is the same, and Postgres infers its type from where it
stands. It cannot for `{tag} is null`. Only for such a parameter, startup declares the type from Python and prepares
the query again, so no cast is needed.

Declaring every type from Python does not work: Postgres then refuses a `str` for an enum column and an `int` for a
function that takes int4.

### Checked at startup

Each query is prepared before the server accepts requests. Startup fails, naming the file and line, if:

- the SQL is wrong, or a parameter has the wrong type;
- a field of `T` has no column with its name, or one of another type;
- `{...}` is inside quotes or a comment, as in `'%{search}%'`. The compiler finds these itself, because Postgres does
  not always notice. Write `'%' || {search} || '%'`.

Columns that `T` does not have are ignored.

A migration on a running server makes Postgres refuse a prepared `select *` ("cached plan must not change result
type"). The engine then prepares the query again, repeats the checks above and retries once. In a transaction it rolls
back and retries the whole handler once. If `T` no longer fits, the request is a logged 500.

Postgres does not say whether a result can be null. For a plain column we look up `not null` in its table, and
**warn** if a field without `| None` reads a nullable one. It cannot be an error: `where published is not null`
makes it safe. A null that does arrive there is a logged 500, also after an outer join.

## Writes

A body that must have a line says so in its type: `lines: Annotated[list[Line], Length(1)]`. An empty list is a 422 before the handler runs.

```python
@app.post("/orders", status=201)
def create_order(body: NewOrder) -> Order:
    order = one(Order, t"insert into orders (customer) values ({body.customer}) returning *")
    execute(
        t"insert into lines (orders, product, quantity) values ({order.id}, {line.product}, {line.quantity})"
        for line in body.lines
    )
    return order

@app.delete("/posts/{id}")
def delete_post(id: int) -> None:
    deleted = execute(t"delete from posts where id = {id}")
    if not deleted:
        raise NotFound()
```

- `body.lines` is a list in the body, which needs step 7.
- `execute` also takes a generator of one t-string over a list. The engine sends all rows in one batch, so there
  are no loops in the language and no round trip per row. A list of more than 10,000 items is a 422.
- **Constraints.** A unique, foreign key or exclusion violation is 409 `Conflict`, also when it only appears at
  `COMMIT`. A `not null` or check violation, or text that is too long for its column, is 422 `Invalid input`.
  For your own message, let SQL decide:

```python
@app.post("/users", status=201)
def sign_up(name: str) -> User:
    user = maybe(User, t"""
        insert into users (name) values ({name}) on conflict (name) do nothing returning *
    """)
    if user is None:
        raise Conflict("Name is taken")
    return user
```

### Transactions

GET and HEAD handlers are read-only. `execute`, or SQL that starts with a write, is an error at startup, and Postgres refuses any
other write with a logged 500, because connections are read-only by default. Its queries do not share a snapshot: a
change made between two of them can be visible in the second only.

Any other handler with queries is one read-write transaction:

- It always starts with `BEGIN`, also for a single statement.
- `COMMIT` is sent only after the response body is built, because building it can still fail. The response is sent
  after Postgres confirms the commit.
- A `raise`, a missing row or any failure rolls everything back.
- A deadlock is a logged 500.
- A connection lost during `COMMIT` is a logged 500 and is never retried, because nobody knows if it was saved.
- If a table changed under a prepared query before `COMMIT`, the handler is rolled back and runs once more from the start.
  Nothing was saved and a handler has no other effects, so this is safe.

A handler has 10 seconds in total, waiting for a connection included. After that it is rolled back and a logged 500.

## Inside a handler

Statements: `name = expression`, `if`/`elif`/`else`, `return`, `raise ...` and `execute(...)`.
A name is assigned once on each path, so both branches of an `if` may assign the same one, with the same type.

Expressions:

- inputs, names, fields at any depth, literals, and calls to a dataclass with positional or keyword arguments;
- `==`, `!=`, `<`, `<=`, `>`, `>=`, `is None`, `and`, `or`, `not`, and `a if condition else b`;
- `+`, `-`, `*`, `//` and `%` on numbers, with Python's rounding; `min`, `max` and `len`;
- module-level constants such as `MAX_PAGE = 100`, read once at startup.

Truth works as in Python: `None`, `0`, `""` and an empty list are false. A stored `0` is false, so check a `maybe(int, ...)` with `is None`, not with `not`. Integers have 64 bits; overflow is a logged 500.

Anything else is a `CompileError` with the file, the line and what to write instead. Not in 0.5: loops,
f-strings, string methods, comprehensions (except in `execute`), your own functions, and `try`.

## Models

A `Model` is a dataclass for one table, from `another.db`. Calls on it compile to the same `fetch` as raw SQL, so nothing about the engine, the groups, the transactions or the startup checks differs.

```python
class User(Model, table="people", key="id"):   # table defaults to the snake-case class name + "s"
    id: int
    name: str
    bio: str | None

User.get(id)                                              # one, 404 `User not found`
User.filter(User.age >= min_age, User.name == name).order_by(desc(User.age), User.id).limit(20).all()
User.first(User.id > id)                                  # maybe, `limit 1`
User.count(User.active)                                   # one(int)
User.create(name=name)                                    # insert ... returning
User.filter(User.id == id).update(name=name)              # execute, the number of rows
User.filter(User.id == id).delete()
```

- Chain `filter`, `order_by`, `limit` and `offset` in any order, then end with `all`, `first`, `count`, `update` or `delete`. `get` and `create` start a query on their own.
- A condition compares a column of the class with a value, `is None` / `is not None`, or is a `bool` column. `and`, `or` and `not` join them; several arguments are `and`ed. Values are parameters, never text. Column names are quoted.
- An optional input that is `None` leaves its comparison out, for reads, directly in `filter` or under `and`: it becomes `($1 is null or "age" >= $2)`. Under `or` or `not`, for any other optional value, and for every optional value in a write, it is an error.
- `update` and `delete` without a `filter` are refused. In GET and HEAD handlers writes are refused, as for raw SQL.
- Not yet: `in` (the engine cannot send a list as a value), relations, joins, `create_many` and migrations. Raw SQL covers them, because a model is also a row type.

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

Handlers never run as Python. `TestClient` compiles the app once and talks to the engine in the same process, through
the real HTTP code but without a port:

```python
with TestClient(app, database=url) as client:
    user = client.post("/users", query={"name": "Ada"}).json()
    profile = client.get(f"/users/{user['id']}").json()
    assert profile["user"]["name"] == "Ada"
```

Validation, SQL checks, errors and bytes are those of production. Everything inside the `with` is one database
transaction that is rolled back at the end, so tests need no cleanup and see their own writes. A handler's own
transaction becomes a savepoint. That makes a few things different from production:

- Sequences are not rolled back, so ids differ from run to run. Use the id from a response, never `1`.
- `now()` is the same for the whole `with`, so two rows created in it have the same time.
- Nothing is really committed. Deferred constraints are checked at the end of each handler inside a savepoint that is then
  rolled back, so they stay deferred for the next handler, as in production.
- Other connections do not see the writes, and deadlocks and races cannot be tested.

`database` is only needed if the app has queries. A breakpoint inside a handler is never hit, and calling `profile(1)`
yourself raises `RuntimeError` at the first query.

## Servers

Proposed, pending the user.

| Command | HTTP | Handlers |
|---|---|---|
| `python -m another run main:app` | engine | engine |
| `uvicorn main:app`, `granian --interface asgi main:app` | that server | engine |

The app stays an ASGI app. For each request it builds a small HTTP/1.1 request, passes it to the engine in the same
process and sends back the result. That keeps these servers for what they are good at, such as TLS or an existing
deployment, without a second implementation of the rules. `TestClient` uses the same way in, HTTP parser included.

Requests:

- The path is percent-encoded again, and a line break in the method, path, query or a header is refused, so a request
  cannot smuggle in a second one.
- The adapter collects the body and stops reading at 1 MiB with a 413, the engine's own limit. Chunked bodies therefore
  work here, while the native server answers 501.
- The engine's `connection` and `date` headers are dropped, because the outer server sets its own.
- Waiting for Postgres does not block the server's event loop.
- If the client leaves and the server cancels the request, the handler keeps running. A write may still commit.

Processes:

- The engine starts in the ASGI lifespan startup, never at import, because its threads do not survive a fork. The app is
  compiled and the queries are checked there, so a mistake still stops the server.
- A request without a lifespan startup is a clear error that says to turn lifespan on.
- The lifespan shutdown closes the engine. It must be closed before Python exits.
- Each server process has its own engine, so Postgres sees processes × the pool connections.

Costs:

- It is slower than the engine's own server, because Python handles each request.
- The engine is a normal dependency of `another`. Platforms without a wheel, such as Windows, must build it or cannot
  run an app.
- ASGI middleware can wrap the app from outside. `@app.use()` goes, until 0.6 covers the common cases.

What goes is running handlers as Python, with `async` and arbitrary code. The idea of the project is that Python
describes the app and never runs it. Today's ASGI mode is a second implementation of every rule, and several bugs
found in review of 0.4 were differences between the two. With `one`, transactions and typed rows it would also need
its own Postgres driver and type conversions. If the user wants to keep it, that is the price.

We also lose Python as the reference to test against. Handlers stay valid Python, so our own tests can still call
them with fake `one`, `maybe`, `many` and `execute`, and compare with the engine.

## Changes to the first sketch

History: the sketch used `abort(...)` and `or`; the redesign replaced both with `raise` and an `if`.

| Sketch | Here | Why |
|---|---|---|
| `one(User, ...) or abort(404)` | `one(User, ...)` | It is by far the most common case. With `one` returning `T \| None`, `insert ... returning` and `count(*)` also need an `or` that never happens. |
| | `maybe(...) or abort(403, "...")` | Keeps the explicit form when the answer is not a plain 404. |
| `execute(...) or abort(404)` | `deleted = execute(...)`, then `if not deleted: abort(404)` | Pyright reports the first as an unused expression, and a query after `=` keeps waiting points simple. |

Considered and rejected:

- **A `Model` base class** instead of `@dataclass`: no shorter, and a new thing to learn.
- **`return post, 201`** or `Created(post)`: the return type no longer says what the body is.
- **`with transaction():`**: easy to forget, and the safe behaviour should be the default.
- **`many[Post](t"...")`**: Python cannot subscript a function.

One idea for later: `t"select {User} from users"`, where a class stands for its columns. It avoids reading columns
that are not used, but the SQL can no longer be pasted into `psql`.

## What was checked

A prototype of the API with typed signatures, and an app using the main forms above.
The engine call was prototyped separately, with a blocking and an asyncio form. The rest of `TestClient` and the ASGI
adapter, the other engine changes and the IR were not.

- Python 3.14 accepts it.
- Pyright 1.1.414 (strict), mypy 2.4.1 (strict) and ty 1.3.0 report nothing.
- All three reject a `maybe` result used without a check, `many(User, ...)` where `list[Post]` is expected,
  a misspelled `{user.idd}` inside a t-string, and an f-string instead of a t-string.
- Postgres 17 prepares all its queries.

On Postgres 17 we also tried the parameter types, the refused `select *` after a migration, text that is too long, a
write on a connection that is read-only by default, and the differences listed under [Testing](#testing). With one shared
number for equal expressions, Postgres accepts `name like '%{s}%' or name = {s}`. With separate numbers it accepts
`name = {s} or name like '%{s}%'`, but reports one parameter too few. The check in the compiler covers both and can say
what is wrong.

Type checkers do not read SQL, so columns are only checked at startup.

## IR version 5

Values become expression trees, and rows have types.

```json
{"version": 5,
 "types": [
   {"name": "User", "fields": [["id", "int"], ["name", "str"], ["bio", {"optional": "str"}]]},
   {"name": "Post", "fields": [["id", "int"], ["author", "int"], ["title", "str"]]},
   {"name": "Profile", "fields": [["user", {"type": 0}], ["posts", {"list": {"type": 1}}]]}],
 "routes": [{"method": "GET", "path": "/users/{id}", "status": 200, "headers": [],
  "inputs": [{"in": "path", "name": "id", "type": "int"}],
  "code": [
    {"fetch": [{"local": 0, "mode": "one", "row": {"type": 0}, "sql": "select * from users where id = $1",
                "args": [{"value": {"input": 0}, "type": "int"}], "at": "app.py:27"}]},
    {"fetch": [{"local": 1, "mode": "many", "row": {"type": 1},
                "sql": "select * from posts where author = $1 limit 10",
                "args": [{"value": {"field": [{"local": 0}, 0]}, "type": "int"}], "at": "app.py:28"}]},
    {"return": {"new": {"type": 2, "values": [{"local": 0}, {"local": 1}]}}}]}]}
```

- Types and fields are referred to by number, because two modules can both have a `User`.
- An input's `in` is `path`, `query`, `body`, `header`, `cookie` or `bearer`. For a header or cookie, `name` is the header (in lower case) or cookie name, and `bearer` always reads `authorization`. A missing `bearer` is a 401.
- An input may have `"check": {"min_length", "max_length", "min", "max", "pattern", "email"}`, and a type may have `"checks"`, one entry or `null` for each field. Only the input reader uses them, so no other type changes. Lengths count characters or items, bounds are ints or floats, and a default that fails its check stops startup.
- Statements: `fetch`, `let`, `if` with `condition`, `then` and `else`, `return` and `abort`. `{"return": null}` has no body.
- An input without `default` is required. A body input's type may be any type tree. A field of a type may have a
  default as a third element, like `["quantity", "int", 1]`, which the engine uses when the key is missing from a body.
- Values: `input`, `lit`, `new`, `list`, `local`, `{"field": [value, number]}`, `not`, `is_none` and `len`, and with two
  operands, like `{"==": [a, b]}`: `==`, `!=`, `<`, `<=`, `>`, `>=`, `and`, `or`, `+`, `-`, `*`, `//`, `%`, `min` and `max`.
- `{"if": [condition, a, b]}` is `a if condition else b`. Like `and` and `or`, it only computes what Python computes.
- `{"let": {"local": 0, "value": v}}` gives a name its value. The route's `locals` is the number of names.
- Constants are sent as `lit`. `-x` is `0 - x`, or `-1.0 * x` for a float to keep `-0.0`, and `a < b < c` is
  `a < b and b < c`.
- Step 8 adds the types `"float"`, `"decimal"`, `"date"`, `"datetime"`, `"uuid"` and `{"choice": ["a", "b"]}`, and the value
  `{"float": v}` for `float(n)`. A float `lit` is written with a `.` or an exponent. Ints and floats never meet in the IR:
  an int literal beside a float is sent as a float when it is exact.
- A query in a `fetch` may have `"missing": {"status": 404, "message": "User not found"}`, for `one` and for
  an `if x is None: raise ...` after it. After a group's answers arrive, the engine goes through its queries in source order: a failure is a
  500, and a query with `missing` and no row answers with it. So the first query in the code that failed or has no row
  decides, also within a group. Only then are the locals set.
  The compiler only groups queries whose arguments cannot fail, so a 500 from an argument cannot overtake a 404.
- `execute` is a query with `"mode": "execute"` and no `row`. Its local is the `int` number of changed rows, and it may
  have `missing` from an `if not x: raise ...` after it. A bare `execute(...)` still gets a local.
- `fetch` is the only place where a handler waits. The compiler, not the engine, decides what is fetched together.
- An argument's `type` is its Python type, for checks and for parameters that Postgres cannot infer.
- `at` lets the engine's startup errors name the file and line.

### Dependent queries

Only queries that directly follow each other and do not use each other's results are fetched together. An `if` or a `raise` between them always ends the group, except the check that becomes `missing`, so a query never runs that the code does not
reach, except after a missing row of `one` in the same group (and a write of that group is undone). If several queries in a group fail or miss their row, the
first in the source decides the response. A handler that writes runs all its queries in one transaction, so a write that
was sent together with a query that then missed its row is undone, like any write of a handler that answers with an error.

So `where author = {user.id}` costs a second round trip, and `where author = {id}` does not.

A `get` whose row the handler never uses is there to answer a missing row, so the compiler makes it select only the key.

## Engine

- **Resumable handlers.** Today all queries run before the compiled code. Now each handler is one compiled function that
  takes a resume number and jumps to the code after that `fetch`. It returns "respond" or "fetch n".
- **A frame** owns every value that outlives a fetch, so nothing points into a buffer that the next fetch reuses.
  The client connection reuses the frame.
- **Typed rows.** A result is now JSON text. Fields that the code reads must be decoded as values. A result that is
  only returned can still go straight from Postgres to JSON, which should stay the fast path.
- **One database connection per handler**, for GET too. A group of queries is sent on it without waiting in between.
  Today a request can use several, so queries in a group no longer run in parallel inside Postgres.
- **A connection returns to the pool only when its transaction has certainly ended.** Otherwise it is closed.
- **A time limit for the whole handler**, beside the one for each query.
- **Startup checks** on columns, types and `not null`.
- **Nested input**: read JSON into lists and objects, with the path for errors.
- **An in-process call** for `TestClient` and the ASGI adapter: `Engine(ir)` starts it, `submit(request, done)` takes the
  bytes of one HTTP request and calls `done` with the response, and `close()` stops it. Python wraps `submit` in a
  `concurrent.futures.Future`, which gives both the blocking and the asyncio form.
- **A pool with one connection for tests**, which holds the outer transaction that `TestClient` rolls back. It is a
  separate mode, because the normal pool gives each handler any free connection.

## Steps of 0.5

Each can be merged by itself, with tests and the blog example updated.

1. **One implementation.** Python 3.14 only, the engine as a normal dependency, `TestClient` on the engine, and the ASGI
   app as an adapter. This removes `@app.use()`, `async` and handlers that run as Python.
2. **Typed output.** No `req` and `Response`: return types, nested dataclasses, `status=` and `abort`, with the
   conditions that 0.4 has. IR version 5.
3. **Expressions.** Comparisons, `and`/`or`/`not`, arithmetic, names, constants, `min`, `max` and `len`.
4. **Read.** `one`, `maybe` and `many` with t-strings, independent queries only, checked against dataclasses at startup.
   They are refused outside GET until step 6. The 0.4 syntax is removed for GET handlers.
5. **Dependent queries.** Resumable handlers, the frame and grouping. The largest engine step. Measure here, against
   0.4 and the same app on another stack, before building on it.
6. **Write.** `execute`, transactions and constraint errors. Rollback in `TestClient`, with the one-connection pool mode
   and savepoints; until then tests read from a database that they fill themselves. The rest of the 0.4 syntax is
   removed, and the README and `engine-contract.md` are rewritten.
7. **Nested and list input**, and `execute` over a list.
8. **More types.** Dates, `UUID`, `Decimal`, `float`, `Literal` and arrays.

## Open

- Serializable transactions. Handlers have no effects outside the database, so the engine could retry them safely
  after a conflict. That is rare among frameworks and worth a step after 0.5.
- Not built from the redesign (see `docs/plan.md`): relations and `Shape` classes, `Patch[T]` bodies, unions of dataclasses, `Page[T]`,
  `create_many`, list values in SQL (and so `in`), `Headers` and `Request`, dynamic response headers and cookies, cross-field validators,
  all validation errors at once, and auth beyond `Bearer`.
- Splitting an app over files works by importing `app`; prefixes and groups are not designed.
- Rows that contain lists, such as posts with their comments in one query.
