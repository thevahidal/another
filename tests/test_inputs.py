import json
from dataclasses import InitVar, dataclass, field
from typing import Optional
from urllib.parse import urlencode

import pytest

from another import Another, CompileError
from another.db import execute
from another.errors import HTTPError
from another.compiler import compile_app
from another.engine import InProcessEngine
from another.testclient import TestClient


@dataclass
class NewPost:
    title: str
    views: int = 0
    pinned: bool = False
    note: str | None = None


@dataclass
class Settings:
    theme: str = "light"


app = Another()


@dataclass
class Echo:
    id: int
    title: str
    views: int
    pinned: bool
    note: str | None
    draft: bool


@dataclass
class Search:
    kind: str
    q: str
    page: int
    tag: str | None
    exact: bool | None


@app.post("/users/{id}/posts", status=201)
def create_post(id: int, body: NewPost, draft: bool = False) -> Echo:
    if body.note == "":
        raise HTTPError(409, "Empty note")
    return Echo(id, body.title, body.views, body.pinned, body.note, draft)


@app.get("/search/{kind}")
def search(kind: str, q: str, page: int = 1, tag: Optional[str] = None, exact: "bool | None" = None) -> Search:
    return Search(kind, q, page, tag, exact)


@app.put("/settings")
def save_settings(*, settings: Settings) -> str:
    return settings.theme


@pytest.fixture(scope="module")
def send():
    engine = InProcessEngine(app)

    def send(method, path, body=b"", query="", content_type="application/json"):
        headers = [(b"content-type", content_type.encode())]
        status, _, data = engine.send(method, path, query.encode(), headers, body).result()
        return status, json.loads(data)

    yield send
    engine.close()


def echo(title="a", views=0, pinned=False, note=None, draft=False):
    return {"id": 7, "title": title, "views": views, "pinned": pinned, "note": note, "draft": draft}


@pytest.mark.parametrize("body, query, status, data", [
    ({"title": "a"}, "", 201, echo()),
    ({"title": "a", "views": -5, "unknown": [1]}, "", 201, echo(views=-5)),
    ({"title": "é"}, "draft=true", 201, echo("é", draft=True)),
    ({"title": "a", "pinned": True}, "draft=false", 201, echo(pinned=True)),
    ({"title": "a", "note": "n", "views": 2**63 - 1}, "", 201, echo(note="n", views=2**63 - 1)),
    ({"title": "a", "note": ""}, "", 409, {"error": "Empty note"}),
])
def test_body(send, body, query, status, data):
    assert send("POST", "/users/007/posts", json.dumps(body).encode(), query) == (status, data)


def found(q, page=1, tag=None, exact=None):
    return {"kind": "x", "q": q, "page": page, "tag": tag, "exact": exact}


@pytest.mark.parametrize("query, data", [
    ("q=a+b%21", found("a b!")),
    ("q=first&q=last&exact=false", found("last", exact=False)),
    ("q=", found("")),
    ("q=a&tag=", found("a", tag="")),
    ("q=a&tag=b&exact=true", found("a", tag="b", exact=True)),
    ("q=a&page=-9223372036854775808", found("a", page=-2**63)),
    ("q=&page=-1", found("", page=-1)),
])
def test_query(send, query, data):
    assert send("GET", "/search/x", query=query) == (200, data)


@pytest.mark.parametrize("body, query, path_id, status, error", [
    (b"{", "draft=x", "x", 400, "Invalid JSON body"),
    (b'{"title": NaN}', "", "1", 400, "Invalid JSON body"),
    (b'{"title": "a", "x": -Infinity}', "", "1", 400, "Invalid JSON body"),
    (b"\xff", "", "1", 400, "Invalid JSON body"),
    (b"[]", "draft=x", "x", 422, "path.id: expected int"),
    (b"[]", "draft=x", "1", 422, "query.draft: expected bool"),
    (b"[]", "", "1", 422, "body: expected object"),
    (b"null", "", "1", 422, "body: expected object"),
    (b"", "", "1", 422, "body.title: required"),
    (b"{}", "", "1", 422, "body.title: required"),
    (b'{"title": null}', "", "1", 422, "body.title: expected str"),
    (b'{"title": 1, "views": "x"}', "", "1", 422, "body.title: expected str"),
    (b'{"title": "\\ud800"}', "", "1", 422, "body.title: expected str"),
    (b'{"title": "a", "views": "1"}', "", "1", 422, "body.views: expected int"),
    (b'{"title": "a", "views": 1.0}', "", "1", 422, "body.views: expected int"),
    (b'{"title": "a", "views": true}', "", "1", 422, "body.views: expected int"),
    (b'{"title": "a", "views": null}', "", "1", 422, "body.views: expected int"),
    (b'{"title": "a", "views": 9223372036854775808}', "", "1", 422, "body.views: expected int"),
    (b'{"title": "a", "pinned": 1}', "", "1", 422, "body.pinned: expected bool"),
    (b'{"title": "a", "note": 1}', "", "1", 422, "body.note: expected str"),
])
def test_invalid_body_and_path(send, body, query, path_id, status, error):
    assert send("POST", f"/users/{path_id}/posts", body, query) == (status, {"error": error})


@pytest.mark.parametrize("value", ["", "1.0", "+1", "1_0", " 1", "١", "0x1", "9223372036854775808", "9" * 5000])
def test_invalid_int_text(send, value):
    assert send("GET", "/search/x", query=urlencode({"q": "a", "page": value})) == (422, {"error": "query.page: expected int"})


@pytest.mark.parametrize("value", ["", "True", "1", "null"])
def test_invalid_bool_text(send, value):
    assert send("GET", "/search/x", query=urlencode({"q": "a", "exact": value})) == (422, {"error": "query.exact: expected bool"})


def test_missing_query(send):
    assert send("GET", "/search/x") == (422, {"error": "query.q: required"})


def test_body_that_is_not_json_counts_as_empty(send):
    assert send("PUT", "/settings", b'{"theme": "dark"}') == (200, "dark")
    assert send("PUT", "/settings", b'{"theme": "dark"}', content_type="text/plain") == (200, "light")
    assert send("PUT", "/settings", b"") == (200, "light")


def test_inputs_ir():
    route = json.loads(compile_app(app))["routes"][0]

    assert route["inputs"] == [
        {"in": "path", "name": "id", "type": "int"},
        {"in": "query", "name": "draft", "type": "bool", "default": False},
        {"in": "body", "name": "title", "type": "str"},
        {"in": "body", "name": "views", "type": "int", "default": 0},
        {"in": "body", "name": "pinned", "type": "bool", "default": False},
        {"in": "body", "name": "note", "type": {"optional": "str"}, "default": None},
    ]
    assert route["code"][0]["if"]["condition"] == {"==": [{"input": 5}, {"lit": ""}]}


def test_inputs_as_query_arguments():
    def handler(id: int, body: NewPost) -> int:
        return execute(t"insert into posts values ({id}, {body.title}, {'x'})")

    [query] = compile_one(handler)["code"][0]["fetch"]
    assert [arg["value"] for arg in query["args"]] == [{"input": 0}, {"input": 1}, {"lit": "x"}]


def compile_one(handler):
    app = Another()
    app.post("/{id}")(handler)
    return json.loads(compile_app(app))["routes"][0]


@dataclass
class Line:
    product: int
    quantity: int = 1
    note: str | None = None


@dataclass
class Order:
    customer: str
    lines: list[Line]
    tags: list[str] | None = None


@dataclass
class Wrapper:
    price: complex


def test_nested_input_ir():
    def handler(order: Order) -> int:
        return execute(t"insert into lines values ({order.customer}, {line.product}, {line.quantity})" for line in order.lines)

    ir = json.loads(compile_app(app_with(handler)))
    [route] = ir["routes"]
    assert route["inputs"] == [
        {"in": "body", "name": "customer", "type": "str"},
        {"in": "body", "name": "lines", "type": {"list": {"type": 0}}},
        {"in": "body", "name": "tags", "type": {"optional": {"list": "str"}}, "default": None},
    ]
    assert ir["types"][0] == {
        "name": "Line", "fields": [["product", "int"], ["quantity", "int", 1], ["note", {"optional": "str"}, None]],
    }
    assert route["code"][0]["fetch"][0]["each"] == {"list": {"input": 1}, "local": 0}


def test_nested_input_as_values():
    def handler(order: Order) -> list[Line]:
        if len(order.lines) > 2 or order.tags is None:
            raise HTTPError(422, "Too many lines")
        return order.lines

    [route] = json.loads(compile_app(app_with(handler)))["routes"]
    assert route["code"][0]["if"]["condition"] == {
        "or": [{">": [{"len": {"input": 1}}, {"lit": 2}]}, {"is_none": {"input": 2}}],
    }
    assert route["code"][-1] == {"return": {"input": 1}}


def app_with(handler):
    app = Another()
    app.post("/orders")(handler)
    return app


def rejected_handlers():
    @dataclass
    class Empty:
        pass

    @dataclass
    class Nested:
        post: "Nested | None"

    @dataclass
    class Factory:
        tags: str = field(default_factory=str)

    @dataclass
    class PostInit:
        title: str

        def __post_init__(self):
            self.title = "changed"

    @dataclass
    class CustomInit:
        title: str

        def __init__(self, title):
            self.title = title.upper()

    class InheritedInit(NewPost):
        def __init__(self, title, views=0, pinned=False, note=None):
            super().__init__(title.upper())

    @dataclass
    class CustomSetattr:
        title: str

        def __setattr__(self, name, value):
            super().__setattr__(name, value.upper())

    @dataclass
    class CustomGetattribute:
        title: str

        def __getattribute__(self, name):
            return "changed"

    class Upper(type):
        def __call__(cls, title):
            return super().__call__(title.upper())

    @dataclass
    class CustomMetaclass(metaclass=Upper):
        title: str

    class PropertyField(NewPost):
        @property
        def title(self):
            return "changed"

        @title.setter
        def title(self, value):
            pass

    @dataclass
    class Extra:
        title: str
        extra: InitVar[int]

    ManyFields = dataclass(type("ManyFields", (), {"__annotations__": {f"f{i}": int for i in range(33)}}))

    def no_hint(page) -> None:
        return

    def unknown_hint(page: "Nope") -> None:
        return

    def complex_input(page: complex) -> None:
        return

    def list_input(page: list[int]) -> None:
        return

    def union(page: int | str) -> None:
        return

    def wrong_default(page: int = "1") -> None:
        return

    def none_default(page: int = None) -> None:
        return

    def big_default(page: int = 2**63) -> None:
        return

    def required_none(page: int | None) -> None:
        return

    def path_default(id: int = 1) -> None:
        return

    def path_none(id: int | None) -> None:
        return

    def two_bodies(a: NewPost, b: Settings) -> None:
        return

    def body_default(a: Settings = Settings()) -> None:
        return

    def positional_only(page: int, /) -> None:
        return

    def empty(body: Empty) -> None:
        return

    def nested(body: Nested) -> None:
        return

    def nested_complex(body: Wrapper) -> None:
        return

    def factory(body: Factory) -> None:
        return

    def post_init(body: PostInit) -> None:
        return

    def custom_init(body: CustomInit) -> str:
        return body.title

    def inherited_init(body: InheritedInit) -> str:
        return body.title

    def custom_setattr(body: CustomSetattr) -> str:
        return body.title

    def custom_getattribute(body: CustomGetattribute) -> str:
        return body.title

    def custom_metaclass(body: CustomMetaclass) -> str:
        return body.title

    def property_field(body: PropertyField) -> str:
        return body.title

    def extra(body: Extra) -> None:
        return

    def many_fields(body: ManyFields) -> None:
        return

    signature_errors = [
        (no_hint, "type hint"),
        (unknown_hint, "type hint"),
        (complex_input, "must be one value"),
        (list_input, "must be one value"),
        (union, "must be one value"),
        (wrong_default, "does not match"),
        (none_default, "does not match"),
        (big_default, "does not match"),
        (required_none, "default is None"),
        (path_default, "cannot have a default"),
        (path_none, "cannot have a default"),
        (two_bodies, "only one"),
        (body_default, "no default"),
        (positional_only, "positional-only"),
        (empty, "plain dataclass"),
        (nested, "cannot read the type hints|cannot contain itself"),
        (nested_complex, "complex is not supported"),
        (factory, "default_factory"),
        (post_init, "plain dataclass"),
        (custom_init, "plain dataclass"),
        (inherited_init, "plain dataclass"),
        (custom_setattr, "plain dataclass"),
        (custom_getattribute, "plain dataclass"),
        (custom_metaclass, "plain dataclass"),
        (property_field, "plain dataclass"),
        (extra, "plain dataclass"),
        (many_fields, "more than 32"),
    ]

    def unknown_field(body: NewPost) -> str:
        return body.nope

    def field_without_body(body: NewPost) -> str:
        return title

    def mixed_types(page: int) -> None:
        if page == "1":
            return
        return

    def bool_and_int(page: int) -> None:
        if page == True:
            return
        return

    def big_literal(page: int) -> None:
        if page == 9223372036854775808:
            return
        return

    def never_none(page: int) -> None:
        if page is None:
            return
        return

    def equals_none(note: str | None = None) -> None:
        if note == None:
            return
        return

    def replaced_input(page: int) -> int:
        page = 1
        return page

    def converted(page: int) -> str:
        return str(page)

    return signature_errors, [
        (unknown_field, "NewPost has no field 'nope'"),
        (field_without_body, "'title' is not an input"),
        (mixed_types, "cannot compare int with str"),
        (bool_and_int, "cannot compare int with bool"),
        (big_literal, "64 bits"),
        (never_none, "never None"),
        (equals_none, "using `is None`"),
        (replaced_input, "'page' already has a value"),
        (converted, "`str` cannot be called here"),
    ]


SIGNATURE_ERRORS, BODY_ERRORS = [
    [pytest.param(handler, reason, id=handler.__name__) for handler, reason in errors]
    for errors in rejected_handlers()
]


@pytest.mark.parametrize("handler, reason", SIGNATURE_ERRORS + BODY_ERRORS)
def test_unsupported_handler_is_rejected(handler, reason):
    with pytest.raises(CompileError, match=reason) as caught:
        compile_one(handler)

    assert caught.value.file == __file__


@pytest.mark.parametrize("handler, reason", SIGNATURE_ERRORS)
def test_unsupported_signature_fails_at_registration(handler, reason):
    with pytest.raises(CompileError, match=reason) as caught:
        Another().post("/{id}")(handler)

    assert caught.value.line == handler.__code__.co_firstlineno


def test_input_named_callback():
    app = Another()

    @app.post("/")
    def handler(callback: str) -> str:
        return callback

    assert TestClient(app).post("/", query={"callback": "x"}).json() == "x"


def test_generated_dataclass_methods_are_allowed():
    @dataclass(frozen=True, slots=True, kw_only=True)
    class Frozen:
        title: str = "x"

    def handler(body: Frozen) -> str:
        return body.title

    assert len(compile_one(handler)["inputs"]) == 1


def test_keyword_only_fields_keep_their_order():
    @dataclass
    class Post:
        id: int
        tag: str = field(kw_only=True)
        title: str

    app = Another()

    @app.post("/")
    def handler(post: Post) -> Post:
        return post

    response = TestClient(app).post("/", json_body={"title": "b", "tag": "a", "id": 1})
    assert response.body == b'{"id":1,"tag":"a","title":"b"}'


@pytest.mark.parametrize("levels, allowed", [(32, True), (33, False)])
def test_nesting_limit(levels, allowed):
    hint = str | None
    for _ in range(levels):
        hint = list[hint] | None

    @dataclass
    class Deep:
        items: hint

    def handler(body: Deep) -> None:
        return

    if allowed:
        compile_one(handler)
    else:
        with pytest.raises(CompileError, match="nested more than 32 levels deep") as caught:
            compile_one(handler)
        assert caught.value.file == __file__


def test_body_size_comes_before_item_count():
    def handler(order: Order) -> int:
        return len(order.lines)

    client = TestClient(app_with(handler))
    line = {"product": 1, "note": "x" * 100}
    assert len(json.dumps(line)) > 110
    assert client.post("/orders", json_body={"customer": "a", "lines": [line] * 10_000}).status_code == 413
    assert client.post("/orders", json_body={"customer": "a", "lines": [{"product": 1}] * 10_001}).json() == {
        "error": "body.lines: at most 10000 items",
    }
