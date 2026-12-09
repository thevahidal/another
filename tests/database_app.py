import os
from dataclasses import dataclass

from another import Another
from another.databases.postgres import Postgres
from another.db import many, maybe, one
from another.errors import HTTPError, NotFound

app = Another(database=Postgres(os.environ.get("DATABASE_URL", "postgresql://localhost/unset")))

OTHERS = 2


@dataclass
class User:
    id: int
    name: str | None
    active: bool | None


@dataclass
class Named:
    id: int
    name: str


@dataclass
class Page:
    user: User
    others: list[int]


@app.get("/users/{id}")
def get_user(id: int) -> Page:
    user = one(User, t"select id, name, active from users where id = {id}")
    others = many(int, t"select id from users where id <> {id} order by id limit {OTHERS}")
    return Page(user, others)


@app.get("/maybe/{id}")
def maybe_user(id: int) -> User | None:
    return maybe(User, t"select id, name, active from users where id = {id}")


@app.get("/named/{id}")
def named(id: int) -> Named:
    user = maybe(Named, t"select id, name from users where id = {id}")
    if user is None:
        raise NotFound("No such user")
    return user


@app.get("/count")
def count(active: bool | None = None) -> int:
    return one(int, t"select count(*) from users where {active} is null or active = {active}")


@app.get("/first/{id}")
def first(id: int) -> str:
    if id < 0:
        raise HTTPError(422, "id must not be negative")
    name = one(str, t"select coalesce(name, '-- {{id}}') from users where id = {id}")
    return name if len(name) > 0 else "empty"


@app.get("/after/{id}")
def after(id: int) -> list[int]:
    user = one(User, t"select id, name, active from users where id = {id}")
    if user.active is None:
        first = one(int, t"select min(id) from users where id <> {user.id}")
        return [first]
    return many(int, t"select id from users where id > {user.id} and active = {not user.active} order by id")


@app.get("/missing-first/{id}")
def missing_first(id: int) -> int:
    found = one(int, t"select id from users where id = {id}")
    broken = one(int, t"select id / 0 from users limit 1")
    return found + broken


@app.get("/failure-first/{id}")
def failure_first(id: int) -> int:
    broken = one(int, t"select id / 0 from users limit 1")
    found = one(int, t"select id from users where id = {id}")
    return found + broken


@app.get("/any")
def any_user() -> int | None:
    return maybe(int, t"select id from users")


@app.get("/branch/{id}")
def branch(id: int) -> int:
    if id > 0:
        found = one(int, t"select 1")
    else:
        missing = one(int, t"select 5 where false")
    return id


@app.get("/either/{id}")
def either(id: int) -> int:
    if id > 50:
        return one(int, t"select id from users where id = {id}")
    else:
        return one(int, t"select -id from users where id = {id}")
