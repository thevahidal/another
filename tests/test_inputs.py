import asyncio
import json
from dataclasses import InitVar, dataclass, field
from functools import partial
from typing import Optional

import pytest

from another import Another, HTTPException, Request, Response, db
from another.compiler import CompileError, compile_app
from another.testclient import TestClient
from test_compiler import run_ir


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


@app.post("/users/{id}/posts")
def create_post(req, id: int, body: NewPost, draft: bool = False):
    if draft:
        return Response({"draft": body.title})
    if body.note is not None:
        if body.note == "":
            raise HTTPException(409, "Empty note")
    elif not body.pinned:
        return Response({"id": id, "text": req.params["id"], "views": [body.views]}, status=201)
    return Response({"note": body.note, "pinned": body.pinned, "views": body.views})


@app.get("/search/{kind}")
def search(req: "Missing", kind: str, q: str, page: int = 1, tag: Optional[str] = None, exact: "bool | None" = None):
    if page == -1:
        return Response(q)
    if page != 1:
        return Response(page)
    if tag is None:
        return Response({"q": q, "kind": kind, "exact": exact})
    if exact == True:
        return Response(exact)
    if q == tag:
        return Response(tag)
    return Response({"tag": tag, "page": page})


@app.put("/settings")
def save_settings(req, *, settings: Settings):
    return Response(settings.theme)


def send(method, path, body=b"", query="", content_type="application/json"):
    """Returns the status and body, checking that the compiled route gives the same response."""
    messages = []

    async def receive():
        return {"type": "http.request", "body": body, "more_body": False}

    async def collect(message):
        messages.append(message)

    scope = {
        "type": "http", "method": method, "path": path, "query_string": query.encode(),
        "headers": [[b"content-type", content_type.encode()]],
    }
    asyncio.run(app(scope, receive, collect))
    status, text = messages[0]["status"], messages[1]["body"]

    if status not in (400, 422):
        route, params = app.router.match(method, path)
        compiled = json.loads(compile_app(app))["routes"][app.router.routes.index(route)]
        request = Request(scope, {"body": body})
        sources = {"path": params, "query": request.query, "body": request.body}
        inputs = [item.read(sources[item.source]) for item in route.inputs.items]
        assert run_ir(compiled, params, inputs)[::2] == (status, text)

    return status, json.loads(text)


@pytest.mark.parametrize("body, query, status, data", [
    ({"title": "a"}, "", 201, {"id": 7, "text": "007", "views": [0]}),
    ({"title": "a", "views": -5, "unknown": [1]}, "", 201, {"id": 7, "text": "007", "views": [-5]}),
    ({"title": "é"}, "draft=true", 200, {"draft": "é"}),
    ({"title": "a", "pinned": True}, "draft=false", 200, {"note": None, "pinned": True, "views": 0}),
    ({"title": "a", "note": "n", "views": 2**63 - 1}, "", 200, {"note": "n", "pinned": False, "views": 2**63 - 1}),
    ({"title": "a", "note": ""}, "", 409, {"error": "Empty note"}),
])
def test_body(body, query, status, data):
    assert send("POST", "/users/007/posts", json.dumps(body).encode(), query) == (status, data)


@pytest.mark.parametrize("query, data", [
    ("q=a+b%21", {"q": "a b!", "kind": "x", "exact": None}),
    ("q=first&q=last&exact=false", {"q": "last", "kind": "x", "exact": False}),
    ("q=", {"q": "", "kind": "x", "exact": None}),
    ("q=a&tag=", {"tag": "", "page": 1}),
    ("q=a&tag=a", "a"),
    ("q=a&tag=b&exact=true", True),
    ("q=a&page=-9223372036854775808", -2**63),
    ("q=a&page=0", {}),
    ("q=&page=-1", {}),
])
def test_query(query, data):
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
def test_invalid_body_and_path(body, query, path_id, status, error):
    assert send("POST", f"/users/{path_id}/posts", body, query) == (status, {"error": error})


@pytest.mark.parametrize("value", ["", "1.0", "+1", "1_0", " 1", "١", "0x1", "9223372036854775808", "9" * 5000])
def test_invalid_int_text(value):
    assert TestClient(app).get("/search/x", query={"q": "a", "page": value}).json() == {"error": "query.page: expected int"}


@pytest.mark.parametrize("value", ["", "True", "1", "null"])
def test_invalid_bool_text(value):
    assert TestClient(app).get("/search/x", query={"q": "a", "exact": value}).json() == {"error": "query.exact: expected bool"}


def test_missing_query():
    assert send("GET", "/search/x") == (422, {"error": "query.q: required"})


def test_body_that_is_not_json_counts_as_empty():
    assert send("PUT", "/settings", b'{"theme": "dark"}') == (200, "dark")
    assert send("PUT", "/settings", b'{"theme": "dark"}', content_type="text/plain") == (200, "light")
    assert send("PUT", "/settings", b"") == (200, "light")


def test_middleware_runs_before_inputs_are_read():
    app = Another()

    @app.use()
    def add_page(req):
        req.query["page"] = "5"
        return req

    @app.get("/")
    async def handler(req, page: int):
        return Response(page)

    assert TestClient(app).get("/").json() == 5


def test_untyped_handlers_still_accept_nan():
    app = Another()

    @app.post("/")
    def handler(req):
        return Response({"keys": list(req.body)})

    assert TestClient(app).post("/", json_body={"a": float("nan")}).json() == {"keys": ["a"]}


def test_inputs_ir():
    route = json.loads(compile_app(app))["routes"][0]

    assert route["inputs"] == [
        {"in": "path", "name": "id", "type": "int", "nullable": False, "required": True},
        {"in": "query", "name": "draft", "type": "bool", "nullable": False, "required": False, "default": False},
        {"in": "body", "name": "title", "type": "str", "nullable": False, "required": True},
        {"in": "body", "name": "views", "type": "int", "nullable": False, "required": False, "default": 0},
        {"in": "body", "name": "pinned", "type": "bool", "nullable": False, "required": False, "default": False},
        {"in": "body", "name": "note", "type": "str", "nullable": True, "required": False, "default": None},
    ]
    assert route["code"][0]["if"]["left"] == {"input": 1}
    assert route["code"][0]["if"]["right"] == {"lit": True}


def test_inputs_as_query_arguments():
    def handler(req, id: int, body: NewPost):
        post = db.one("INSERT ... VALUES ($1, $2, $3)", id, body.title, "x")
        return Response({"post": post, "title": body.title})

    route = compile_one(handler)
    assert route["queries"][0]["args"] == [{"input": 0}, {"input": 1}, {"lit": "x"}]
    assert route["code"][0]["return"]["body"] == [
        {"lit": '{"post": '}, {"query": 0}, {"lit": ', "title": '}, {"input": 1}, {"lit": "}"},
    ]


def compile_one(handler):
    app = Another()
    app.post("/{id}")(handler)
    return json.loads(compile_app(app))["routes"][0]


def rejected_handlers():
    @dataclass
    class Empty:
        pass

    @dataclass
    class Nested:
        post: NewPost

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

    @dataclass
    class Extra:
        title: str
        extra: InitVar[int]

    ManyFields = dataclass(type("ManyFields", (), {"__annotations__": {f"f{i}": int for i in range(33)}}))

    def no_hint(req, page):
        return Response({})

    def unknown_hint(req, page: "Nope"):
        return Response({})

    def float_input(req, page: float):
        return Response({})

    def list_input(req, page: list[int]):
        return Response({})

    def union(req, page: int | str):
        return Response({})

    def wrong_default(req, page: int = "1"):
        return Response({})

    def none_default(req, page: int = None):
        return Response({})

    def big_default(req, page: int = 2**63):
        return Response({})

    def required_none(req, page: int | None):
        return Response({})

    def path_default(req, id: int = 1):
        return Response({})

    def path_none(req, id: int | None):
        return Response({})

    def two_bodies(req, a: NewPost, b: Settings):
        return Response({})

    def body_default(req, a: Settings = Settings()):
        return Response({})

    def positional_only(req, page: int, /):
        return Response({})

    def empty(req, body: Empty):
        return Response({})

    def nested(req, body: Nested):
        return Response({})

    def factory(req, body: Factory):
        return Response({})

    def post_init(req, body: PostInit):
        return Response({})

    def custom_init(req, body: CustomInit):
        return Response(body.title)

    def inherited_init(req, body: InheritedInit):
        return Response(body.title)

    def custom_setattr(req, body: CustomSetattr):
        return Response(body.title)

    def custom_getattribute(req, body: CustomGetattribute):
        return Response(body.title)

    def extra(req, body: Extra):
        return Response({})

    def many_fields(req, body: ManyFields):
        return Response({})

    signature_errors = [
        (no_hint, "type hint"),
        (unknown_hint, "type hint"),
        (float_input, "str, int or bool"),
        (list_input, "str, int or bool"),
        (union, "str, int or bool"),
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
        (nested, "str, int or bool"),
        (factory, "default_factory"),
        (post_init, "plain dataclass"),
        (custom_init, "plain dataclass"),
        (inherited_init, "plain dataclass"),
        (custom_setattr, "plain dataclass"),
        (custom_getattribute, "plain dataclass"),
        (extra, "plain dataclass"),
        (many_fields, "more than 32"),
    ]

    def whole_body(req, body: NewPost):
        return Response(body)

    def unknown_field(req, body: NewPost):
        return Response(body.nope)

    def field_without_body(req, body: NewPost):
        return Response(title)

    def truthy_int(req, page: int):
        if page:
            return Response({})
        return Response({})

    def mixed_types(req, page: int):
        if page == "1":
            return Response({})
        return Response({})

    def bool_and_int(req, page: int):
        if page == True:
            return Response({})
        return Response({})

    def big_literal(req, page: int):
        if page == 9223372036854775808:
            return Response({})
        return Response({})

    def never_none(req, page: int):
        if page is None:
            return Response({})
        return Response({})

    def equals_none(req, note: str | None = None):
        if note == None:
            return Response({})
        return Response({})

    def replaced_input(req, page: int):
        page = db.one("SELECT 1")
        return Response(page)

    def input_arithmetic(req, page: int):
        return Response(page + 1)

    def negative_input(req, page: int):
        return Response({"page": -page})

    def arithmetic_in_condition(req, page: int):
        if page * 2 == 4:
            return Response({})
        return Response({})

    def negative_literal(req, page: int):
        return Response({"offset": -1, "page": str(page)})

    def input_in_header(req, page: str):
        return Response({}, headers={"x-page": page})

    return signature_errors, [
        (whole_body, "literal"),
        (unknown_field, "literal"),
        (field_without_body, "literal"),
        (truthy_int, "condition must be"),
        (mixed_types, "cannot compare int with str"),
        (bool_and_int, "cannot compare int with bool"),
        (big_literal, "64 bits"),
        (never_none, "never None"),
        (equals_none, "expected an input"),
        (replaced_input, "already used"),
        (input_arithmetic, "`page \\+ 1` is valid Python, but arithmetic is not supported yet"),
        (negative_input, "`-page` is valid Python"),
        (arithmetic_in_condition, "`page \\* 2` is valid Python"),
        (negative_literal, "response data can only contain"),
        (input_in_header, "literal"),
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


def test_extra_arguments_without_a_hint_are_ignored():
    app = Another()

    @app.get("/default")
    def default(req: "Missing", limit=10):
        return Response({"limit": limit})

    def typed(req, limit: int, service: object):
        return Response({"limit": limit})

    app.get("/partial")(partial(typed, limit=10, service=object()))

    for path in ("/default", "/partial"):
        assert TestClient(app).get(path, query={"limit": "99"}).json() == {"limit": 10}


def test_ignored_argument_compiles_unless_it_is_used():
    def unused(req, limit=10):
        return Response({})

    def used(req, limit=10):
        return Response(limit)

    assert compile_one(unused)["inputs"] == []
    with pytest.raises(CompileError, match="response data"):
        compile_one(used)


def test_input_named_callback():
    app = Another()

    @app.get("/")
    def handler(req, callback: str):
        return Response({"callback": callback})

    assert TestClient(app).get("/", query={"callback": "x"}).json() == {"callback": "x"}


def test_generated_dataclass_methods_are_allowed():
    @dataclass(frozen=True, slots=True, kw_only=True)
    class Frozen:
        title: str = "x"

    def handler(req, body: Frozen):
        return Response(body.title)

    assert len(compile_one(handler)["inputs"]) == 1
