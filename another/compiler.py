import ast
import inspect
import json
import linecache
import re
from functools import lru_cache

from .another import Another
from .response import Response
from .routing import PARAM_PATTERN
from .status import Status

HEADER_NAME = re.compile(r"[\w!#$%&'*+.^`|~-]+", re.ASCII)
SERVER_HEADERS = {"connection", "content-length", "date", "transfer-encoding"}


class CompileError(Exception):
    def __init__(self, file: str, line: int, reason: str) -> None:
        self.file = file
        self.line = line
        self.reason = reason
        super().__init__(f"{file}:{line}: {reason}")


def compile_app(app) -> str:
    if type(app) is not Another:
        raise error_at(app, f"expected a plain Another app, got {type(app).__name__}")

    if app.middlewares:
        raise error_at(app.middlewares[0], "middlewares are not supported")

    routes = []
    for route in app.router.routes:
        check_path(route)
        routes.append({
            "method": route.method,
            "path": route.path,
            "response": compile_handler(route.handler),
        })

    return json.dumps({"version": 1, "routes": routes})


def error_at(target, reason: str) -> CompileError:
    code = getattr(target, "__code__", None) or getattr(type(target).__call__, "__code__", None)
    if code is None:
        return CompileError("<unknown>", 0, reason)
    return CompileError(code.co_filename, code.co_firstlineno, reason)


def check_path(route) -> None:
    if not route.path.startswith("/"):
        raise error_at(route.handler, f"path {route.path!r} must start with '/'")

    for segment in route.path.split("/"):
        if ("{" in segment or "}" in segment) and not PARAM_PATTERN.fullmatch(segment):
            raise error_at(route.handler, f"path {route.path!r}: a parameter must be a whole segment, like '/{{name}}'")


def compile_handler(handler) -> dict:
    if not inspect.isfunction(handler):
        raise error_at(handler, f"handler must be a plain function, got {handler!r}")

    function = find_function(handler)
    if isinstance(function, ast.AsyncFunctionDef):
        raise error_at(handler, "async handlers are not supported")

    try:
        inspect.signature(handler, follow_wrapped=False).bind("request")
    except TypeError:
        raise error_at(handler, "handler must accept exactly one argument, the request") from None

    def error(node, reason):
        return CompileError(handler.__code__.co_filename, node.lineno, reason)

    def literal(node, name):
        try:
            value = ast.literal_eval(node)
            json.dumps(value)
        except (TypeError, ValueError):
            raise error(node, f"{name} must be a literal that JSON can represent") from None
        return value

    body = function.body
    if ast.get_docstring(function) is not None:
        body = body[1:]
    if not body:
        raise error(function, "handler must return Response(...)")
    if not isinstance(body[0], ast.Return):
        raise error(body[0], "handler may only contain `return Response(...)`")
    if len(body) > 1:
        raise error(body[1], "handler may only contain `return Response(...)`")

    call = body[0].value
    if not isinstance(call, ast.Call) or not refers_to(handler, call.func, Response):
        raise error(body[0], "handler must return a direct call to another's Response")

    options = {keyword.arg: keyword.value for keyword in call.keywords}
    if len(call.args) != 1 or not options.keys() <= {"status", "headers"}:
        raise error(call, "expected Response(<data>, status=..., headers=...)")

    data = literal(call.args[0], "response data")
    status = Status.HTTP_200_OK
    headers = [["content-type", "application/json"]]

    if "status" in options:
        node = options["status"]
        if isinstance(node, ast.Attribute) and refers_to(handler, node.value, Status):
            status = getattr(Status, node.attr, None)
        else:
            status = literal(node, "status")
        if type(status) is not int or not 200 <= status <= 599:
            raise error(node, "status must be Status.X or an integer from 200 to 599")

    if "headers" in options:
        node = options["headers"]
        extra = literal(node, "headers")
        if not isinstance(extra, dict):
            raise error(node, "headers must be a literal dict")
        for key, value in extra.items():
            if not isinstance(key, str) or not HEADER_NAME.fullmatch(key):
                raise error(node, f"invalid header name {key!r}")
            if key.lower() in SERVER_HEADERS:
                raise error(node, f"header {key!r} is set by the server")
            if not str(value).isprintable():
                raise error(node, f"invalid value for header {key!r}")
            headers.append([key, str(value)])

    return {"status": status, "headers": headers, "body": json.dumps(data or {})}


def find_function(handler):
    # inspect.getsource would look through functools.wraps and miss the wrapper.
    code = handler.__code__
    linecache.checkcache(code.co_filename)
    source = "".join(linecache.getlines(code.co_filename, handler.__globals__))
    if not source:
        raise error_at(handler, "handler source code is not available")

    function = functions_by_line(source).get(code.co_firstlineno)
    if function is None or function.name != code.co_name:
        raise error_at(handler, "handler must be defined with `def`")
    return function


@lru_cache
def functions_by_line(source: str) -> dict:
    # A code object's first line is its first decorator, if it has one.
    return {
        min([node.lineno] + [decorator.lineno for decorator in node.decorator_list]): node
        for node in ast.walk(ast.parse(source))
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
    }


def refers_to(handler, node, expected) -> bool:
    if not isinstance(node, ast.Name):
        return False

    code = handler.__code__
    is_local = node.id in code.co_varnames + code.co_freevars
    return not is_local and handler.__globals__.get(node.id) is expected
