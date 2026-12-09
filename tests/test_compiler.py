import dataclasses
import json
from dataclasses import dataclass, field
from decimal import Decimal
from http import HTTPStatus
from typing import Optional

import pytest

from another import Another, CompileError, db
from another.compiler import compile_app
from another.errors import HTTPError, NotFound
from another.testclient import TestClient

LIMIT = 10
RATIO = 1.5
PRICE = Decimal("1.5")
CHANGING = 1


def change():
    global CHANGING
    CHANGING = 2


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


app = Another()


@app.get("/menu/{name}", headers={"cache-control": "max-age=10"})
def menu(name: str, note: Optional[str] = None, large: bool = False, sold_out: bool | None = None) -> Menu:
    """Docstrings are fine."""
    if name == "cola":
        raise HTTPError(404, "We don't serve \"cola\"")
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
    except HTTPError as e:
        return e.status, {"error": e.message or HTTPStatus(e.status).phrase}
    if isinstance(data, list):
        return 200, [dataclasses.asdict(item) if dataclasses.is_dataclass(item) else item for item in data]
    return 200, dataclasses.asdict(data) if dataclasses.is_dataclass(data) else data


@pytest.fixture(scope="module")
def client():
    return TestClient(app)


def assert_matches_python(monkeypatch, client, handler, path, **arguments):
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
            raise HTTPError(422)
        return drink

    @app.post("/menus")
    def create_menu(drink: Drink) -> Menu:
        return Menu([drink, Drink(drink.name)], drink, True)

    @app.delete("/drinks/{name}")
    def delete(name: str) -> None:
        if name == "tea":
            raise HTTPError(409, "Never")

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
            raise HTTPError(404)
        return Menu([Drink(name, 1, note)], None, open)

    assert json.loads(compile_app(app)) == {
        "version": 5,
        "types": [
            {"name": "Drink", "fields": [["name", "str"], ["price", "int", 3], ["note", {"optional": "str"}, None]]},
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
            "locals": 0,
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

    def complex_return() -> complex:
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
        (complex_return, "complex is not supported"),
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

    def value_without_type() -> None:
        return 1

    def no_value() -> int:
        return

    def missing_return(flag: bool) -> int:
        if flag:
            return 1

    def unreachable() -> int:
        raise HTTPError(404)
        return 1

    def raised() -> int:
        raise ValueError("no")

    def float_constant() -> int:
        return RATIO

    def decimal_constant() -> Decimal:
        return PRICE

    def changed_constant() -> int:
        return CHANGING

    def assigned_twice() -> int:
        page = 1
        page = 2
        return page

    def assigned_input(page: int) -> int:
        page = max(page, 1)
        return page

    def augmented(page: int) -> int:
        page += 1
        return page

    def two_targets() -> int:
        a = b = 1
        return a

    def assigned_on_one_path(flag: bool) -> int:
        if flag:
            page = 1
        return page

    def two_types(flag: bool) -> int:
        if flag:
            page = 1
        else:
            page = "1"
        return 1

    def optional_object(flag: bool) -> str:
        drink = Drink("tea") if flag else None
        return drink.name

    def used_before_assignment() -> int:
        if LATER == 1:
            return 1
        LATER = 1
        return LATER

    def unknown_field(drink: Drink) -> str:
        return drink.size

    def truthy_object(drink: Drink) -> int:
        if drink:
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

    def ordered_bools(a: bool, b: bool) -> bool:
        return a < b

    def ordered_none(page: int | None = None) -> bool:
        return page < 1

    def checked_too_late(page: int | None = None) -> bool:
        return page > 1 and page is not None

    def checked_on_one_side(page: int | None = None) -> bool:
        return page is not None or page > 1

    def checked_result(a: int | None = None, b: int | None = None) -> int:
        if (a and b) is not None:
            return b + 1
        return 0

    def contains(name: str) -> bool:
        return "a" in name

    def mixed_or(page: int) -> int:
        return page or "none"

    def mixed_choice(flag: bool) -> int:
        return (1 if flag else "1") + 1

    def none_arithmetic(page: int | None = None) -> int:
        return page * 2

    def bool_arithmetic(flag: bool) -> int:
        return flag + 1

    def negative_bool() -> int:
        return -True

    def joined_strings(name: str) -> str:
        return "Hello " + name

    def repeated_string(name: str) -> str:
        return name * 2

    def division(page: int) -> int:
        return page / 2

    def power(page: int) -> int:
        return page ** 2

    def smallest_of_one(page: int) -> int:
        return min(page)

    def smallest_of_two_types(page: int) -> int:
        return min(page, "1")

    def smallest_with_key(page: int) -> int:
        return min(page, 1, key=abs)

    def length_of_int(page: int) -> int:
        return len(page)

    def other_builtin(page: int) -> int:
        return abs(page)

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
        raise HTTPError(200, "Fine")

    def abort_unknown_status() -> int:
        raise HTTPError(499)

    def abort_input(name: str) -> int:
        raise HTTPError(404, name)

    def abort_without_status() -> int:
        raise HTTPError()

    def abort_as_value() -> int:
        return NotFound()

    def raise_other() -> int:
        raise ValueError("no")

    def raise_from() -> int:
        raise NotFound() from None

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
        (value_without_type, "return type is None"),
        (no_value, "expected a value of type int"),
        (missing_return, "every path"),
        (unreachable, "never run"),
        (raised, "only an HTTPError"),
        (float_constant, "expected int, got float"),
        (decimal_constant, "module-level str, int, bool or float"),
        (changed_constant, "'CHANGING' is changed with `global`"),
        (assigned_twice, "'page' already has a value"),
        (assigned_input, "'page' already has a value"),
        (augmented, "with a new name"),
        (two_targets, "must look like"),
        (assigned_on_one_path, "'page' does not have a value on every path"),
        (two_types, "can be int or str"),
        (optional_object, "`drink` can be None here"),
        (used_before_assignment, "'LATER' is not an input"),
        (unknown_field, "Drink has no field 'size'"),
        (truthy_object, "Drink is always true here"),
        (mixed_comparison, "cannot compare int with str"),
        (compared_objects, "cannot compare Drink with Drink"),
        (equals_none, "using `is None`"),
        (never_none, "never None"),
        (never_none_twice, "never None"),
        (is_itself, "use `==`"),
        (ordered_bools, "`a < b` does not work with bool and bool"),
        (ordered_none, "can be None here"),
        (checked_too_late, "can be None here"),
        (checked_on_one_side, "can be None here"),
        (checked_result, "can be None here"),
        (contains, "`in` is not supported yet"),
        (mixed_or, "can be int or str"),
        (mixed_choice, "can be int or str"),
        (none_arithmetic, "can be None here"),
        (bool_arithmetic, "does not work with bool and int"),
        (negative_bool, "does not work with int and bool"),
        (joined_strings, "joining strings is not supported yet"),
        (repeated_string, "does not work with str and int"),
        (division, "use `//`"),
        (power, "cannot be compiled"),
        (smallest_of_one, "at least two"),
        (smallest_of_two_types, "does not work with int and str"),
        (smallest_with_key, "plain arguments"),
        (length_of_int, "does not work with int"),
        (other_builtin, "`abs` cannot be called here"),
        (f_string, "f-strings are not supported yet"),
        (method_call, "`name.upper` cannot be called here"),
        (float_literal, "expected int, got float"),
        (big_literal, "64 bits"),
        (surrogate, "Unicode"),
        (abort_success, "from 400 to 599"),
        (abort_unknown_status, "needs a message"),
        (abort_input, "constant string"),
        (abort_without_status, "missing a required argument: 'status'"),
        (abort_as_value, "`NotFound` cannot be called here"),
        (raise_other, "only an HTTPError"),
        (raise_from, "with no `from`"),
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
    ({"status": 404}, "use `raise`"),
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


def test_queries_need_the_engine():
    with pytest.raises(RuntimeError, match="only works in a handler"):
        db.one(int, t"select 1")
