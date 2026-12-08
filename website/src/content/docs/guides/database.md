---
title: Database
description: Query Postgres with db.one and db.all.
---

`db` talks to Postgres. Set `DATABASE_URL` before starting the server.

```python title="main.py"
from another import Another, HTTPException, Response, db

app = Another()

@app.get("/authors/{id}")
def get_author(req, id: int):
    author = db.one("SELECT id, name FROM authors WHERE id = $1", id)
    posts = db.all("SELECT id, title FROM posts WHERE author_id = $1 ORDER BY id", id)
    if author is None:
        raise HTTPException(404, "Author not found")
    return Response({"author": author, "posts": posts})
```

```console
$ curl localhost:8000/authors/1
{"author": {"id": 1, "name": "Ada"}, "posts": [{"id": 1, "title": "Hello, engine"}, {"id": 2, "title": "Why 100% compiled?"}]}
```

The examples on this page use the tables from the [tutorial](/another/tutorial/first-route/).

- `db.one` gives the first row, or `None`.
- `db.all` gives a list of rows, which may be empty.

## Rules

- Queries come first in the handler, before any `if`.
- SQL is a literal string. Arguments are inputs, `req.params["name"]` or string literals.
- One query can't use the result of another. Use a join or a subquery instead.
- A result can only be used whole. To return fewer fields, select fewer columns.

Instead of `author["name"]`, select only the name:

```python title="main.py"
from another import Another, Response, db

app = Another()

@app.get("/authors/{id}/name")
def get_author_name(req, id: int):
    author = db.one("SELECT name FROM authors WHERE id = $1", id)
    return Response({"author": author})
```

```console
$ curl localhost:8000/authors/1/name
{"author": {"name": "Ada"}}
```

## Types

Columns and arguments can be `bool`, `int2`, `int4`, `int8`, `text` or `varchar`. Cast anything else, for example `created_at::text`.

| Input | Can be used as |
|---|---|
| `int` | `int2`, `int4` or `int8` |
| `bool` | `bool` |
| `str` and `req.params["name"]` | Any of the types. The text is converted |

A value that doesn't convert, such as a number too big for an `int4` column, is answered with `{"error": "Invalid parameter"}`. The status is `422` for an input and `400` for `req.params`.

## Checked at startup

The engine prepares every query when it starts. Wrong SQL, an unknown column, a wrong number of arguments or an unsupported type stops the server:

```python title="main.py"
from another import Another, Response, db

app = Another()

@app.get("/authors")
def list_authors(req):
    authors = db.all("SELECT id, nmae FROM authors")
    return Response({"authors": authors})
```

```text
Cannot serve main:app
GET /authors: ERROR: column "nmae" does not exist
HINT: Perhaps you meant to reference the column "authors.name". in "SELECT id, nmae FROM authors"
```

This also means the database must be reachable when the server starts.

## Writes

0.4 is made for reading, but `INSERT`, `UPDATE` and `DELETE` with `RETURNING` work:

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

```console
$ curl -X PUT localhost:8000/authors/2/bio -H "content-type: application/json" -d '{"text": "Likes kernels."}'
{"id": 2, "bio": "Likes kernels."}
```

:::caution[One write per handler]
Queries in one handler do not share a transaction, so a handler with two writes can save only one of them. Transactions are [planned for 0.5](/another/project/roadmap/).
:::

## Connections

Each worker keeps its own pool of 2 connections. Change it with `DATABASE_POOL`. See [Production](/another/guides/production/#database-connections) for how to choose a number.

Connections to Postgres are not encrypted.
