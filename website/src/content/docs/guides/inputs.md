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

- A path input has no default and can't be `None`.
- A query input without a default is required. It can be `T | None` only if its default is `None`.
- A handler has at most one body input, with any name and no default. Use `body` as a whole, or its fields, like `body.title`.

## Types

The types are `str`, `int` and `bool`. Lists and nested objects in the input are [planned for 0.5](/another/project/roadmap/). Floats and custom validation are not supported.

| Type | In the path or query | In JSON |
|---|---|---|
| `str` | Any text | A string |
| `int` | Digits with an optional `-`, 64-bit | An integer, 64-bit. `"1"`, `1.0` and `true` are refused |
| `bool` | `true` or `false` | `true` or `false` |
| `T \| None` | Left out | Left out if it has a default, or `null` |

If a query parameter is repeated, the last one wins. Unknown JSON fields are ignored.

The body class must be a plain dataclass. `__post_init__`, a custom `__init__` and `default_factory` are refused, because the engine would not run them.

## Errors

Input is checked before any query runs. The first problem is the response:

| Problem | Response |
|---|---|
| Malformed JSON | `400` `{"error":"Invalid JSON body"}` |
| JSON that is not an object | `422` `{"error":"body: expected object"}` |
| A missing value | `422` `{"error":"query.page: required"}` |
| A wrong type, or a number that doesn't fit | `422` `{"error":"path.id: expected int"}` |

JSON syntax is checked first, then the path, the query and the body.

:::caution[Send the content type]
A body without `content-type: application/json` counts as `{}`, so required fields are reported as missing. `curl -d` sends a form content type unless you set the header.
:::
