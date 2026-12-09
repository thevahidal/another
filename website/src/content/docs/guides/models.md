---
title: Models
description: Read and write Postgres tables from classes, with raw SQL when you need it.
---

A `Model` is a dataclass for one table. Its fields are the columns. The compiler turns calls on it into SQL, so no handler runs Python and the queries are checked at startup like any other.

```python title="main.py"
from another import Another
from another.db import Model, desc
from another.errors import NotFound

app = Another()

class User(Model):
    id: int
    name: str
    age: int
    bio: str | None

@app.get("/users/{id}")
def get_user(id: int) -> User:
    return User.get(id)

@app.get("/users")
def list_users(min_age: int | None = None, name: str | None = None, limit: int = 20) -> list[User]:
    return User.filter(User.age >= min_age, User.name == name).order_by(desc(User.age), User.id).limit(limit).all()

@app.post("/users", status=201)
def add_user(name: str, age: int) -> User:
    return User.create(name=name, age=age)

@app.put("/users/{id}/age")
def set_age(id: int, age: int) -> None:
    changed = User.filter(User.id == id).update(age=age)
    if not changed:
        raise NotFound("No such user")

@app.delete("/users/{id}")
def remove(id: int) -> None:
    User.filter(User.id == id).delete()
```

The table is the class name in snake case with an `s`: `OrderLine` is `order_lines`. For another name or key write `class Person(Model, table="people", key="code")`. The key is `id` by default.

`get`, `create`, `filter`, `order_by`, `limit`, `all`, `first` and `count` are methods of `Model`, so a field cannot have these names. If a table has such a column, give the attribute another name and say which column it is:

```python
from typing import Annotated
from another.db import Column

class Page(Model):
    id: int
    total: Annotated[int, Column("count")]   # the column "count"
```

Reading gives `total`, and `Page.total` in a condition means the column `count`. A model that uses a reserved name stops at its definition and shows this fix.

| Call | Gives | SQL |
|---|---|---|
| `User.get(key)` | `User`, or a 404 `User not found` | `select ... where "id" = $1` |
| `User.first(...)`, `.first()` | `User \| None` | `... limit 1` |
| `User.all()`, `.all()` | `list[User]` | |
| `User.count(...)`, `.count()` | `int` | `select count(*)` |
| `User.create(name=...)`, `User.create(body)` | the new `User` | `insert ... returning` |
| `.update(name=...)` | the number of changed rows | `update ... set` |
| `.delete()` | the number of deleted rows | `delete from` |

Before the last call you may chain `filter(...)`, `order_by(...)`, `limit(n)` and `offset(n)`, in this order or another. Conditions given to several `filter` calls, or to one, all must hold.

## Conditions

A condition compares a column with a value, or a column alone if it is a `bool`: `User.age >= 18`, `User.bio is None`, `User.active`. Join them with `and`, `or` and `not`, and put the column on either side. A value is an input, a name assigned before, a constant or a field, such as `user.id`, and is always sent beside the SQL, never as text in it.

- **An optional input that is `None` leaves its condition out**, in `all`, `first` and `count`, when the condition is in `filter` directly or joined by `and`. Under `or` or `not` it is an error, because leaving it out would change what the rest means. So `User.filter(User.age >= min_age)` with `min_age: int | None = None` is every user when there is no `min_age`.
- An optional value that is not an input, or any optional value in `update` and `delete`, is an error: a missing value must not widen a write.
- `first` is one row, so it takes no `limit`. A `float` column compares with an `int`.
- `update` and `delete` need a `filter`, or the server refuses to start.
- `in` is not supported yet. The engine cannot send a list as a value.

## Raw SQL

A model is also a row type, so [raw queries](/another/connectors/postgres/) read into it: `many(User, t"select ... join ...")`, with `many`, `one`, `maybe` and `execute` from `another.db`. Use them for joins, aggregates and anything else a model cannot say. A model and raw SQL can be mixed in one handler, and queries that do not need each other still run together.

## Not yet

Relations between models (`post.author`), `create_many`, `in`, joins and migrations are not part of this version. Write a join as raw SQL, with a dataclass for the row.
