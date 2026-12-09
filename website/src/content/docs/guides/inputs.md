---
title: Typed inputs
description: Read path parameters, query parameters and JSON bodies from a handler's signature.
---

A handler's arguments are read from the request and checked against their type hints.

```python title="main.py"
from dataclasses import dataclass

from another import Another

app = Another()

@dataclass
class NewPost:
    title: str
    views: int = 0
    note: str | None = None

@dataclass
class Created:
    user: int
    post: NewPost
    draft: bool

@app.post("/users/{id}/posts", status=201)
def create_post(id: int, body: NewPost, draft: bool = False) -> Created:
    return Created(id, body, draft)
```

```console
$ curl "localhost:8000/users/7/posts?draft=true" -H "content-type: application/json" -d '{"title": "Hi"}'
{"user":7,"post":{"title":"Hi","views":0,"note":null},"draft":true}
$ curl "localhost:8000/users/7/posts" -H "content-type: application/json" -d '{"title": 5}'
{"error":"body.title: expected str"}
```

## Where a value comes from

| Argument | Source |
|---|---|
| Its name is in the path, like `id` in `/users/{id}/posts` | Path |
| Its type is a dataclass | JSON body |
| Anything else | Query string |

To say where a value comes from, wrap its type. `Query[int]`, `Body[Order]`, `Header[str]`, `Cookie[str]` and `Bearer` come from `another.http`:

```python
from another.http import Bearer, Cookie, Header, Query

@app.get("/me")
def me(token: Bearer, user_agent: Header[str], theme: Cookie[str] = "light", page: Query[int] = 1) -> str: ...
```

- A header is found by the argument's name, with `_` turned into `-` and no regard for case: `user_agent` reads `User-Agent`. For another name write `Header[Annotated[str, Name("X-Api-Key")]]`, with `Name` from `another.http`.
- A cookie is found by the argument's name, as it is.
- `Bearer` reads `Authorization: Bearer <token>` and gives the token. A missing or malformed header is a `401` with `{"error":"Bearer token required"}`, and the handler never runs.
- A header or cookie is one value, like a query input: `str`, `int`, `bool`, ..., or `T | None` with the default `None`. The first header with a name wins. The error names it: `{"error":"header.user-agent: required"}`.
- A path input has no default and can't be `None`.
- A query input without a default is required. It can be `T | None` only if its default is `None`.
- A handler has at most one body input, with any name and no default. Use `body` as a whole, or its fields, like `body.title`.

## Types

The types are `str`, `int`, `bool`, `float`, `Decimal`, `date`, `datetime`, `UUID` and `Literal` of strings. [Constraints](/another/guides/validation/) like `Length` and `Range` go in `Annotated`.

| Type | In the path or query | In JSON |
|---|---|---|
| `str` | Any text | A string |
| `int` | Digits with an optional `-`, 64-bit | An integer, 64-bit. `"1"`, `1.0` and `true` are refused |
| `bool` | `true` or `false` | `true` or `false` |
| `float` | A JSON number, like `1.5` or `-2e3` | A finite number. `1` becomes `1.0` |
| `Decimal` | Digits with an optional `-` and `.`, like `9.90` | The same, as a string |
| `date` | `2026-03-15` | The same, as a string |
| `datetime` | `2026-03-15T10:00:00Z`, or with an offset like `+02:00` | The same, as a string. It must have `Z` or an offset |
| `UUID` | `123e4567-e89b-12d3-a456-426614174000`, in any case | The same, as a string |
| `Literal["a", "b"]` | One of its values | One of its values, as a string |
| `T \| None` | Left out | Left out if it has a default, or `null` |

If a query parameter is repeated, the last one wins. Unknown JSON fields are ignored.

## Nested data

Fields of the body can also be dataclasses, lists, and `None` of these, nested up to 32 levels:

```python
@dataclass
class Line:
    product: int
    quantity: int = 1

@dataclass
class NewOrder:
    customer: str
    lines: list[Line]

@app.post("/orders", status=201)
def create_order(order: NewOrder) -> int:
    return len(order.lines)
```

```console
$ curl localhost:8000/orders -H "content-type: application/json" -d '{"customer": "Ada", "lines": [{"product": 1}, {"product": "x"}]}'
{"error":"body.lines[1].product: expected int"}
```

Each list and each dataclass inside the body is a level; `| None` is not. A deeper type, or a dataclass that contains itself, is refused at startup. A list has at most 10,000 items, and the whole body at most 1 MiB, whichever comes first. Lists in the path or query are not supported. To save each item, see [`execute` over a list](/another/connectors/postgres/#writes).

The body class must be a plain dataclass. `__post_init__`, a custom `__init__` and `default_factory` are refused, because the engine would not run them.

## Errors

Input is checked before any query runs. The first problem is the response:

| Problem | Response |
|---|---|
| Malformed JSON | `400` `{"error":"Invalid JSON body"}` |
| JSON that is not an object | `422` `{"error":"body: expected object"}` |
| A nested value of the wrong kind | `422` `{"error":"body.lines: expected list"}` |
| A list with more than 10,000 items | `422` `{"error":"body.lines: at most 10000 items"}` |
| A missing value | `422` `{"error":"query.page: required"}` |
| A wrong type, or a number that doesn't fit | `422` `{"error":"path.id: expected int"}` |

JSON syntax is checked first, then the path, the query and the body.

:::caution[Send the content type]
A body without `content-type: application/json` counts as `{}`, so required fields are reported as missing. `curl -d` sends a form content type unless you set the header.
:::
