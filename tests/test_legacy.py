import functools
import json
import re
from types import SimpleNamespace

import pytest

from another import Another, HTTPException, Request, Response, Status, db
from another.compiler import compile_app
from another.exceptions import CompileError
from another.routing import PARAM_PATTERN, SERVER_HEADERS
from another.testclient import TestClient

MESSAGE = "hello"
MAX_NESTED_IFS = 39


class FakeStatus:
    HTTP_200_OK = 201


def build_app():
    app = Another()

    @app.post("/")
    def index(req: Request):
        """Docstrings are fine."""
        return Response({"message": "héllo", "items": [1, 2.5, None, True, -3]})

    @app.put("/users/{id}")
    def create_user(req: Request):
        return Response({"ok": True}, status=Status.HTTP_201_CREATED, headers={"X-Version": 2})

    @app.post("/empty")
    def empty(req):
        return Response([], status=404)

    @app.post("/text")
    def text(req):
        return Response("""first
            indented""", headers={"content-type": "text/plain"})

    return app


def call_python(app, method, path):
    """Runs the handler as Python, to compare it with the engine."""
    for route in app.routes:
        match = re.fullmatch(PARAM_PATTERN.sub(r"(?P<\1>[^/]+)", route.path), path)
        if match and route.method == method:
            try:
                response = route.handler(SimpleNamespace(params=match.groupdict()))
            except HTTPException as e:
                response = Response({"error": e.message}, status=e.status)
            headers = {name: str(value) for name, value in response.headers.items()}
            return response.status, {"content-type": "application/json", **headers}, json.dumps(response.data, ensure_ascii=False, separators=(",", ":")).encode()
    pytest.fail(f"no route for {path}")


def assert_matches_python(app, *paths, method="POST"):
    client = TestClient(app)
    for path in paths:
        response = client.request(method, path)
        headers = {name: value for name, value in response.headers.items() if name not in SERVER_HEADERS}
        assert (response.status_code, headers, response.body) == call_python(app, method, path)


def compile_one(handler, path="/"):
    app = Another()
    app.post(path)(handler)
    return json.loads(compile_app(app))["routes"][0]


def test_ir_shape_and_route_order():
    ir = json.loads(compile_app(build_app()))

    assert ir["version"] == 5
    assert [(r["method"], r["path"]) for r in ir["routes"]] == [
        ("POST", "/"), ("PUT", "/users/{id}"), ("POST", "/empty"), ("POST", "/text"),
    ]
    assert ir["routes"][1]["code"] == [{"respond": {
        "status": 201,
        "headers": [["content-type", "application/json"], ["X-Version", "2"]],
        "body": [{"json": "{"}, {"json": '"ok":'}, {"lit": True}, {"json": "}"}],
    }}]


def test_responses_match_python():
    app = build_app()

    assert_matches_python(app, "/", "/empty", "/text")
    assert_matches_python(app, "/users/42", method="PUT")


def test_code_ir():
    app = Another()

    @app.post("/users/{id}")
    def get_user(req):
        if req.params["id"] == "0":
            raise HTTPException(Status.HTTP_404_NOT_FOUND, "User not found")

        return Response({"id": req.params["id"]})

    route = json.loads(compile_app(app))["routes"][0]
    assert route["inputs"] == [{"in": "path", "name": "id", "type": "str"}]
    assert route["code"] == [
        {"if": {
            "condition": {"==": [{"input": 0}, {"lit": "0"}]},
            "then": [{"abort": {"status": 404, "message": "User not found"}}],
            "else": [],
        }},
        {"respond": {
            "status": 200, "headers": [["content-type", "application/json"]],
            "body": [{"json": "{"}, {"json": '"id":'}, {"input": 0}, {"json": "}"}],
        }},
    ]


@pytest.mark.parametrize("value", ["42", 'a"b\\c', "héllo 😀", "\x01\x7f\t", "{}"])
def test_params_in_data_match_python(value):
    app = Another()

    @app.post("/data/{a}/{b}")
    def data(request):
        return Response({
            "a": 1,
            "list": [request.params["b"], (request.params["a"], "é")],
            "c": {"nested": request.params["b"]},
            "a": request.params["a"],
        }, status=201)

    @app.post("/{only}")
    def only(req):
        return Response(req.params["only"])

    assert_matches_python(app, f"/data/{value}/other")
    assert_matches_python(app, f"/data/other/{value}")
    assert_matches_python(app, f"/{value}")


@pytest.mark.parametrize("a", ["0", "1", "2", "3", "é"])
@pytest.mark.parametrize("b", ["0", "1", "2"])
def test_branches_match_python(a, b):
    app = Another()

    @app.post("/chain/{a}/{b}")
    def chain(req):
        if req.params["a"] == "0":
            return Response({"branch": "if"})
        elif "1" == req.params["a"]:
            raise HTTPException(418)
        elif req.params["a"] != req.params["b"]:
            return Response({"branch": "different"})
        else:
            raise HTTPException(409, "")

    @app.post("/nested/{a}/{b}")
    def nested(req):
        if req.params["a"] == "1":
            if req.params["b"] == "1":
                return Response({"branch": "both"})
        elif req.params["a"] != "2":
            if req.params["b"] == "0":
                return Response({"branch": "not two, zero"})
        else:
            return Response({"branch": "two"})

        if req.params["b"] != "2":
            return Response({"branch": "after"})
        return Response({"branch": "end"})

    @app.post("/unicode/{a}/{b}")
    def unicode(req):
        if req.params["a"] == "é":
            return Response({"branch": "é"})
        return Response({"b": req.params["b"]})

    assert_matches_python(app, f"/chain/{a}/{b}")
    assert_matches_python(app, f"/nested/{a}/{b}")
    assert_matches_python(app, f"/unicode/{a}/{b}")


def test_one_handler_on_two_routes():
    app = Another()

    @app.post("/one/{id}")
    @app.post("/two/{other}/{id}")
    def handler(req):
        return Response({"id": req.params["id"]})

    assert_matches_python(app, "/one/1")
    assert_matches_python(app, "/two/2/3")


def test_handlers_are_never_called(monkeypatch):
    def fail(*args, **kwargs):
        raise AssertionError("Response was created")

    app = build_app()
    monkeypatch.setattr(Response, "__init__", fail)
    compile_app(app)


def test_error_names_file_and_line():
    def handler(req):
        return Response(
            {"message": "hi"},
            status=MESSAGE,
        )

    with pytest.raises(CompileError) as caught:
        compile_one(handler)

    line = handler.__code__.co_firstlineno + 3
    assert caught.value.file == __file__
    assert caught.value.line == line
    assert str(caught.value).startswith(f"{__file__}:{line}: ")


def test_error_points_to_the_unsupported_value():
    def handler(req):
        return Response({
            "message": "hi",
            "page": req.query["page"],
        })

    with pytest.raises(CompileError) as caught:
        compile_one(handler)

    assert caught.value.line == handler.__code__.co_firstlineno + 3


def rejected_handlers():
    captured = "value"
    LocalResponse = Response

    def wrap(function):
        @functools.wraps(function)
        def wrapper(req):
            return function(req)
        return wrapper

    @wrap
    def decorated(req):
        return Response({})

    async def async_handler(req):
        return Response({})

    def global_name(req):
        return Response({"message": json})

    def closure(req):
        return Response({"message": captured})

    def request_data(req):
        return Response(req.query)

    def request_body(request):
        return Response({"title": request.body["title"]})

    def request_query_in_condition(req):
        if req.query["page"] == "1":
            return Response({})
        return Response({})

    def query_field_in_condition(req):
        user = db.one("SELECT 1 AS id")
        if user["id"] == "1":
            return Response({})
        return Response({})

    def result_as_condition(req):
        users = db.all("select 1")
        if users:
            return Response(users)
        return Response({})

    def result_with_not(req):
        user = db.one("select 1")
        if not user:
            return Response({})
        return Response(user)

    def result_length(req):
        users = db.all("select 1")
        return Response(len(users))

    def result_choice(req):
        user = db.one("select 1")
        return Response(user if user is not None else None)

    def result_or(req):
        user = db.one("select 1")
        return Response(user or None)

    def infinite(req):
        return Response({"a": 1e999})

    def negative_infinite(req):
        return Response([-1e999])

    def f_string(req):
        return Response(f"{1}")

    def empty_set_call(req):
        return Response(set())

    def local_response(req):
        return LocalResponse({})

    def shadowed_response(Response):
        return Response({})

    def shadowed_status(Status):
        return Response({}, status=Status.HTTP_200_OK)

    def fake_status(req):
        return Response({}, status=FakeStatus.HTTP_200_OK)

    def unknown_status(req):
        return Response({}, status=Status.NOPE)

    def bool_status(req):
        return Response({}, status=True)

    def out_of_range_status(req):
        return Response({}, status=1000)

    def unpacked_options(req):
        return Response({}, **{"status": 201})

    def no_data(req):
        return Response()

    def header_list(req):
        return Response({}, headers=[["a", "b"]])

    def header_injection(req):
        return Response({}, headers={"x-a": "1\r\nx-b: 2"})

    def header_name(req):
        return Response({}, headers={"x a": "1"})

    def server_header(req):
        return Response({}, headers={"Content-Length": "1"})

    def extra_statement(req):
        print("side effect")
        return Response({})

    def unreachable_statement(req):
        return Response({})
        print("never")

    def only_docstring(req):
        """Nothing here."""

    def plain_dict(req):
        return {}

    def no_argument():
        return Response({})

    def unknown_param(req):
        return Response(req.params["nope"])

    def unknown_param_in_condition(req):
        if req.params["nope"] == "1":
            return Response({})
        return Response({})

    def param_as_key(req):
        return Response({req.params["id"]: 1})

    def param_in_header(req):
        return Response({}, headers={"x-id": req.params["id"]})

    def param_in_f_string(req):
        return Response({"id": f"user {req.params['id']}"})

    def other_params(req, other=None):
        return Response(other.params["id"])

    def missing_return(req):
        if req.params["id"] == "1":
            return Response({})

    def after_complete_if(req):
        if req.params["id"] == "1":
            return Response({})
        else:
            return Response({})
        yield

    def int_comparison(req):
        if req.params["id"] == 1:
            return Response({})
        return Response({})

    def surrogate(req):
        if req.params["id"] == "\ud800":
            return Response({})
        return Response({})

    def surrogate_header(req):
        return Response({}, headers={"x-a": "\ud800"})

    def query_after_if(req):
        if req.params["id"] == "1":
            return Response({})
        user = db.one("SELECT 1")
        return Response(user)

    def query_without_name(req):
        db.one("SELECT 1")
        return Response({})

    def query_in_response(req):
        return Response(db.one("SELECT 1"))

    def two_targets(req):
        a = b = db.one("SELECT 1")
        return Response([a, b])

    def plain_assignment(req):
        user = "1"
        return Response(user)

    def other_db_function(req):
        user = db.execute("SELECT 1")
        return Response(user)

    def dynamic_sql(req):
        user = db.one(f"SELECT {MESSAGE}")
        return Response(user)

    def surrogate_sql(req):
        user = db.one("SELECT '\ud800'")
        return Response(user)

    def int_argument(req):
        user = db.one("SELECT $1", 1)
        return Response(user)

    def query_as_argument(req):
        user = db.one("SELECT 1")
        post = db.one("SELECT $1", user)
        return Response(post)

    def keyword_argument(req):
        user = db.one(sql="SELECT 1")
        return Response(user)

    def unknown_param_in_query(req):
        user = db.one("SELECT $1", req.params["nope"])
        return Response(user)

    def reused_name(req):
        user = db.one("SELECT 1")
        user = db.one("SELECT 2")
        return Response(user)

    def replaced_request(req):
        req = db.one("SELECT 1")
        return Response(req)

    def replaced_response(req):
        Response = db.one("SELECT 1")
        return Response({})

    def shadowed_db(db):
        user = db.one("SELECT 1")
        return Response(user)

    def all_is_none(req):
        users = db.all("SELECT 1")
        if users is None:
            return Response({})
        return Response(users)

    def param_is_none(req):
        if req.params["id"] is None:
            return Response({})
        return Response({})

    def query_equals(req):
        user = db.one("SELECT 1")
        if user == "1":
            return Response({})
        return Response({})

    def query_field(req):
        user = db.one("SELECT 1 AS id")
        return Response(user["id"])

    def query_as_key(req):
        user = db.one("SELECT 1")
        return Response({user: 1})

    def unpacked_query(req):
        user = db.one("SELECT 1")
        return Response({**user})

    def unpacked_list(req):
        users = db.all("SELECT 1")
        return Response([*users])

    def query_in_header(req):
        user = db.one("SELECT 1")
        return Response({}, headers={"x-user": user})

    def other_exception(req):
        raise ValueError("no")

    def exception_class(req):
        raise HTTPException

    def exception_cause(req):
        raise HTTPException(400, "no") from None

    def shadowed_exception(HTTPException):
        raise HTTPException(400, "no")

    def param_in_message(req):
        raise HTTPException(400, req.params["id"])

    class Methods:
        def method(self, req):
            return Response({})

        def __call__(self, req):
            return Response({})

    return [
        (decorated, "direct call"),
        (async_handler, "async"),
        (global_name, "'json' is not an input"),
        (closure, "'captured' is not an input"),
        (request_data, "req.query cannot be compiled: add a typed argument"),
        (request_body, "request.body cannot be compiled: add an argument .* dataclass"),
        (request_query_in_condition, "req.query cannot be compiled"),
        (query_field_in_condition, "'user' can only be used whole"),
        (result_as_condition, "query result can only be"),
        (result_with_not, "query result can only be"),
        (result_length, "query result can only be"),
        (result_choice, "query result can only be"),
        (result_or, "query result can only be"),
        (infinite, "too large for a float"),
        (negative_infinite, "too large for a float"),
        (f_string, "f-strings are not supported yet"),
        (empty_set_call, "`set` cannot be called here"),
        (local_response, "direct call"),
        (shadowed_response, "direct call"),
        (shadowed_status, "status must be"),
        (fake_status, "status must be"),
        (unknown_status, "status must be"),
        (bool_status, "status must be"),
        (out_of_range_status, "status must be"),
        (unpacked_options, "expected Response"),
        (no_data, "expected Response"),
        (header_list, "must be a dict"),
        (header_injection, "invalid value"),
        (header_name, "invalid header name"),
        (server_header, "set by the server"),
        (extra_statement, "may only contain"),
        (unreachable_statement, "never run"),
        (only_docstring, "every path"),
        (plain_dict, "direct call"),
        (no_argument, "needs a return type"),
        (unknown_param, "no parameter 'nope'"),
        (unknown_param_in_condition, "no parameter 'nope'"),
        (param_as_key, "literal"),
        (param_in_header, "literal"),
        (param_in_f_string, "f-strings"),
        (other_params, "'other' is not an input"),
        (missing_return, "every path"),
        (after_complete_if, "never run"),
        (int_comparison, "cannot compare str with int"),
        (surrogate, "Unicode"),
        (surrogate_header, "invalid value"),
        (query_after_if, "before any other statement"),
        (query_without_name, "may only contain"),
        (query_in_response, "`db.one` cannot be called here"),
        (two_targets, "can be assigned"),
        (plain_assignment, "can be assigned"),
        (other_db_function, "can be assigned"),
        (dynamic_sql, "can be assigned"),
        (surrogate_sql, "Unicode"),
        (int_argument, "string literal"),
        (query_as_argument, "a query argument must be"),
        (keyword_argument, "can be assigned"),
        (unknown_param_in_query, "no parameter 'nope'"),
        (reused_name, "already used"),
        (replaced_request, "already used"),
        (replaced_response, "direct call"),
        (shadowed_db, "can be assigned"),
        (all_is_none, "never None"),
        (param_is_none, "never None"),
        (query_equals, "cannot compare Row | None with str"),
        (query_field, "'user' can only be used whole"),
        (query_as_key, "literal"),
        (unpacked_query, "literal"),
        (unpacked_list, "`\\*users` cannot be compiled"),
        (query_in_header, "literal"),
        (other_exception, "HTTPException"),
        (exception_class, "HTTPException"),
        (exception_cause, "HTTPException"),
        (shadowed_exception, "HTTPException"),
        (param_in_message, "literal"),
        (lambda req: Response({}), "`def`"),
        (Methods().method, "plain function"),
        (Methods(), "plain function"),
        (functools.partial(global_name), "plain function"),
    ]


@pytest.mark.parametrize(
    "handler, reason",
    [pytest.param(h, r, id=getattr(h, "__name__", type(h).__name__)) for h, r in rejected_handlers()],
)
def test_unsupported_handler_is_rejected(handler, reason):
    with pytest.raises(CompileError, match=reason):
        compile_one(handler, "/{id}")


@pytest.mark.parametrize("path, reason", [
    ("/files/{name}.txt", "whole segment"),
    ("/{a}{b}", "whole segment"),
    ("/{not-a-param}", "whole segment"),
    ("users", "must start with"),
    ("/\ud800", "not valid Unicode"),
    ("".join(f"/{{p{i}}}" for i in range(17)), "more than 16 parameters"),
    ("/{id}/{id}", "twice"),
])
def test_unsupported_path_is_rejected(path, reason):
    def handler(req):
        return Response({})

    with pytest.raises(CompileError, match=reason) as caught:
        compile_one(handler, path)

    assert (caught.value.file, caught.value.line) == (__file__, handler.__code__.co_firstlineno)


def test_sixteen_params_are_allowed():
    def handler(req):
        return Response({"last": req.params["p15"]})

    compile_one(handler, "".join(f"/{{p{i}}}" for i in range(16)))


def test_queries_ir():
    app = Another()

    @app.post("/users/{id}")
    def get_user(req):
        user = db.one("SELECT id, name FROM users WHERE id = $1", req.params["id"])
        posts = db.all("SELECT title FROM posts WHERE user_id = $1", "7")
        if user is None:
            raise HTTPException(404, "User not found")
        return Response({"user": user, "posts": posts})

    route = json.loads(compile_app(app))["routes"][0]
    assert route["queries"] == [
        {"sql": "SELECT id, name FROM users WHERE id = $1", "mode": "maybe", "args": [{"input": 0}]},
        {"sql": "SELECT title FROM posts WHERE user_id = $1", "mode": "many", "args": [{"lit": "7"}]},
    ]
    assert route["code"] == [
        {"if": {
            "condition": {"is_none": {"query": 0}},
            "then": [{"abort": {"status": 404, "message": "User not found"}}],
            "else": [],
        }},
        {"respond": {"status": 200, "headers": [["content-type", "application/json"]], "body": [
            {"json": "{"}, {"json": '"user":'}, {"query": 0}, {"json": ","}, {"json": '"posts":'}, {"query": 1}, {"json": "}"},
        ]}},
    ]


@pytest.mark.parametrize("function", [db.one, db.all])
def test_db_needs_the_engine(function):
    with pytest.raises(RuntimeError, match="only works in a handler"):
        function("SELECT 1")


def generated_app(tmp_path, lines):
    file = tmp_path / "generated.py"
    file.write_text("\n".join(["def handler(req):", *lines, "    return Response({})"]))
    namespace = {"Response": Response, "db": db}
    exec(compile(file.read_text(), str(file), "exec"), namespace)

    app = Another()
    app.post("/{id}")(namespace["handler"])
    return app


def nested_ifs(count):
    lines = [" " * (4 + i) + f'if req.params["id"] != "{i}":' for i in range(count)]
    return [*lines, " " * (4 + count) + "return Response({'deepest': 1})"]


def elif_chain(count, falls_through):
    lines = []
    for i in range(count):
        lines.append(f'    {"elif" if i else "if"} req.params["id"] == "{i}":')
        if falls_through:
            lines.append('        if req.params["id"] == "x":')
        lines.append(f"            return Response({{'branch': {i}}})")
    return lines


def test_deepest_allowed_nesting(tmp_path):
    app = generated_app(tmp_path, nested_ifs(MAX_NESTED_IFS))

    assert_matches_python(app, "/x", f"/{MAX_NESTED_IFS - 1}")


def test_deepest_allowed_elif_chain_that_falls_through(tmp_path):
    assert_matches_python(generated_app(tmp_path, elif_chain(MAX_NESTED_IFS - 1, falls_through=True)), "/x")


def test_long_elif_chain_that_returns(tmp_path):
    assert_matches_python(generated_app(tmp_path, elif_chain(300, falls_through=False)), "/299", "/x")


@pytest.mark.parametrize("lines", [
    nested_ifs(MAX_NESTED_IFS + 1),
    elif_chain(MAX_NESTED_IFS + 1, falls_through=True),
    elif_chain(1000, falls_through=False),
])
def test_too_much_nesting_is_rejected(tmp_path, lines):
    with pytest.raises(CompileError, match="too long or too deeply nested") as caught:
        compile_app(generated_app(tmp_path, lines))

    assert (caught.value.file, caught.value.line) == (str(tmp_path / "generated.py"), 1)


def test_query_limit(tmp_path):
    lines = [f'    q{i} = db.one("SELECT {i}")' for i in range(17)]
    compile_app(generated_app(tmp_path, lines[:16]))

    with pytest.raises(CompileError, match="more than 16 queries") as caught:
        compile_app(generated_app(tmp_path, lines))

    assert (caught.value.file, caught.value.line) == (str(tmp_path / "generated.py"), 18)
