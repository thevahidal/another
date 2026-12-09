import dataclasses
import json
from dataclasses import dataclass
from typing import Annotated

import pytest

from another import Another, CompileError
from another.compiler import compile_app
from another.db import Column, Create, Model, desc, execute, one
from another.errors import Conflict, NotFound
from another.validate import Length
from another.testclient import TestClient

# Importing these skips this file too when Postgres is missing.
from test_engine_database import database

SCHEMA = """
CREATE TABLE people (id int GENERATED ALWAYS AS IDENTITY PRIMARY KEY, name text NOT NULL UNIQUE, age int NOT NULL, bio text, active bool NOT NULL DEFAULT true);
INSERT INTO people (name, age, bio) VALUES ('Ada', 36, 'Engines'), ('Linus', 28, NULL), ('Grace', 45, 'Compilers'), ('Alan', 41, NULL);
UPDATE people SET active = false WHERE name = 'Alan';
CREATE TABLE order_lines (code text PRIMARY KEY, qty int NOT NULL);
INSERT INTO order_lines VALUES ('A1', 5), ('B2', 9);
"""


class Person(Model, table="people"):
    id: int
    name: Annotated[str, Length(2, 20)]
    age: int
    bio: str | None
    active: bool


class Item(Model):
    id: int
    price: float


class Line(Model, table="order_lines", key="code"):
    code: str
    quantity: Annotated[int, Column("qty")]


class OrderLine(Model, key="code"):
    code: str
    qty: int


@dataclass
class NewPerson:
    name: str
    age: int


@dataclass
class Names:
    names: list[str]


app = Another()


@app.post("/members")
def add_member(person: Create[Person]) -> Person:
    return Person.create(person)


@app.get("/stock/{code}")
def stock_line(code: str) -> Line:
    return Line.get(code)


@app.get("/stock")
def stock_lines(min: int) -> list[Line]:
    return Line.filter(Line.quantity >= min).order_by(Line.quantity).all()


@app.post("/stock")
def add_line(code: str, quantity: int) -> Line:
    return Line.create(code=code, quantity=quantity)


@app.get("/people/{id}")
def get_person(id: int) -> Person:
    return Person.get(id)


@app.get("/people")
def list_people(
    min_age: int | None = None, name: str | None = None, active: bool | None = None, limit: int = 10, offset: int = 0,
) -> list[Person]:
    return Person.filter(Person.age >= min_age, Person.name == name, Person.active == active).order_by(
        desc(Person.age), Person.id,
    ).limit(limit).offset(offset).all()


@app.get("/ages")
def ages(low: int, high: int) -> list[Person]:
    return Person.filter(Person.age >= low and Person.age < high or Person.bio is None).all()


@app.get("/count")
def count(min_age: int = 0) -> int:
    return Person.filter(min_age <= Person.age).count()


@app.get("/first/{id}")
def first(id: int) -> Person:
    person = Person.filter(Person.id > id).order_by(Person.id).first()
    if person is None:
        raise NotFound("Nobody after that")
    return person


@app.get("/active")
def active() -> int:
    return Person.count(Person.active)


@app.post("/people", status=201)
def create(body: NewPerson) -> Person:
    return Person.create(name=body.name, age=body.age)


@app.put("/people/{id}/age")
def birthday(id: int, age: int) -> int:
    changed = Person.filter(Person.id == id).update(age=age)
    if not changed:
        raise NotFound("No such person")
    return changed


@app.delete("/people/{id}")
def remove(id: int) -> None:
    removed = Person.filter(Person.id == id).delete()
    if not removed:
        raise NotFound()


@app.get("/lines/{code}")
def line(code: str) -> OrderLine:
    return OrderLine.get(code)


@app.post("/signup", status=201)
def signup(body: NewPerson) -> Person:
    taken = Person.first(Person.name == body.name)
    if taken is not None:
        raise Conflict("Name is taken")
    return Person.create(name=body.name, age=body.age)


@pytest.fixture(scope="module")
def client(database):
    database.sql(SCHEMA)
    with TestClient(app, database=database.url) as client:
        yield client


def names(response):
    return [person["name"] for person in response.json()]


def test_get(client):
    assert client.get("/people/1").json() == {"id": 1, "name": "Ada", "age": 36, "bio": "Engines", "active": True}
    response = client.get("/people/99")
    assert (response.status_code, response.json()) == (404, {"error": "Person not found"})


def test_get_by_another_key(client):
    response = client.get("/lines/zzz")
    assert (response.status_code, response.json()) == (404, {"error": "OrderLine not found"})


@pytest.mark.parametrize("query, expected", [
    ({}, ["Grace", "Alan", "Ada", "Linus"]),
    ({"min_age": 40}, ["Grace", "Alan"]),
    ({"min_age": 40, "active": "true"}, ["Grace"]),
    ({"name": "Linus"}, ["Linus"]),
    ({"limit": 2, "offset": 1}, ["Alan", "Ada"]),
    ({"active": "false", "min_age": 50}, []),
])
def test_filters_skip_missing_inputs(client, query, expected):
    assert names(client.get("/people", query=query)) == expected


def test_and_or(client):
    assert sorted(names(client.get("/ages", query={"low": 30, "high": 40}))) == ["Ada", "Alan", "Linus"]


def test_count_first_and_boolean_column(client):
    assert client.get("/count", query={"min_age": 40}).body == b"2"
    assert client.get("/first/1").json()["name"] == "Linus"
    response = client.get("/first/50")
    assert (response.status_code, response.json()) == (404, {"error": "Nobody after that"})
    assert client.get("/active").body == b"3"


def test_writes(client):
    created = client.post("/people", json_body={"name": "Edsger", "age": 72})
    assert created.status_code == 201
    person = created.json()
    assert (person["name"], person["age"], person["bio"], person["active"]) == ("Edsger", 72, None, True)

    assert client.put(f"/people/{person['id']}/age", query={"age": 73}).body == b"1"
    assert client.get(f"/people/{person['id']}").json()["age"] == 73
    assert client.put("/people/999/age", query={"age": 1}).status_code == 404

    assert client.delete(f"/people/{person['id']}").status_code == 204
    assert client.delete(f"/people/{person['id']}").status_code == 404


def test_constraint_violations_keep_their_answers(client):
    assert client.post("/people", json_body={"name": "Ada", "age": 1}).status_code == 409
    response = client.post("/signup", json_body={"name": "Ada", "age": 1})
    assert (response.status_code, response.json()) == (409, {"error": "Name is taken"})


def sql_of(handler, method="get"):
    local = Another()
    getattr(local, method)("/{id}")(handler)
    [route] = json.loads(compile_app(local))["routes"]
    return [fetch["sql"] for statement in route["code"] if "fetch" in statement for fetch in statement["fetch"]]


def test_generated_sql():
    def get(id: int) -> Person:
        return Person.get(id)

    def listing(age: int, name: str | None = None) -> list[Person]:
        return Person.filter(Person.age > age, Person.name == name).order_by(desc(Person.name)).limit(5).all()

    def mirrored(id: int) -> list[Person]:
        return Person.filter(3 < Person.age, Person.bio is not None).all()

    cols = '"id", "name", "age", "bio", "active"'
    assert sql_of(get) == [f'select {cols} from "people" where "id" = $1']
    assert sql_of(listing) == [
        f'select {cols} from "people" where "age" > $1 and ($2 is null or "name" = $3) order by "name" desc limit $4'
    ]
    assert sql_of(mirrored) == [f'select {cols} from "people" where "age" > $1 and "bio" is not null']


def test_optional_inputs_are_skipped_under_and_only():
    def handler(id: int, a: int | None = None, b: str | None = None) -> list[Person]:
        return Person.filter((Person.age >= a and Person.name == b) or Person.bio is None).all()

    local = Another()
    local.get("/{id}")(handler)
    with pytest.raises(CompileError, match="can be None here"):
        compile_app(local)

    def anded(id: int, a: int | None = None, b: str | None = None) -> list[Person]:
        return Person.filter(Person.age >= a and Person.name == b).all()

    assert sql_of(anded)[0].endswith('where (($1 is null or "age" >= $2) and ($3 is null or "name" = $4))')


def test_a_float_column_compares_with_an_int():
    def cheap(id: int) -> list[Item]:
        return Item.filter(Item.price >= 10).all()

    assert sql_of(cheap)[0].endswith('where "price" >= $1')


def test_a_column_with_another_attribute_name(client):
    assert client.get("/stock/A1").json() == {"code": "A1", "quantity": 5}
    assert client.get("/stock", query={"min": 6}).json() == [{"code": "B2", "quantity": 9}]
    assert client.post("/stock", query={"code": "C3", "quantity": 2}).json() == {"code": "C3", "quantity": 2}
    assert client.get("/stock/C3").json() == {"code": "C3", "quantity": 2}


def test_create_from_a_body_that_comes_from_the_model(client):
    body = {"name": "Barbara", "age": 30, "bio": None, "active": True}
    created = client.post("/members", json_body=body).json()
    assert {key: created[key] for key in body} == body and isinstance(created["id"], int)
    assert client.post("/members", json_body=body | {"name": "B"}).json() == {"error": "body.name: length must be 2 to 20"}
    assert client.post("/members", json_body=body | {"id": 7, "name": "Carl"}).json()["id"] != 7


def test_a_derived_body_keeps_checks_and_can_be_changed():
    shape = Create[Person]
    assert [field.name for field in dataclasses.fields(shape)] == ["name", "age", "bio", "active"]
    assert Create[Person] is shape
    with pytest.raises(TypeError, match="takes a Model"):
        Create[int]


def test_a_column_named_like_a_method_is_refused():
    with pytest.raises(TypeError, match="Column"):

        class Counter(Model):
            id: int
            count: int


def test_queries_group_like_raw_ones():
    def both(id: int) -> list[Person]:
        first = Person.get(id)
        return Person.filter(Person.age >= 0).all()

    local = Another()
    local.get("/{id}")(both)
    [route] = json.loads(compile_app(local))["routes"]
    assert [len(statement["fetch"]) for statement in route["code"] if "fetch" in statement] == [2]


def rejected():
    def no_end(id: int) -> int:
        people = Person.filter(Person.age > 3)
        return 1

    def unknown_column(id: int) -> Person:
        return Person.filter(Person.height > 3).first()

    def wrong_type(id: int) -> list[Person]:
        return Person.filter(Person.age == "old").all()

    def other_table(id: int) -> list[Person]:
        return Person.filter(OrderLine.qty > 1).all()

    def update_everything(id: int) -> None:
        Person.filter().update(age=1)

    def delete_without_filter(id: int) -> None:
        Person.delete()

    def optional_in_write(id: int, age: int | None = None) -> None:
        Person.filter(Person.age == age).delete()

    def optional_local(id: int) -> list[Person]:
        person = Person.first(Person.id == id)
        if person is None:
            return []
        return Person.filter(Person.bio == person.bio).all()

    def skipped_under_or(id: int, name: str | None = None, min_age: int | None = None) -> list[Person]:
        return Person.filter(Person.age >= min_age or Person.name == name).all()

    def skipped_under_not(id: int, min_age: int | None = None) -> list[Person]:
        return Person.filter(not (Person.age >= min_age)).all()

    def first_with_limit(id: int) -> Person | None:
        return Person.order_by(Person.id).limit(3).first()

    def get_with_filter(id: int) -> Person:
        return Person.filter(Person.id == id).get(id)

    def two_comparisons(id: int) -> list[Person]:
        return Person.filter(1 < Person.age < 5).all()

    def none_comparison(id: int) -> list[Person]:
        return Person.filter(Person.bio == None).all()  # noqa: E711

    def count_with_order(id: int) -> int:
        return Person.order_by(Person.id).count()

    def membership(body: Names) -> list[Person]:
        return Person.filter(Person.name in body.names).all()

    def in_a_value(id: int) -> int:
        return len(Person.all())

    def unknown_key(id: int) -> OrderLine:
        return OrderLine.get(id)

    def unknown_update_column(id: int) -> None:
        Person.filter(Person.id == id).update(height=1)

    def limit_str(id: int) -> list[Person]:
        return Person.limit("x").all()

    def order_by_value(id: int) -> list[Person]:
        return Person.order_by(id).all()

    return [
        (no_end, "must end with"),
        (unknown_column, "Person has no column 'height'"),
        (wrong_type, "column 'age' is int, but this is str"),
        (other_table, "this query is on Person"),
        (update_everything, "without a `filter`"),
        (delete_without_filter, "without a `filter`"),
        (optional_in_write, "can be None here"),
        (optional_local, "can be None here"),
        (skipped_under_or, "can be None here"),
        (skipped_under_not, "can be None here"),
        (first_with_limit, "`first` is one row already"),
        (get_with_filter, "starts a query on its own"),
        (two_comparisons, "compare once"),
        (none_comparison, "is None"),
        (count_with_order, "does not take"),
        (membership, "`in` is not supported yet"),
        (in_a_value, "must stand alone"),
        (unknown_update_column, "Person has no column 'height'"),
        (limit_str, "takes an int"),
        (order_by_value, "takes columns"),
    ]


@pytest.mark.parametrize("handler, reason", rejected())
def test_rejected(handler, reason):
    local = Another()
    method = "put" if handler.__name__ in ("update_everything", "delete_without_filter", "optional_in_write", "unknown_update_column") else "get"
    getattr(local, method)("/{id}")(handler)
    with pytest.raises(CompileError, match=reason):
        compile_app(local)


def test_writes_are_refused_in_get():
    def handler(id: int) -> int:
        return Person.filter(Person.id == id).update(age=1)

    local = Another()
    local.get("/{id}")(handler)
    with pytest.raises(CompileError, match="only reads"):
        compile_app(local)


def test_a_model_is_a_dataclass_with_a_table():
    assert (Person.__table__, OrderLine.__table__, OrderLine.__key__) == ("people", "order_lines", "code")
    assert Person(1, "a", 2, None, True).name == "a"
