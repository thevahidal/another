from dataclasses import dataclass

from another import Another, abort, many, maybe, one

app = Another()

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
    return maybe(Named, t"select id, name from users where id = {id}") or abort(404, "No such user")


@app.get("/count")
def count(active: bool | None = None) -> int:
    return one(int, t"select count(*) from users where {active} is null or active = {active}")


@app.get("/first/{id}")
def first(id: int) -> str:
    if id < 0:
        abort(422, "id must not be negative")
    name = one(str, t"select coalesce(name, '-- {{id}}') from users where id = {id}")
    return name if len(name) > 0 else "empty"


@app.get("/any")
def any_user() -> int | None:
    return maybe(int, t"select id from users")
