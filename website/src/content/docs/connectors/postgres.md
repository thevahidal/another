---
title: Postgres
description: Connect an app to Postgres and read rows with one, maybe and many.
---

Postgres is a connector: an app works without it. It is built in, and it is the only connector so far. Set `DATABASE_URL` before starting the server.

```python title="main.py"
from dataclasses import dataclass

from another import Another, many, one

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

`or abort(...)` chooses your own answer for a missing row:

```python
post = maybe(Post, t"select id, title from posts where id = {id}") or abort(404, "No such post")
```

## Values in SQL

A query is a [t-string](https://docs.python.org/3.14/library/string.templatelib.html), so `{id}` is never pasted into the SQL. Each `{...}` is sent to Postgres separately, as `$1`, `$2` and so on, and a search for `'; drop table posts` is only a strange search. An f-string doesn't compile.

- A value is any `str`, `int` or `bool` the handler has: an input, a constant, a field of an earlier row, or a calculation such as `{min(limit, 100)}`.
- `{...}` inside quotes or a comment is refused, because Postgres would read it as text. Write `'%' || {search} || '%'`, not `'%{search}%'`.
- `{tag} is null` works for an optional input, so a filter can be left out: `where {tag} is null or tag = {tag}`.

## Rules

- A query stands alone after `name =` or `return`. It may be inside an `if`, and it only runs when the code gets there.
- Queries only work in GET handlers. For writes, see [below](#writes).

## Round trips

A handler waits for Postgres at each query. Queries that follow each other directly are sent together and cost one wait, if none of them uses another's result:

```python
user = one(User, t"select id, name from users where id = {id}")
posts = many(Post, t"select id, title from posts where author_id = {id}")
```

With `{user.id}` instead of `{id}`, `posts` has to wait for `user`, and the handler waits twice. A query also starts a new wait after any other statement, or when one of its values is calculated, as in `{id + 1}`.

Queries sent together still answer in the order of the code, as in Python: the first one that has no row or fails decides, even if a later one failed too. The later ones were sent anyway, and their rows are not used.

## Types

| Field | Column |
|---|---|
| `int` | `int2`, `int4` or `int8` |
| `str` | `text` or `varchar` |
| `bool` | `bool` |

A field that can be null needs `| None`. A `null` in any other field is an error that is logged and answered with `500`. Cast other types to one of these, for example `created_at::text`.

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

Writes come in a later step of 0.5. Until then, a handler that is not GET can still use the 0.4 syntax, with `req`, `db` and `Response`. `INSERT`, `UPDATE` and `DELETE` with `RETURNING` work:

```python title="main.py"
from dataclasses import dataclass

from another import Another, HTTPException, Response, db

app = Another()

@dataclass
class Bio:
    text: str

@app.put("/authors/{id}/bio")
def set_bio(req, id: int, body: Bio):
    author = db.one("UPDATE authors SET bio = $1 WHERE id = $2 RETURNING id, bio", body.text, id)
    if author is None:
        raise HTTPException(404, "Author not found")
    return Response(author)
```

`db.one` gives the first row or `None`, and `db.all` a list of rows. Their arguments fill in `$1`, `$2` and so on, and they must come first in the handler.

```console
$ curl -X PUT localhost:8000/authors/2/bio -H "content-type: application/json" -d '{"text": "Likes kernels."}'
{"id":2,"bio":"Likes kernels."}
```

:::caution[One write per handler]
Queries in one handler do not share a transaction, so a handler with two writes can save only one of them. Transactions are [planned for 0.5](/another/project/roadmap/).
:::

## Connections

Each worker keeps its own pool of 2 connections. Change it with `DATABASE_POOL`. See [Production](/another/guides/production/#database-connections) for how to choose a number.

Connections to Postgres are not encrypted.
