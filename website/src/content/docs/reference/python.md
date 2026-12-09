---
title: What compiles
description: The exact subset of Python the native engine accepts in a handler, and what it refuses.
---

The [engine](/another/project/how-it-works/) runs every handler, also in tests and on [ASGI servers](/another/guides/asgi/), so these rules always apply.

:::caution[This will change]
The way handlers are written is being redesigned for 0.5, so expect to change your code.
:::

Only handlers are compiled. The rest of your module runs as normal Python, once, when the app is imported. But a handler can't use values from it, not even constants.

## The shape of a handler

A handler is a plain `def` whose first argument is the request. Its body has these parts, in this order:

1. A docstring, if you want one.
2. Queries, as `name = db.one(...)` or `name = db.all(...)`.
3. `if`, `elif` and `else`, with `return` and `raise`. Every path must end in one of these two.

This handler uses nearly everything there is:

```python title="main.py"
from dataclasses import dataclass

from another import Another, HTTPException, Response, Status, db

app = Another()

@dataclass
class Search:
    text: str
    author: int | None = None

@app.post("/search/{kind}")
def search(req, kind: str, body: Search, titles: bool = False):
    """Find posts."""
    author = db.one("SELECT id, name FROM authors WHERE id = $1", body.author)
    posts = db.all("SELECT id, title FROM posts WHERE strpos(title, $1) > 0 ORDER BY id", body.text)

    if kind != "posts":
        raise HTTPException(Status.HTTP_404_NOT_FOUND, "Only posts can be searched")
    if titles:
        return Response(posts)
    elif body.author is None:
        return Response({"posts": posts, "filters": [body.text, None]})
    else:
        return Response(
            {"posts": posts, "author": author, "kind": req.params["kind"]},
            status=Status.HTTP_200_OK,
            headers={"cache-control": "no-store"},
        )
```

```console
$ curl "localhost:8000/search/posts" -H "content-type: application/json" -d '{"text": "Hello"}'
{"posts": [{"id": 1, "title": "Hello, engine"}], "filters": ["Hello", null]}
$ curl "localhost:8000/search/pages" -H "content-type: application/json" -d '{"text": "Hello"}'
{"error": "Only posts can be searched"}
```

## Conditions

A condition is exactly one of these:

| Condition | Works on |
|---|---|
| `a == b`, `a != b` | Inputs, `req.params["name"]` and `str`, `int` or `bool` literals. Both sides have the same type |
| `flag`, `not flag` | A `bool` input |
| `x is None`, `x is not None` | A `T \| None` input or a `db.one` result |

To combine conditions, nest `if`s. At most 32 levels.

## Responses

`return Response(data, status=..., headers=...)`, with `data` as the only positional argument.

- **`data`** is made of JSON literals, inputs, `req.params["name"]` and whole query results. Dict keys are literals.
- **`status`** is a number from 200 to 599 or a name such as `Status.HTTP_201_CREATED`. The default is 200.
- **`headers`** is a literal dict. The engine sets `connection`, `content-length`, `date` and `transfer-encoding` itself, so you can't.

`raise HTTPException(status, message)` takes a constant status and message. The message is optional.

:::note
If the whole of `data` is empty or false, such as `None`, `[]` or `0`, the body is `{}`. Wrap it in a dict to keep it: `{"posts": posts}`.
:::

## Queries

`db.one("SQL", ...)` and `db.all("SQL", ...)`, where the SQL is a literal string and each argument is an input, `req.params["name"]` or a string literal. [Postgres](/another/connectors/postgres/) has the details.

## Inputs

`str`, `int` and `bool`, sometimes with `| None`, and one dataclass for the body. [Typed inputs](/another/guides/inputs/) has the rules.

## Routes

`app.get`, `post`, `put`, `patch`, `delete`, `options` and `head`. A path starts with `/`, and a parameter is a whole segment, like `/users/{id}`. Routes are tried in the order they were added, and the first match wins. A `GET` route does not answer `HEAD`.

## What is refused

Everything else. These are the things people reach for first, with what to do today:

| Not supported | Instead |
|---|---|
| `req.query`, `req.body`, `req.headers` | [Typed inputs](/another/guides/inputs/) for the first two. Headers can't be read |
| Middleware | Your proxy, or [ASGI middleware](/another/guides/asgi/#middleware) around the app |
| `async def` | `def`. The engine is never blocked by a query |
| `<`, `>`, `<=`, `>=`, `in` | Compare in SQL |
| `and`, `or` | Nested `if`s |
| Arithmetic, f-strings, function and method calls | Do it in SQL, or in the client |
| Variables, constants from the module | Write the literal in the handler |
| `for`, `while`, `try`, `with`, comprehensions, `a if b else c` | `if` statements, and lists from `db.all` |
| `row["column"]` | Select only the columns you need and return the row |
| A query after an `if`, or one that uses another's result | A join or subquery |
| `float`, `list`, `dict` and `datetime` inputs | `str` and a cast in SQL, such as `($1::text)::date`. Text that does not convert is answered with `500` |
| A bare `return {...}` | `return Response({...})` |
| Lambdas and callable objects as handlers | Plain functions |

Comparisons, arithmetic, lists and nested data are [planned for 0.5](/another/project/roadmap/).

## Reading the error

The server exits before it listens, and says where and why:

```python title="main.py" {7}
from another import Another, Response

app = Another()

@app.get("/posts")
def list_posts(req):
    return Response({"page": req.query["page"]})
```

```text
Cannot compile main:app
/app/main.py:7: req.query cannot be compiled: add a typed argument to the handler, like `page: int = 1`
```

It reports one problem at a time.
