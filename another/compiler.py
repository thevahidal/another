import ast
import copy
import inspect
import json
import linecache
import re
from functools import lru_cache
from uuid import uuid4

from . import db
from .another import Another
from .exceptions import HTTPException
from .inputs import InputError, is_valid_literal, is_valid_unicode
from .response import Response
from .routing import PARAM_PATTERN
from .status import Status

HEADER_NAME = re.compile(r"[\w!#$%&'*+.^`|~-]+", re.ASCII)
SERVER_HEADERS = {"connection", "content-length", "date", "transfer-encoding"}
MAX_PARAMS = 16  # Same as MAX_PARAMS in engine/src/compiler.rs.
MAX_QUERIES = 16  # The engine's limit for one handler.
MAX_NESTED_IFS = 32  # The engine rejects JSON nested 128 levels deep; each `if` adds 3.
VALUE_MARK = uuid4().hex
REQUEST_HINTS = {
    "query": "add a typed argument to the handler, like `page: int = 1`",
    "body": "add an argument to the handler whose type is a dataclass, like `body: NewPost`",
}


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
        try:
            compiled = HandlerCompiler(route).compile()
        except RecursionError:
            raise error_at(route.handler, "handler is too long or too deeply nested") from None
        routes.append({"method": route.method, "path": route.path, **compiled})

    return json.dumps({"version": 4, "routes": routes})


def error_at(target, reason: str) -> CompileError:
    code = getattr(target, "__code__", None) or getattr(type(target).__call__, "__code__", None)
    if code is None:
        return CompileError("<unknown>", 0, reason)
    return CompileError(code.co_filename, code.co_firstlineno, reason)


def check_path(route) -> None:
    if not route.path.startswith("/"):
        raise error_at(route.handler, f"path {route.path!r} must start with '/'")
    if not is_valid_unicode(route.path):
        raise error_at(route.handler, f"path {route.path!r} is not valid Unicode")
    if len(route.param_names) > MAX_PARAMS:
        raise error_at(route.handler, f"path {route.path!r} has more than {MAX_PARAMS} parameters")

    for segment in route.path.split("/"):
        if ("{" in segment or "}" in segment) and not PARAM_PATTERN.fullmatch(segment):
            raise error_at(route.handler, f"path {route.path!r}: a parameter must be a whole segment, like '/{{name}}'")


class HandlerCompiler:
    def __init__(self, route) -> None:
        self.route = route
        self.handler = route.handler
        self.path = route.path
        self.param_names = route.param_names
        self.queries = []
        self.query_names = []

    def compile(self) -> dict:
        handler = self.handler
        if not inspect.isfunction(handler):
            raise error_at(handler, f"handler must be a plain function, got {handler!r}")

        function = find_function(handler)
        if isinstance(function, ast.AsyncFunctionDef):
            raise error_at(handler, "async handlers are not supported")

        if self.request_name() is None:
            raise error_at(handler, "handler must accept the request as its first argument")
        try:
            self.inputs = self.route.inputs
        except InputError as e:
            raise error_at(handler, str(e)) from None

        body = function.body
        if ast.get_docstring(function) is not None:
            body = body[1:]

        while body and isinstance(body[0], ast.Assign):
            self.query(body[0])
            body = body[1:]

        code = self.block(body)
        if not always_returns(code):
            raise self.error(function.body[-1], "every path must end in `return` or `raise`")
        return {"inputs": [input_ir(item) for item in self.inputs.items], "queries": self.queries, "code": code}

    def error(self, node, reason: str) -> CompileError:
        return CompileError(self.handler.__code__.co_filename, node.lineno, reason)

    def request_name(self):
        code = self.handler.__code__
        return code.co_varnames[0] if code.co_argcount else None

    def query(self, node) -> None:
        match node:
            case ast.Assign(
                targets=[ast.Name(id=name)],
                value=ast.Call(
                    func=ast.Attribute(value=module, attr="one" | "all" as mode),
                    args=[ast.Constant(value=str(sql)), *args],
                    keywords=[],
                ),
            ) if refers_to(self.handler, module, db):
                pass
            case _:
                raise self.error(node, 'only `name = db.one("SQL", ...)` or `name = db.all("SQL", ...)` can be assigned')

        if len(self.queries) == MAX_QUERIES:
            raise self.error(node, f"more than {MAX_QUERIES} queries")
        code = self.handler.__code__
        arguments = code.co_varnames[:code.co_argcount + code.co_kwonlyargcount]
        if name in arguments or name in self.query_names:
            raise self.error(node, f"name {name!r} is already used")
        if not is_valid_unicode(sql):
            raise self.error(node, "SQL is not valid Unicode")

        self.queries.append({"sql": sql, "mode": mode, "args": [self.query_argument(arg) for arg in args]})
        self.query_names.append(name)

    def unsupported(self, node, reason: str) -> CompileError:
        """Says what to write instead of common mistakes, or gives the reason."""
        for child in ast.walk(node):
            match child:
                case ast.Attribute(value=ast.Name(id=name), attr=attribute) if name == self.request_name():
                    if attribute in REQUEST_HINTS:
                        return self.error(child, f"{name}.{attribute} cannot be compiled: {REQUEST_HINTS[attribute]}")
                case ast.Subscript(value=ast.Name(id=name)) if name in self.query_names:
                    return self.error(
                        child, f"{name!r} can only be used whole: select just the columns you need and write `{name}`",
                    )
        return self.error(node, reason)

    def block(self, statements, depth: int = 0) -> list:
        code = []
        for statement in statements:
            if always_returns(code):
                raise self.error(statement, "this code can never run")

            if isinstance(statement, ast.If):
                code += self.if_statement(statement, depth)
            elif isinstance(statement, ast.Return):
                code.append(self.return_statement(statement))
            elif isinstance(statement, ast.Raise):
                code.append(self.raise_statement(statement))
            elif isinstance(statement, ast.Assign):
                raise self.error(statement, "queries must come before any other statement")
            else:
                raise self.error(statement, "handler may only contain `if`, `return` and `raise`")
        return code

    def if_statement(self, node, depth: int) -> list:
        if depth == MAX_NESTED_IFS:
            raise self.error(node, f"more than {MAX_NESTED_IFS} nested `if`s (`elif` counts if an earlier branch may not return)")

        test, opposite = self.condition(node.test)
        then = self.block(node.body, depth + 1)
        otherwise = self.block(node.orelse, depth if always_returns(then) else depth + 1)
        code = [{"if": {**test, "then": then}}]

        # The IR has no else: what follows an `if` that returns already is one.
        if otherwise and not always_returns(then):
            otherwise = [{"if": {**opposite, "then": otherwise}}]
        return code + otherwise

    def condition(self, node) -> tuple:
        """Returns the condition and its opposite."""
        match node:
            case ast.UnaryOp(op=ast.Not(), operand=flag) if self.input_type(flag) is bool:
                equal, different = comparison(self.value(flag), {"lit": True})
                return different, equal

            case ast.Name() | ast.Attribute() if self.input_type(node) is bool:
                return comparison(self.value(node), {"lit": True})

            case ast.Compare(ops=[ast.Eq() | ast.NotEq() as op], comparators=[right_node]):
                left, left_type = self.operand(node.left)
                right, right_type = self.operand(right_node)
                if left_type is not right_type:
                    raise self.error(node, f"cannot compare {left_type.__name__} with {right_type.__name__}")
                equal, different = comparison(left, right)
                return (equal, different) if isinstance(op, ast.Eq) else (different, equal)

            case ast.Compare(ops=[ast.Is() | ast.IsNot() as op], comparators=[ast.Constant(value=None)]):
                value = self.value(node.left)
                if value is not None and "param" not in value:
                    if not self.can_be_none(value):
                        raise self.error(node, "this value is never None")
                    negate = isinstance(op, ast.IsNot)
                    return {"is_none": value, "negate": negate}, {"is_none": value, "negate": not negate}

        raise self.error(node, "condition must be a single `==` or `!=`, a bool input, or `is None` on a db.one result or input")

    def can_be_none(self, value: dict) -> bool:
        if "query" in value:
            return self.queries[value["query"]]["mode"] == "one"
        return self.inputs.items[value["input"]].nullable

    def value(self, node):
        """Returns the IR of a param, input or query result, or None for anything else."""
        param = self.param_name(node)
        if param is not None:
            return {"param": param}

        match node:
            case ast.Name(id=name) if name in self.query_names:
                return {"query": self.query_names.index(name)}
            case ast.Name(id=name):
                is_body = False
            case ast.Attribute(value=ast.Name(id=body), attr=name) if body == self.inputs.body_name:
                is_body = True
            case _:
                return None

        for index, item in enumerate(self.inputs.items):
            if item.name == name and (item.source == "body") == is_body:
                return {"input": index}
        return None

    def input_type(self, node):
        value = self.value(node)
        return self.inputs.items[value["input"]].type if value and "input" in value else None

    def operand(self, node) -> tuple:
        """Returns the operand and its type."""
        value = self.value(node)
        if value is not None and "query" not in value:
            return value, self.input_type(node) or str

        try:
            literal = ast.literal_eval(node)
        except (TypeError, ValueError):
            literal = None
        if type(literal) not in (str, int, bool):
            raise self.unsupported(node, 'expected an input, req.params["name"] or a str, int or bool literal')
        if not is_valid_literal(literal):
            raise self.error(node, "string is not valid Unicode, or integer does not fit in 64 bits")
        return {"lit": literal}, type(literal)

    def query_argument(self, node) -> dict:
        operand, _ = self.operand(node)
        if "lit" in operand and not isinstance(operand["lit"], str):
            raise self.error(node, 'a query argument must be an input, req.params["name"] or a string literal')
        return operand

    def param_name(self, node):
        match node:
            case ast.Subscript(
                value=ast.Attribute(value=ast.Name(id=name), attr="params"),
                slice=ast.Constant(value=str(param)),
            ) if name == self.request_name():
                if param not in self.param_names:
                    raise self.error(node, f"path {self.path!r} has no parameter {param!r}")
                return param
        return None

    def return_statement(self, node) -> dict:
        call = node.value
        if not isinstance(call, ast.Call) or not refers_to(self.handler, call.func, Response):
            raise self.error(node, "handler must return a direct call to another's Response")

        options = {keyword.arg: keyword.value for keyword in call.keywords}
        if len(call.args) != 1 or not options.keys() <= {"status", "headers"}:
            raise self.error(call, "expected Response(<data>, status=..., headers=...)")

        body = self.body(call.args[0])
        status = self.status(options["status"]) if "status" in options else Status.HTTP_200_OK
        headers = self.headers(options["headers"]) if "headers" in options else []
        return response(status, body, headers)

    def raise_statement(self, node) -> dict:
        call = node.exc
        if node.cause or not isinstance(call, ast.Call) or not refers_to(self.handler, call.func, HTTPException):
            raise self.error(node, "only a direct call to another's HTTPException can be raised")
        if call.keywords or len(call.args) not in (1, 2):
            raise self.error(call, "expected HTTPException(<status>, <message>)")

        status = self.status(call.args[0])
        message = self.literal(call.args[1], "message") if len(call.args) == 2 else None
        error = HTTPException(status, message)
        return response(status, [{"lit": json.dumps({"error": error.message})}])

    def literal(self, node, name: str):
        try:
            value = ast.literal_eval(node)
            json.dumps(value)
        except (TypeError, ValueError):
            raise self.error(node, f"{name} must be a literal that JSON can represent") from None
        return value

    def body(self, node) -> list:
        # The tree is cached and shared by routes, so change a copy.
        marker = ValueMarker(self)
        marked = marker.visit(copy.deepcopy(node))
        try:
            text = json.dumps(self.literal(marked, "response data") or {})
        except CompileError:
            raise self.unsupported(
                node, 'response data can only contain JSON literals, inputs, req.params["name"] and whole query results',
            ) from None

        # Splitting on a captured group puts the marker indexes at odd positions.
        pieces = re.split(f'"{VALUE_MARK}(\\d+)"', text)
        return [
            marker.parts[int(piece)] if i % 2 else {"lit": piece}
            for i, piece in enumerate(pieces)
            if piece
        ]

    def status(self, node) -> int:
        if isinstance(node, ast.Attribute) and refers_to(self.handler, node.value, Status):
            status = getattr(Status, node.attr, None)
        else:
            status = self.literal(node, "status")
        if type(status) is not int or not 200 <= status <= 599:
            raise self.error(node, "status must be Status.X or an integer from 200 to 599")
        return status

    def headers(self, node) -> list:
        headers = self.literal(node, "headers")
        if not isinstance(headers, dict):
            raise self.error(node, "headers must be a literal dict")

        for key, value in headers.items():
            if not isinstance(key, str) or not HEADER_NAME.fullmatch(key):
                raise self.error(node, f"invalid header name {key!r}")
            if key.lower() in SERVER_HEADERS:
                raise self.error(node, f"header {key!r} is set by the server")
            if not str(value).isprintable():
                raise self.error(node, f"invalid value for header {key!r}")
        return [[key, str(value)] for key, value in headers.items()]


class ValueMarker(ast.NodeTransformer):
    """Replaces each param, input and query result with a marker string."""

    def __init__(self, compiler: HandlerCompiler) -> None:
        self.compiler = compiler
        self.parts = []

    def visit(self, node):
        part = self.compiler.value(node)
        if part is None:
            return super().visit(node)
        self.parts.append(part)
        return ast.copy_location(ast.Constant(f"{VALUE_MARK}{len(self.parts) - 1}"), node)

    def visit_Dict(self, node):
        node.values = [self.visit(value) for value in node.values]
        return node


def input_ir(item) -> dict:
    ir = {
        "in": item.source,
        "name": item.name,
        "type": item.type.__name__,
        "nullable": item.nullable,
        "required": item.required,
    }
    return ir if item.required else {**ir, "default": item.default}


def comparison(left: dict, right: dict) -> tuple:
    sides = {"left": left, "right": right}
    return {**sides, "op": "=="}, {**sides, "op": "!="}


def response(status: int, body: list, headers: list = []) -> dict:
    return {"return": {
        "status": status,
        "headers": [["content-type", "application/json"], *headers],
        "body": body,
    }}


def always_returns(code: list) -> bool:
    return bool(code) and "return" in code[-1]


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
