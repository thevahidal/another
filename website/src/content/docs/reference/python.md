---
title: What compiles
description: The exact subset of Python the native engine accepts in a handler, and what it refuses.
---

The [engine](/another/project/how-it-works/) runs every handler, also in tests and on [ASGI servers](/another/guides/asgi/), so these rules always apply.

Only handlers are compiled. The rest of your module runs as normal Python, once, when the app is imported. A handler can use dataclasses from it, but no other values, not even constants.

## The shape of a handler

A handler is a plain `def` whose arguments are [typed inputs](/another/guides/inputs/) and whose return type says what it answers. Its body is an optional docstring, then `if`, `elif` and `else` with `return` and `abort`.

```python title="main.py"
from dataclasses import dataclass

from another import Another, abort

app = Another()

@dataclass
class Item:
    product: str
    quantity: int = 1

@dataclass
class Basket:
    customer: int
    items: list[Item]
    note: str | None = None

@app.post("/customers/{id}/baskets", status=201, headers={"cache-control": "no-store"})
def create_basket(id: int, item: Item, gift: bool = False, note: str | None = None) -> Basket:
    """Start a basket with one item."""
    if item.quantity == 0:
        abort(422, "Take at least one")
    if gift:
        return Basket(id, [item, Item("wrapping paper")], note)
    elif note is not None:
        abort(422, "Only gifts have a note")
    return Basket(id, [item])
```

```console
$ curl "localhost:8000/customers/7/baskets?gift=true" -H "content-type: application/json" -d '{"product": "tea"}'
{"customer":7,"items":[{"product":"tea","quantity":1},{"product":"wrapping paper","quantity":1}],"note":null}
$ curl "localhost:8000/customers/7/baskets?note=Hi" -H "content-type: application/json" -d '{"product": "tea"}'
{"error":"Only gifts have a note"}
```

Every path must end in `return` or `abort`. Only a handler with `-> None` may just end.

## Output

| Return type | Response body |
|---|---|
| A dataclass | An object, with the fields in order |
| `list[T]` | An array |
| `str`, `int`, `bool` | That value |
| `T \| None` | The value or `null` |
| `None` | None, with status 204 |

`T` and the fields of a dataclass can be any of these types except `None`. A dataclass must be plain, as for [inputs](/another/guides/inputs/#types), and can't contain itself.

Types are checked at startup. Returning a `str | None` as a `str` is an error, unless an `if` has ruled out `None` before.

The route sets the rest:

- **`status=`** is a number from 200 to 399. The default is 200, or 204 for `-> None`.
- **`headers=`** is a dict. The engine sets `connection`, `content-length`, `date` and `transfer-encoding` itself, so you can't. `abort` does not send these headers.

## Values

A value is an input such as `id`, a body such as `item` or its field `item.product`, a literal, a comparison, a list, or a new object. Create an object as `Item("tea")` or `Item(product="tea")`, with a dataclass from the top level of a module.

## Conditions

| Condition | Works on |
|---|---|
| `a == b`, `a != b` | Two values of type `str`, `int` or `bool`, both of the same type |
| `flag`, `not flag` | A `bool`. `None` counts as false |
| `x is None`, `x is not None` | A value that can be `None` |

To combine conditions, nest `if`s.

## Routes

`app.get`, `post`, `put`, `patch`, `delete`, `options` and `head`. A path starts with `/`, and a parameter is a whole segment, like `/users/{id}`. Routes are tried in the order they were added, and the first match wins. A `GET` route does not answer `HEAD`.

## Handlers with queries

:::caution[This will change]
Queries still need the handlers of 0.4. Typed queries replace them later in 0.5.
:::

Such a handler takes the request as its first argument, `req`, and has no return type. All queries come first, and it answers with `Response` or `HTTPException`:

```python title="main.py"
from another import Another, HTTPException, Response, db

app = Another()

@app.get("/authors/{id}")
def get_author(req, id: int):
    author = db.one("SELECT id, name FROM authors WHERE id = $1", id)
    posts = db.all("SELECT id, title FROM posts WHERE author_id = $1 ORDER BY id", id)
    if author is None:
        raise HTTPException(404, "Author not found")
    return Response({"author": author, "posts": posts}, status=200, headers={"cache-control": "no-store"})
```

- The data of a `Response` is made of JSON literals, inputs, `req.params["name"]` and whole query results.
- `status`, `headers` and the arguments of `HTTPException` are literals. `status` can also be a name such as `Status.HTTP_201_CREATED`.

[Postgres](/another/connectors/postgres/) explains `db`.

## What is refused

Everything else. These are the things people reach for first, with what to do today:

| Not supported | Instead |
|---|---|
| Reading headers or cookies | Nothing yet |
| Middleware | Your proxy, or [ASGI middleware](/another/guides/asgi/#middleware) around the app |
| `async def` | `def`. The engine is never blocked by a query |
| `<`, `>`, `<=`, `>=`, `in` | Compare in SQL |
| `and`, `or` | Nested `if`s |
| Arithmetic, f-strings, function and method calls | Do it in SQL, or in the client |
| Variables, constants from the module | Write the literal in the handler |
| `for`, `while`, `try`, `with`, comprehensions, `a if b else c` | `if` statements, and lists from `db.all` |
| A dict as output | A dataclass |
| `float`, `list`, `dict` and `datetime` inputs | `str` and a cast in SQL, such as `($1::text)::date`. Text that does not convert is answered with `500` |
| A query after an `if`, or one that uses another's result | A join or subquery |
| `row["column"]` | Select only the columns you need and return the row |
| Lambdas and callable objects as handlers | Plain functions |

Comparisons, arithmetic, constants, and lists and nested data as input are [planned for 0.5](/another/project/roadmap/).

## Reading the error

The server exits before it listens, and says where and why:

```python title="main.py" {7}
from another import Another

app = Another()

@app.get("/pages/{page}")
def next_page(page: int) -> str:
    return page
```

```text
Cannot compile main:app
/app/main.py:7: expected str, got int
```

It reports one problem at a time.
