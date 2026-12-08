import functools
import json
import sys
from types import SimpleNamespace

import pytest

from another import Another, Request, Response, Status
from another.__main__ import main
from another.compiler import CompileError, compile_app
from another.testclient import TestClient

MESSAGE = "hello"


class FakeStatus:
    HTTP_200_OK = 201


def build_app():
    app = Another()

    @app.get("/")
    def index(req: Request):
        """Docstrings are fine."""
        return Response({"message": "héllo", "items": [1, 2.5, None, True, -3]})

    @app.post("/users/{id}")
    def create_user(req: Request):
        return Response({"ok": True}, status=Status.HTTP_201_CREATED, headers={"X-Version": 2})

    @app.get("/empty")
    def empty(req):
        return Response([], status=404)

    @app.get("/text")
    def text(req):
        return Response("""first
            indented""", headers={"content-type": "text/plain"})

    return app


def compile_one(handler, path="/"):
    app = Another()
    app.get(path)(handler)
    return json.loads(compile_app(app))["routes"][0]


def test_ir_shape_and_route_order():
    ir = json.loads(compile_app(build_app()))

    assert ir["version"] == 1
    assert [(r["method"], r["path"]) for r in ir["routes"]] == [
        ("GET", "/"), ("POST", "/users/{id}"), ("GET", "/empty"), ("GET", "/text"),
    ]
    assert ir["routes"][1]["response"] == {
        "status": 201,
        "headers": [["content-type", "application/json"], ["X-Version", "2"]],
        "body": '{"ok": true}',
    }


def test_compiled_responses_match_the_python_framework():
    app = build_app()
    client = TestClient(app)

    for route in json.loads(compile_app(app))["routes"]:
        expected = client.request(route["method"], route["path"].replace("{id}", "42"))
        compiled = route["response"]

        assert compiled["status"] == expected.status_code
        assert dict(compiled["headers"]) == expected.headers
        assert compiled["body"].encode() == expected.body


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
        return Response({"message": MESSAGE})

    def closure(req):
        return Response({"message": captured})

    def request_data(req):
        return Response(req.query)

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

    class Methods:
        def method(self, req):
            return Response({})

        def __call__(self, req):
            return Response({})

    return [
        (decorated, "direct call"),
        (async_handler, "async"),
        (global_name, "literal"),
        (closure, "literal"),
        (request_data, "literal"),
        (f_string, "literal"),
        (empty_set_call, "literal"),
        (local_response, "direct call"),
        (shadowed_response, "direct call"),
        (shadowed_status, "status must be"),
        (fake_status, "status must be"),
        (unknown_status, "status must be"),
        (bool_status, "status must be"),
        (out_of_range_status, "status must be"),
        (unpacked_options, "expected Response"),
        (no_data, "expected Response"),
        (header_list, "literal dict"),
        (header_injection, "invalid value"),
        (header_name, "invalid header name"),
        (server_header, "set by the server"),
        (extra_statement, "may only contain"),
        (unreachable_statement, "may only contain"),
        (only_docstring, "must return"),
        (plain_dict, "direct call"),
        (no_argument, "one argument"),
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
        compile_one(handler)


@pytest.mark.parametrize("path", ["/files/{name}.txt", "/{a}{b}", "/{not-a-param}", "users"])
def test_unsupported_path_is_rejected(path):
    def handler(req):
        return Response({})

    with pytest.raises(CompileError, match="path"):
        compile_one(handler, path)


def test_middleware_is_rejected():
    app = build_app()

    @app.use()
    def middleware(req):
        return req

    with pytest.raises(CompileError, match="middlewares") as caught:
        compile_app(app)

    assert caught.value.line == middleware.__code__.co_firstlineno


def test_app_subclass_is_rejected():
    class CustomApp(Another):
        pass

    with pytest.raises(CompileError, match="plain Another app"):
        compile_app(CustomApp())


def test_run_passes_the_compiled_app_to_the_engine(monkeypatch):
    app = build_app()
    calls = []
    monkeypatch.setitem(sys.modules, "another_engine", SimpleNamespace(serve=lambda *args: calls.append(args)))
    monkeypatch.setitem(sys.modules, "fake_app", SimpleNamespace(app=app))
    monkeypatch.setattr(sys, "argv", ["another", "run", "fake_app:app", "--port", "9000"])

    main()

    assert calls == [(compile_app(app), "127.0.0.1", 9000, 0)]


def test_run_reports_compile_errors(monkeypatch):
    monkeypatch.setattr(sys, "argv", ["another", "run", "fake_app:app"])
    monkeypatch.setitem(sys.modules, "fake_app", SimpleNamespace(app=None))

    with pytest.raises(SystemExit, match="Cannot compile fake_app:app"):
        main()
