---
title: Validation
description: Constrain inputs with Annotated, checked by the engine before the handler runs.
---

The types of a handler's inputs are already checked. To say more, put a constraint in `Annotated`. They come from `another.validate`:

```python title="main.py"
from dataclasses import dataclass
from typing import Annotated

from another import Another
from another.http import Query
from another.validate import Email, Length, Pattern, Range

app = Another()

@dataclass
class Address:
    city: Annotated[str, Length(1, 60)]
    country: Annotated[str, Pattern(r"^[A-Z]{2}$")]

@dataclass
class NewUser:
    name: Annotated[str, Length(1, 80)]
    email: Annotated[str, Email]
    age: Annotated[int, Range(13, 120)] = 18
    nick: Annotated[str, Length(2)] | None = None
    tags: Annotated[list[str], Length(max=10)] | None = None
    home: Address | None = None

@app.post("/users", status=201)
def sign_up(user: NewUser, limit: Query[Annotated[int, Range(1, 100)]] = 20) -> str:
    return user.name
```

```console
$ curl localhost:8000/users -H "content-type: application/json" -d '{"name": "", "email": "ada@example.com"}'
{"error":"body.name: length must be 1 to 80"}
$ curl localhost:8000/users -H "content-type: application/json" -d '{"name": "Ada", "email": "x", "home": {"city": "Oslo", "country": "Norway"}}'
{"error":"body.email: not a valid email"}
```

## Say it once, on the model

With a [Model](/another/guides/models/), the table and the request share their constraints, so you write them once. `Create[User]` is a body with the fields of `User`, their constraints included, and without an `int` key that the database makes:

```python
from another.db import Create, Model

class User(Model):
    id: int
    name: Annotated[str, Length(1, 80)]
    email: Annotated[str, Email]
    age: Annotated[int, Range(13, 120)] = 18

@app.post("/users", status=201)
def sign_up(user: Create[User]) -> User:
    return User.create(user)
```

To change a field for one request, subclass it. The other fields keep what the model says:

```python
@dataclass
class SignUp(Create[User]):
    age: Annotated[int, Range(18, 120)] = 18
```

| Constraint | Applies to | Means |
|---|---|---|
| `Length(min, max)` | `str`, `list[...]` | The number of characters, or of items. `Length(max=10)` has no minimum |
| `Range(min, max)` | `int`, `float` | A value from `min` to `max`, both included. Either can be left out |
| `Pattern(regex)` | `str` | A match anywhere in the text. Use `^` and `$` for all of it |
| `Email` | `str` | One `@`, a local part and a domain with a dot. This is a sanity check, not the full RFC |

- A constraint works on a body field, at any depth, and on a path, query, header or cookie input. A `None` is not checked, so write `| None` after `Annotated[...]`.
- The type is checked first: `"age": "old"` is `expected int`, not a range error.
- A wrong constraint, like `Length` on an `int`, or a default that breaks its own constraint, stops the server at startup with the file and line.
- `Pattern` is a regular expression of Rust's `regex` crate, which has no look-around or back-references, and never takes more than linear time. It is checked when the route is registered, by the engine, so what the engine refuses is refused with the file and line.
- Constraints go on a field or an input, not inside `list[...]`.
- The error is the first problem found, as `{"error":"..."}`, with the place in front.
