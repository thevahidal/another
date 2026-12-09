---
title: Postgres
description: Connect an app to Postgres, read rows with one, maybe and many, and write in transactions.
---

Postgres is a connector: an app works without it. It is built in, and it is the only connector so far. Pass it to the app: `Another(database=Postgres("postgresql://user:password@host/name"))`, with `from another.databases.postgres import Postgres`.

This page is about raw SQL in t-strings. For tables as classes, with `get`, `filter` and `create`, see [Models](/another/guides/models/).

```python title="main.py"
from dataclasses import dataclass

from another import Another
from another.db import many, one

app = Another()

@dataclass
class Author:
    id: int
    name: str

@dataclass
class Post:
    id: int
    title: str

@dataclass
class AuthorPage:
    author: Author
    posts: list[Post]

@app.get("/authors/{id}")
def get_author(id: int) -> AuthorPage:
    author = one(Author, t"select id, name from authors where id = {id}")
    posts = many(Post, t"select id, title from posts where author_id = {id} order by id")
    return AuthorPage(author, posts)
```

```console
$ curl localhost:8000/authors/1
{"author":{"id":1,"name":"Ada"},"posts":[{"id":1,"title":"Hello, engine"},{"id":2,"title":"Why 100% compiled?"}]}
$ curl localhost:8000/authors/9
{"error":"Author not found"}
```

The examples on this page use the tables from the [blog tutorial](/another/connectors/blog/setup/).

## Queries

| Call | Gives | When there is no row |
|---|---|---|
| `one(T, t"...")` | `T` | `404` with `{"error":"T not found"}`, such as `Author not found` |
| `maybe(T, t"...")` | `T \| None` | `None` |
| `many(T, t"...")` | `list[T]` | `[]` |

`T` is a dataclass, whose fields read the columns of the same name, or `str`, `int` or `bool` for a single column: `one(int, t"select count(*) from posts")`. Columns that `T` doesn't have are ignored. More than one row for `one` or `maybe` is an error, so write `limit 1` if you want the first.

`maybe` and a check for `None` choose your own answer for a missing row:

```python
post = maybe(Post, t"select id, title from posts where id = {id}")
if post is None:
    raise NotFound("No such post")
```

## Values in SQL

A query is a [t-string](https://docs.python.org/3.14/library/string.templatelib.html), so `{id}` is never pasted into the SQL. Each `{...}` is sent to Postgres separately, as `$1`, `$2` and so on, and a search for `'; drop table posts` is only a strange search. An f-string doesn't compile.

- A value is any `str`, `int` or `bool` the handler has: an input, a constant, a field of an earlier row, or a calculation such as `{min(limit, 100)}`.
- `{...}` inside quotes or a comment is refused, because Postgres would read it as text. Write `'%' || {search} || '%'`, not `'%{search}%'`.
- `{tag} is null` works for an optional input, so a filter can be left out: `where {tag} is null or tag = {tag}`.

## Rules

- A query stands alone after `name =` or `return`. It may be inside an `if`, and it only runs when the code gets there.

## Round trips

A handler waits for Postgres at each query. In a GET handler, queries that follow each other directly are sent together and cost one wait, if none of them uses another's result:

```python
user = one(User, t"select id, name from users where id = {id}")
posts = many(Post, t"select id, title from posts where author_id = {id}")
```

With `{user.id}` instead of `{id}`, `posts` has to wait for `user`, and the handler waits twice. A query also starts a new wait after any other statement, or when one of its values is calculated, as in `{id + 1}`.

Queries sent together still answer in the order of the code, as in Python: the first one that has no row or fails decides, even if a later one failed too. The later ones were sent anyway, and their rows are not used.

## Types

| Field | Column | JSON |
|---|---|---|
| `int` | `int2`, `int4` or `int8` | number |
| `str` | `text` or `varchar` | string |
| `bool` | `bool` | `true` or `false` |
| `float` | `float4` or `float8` | number, like `1.0` |
| `Decimal` | `numeric` | string, like `"9.90"` |
| `date` | `date` | `"2026-03-15"` |
| `datetime` | `timestamptz` | `"2026-03-15T10:00:00Z"`, always UTC |
| `UUID` | `uuid` | string |
| `Literal["a", "b"]` | `text`, `varchar` or an enum | string |
| `list[T]` of these | an array | array |

A field that can be null needs `| None`, and so does an array item that can be null. A `null` anywhere else is an error that is logged and answered with `500`, and so is a value that JSON or Python can't hold: a float that is NaN or infinite, a `numeric` that is NaN, a date outside the years 1 to 9999, or a text that isn't one of the Literal's values. A `timestamp` without time zone stops the server at startup: use `timestamptz`. Cast other types to one of these, for example `ip::text`.

A list works as a value in a query too: `where id = any({ids})`.

A value in a query that doesn't fit where Postgres uses it, such as `99999999999` for an `int4` column, is answered with `422` and `{"error":"Invalid parameter"}`.

## Checked at startup

The engine prepares every query when it starts. Wrong SQL, an unknown column, a column of another type or a wrong number of columns stops the server:

```python title="main.py"
@app.get("/authors")
def list_authors() -> list[Author]:
    return many(Author, t"select id, nmae from authors")
```

```text
Cannot serve main:app
/app/main.py:30: ERROR: column "nmae" does not exist
HINT: Perhaps you meant to reference the column "authors.name".
```

A field without `| None` that reads a column without `not null` is only a warning, because a query such as `where bio is not null` makes it safe:

```text
/app/main.py:30: warning: Author.bio is not optional, but column "bio" can be null
```

This also means the database must be reachable when the server starts.

## Writes

Any handler that is not GET can write. `execute(t"...")` runs a statement and gives the number of rows it changed, and `one`, `maybe` and `many` read what a statement returns:

```python title="main.py"
from dataclasses import dataclass

from another import Another
from another.db import execute, maybe
from another.errors import NotFound

app = Another()

@dataclass
class Bio:
    text: str

@dataclass
class AuthorBio:
    id: int
    bio: str | None

@app.put("/authors/{id}/bio")
def set_bio(id: int, body: Bio) -> AuthorBio:
    author = maybe(AuthorBio, t"update authors set bio = {body.text} where id = {id} returning id, bio")
    if author is None:
        raise NotFound("Author not found")
    return author

@app.delete("/authors/{id}/bio")
def clear_bio(id: int) -> None:
    changed = execute(t"update authors set bio = null where id = {id}")
    if not changed:
        raise NotFound("Author not found")
```

```console
$ curl -X PUT localhost:8000/authors/1/bio -H "content-type: application/json" -d '{"text": "Builds engines."}'
{"id":1,"bio":"Builds engines."}
$ curl -X DELETE localhost:8000/authors/9/bio
{"error":"Author not found"}
```

`if not changed: raise ...` answers when no row changed, because `0` is false in Python too.

To run a statement once for each item of a list, give `execute` a generator. The rows are sent together, and the count is their sum:

```python
execute(t"insert into tags (post_id, name) values ({id}, {tag.name})" for tag in tags)
```

An empty list sends nothing, and more than 10,000 items is a `422`.

## Transactions

GET and HEAD handlers only read. `execute`, or SQL that starts with `insert`, `update`, `delete`, `merge` or `truncate`, stops the server at startup, and Postgres refuses any other write with a logged `500`.

Any other handler is one transaction. Its queries run one by one, in order, and are saved together when the response is ready, or not at all: a `raise`, a missing row or an error rolls everything back. The response is sent after Postgres confirms.

| When Postgres says | The answer is |
|---|---|
| A unique, foreign key or exclusion constraint is violated | `409` with `{"error":"Conflict"}` |
| A `not null` or check constraint is violated, or text is too long for its column | `422` with `{"error":"Invalid input"}` |
| Anything else, such as a deadlock | `500`, and the error is logged |

A handler is never retried, with one exception: if a migration changed a table under one of its queries before the commit, it is rolled back and runs once more. Nothing was saved yet, so that is safe.

For your own message, let SQL decide and answer the missing row:

```python
@app.post("/authors", status=201)
def add_author(name: str) -> Author:
    author = maybe(Author, t"""
        insert into authors (name) values ({name}) on conflict (name) do nothing returning id, name
        """)
    if author is None:
        raise Conflict("That name is taken")
    return author
```

A handler has 10 seconds for the database, waiting for a connection included. After that it is rolled back and answered with `500`.

## Connections

Each worker keeps its own pool of 2 connections. Change it with `Postgres(url, pool=4)`. See [Production](/another/guides/production/#database-connections) for how to choose a number.

Connections to Postgres are not encrypted.
