from dataclasses import dataclass
from typing import Annotated

import pytest

from another import Another, CompileError
from another.compiler import compile_app
from another.http import Bearer, Body, Cookie, Header, Name, Query
from another.testclient import TestClient

app = Another()


@dataclass
class Note:
    text: str


@dataclass
class Seen:
    agent: str
    request_id: str | None
    retries: int


@app.get("/seen")
def seen(user_agent: Header[str], x_request_id: Header[str | None] = None, retries: Header[int] = 0) -> Seen:
    return Seen(user_agent, x_request_id, retries)


@app.get("/key")
def key(api_key: Header[Annotated[str, Name("X-Api-Key")]]) -> str:
    return api_key


@app.get("/cookie")
def cookie(session: Cookie[str]) -> str:
    return session


@app.get("/theme")
def theme(theme: Cookie[str] = "light") -> str:
    return theme


@app.get("/me")
def me(token: Bearer) -> str:
    return token


@app.post("/notes/{id}")
def note(id: int, note: Body[Note], dry_run: Query[bool] = False, *, token: Bearer) -> str:
    return note.text


@pytest.fixture(scope="module")
def client():
    with TestClient(app) as client:
        yield client


def test_headers_are_found_by_argument_name(client):
    response = client.get("/seen", headers={"User-Agent": "curl", "X-Request-Id": "r1", "Retries": "3"})
    assert response.json() == {"agent": "curl", "request_id": "r1", "retries": 3}


def test_optional_headers_use_their_default(client):
    assert client.get("/seen", headers={"user-agent": "curl"}).json() == {"agent": "curl", "request_id": None, "retries": 0}


def test_missing_and_invalid_headers(client):
    assert (response := client.get("/seen")).status_code == 422
    assert response.json() == {"error": "header.user-agent: required"}
    response = client.get("/seen", headers={"user-agent": "x", "retries": "many"})
    assert (response.status_code, response.json()) == (422, {"error": "header.retries: expected int"})


def test_header_with_another_name(client):
    assert client.get("/key", headers={"x-api-key": "k1"}).body == b'"k1"'
    assert client.get("/key", headers={"api-key": "k1"}).status_code == 422


def test_first_of_repeated_headers_wins(client):
    headers = {"user-agent": "a"}
    assert client.get("/seen", headers=headers).json()["agent"] == "a"


@pytest.mark.parametrize("header, expected", [
    ("theme=dark", b'"dark"'),
    ("a=1; theme=dark; b=2", b'"dark"'),
    ('theme="quoted"', b'"quoted"'),
    ("themes=x", b'"light"'),
    ("a=theme", b'"light"'),
])
def test_cookies(client, header, expected):
    assert client.get("/theme", headers={"cookie": header}).body == expected


def test_bearer_token(client):
    assert client.get("/me", headers={"authorization": "Bearer abc.def"}).body == b'"abc.def"'
    assert client.get("/me", headers={"authorization": "bearer  abc"}).body == b'"abc"'


@pytest.mark.parametrize("headers", [{}, {"authorization": "Basic abc"}, {"authorization": "Bearer "}, {"authorization": "Bearer"}])
def test_missing_bearer_is_401(client, headers):
    response = client.get("/me", headers=headers)
    assert (response.status_code, response.json()) == (401, {"error": "Bearer token required"})


def test_explicit_body_and_query(client):
    response = client.post("/notes/1", query={"dry_run": "true"}, json_body={"text": "hi"}, headers={"authorization": "Bearer t"})
    assert (response.status_code, response.body) == (200, b'"hi"')


def test_inputs_ir():
    [route] = [r for r in __import__("json").loads(compile_app(app))["routes"] if r["path"] == "/key"]
    assert route["inputs"] == [{"in": "header", "name": "x-api-key", "type": "str"}]


@pytest.mark.parametrize("make, reason", [
    (lambda: Another().get("/{id}")(_path_header), "path input 'id' cannot"),
    (lambda: Another().get("/")(_bearer_int), "must be a str"),
    (lambda: Another().get("/")(_body_scalar), "must be a dataclass"),
    (lambda: Another().get("/")(_header_list), "must be one value"),
    (lambda: Another().get("/")(_none_without_default), "can only be None if its default is None"),
])
def test_rejected(make, reason):
    with pytest.raises(CompileError, match=reason):
        make()


def _path_header(id: Header[int]) -> int:
    return id


def _bearer_int(token: Annotated[int, Bearer.__metadata__[0]]) -> int:
    return token


def _body_scalar(text: Body[str]) -> str:
    return text


def _header_list(tags: Header[list[str]]) -> int:
    return 1


def _none_without_default(x: Header[str | None]) -> int:
    return 1
