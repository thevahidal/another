---
title: Typed inputs
description: Read path parameters, query parameters and JSON bodies from a handler's signature.
---

Arguments after the request are read from it and checked against their type hints.

```python title="main.py"
from dataclasses import dataclass

from another import Another, Response

app = Another()

@dataclass
class NewPost:
    title: str
    views: int = 0
    note: str | None = None

@app.post("/users/{id}/posts")
def create_post(req, id: int, body: NewPost, draft: bool = False):
    return Response({"user": id, "title": body.title, "note": body.note, "draft": draft}, status=201)
```

```console
$ curl "localhost:8000/users/7/posts?draft=true" -H "content-type: application/json" -d '{"title": "Hi"}'
{"user": 7, "title": "Hi", "note": null, "draft": true}
$ curl "localhost:8000/users/7/posts" -H "content-type: application/json" -d '{"title": 5}'
{"error": "body.title: expected str"}
```

## Where a value comes from

| Argument | Source |
|---|---|
| Its name is in the path, like `id` in `/users/{id}/posts` | Path |
| Its type is a dataclass | JSON body |
| Anything else | Query string |

- A path input has no default and can't be `None`.
- A query input without a default is required. It can be `T | None` only if its default is `None`.
- A handler has at most one body input, with any name and no default. Use its fields, like `body.title`. You can't use `body` itself.

## Types

The types are `str`, `int` and `bool`. Lists and nested objects are [planned for 0.5](/another/project/roadmap/). Floats and custom validation are not supported.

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
| Malformed JSON | `400` `{"error": "Invalid JSON body"}` |
| JSON that is not an object | `422` `{"error": "body: expected object"}` |
| A missing value | `422` `{"error": "query.page: required"}` |
| A wrong type, or a number that doesn't fit | `422` `{"error": "path.id: expected int"}` |

JSON syntax is checked first, then the path, the query and the body.

:::caution[Send the content type]
A body without `content-type: application/json` counts as `{}`, so required fields are reported as missing. `curl -d` sends a form content type unless you set the header.
:::

## Path parameters as text

`req.params["name"]` is a path parameter without a check. It is always text:

```python title="main.py"
from another import Another, Response

app = Another()

@app.get("/tags/{name}")
def get_tag(req):
    return Response({"tag": req.params["name"]})
```

```console
$ curl localhost:8000/tags/42
{"tag": "42"}
```
