import json
from dataclasses import dataclass
from typing import Annotated

import pytest

from another import Another, CompileError
from another.compiler import compile_app
from another.http import Header, Query
from another.testclient import TestClient
from another.validate import Email, Length, Pattern, Range

app = Another()


@dataclass
class Address:
    city: Annotated[str, Length(1, 5)]
    country: Annotated[str, Pattern(r"^[A-Z]{2}$")]


@dataclass
class NewUser:
    name: Annotated[str, Length(1, 8)]
    email: Annotated[str, Email]
    age: Annotated[int, Range(13, 120)] = 18
    score: Annotated[float, Range(max=1.5)] = 0.5
    nick: Annotated[str, Length(2)] | None = None
    tags: Annotated[list[str], Length(max=2)] | None = None
    home: Address | None = None
    stops: list[Address] | None = None


@dataclass
class Page:
    limit: int
    q: str | None


@app.post("/users")
def create(user: NewUser) -> str:
    return user.name


@app.get("/page")
def page(limit: Query[Annotated[int, Range(1, 100)]] = 20, q: Annotated[str, Length(max=3)] | None = None) -> Page:
    return Page(limit, q)


@dataclass
class Named:
    word: Annotated[str, Pattern(r"^\p{L}+$")]


@app.post("/word")
def word(body: Named) -> str:
    return body.word


@dataclass
class Tags:
    tag: str | None
    q: str | None


@app.get("/optional")
def optional(
    x_tag: Header[Annotated[str, Length(3)] | None] = None, q: Query[Annotated[str, Length(2)] | None] = None,
) -> Tags:
    return Tags(x_tag, q)


@app.get("/who")
def who(x_name: Header[Annotated[str, Length(2, 4)]]) -> str:
    return x_name


@pytest.fixture(scope="module")
def client():
    with TestClient(app) as client:
        yield client


GOOD = {"name": "Ada", "email": "ada@example.com"}


def test_valid_body(client):
    assert client.post("/users", json_body=GOOD).body == b'"Ada"'
    full = GOOD | {"age": 13, "score": 1.5, "nick": "ab", "tags": ["a", "b"], "home": {"city": "Oslo", "country": "NO"}}
    assert client.post("/users", json_body=full).status_code == 200


@pytest.mark.parametrize("change, error", [
    ({"name": ""}, "body.name: length must be 1 to 8"),
    ({"name": "x" * 9}, "body.name: length must be 1 to 8"),
    ({"name": "é" * 8}, None),
    ({"email": "nope"}, "body.email: not a valid email"),
    ({"age": 12}, "body.age: must be at least 13"),
    ({"age": 121}, "body.age: must be at most 120"),
    ({"score": 1.6}, "body.score: must be at most 1.5"),
    ({"score": 2}, "body.score: must be at most 1.5"),
    ({"nick": "a"}, "body.nick: length must be at least 2"),
    ({"nick": None}, None),
    ({"tags": ["a", "b", "c"]}, "body.tags: must have at most 2 items"),
    ({"home": {"city": "", "country": "NO"}}, "body.home.city: length must be 1 to 5"),
    ({"home": {"city": "Oslo", "country": "Norway"}}, "body.home.country: must match ^[A-Z]{2}$"),
    ({"stops": [{"city": "Oslo", "country": "NO"}, {"city": "Oslo", "country": "no"}]}, "body.stops[1].country: must match ^[A-Z]{2}$"),
])
def test_body_checks(client, change, error):
    response = client.post("/users", json_body=GOOD | change)
    if error is None:
        assert response.status_code == 200
    else:
        assert (response.status_code, response.json()) == (422, {"error": error})


def test_type_errors_come_before_checks(client):
    response = client.post("/users", json_body=GOOD | {"age": "old"})
    assert response.json() == {"error": "body.age: expected int"}


@pytest.mark.parametrize("query, status, data", [
    ({}, 200, {"limit": 20, "q": None}),
    ({"limit": "100"}, 200, {"limit": 100, "q": None}),
    ({"limit": "0"}, 422, {"error": "query.limit: must be at least 1"}),
    ({"limit": "101"}, 422, {"error": "query.limit: must be at most 100"}),
    ({"q": "abcd"}, 422, {"error": "query.q: length must be at most 3"}),
])
def test_query_checks(client, query, status, data):
    response = client.get("/page", query=query)
    assert (response.status_code, response.json()) == (status, data)


def test_rust_regex_syntax_is_accepted(client):
    assert client.post("/word", json_body={"word": "Zoë"}).status_code == 200
    assert client.post("/word", json_body={"word": "a1"}).json() == {"error": "body.word: must match ^\\p{L}+$"}


def test_optional_constrained_header_and_query(client):
    assert client.get("/optional").json() == {"tag": None, "q": None}
    assert client.get("/optional", headers={"x-tag": "abc"}, query={"q": "xy"}).json() == {"tag": "abc", "q": "xy"}
    assert client.get("/optional", headers={"x-tag": "a"}).json() == {"error": "header.x-tag: length must be at least 3"}


def test_header_checks(client):
    assert client.get("/who", headers={"x-name": "abc"}).status_code == 200
    assert client.get("/who", headers={"x-name": "a"}).json() == {"error": "header.x-name: length must be 2 to 4"}


def test_checks_in_the_ir():
    ir = json.loads(compile_app(app))
    user = next(item for item in ir["types"] if item["name"] == "NewUser")
    assert user["checks"][:2] == [{"min_length": 1, "max_length": 8}, {"email": True}]
    [route] = [route for route in ir["routes"] if route["path"] == "/page"]
    assert route["inputs"][0]["check"] == {"min": 1, "max": 100}


@pytest.mark.parametrize("make, reason", [
    (lambda: Annotated[int, Length(1)], "Length does not apply to int"),
    (lambda: Annotated[str, Range(1, 2)], "Range does not apply to str"),
    (lambda: Annotated[int, Pattern("a")], "Pattern does not apply to int"),
    (lambda: Annotated[int, Email], "Email does not apply to int"),
    (lambda: Annotated[str, Length(3, 1)], "0 <= min <= max"),
    (lambda: Annotated[int, Range(5, 1)], "min <= max"),
    (lambda: Annotated[int, Range(0.5, 1)], "must be ints"),
    (lambda: Annotated[str, Pattern("(")], "not a regular expression"),
    (lambda: Annotated[str, Pattern("^(?!admin).*$")], "not a regular expression for the engine"),
    (lambda: Annotated[str, Length(1), Length(2)], "two Length constraints"),
    (lambda: list[Annotated[str, Length(1)]], "not inside list"),
])
def test_bad_constraints(make, reason):
    hint = make()

    @dataclass
    class Bad:
        value: hint

    def handler(body: Bad) -> int:
        return 1

    with pytest.raises(CompileError, match=reason):
        Another().post("/")(handler)


def test_invalid_default_fails_at_startup():
    @dataclass
    class Wrong:
        age: Annotated[int, Range(13, 120)] = 5

    def handler(body: Wrong) -> int:
        return body.age

    small = Another()
    small.post("/")(handler)
    with pytest.raises(ValueError, match='default of "age" is invalid: must be at least 13'):
        TestClient(small)
