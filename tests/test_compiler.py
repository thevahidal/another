import dataclasses
import json
from dataclasses import dataclass, field
from typing import Optional

import pytest

import another
from another import Another, CompileError, Response, abort
from another.compiler import compile_app
from another.testclient import TestClient

LIMIT = 10


@dataclass
class Drink:
    name: str
    price: int = 3
    note: str | None = None


@dataclass
class Menu:
    drinks: list[Drink]
    best: Drink | None
    open: bool


@dataclass
class Node:
    children: "list[Node]"


@dataclass
class WithFactory:
    tags: list[str] = field(default_factory=list)


class Aborted(Exception):
    pass


def fake_abort(status, message):
    raise Aborted(status, message)


app = Another()


@app.get("/menu/{name}", headers={"cache-control": "max-age=10"})
def menu(name: str, note: Optional[str] = None, large: bool = False, sold_out: bool | None = None) -> Menu:
    """Docstrings are fine."""
    if name == "cola":
        abort(404, "We don't serve \"cola\"")
    elif name == "é":
        return Menu([], None, not large)
    if sold_out:
        return Menu(open=name != "tea", drinks=[Drink(name, note=note)], best=None)
    if note is not None:
        if not large:
            return Menu([Drink(note), Drink(name, -5, note)], Drink(note, 4), large)
    else:
        return Menu([Drink("no note")], None, sold_out == False)
    return Menu([], Drink(name), True)


@app.get("/list")
def drinks() -> list[Drink]:
    return [Drink("espresso"), Drink("latte", note="with\nmilk 🥛")]


@app.get("/empty")
def empty() -> list[str]:
    return []


@app.get("/scalar/{page}")
def scalar(page: int) -> int | None:
    if page == 0:
        return None
    return page


@app.get("/narrowed")
def narrowed(note: str | None = None) -> str:
    if note is None:
        return ""
    return note


@app.get("/is-tea/{name}")
def is_tea(name: str) -> bool:
    return name == "tea"


def call_python(handler, **arguments):
    """Runs the handler as Python, to compare it with the engine."""
    try:
        data = handler(**arguments)
    except Aborted as e:
        status, message = e.args
        return status, {"error": message}
    if isinstance(data, list):
        return 200, [dataclasses.asdict(item) if dataclasses.is_dataclass(item) else item for item in data]
    return 200, dataclasses.asdict(data) if dataclasses.is_dataclass(data) else data


@pytest.fixture(scope="module")
def client():
    return TestClient(app)


def assert_matches_python(monkeypatch, client, handler, path, **arguments):
    monkeypatch.setitem(globals(), "abort", fake_abort)
    status, data = call_python(handler, **arguments)
    query = {name: json.dumps(value) if isinstance(value, bool) else value for name, value in arguments.items()}
    response = client.get(path, query={name: value for name, value in query.items() if value is not None})

    text = json.dumps(data, ensure_ascii=False, separators=(",", ":"))
    assert (response.status_code, response.body.decode()) == (status, text)
    return response


@pytest.mark.parametrize("name", ["tea", "cola", "é", 'a"\\b\x01'])
@pytest.mark.parametrize("note", [None, "", "ö"])
@pytest.mark.parametrize("large", [True, False])
@pytest.mark.parametrize("sold_out", [None, True, False])
def test_branches_match_python(monkeypatch, client, name, note, large, sold_out):
    response = assert_matches_python(
        monkeypatch, client, menu, f"/menu/{name}", name=name, note=note, large=large, sold_out=sold_out,
    )

    assert response.headers["content-type"] == "application/json"
    assert response.headers.get("cache-control") == ("max-age=10" if response.status_code == 200 else None)


@pytest.mark.parametrize("handler, path, arguments", [
    (drinks, "/list", {}),
    (empty, "/empty", {}),
    (scalar, "/scalar/0", {"page": 0}),
    (scalar, "/scalar/-7", {"page": -7}),
    (narrowed, "/narrowed", {}),
    (narrowed, "/narrowed", {"note": "a"}),
    (is_tea, "/is-tea/tea", {"name": "tea"}),
    (is_tea, "/is-tea/cola", {"name": "cola"}),
])
def test_return_types_match_python(monkeypatch, client, handler, path, arguments):
    assert_matches_python(monkeypatch, client, handler, path, **arguments)


def test_body_and_status():
    app = Another()

    @app.post("/drinks", status=201)
    def create(drink: Drink) -> Drink:
        if drink.price == 0:
            abort(422)
        return drink

    @app.post("/menus")
    def create_menu(drink: Drink) -> Menu:
        return Menu([drink, Drink(drink.name)], drink, True)

    @app.delete("/drinks/{name}")
    def delete(name: str) -> None:
        if name == "tea":
            abort(409, "Never")

    @app.post("/accepted", status=202, headers={"Location": "/drinks"})
    def accept(now: bool = False) -> None:
        if now:
            return
        return None

    client = TestClient(app)
    data = {"name": "tea", "price": 2, "note": None}

    response = client.post("/drinks", json_body={"name": "tea", "price": 2})
    assert (response.status_code, response.json()) == (201, data)
    response = client.post("/drinks", json_body={"name": "tea", "price": 0})
    assert (response.status_code, response.body) == (422, b'{"error":"Unprocessable Content"}')

    assert client.post("/menus", json_body=data).json() == {
        "drinks": [data, {"name": "tea", "price": 3, "note": None}], "best": data, "open": True,
    }

    response = client.delete("/drinks/cola")
    assert (response.status_code, response.body) == (204, b"")
    assert "content-type" not in response.headers
    assert client.delete("/drinks/tea").json() == {"error": "Never"}

    response = client.post("/accepted")
    assert (response.status_code, response.body, response.headers["Location"]) == (202, b"", "/drinks")


def test_ir():
    app = Another()

    @app.get("/menu/{name}")
    def menu(name: str, note: str | None = None, open: bool = True) -> Menu:
        if name == "cola":
            abort(404)
        return Menu([Drink(name, 1, note)], None, open)

    assert json.loads(compile_app(app)) == {
        "version": 5,
        "types": [
            {"name": "Drink", "fields": [["name", "str"], ["price", "int"], ["note", {"optional": "str"}]]},
            {"name": "Menu", "fields": [
                ["drinks", {"list": {"type": 0}}], ["best", {"optional": {"type": 0}}], ["open", "bool"],
            ]},
        ],
        "routes": [{
            "method": "GET", "path": "/menu/{name}", "status": 200, "headers": [["content-type", "application/json"]],
            "inputs": [
                {"in": "path", "name": "name", "type": "str"},
                {"in": "query", "name": "note", "type": {"optional": "str"}, "default": None},
                {"in": "query", "name": "open", "type": "bool", "default": True},
            ],
            "code": [
                {"if": {
                    "condition": {"==": [{"input": 0}, {"lit": "cola"}]},
                    "then": [{"abort": {"status": 404, "message": "Not Found"}}],
                    "else": [],
                }},
                {"return": {"new": {"type": 1, "values": [
                    {"list": [{"new": {"type": 0, "values": [{"input": 0}, {"lit": 1}, {"input": 1}]}}]},
                    {"lit": None},
                    {"input": 2},
                ]}}},
            ],
        }],
    }


def rejected_handlers():
    def no_return_type(name: str):
        return name

    def float_return() -> float:
        return 1.5

    def dict_return() -> dict[str, int]:
        return {"a": 1}

    def recursive() -> Node:
        return Node([])

    def factory() -> WithFactory:
        return WithFactory()

    def no_hint(page) -> int:
        return page

    def variadic(*names: str) -> int:
        return 1

    def unknown_return() -> "Nope":
        return 1

    signature_errors = [
        (no_return_type, "needs a return type"),
        (float_return, "float is not supported"),
        (dict_return, "dict\\[str, int\\] is not supported"),
        (recursive, "Node cannot contain itself"),
        (factory, "default_factory"),
        (no_hint, "'page' needs a type hint"),
        (variadic, "cannot be positional-only"),
        (unknown_return, "cannot read the type hint"),
    ]

    async def async_handler() -> int:
        return 1

    def wrong_type(name: str) -> int:
        return name

    def wrong_field(page: int) -> Drink:
        return Drink(page)

    def bool_as_int(flag: bool) -> int:
        return flag

    def maybe_none(note: str | None = None) -> str:
        return note

    def none_after_join(flag: bool, note: str | None = None) -> str:
        if flag:
            if note is None:
                return ""
        return note

    def missing_argument() -> Drink:
        return Drink()

    def unknown_argument() -> Drink:
        return Drink("tea", size=3)

    def unpacked() -> Drink:
        return Drink(*["tea"])

    def returned_dict() -> Drink:
        return {"name": "tea"}

    def returned_response() -> Drink:
        return Response({"name": "tea"})

    def value_without_type() -> None:
        return 1

    def no_value() -> int:
        return

    def missing_return(flag: bool) -> int:
        if flag:
            return 1

    def unreachable() -> int:
        abort(404)
        return 1

    def raised() -> int:
        raise ValueError("no")

    def assignment() -> int:
        page = 1
        return page

    def constant() -> int:
        return LIMIT

    def unknown_field(drink: Drink) -> str:
        return drink.size

    def truthy_int(page: int) -> int:
        if page:
            return 1
        return 2

    def mixed_comparison(page: int) -> bool:
        return page == "1"

    def compared_objects(drink: Drink) -> bool:
        return drink == drink

    def equals_none(note: str | None = None) -> bool:
        return note == None

    def never_none(page: int) -> bool:
        return page is None

    def never_none_twice(note: str | None = None) -> bool:
        if note is None:
            return True
        return note is None

    def is_itself(page: int) -> bool:
        return page is page

    def less_than(page: int) -> bool:
        return page < 1

    def both(a: bool, b: bool) -> bool:
        return a and b

    def arithmetic(page: int) -> int:
        return page * 2

    def negative(page: int) -> int:
        return -page

    def f_string(name: str) -> str:
        return f"Hello {name}"

    def method_call(name: str) -> str:
        return name.upper()

    def float_literal() -> int:
        return 1.5

    def big_literal() -> int:
        return 9223372036854775808

    def surrogate() -> str:
        return "\ud800"

    def abort_success() -> int:
        abort(200, "Fine")

    def abort_unknown_status() -> int:
        abort(499)

    def abort_input(name: str) -> int:
        abort(404, name)

    def abort_without_status() -> int:
        abort()

    def abort_as_value() -> int:
        return abort(404)

    return signature_errors, [
        (async_handler, "async"),
        (wrong_type, "expected int, got str"),
        (wrong_field, "expected str, got int"),
        (bool_as_int, "expected int, got bool"),
        (maybe_none, "expected str, got str | None"),
        (none_after_join, "expected str, got str | None"),
        (missing_argument, "Drink: missing a required argument: 'name'"),
        (unknown_argument, "Drink: got an unexpected keyword argument 'size'"),
        (unpacked, "not supported in calls"),
        (returned_dict, "make a dataclass"),
        (returned_response, "`Response` cannot be called here"),
        (value_without_type, "return type is None"),
        (no_value, "expected a value of type int"),
        (missing_return, "every path"),
        (unreachable, "never run"),
        (raised, "write `abort"),
        (assignment, "may only contain"),
        (constant, "'LIMIT' is not an input"),
        (unknown_field, "Drink has no field 'size'"),
        (truthy_int, "must be a bool, not int"),
        (mixed_comparison, "cannot compare int with str"),
        (compared_objects, "cannot compare Drink with Drink"),
        (equals_none, "using `is None`"),
        (never_none, "never None"),
        (never_none_twice, "never None"),
        (is_itself, "use `==`"),
        (less_than, "`page < 1` is valid Python, but this comparison is not supported yet"),
        (both, "`a and b` is valid Python"),
        (arithmetic, "`page \\* 2` is valid Python, but arithmetic is not supported yet"),
        (negative, "`-page` is valid Python"),
        (f_string, "f-strings are not supported yet"),
        (method_call, "`name.upper` cannot be called here"),
        (float_literal, "`1.5` cannot be compiled"),
        (big_literal, "64 bits"),
        (surrogate, "Unicode"),
        (abort_success, "from 400 to 599"),
        (abort_unknown_status, "needs a message"),
        (abort_input, "string literal"),
        (abort_without_status, "missing a required argument: 'status'"),
        (abort_as_value, "`abort` cannot be called here"),
    ]


SIGNATURE_ERRORS, BODY_ERRORS = [
    [pytest.param(handler, reason, id=handler.__name__) for handler, reason in errors] for errors in rejected_handlers()
]


@pytest.mark.parametrize("handler, reason", SIGNATURE_ERRORS)
def test_unsupported_signature_fails_at_registration(handler, reason):
    with pytest.raises(CompileError, match=reason) as caught:
        Another().post("/")(handler)

    assert (caught.value.file, caught.value.line) == (__file__, handler.__code__.co_firstlineno)


@pytest.mark.parametrize("handler, reason", BODY_ERRORS)
def test_unsupported_code_is_rejected(handler, reason):
    app = Another()
    app.post("/")(handler)

    with pytest.raises(CompileError, match=reason) as caught:
        compile_app(app)

    assert caught.value.file == __file__


@pytest.mark.parametrize("options, reason", [
    ({"status": 404}, "use `abort`"),
    ({"status": True}, "must be an integer"),
    ({"status": 204}, "has no body"),
    ({"headers": [("a", "b")]}, "must be a dict"),
    ({"headers": {"x a": "1"}}, "invalid header name"),
    ({"headers": {"Content-Length": "1"}}, "set by the server"),
    ({"headers": {"x-a": "1\r\nx-b: 2"}}, "invalid value"),
])
def test_unsupported_route_options(options, reason):
    with pytest.raises(CompileError, match=reason):
        Another().get("/", **options)(drinks)


def test_legacy_handlers_take_no_route_options():
    def handler(req):
        return Response({})

    with pytest.raises(CompileError, match="need a handler with a return type"):
        Another().get("/", status=201)(handler)


def test_abort_needs_the_engine():
    with pytest.raises(RuntimeError, match="only works in a handler"):
        another.abort(404)
