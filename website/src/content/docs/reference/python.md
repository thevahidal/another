---
title: What compiles
description: The exact subset of Python the native engine accepts in a handler, and what it refuses.
---

The [engine](/another/project/how-it-works/) runs every handler, also in tests and on [ASGI servers](/another/guides/asgi/), so these rules always apply.

Only handlers are compiled. The rest of your module runs as normal Python, once, when the app is imported. A handler can use its dataclasses and simple constants, but not its functions or other objects.

## The shape of a handler

A handler is a plain `def` whose arguments are [typed inputs](/another/guides/inputs/) and whose return type says what it answers. Its body is an optional docstring, then `name = value`, `if`, `elif` and `else`, with `return` and `raise`. Check an input's range or length with a [constraint](/another/guides/validation/), not an `if`: the engine does it before the handler runs, and the answer names the field.

```python title="main.py"
from dataclasses import dataclass
from typing import Annotated

from another import Another
from another.errors import Unprocessable
from another.validate import Range

app = Another()

@dataclass
class Item:
    product: str
    quantity: Annotated[int, Range(1, 99)] = 1

@dataclass
class Basket:
    customer: int
    items: list[Item]
    note: str | None = None

@app.post("/customers/{id}/baskets", status=201, headers={"cache-control": "no-store"})
def create_basket(id: int, item: Item, gift: bool = False, note: str | None = None) -> Basket:
    """Start a basket with one item."""
    if gift:
        return Basket(id, [item, Item("wrapping paper")], note)
    elif note is not None:
        raise Unprocessable("Only gifts have a note")
    return Basket(id, [item])
```

```console
$ curl "localhost:8000/customers/7/baskets?gift=true" -H "content-type: application/json" -d '{"product": "tea"}'
{"customer":7,"items":[{"product":"tea","quantity":1},{"product":"wrapping paper","quantity":1}],"note":null}
$ curl "localhost:8000/customers/7/baskets?note=Hi" -H "content-type: application/json" -d '{"product": "tea"}'
{"error":"Only gifts have a note"}
```

Every path must end in `return` or `raise`. Only a handler with `-> None` may just end.

## Output

| Return type | Response body |
|---|---|
| A dataclass | An object, with the fields in order |
| `list[T]` | An array |
| `str`, `int`, `bool`, `float` | That value |
| `Decimal`, `date`, `datetime`, `UUID`, `Literal[...]` | A string, as in the [Postgres types](/another/connectors/postgres/#types) |
| `T \| None` | The value or `null` |
| `None` | None, with status 204 |

`T` and the fields of a dataclass can be any of these types except `None`. A dataclass must be plain, as for [inputs](/another/guides/inputs/#types), and can't contain itself.

Types are checked at startup. Returning a `str | None` as a `str` is an error, unless an `if` has ruled out `None` before.

The route sets the rest:

- **`status=`** is a number from 200 to 399. The default is 200, or 204 for `-> None`.
- **`headers=`** is a dict. The engine sets `connection`, `content-length`, `date` and `transfer-encoding` itself, so you can't. An error from `raise` does not send these headers.

## Values

| Value | Examples |
|---|---|
| Inputs and their fields | `id`, `item`, `item.product` |
| Literals | `"tea"`, `5`, `True`, `None` |
| Constants from the top level of a module | `MAX_PAGE`, if it is a `str`, `int`, `bool` or `float`. It is read once, at startup |
| New objects and lists | `Item("tea")`, `Item(product="tea")`, `[item]` |
| Arithmetic on `int` | `n * 2`, `(page - 1) * size`, `-n`, with `+`, `-`, `*`, `//` and `%` |
| Arithmetic on `float` | `price * 2`, `-price`, with `+`, `-` and `*`. `float(n)` turns an `int` into a `float` |
| Comparisons | `==` and `!=` for any two values of one type. `<`, `>` and the rest also for `int`, `str`, `float`, `date` and `datetime` |
| `min`, `max` | Two or more values of one of those types |
| `len` | A `str` or a list |
| A choice | `size or 20`, `"big" if n > 9 else "small"`, where both sides have the same type or one is `None` |
| A condition | `n > 9` is a `bool` |

They give what Python gives, with one exception: an `int` has 64 bits. A result that doesn't fit is logged and answered with `500`, and so is a division by zero.

An `int` and a `float` only meet when the `int` is a literal, as in `price > 0`: Python compares a large `int` with a `float` exactly, which the engine does not. Write `float(n)` instead. `Decimal`, `date`, `datetime` and `UUID` have no arithmetic, and a `Decimal` has no `<` or `>` yet: compare in SQL. A `date`, `datetime` or `UUID` can't be a condition by itself: write `is None` or a comparison.

## Names

```python title="main.py"
from dataclasses import dataclass
from typing import Annotated

from another import Another
from another.validate import Range

app = Another()

@dataclass
class Page:
    size: int
    offset: int

@app.get("/page")
def page(number: int = 1, size: Annotated[int, Range(1, 100)] | None = None) -> Page:
    limit = size or 20
    return Page(limit, (max(number, 1) - 1) * limit)
```

```console
$ curl "localhost:8000/page?number=3"
{"size":20,"offset":40}
$ curl "localhost:8000/page?size=500"
{"error":"query.size: must be at most 100"}
```

A name gets a value once, as `name = value`. Both branches of an `if` may set the same name, with the same type.

## Conditions

| Condition | Works on |
|---|---|
| `a == b`, `a != b` | Two values of type `str`, `int` or `bool`, both of the same type |
| `<`, `<=`, `>`, `>=`, also as `1 <= n <= 9` | Two `int` or two `str` that can't be `None` |
| `x is None`, `x is not None` | A value that can be `None` |
| `and`, `or`, `not` | Any conditions |
| `x` | `None`, `0`, `""`, `False` and an empty list are false, as in Python |

A value that can be `None` must be checked before you calculate with it or order it: `size is not None and size > 9`.

## Routes

`app.get`, `post`, `put`, `patch`, `delete`, `options` and `head`. A path starts with `/`, and a parameter is a whole segment, like `/users/{id}`. Routes are tried in the order they were added, and the first match wins. A `GET` route does not answer `HEAD`.

## Queries

`name = one(T, t"...")`, `maybe` and `many`, or the same after `return`. `execute(t"...")`, or `execute(t"..." for item in items)` over a list, may also stand alone, outside GET handlers. A `maybe` followed by `if x is None: raise ...`, or a `many` or `execute` followed by `if not x: raise ...`, stays in the same group of queries. Each `{...}` is a `str`, `int` or `bool`, and may use an earlier row, as in `{user.id}`. [Postgres](/another/connectors/postgres/) has the details.

## What is refused

Everything else. These are the things people reach for first, with what to do today:

| Not supported | Instead |
|---|---|
| Reading headers or cookies | Nothing yet |
| Middleware | Your proxy, or [ASGI middleware](/another/guides/asgi/#middleware) around the app |
| `async def` | `def`. The engine is never blocked by a query |
| f-strings, joining strings, `in` | Do it in SQL, or in the client |
| Your own functions, methods such as `name.upper()`, and libraries | Do it in SQL, or in the client |
| `/`, and `//` or `%` with a `float` | `//` on whole numbers, such as cents, or `*` with a `float` |
| Changing a name, as in `n += 1` | A new name |
| `for`, `while`, `try`, `with`, comprehensions | `if` statements, and lists from `many` |
| A dict as output | A dataclass |
| Lists in the path or query, and `dict` inputs | A body with a list or a dataclass |
| Lambdas and callable objects as handlers | Plain functions |

Body fields can be dataclasses, lists and `T | None` of these. See [Typed inputs](/another/guides/inputs/#nested-data).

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
