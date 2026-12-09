"""The 0.4 handler syntax, with `req`, `Response` and `db`. It is removed during 0.5."""

import ast
import json
import math

from . import db
from .exceptions import HTTPException
from .expressions import Value
from .handler import HandlerCompiler
from .inputs import MAX_INPUTS, Input
from .response import Response
from .routing import read_headers
from .source import find_function, find_global, statements
from .status import Status
from .types import SignatureError, is_valid_unicode

MAX_QUERIES = 16  # The engine's limit for one handler.
REQUEST_HINTS = {
    "query": "add a typed argument to the handler, like `page: int = 1`",
    "body": "add an argument to the handler whose type is a dataclass, like `body: NewPost`",
}
RESULT_HINT = "a query result can only be returned or compared with `is None`"


class Row:
    """The type of a row from `db`, whose columns are not known."""


class LegacyCompiler(HandlerCompiler):
    def __init__(self, route, types) -> None:
        super().__init__(route, types)
        self.request_name = self.handler.__code__.co_varnames[0]
        self.params = []
        self.queries = []

    def compile(self) -> dict:
        function = find_function(self.handler)
        body = statements(function)
        while body and isinstance(body[0], ast.Assign):
            self.query(body[0])
            body = body[1:]

        code = self.block(body)
        if self.scope is not None:
            raise self.error(function.body[-1], "every path must end in `return` or `raise`")

        inputs = [*self.route.inputs.items, *[Input(name, str, source="path") for name in self.params]]
        if len(inputs) > MAX_INPUTS:
            raise self.error(function, f"more than {MAX_INPUTS} inputs, with `{self.request_name}.params`")
        return {"inputs": [self.types.input(item) for item in inputs], "queries": self.queries, "code": code}

    def query(self, node) -> None:
        match node:
            case ast.Assign(
                targets=[ast.Name(id=name)],
                value=ast.Call(
                    func=ast.Attribute(value=module, attr="one" | "all" as mode),
                    args=[ast.Constant(value=str(sql)), *args],
                    keywords=[],
                ),
            ) if find_global(self.handler, module) is db:
                pass
            case _:
                raise self.error(node, 'only `name = db.one("SQL", ...)` or `name = db.all("SQL", ...)` can be assigned')

        if len(self.queries) == MAX_QUERIES:
            raise self.error(node, f"more than {MAX_QUERIES} queries")
        code = self.handler.__code__
        if name in code.co_varnames[:code.co_argcount + code.co_kwonlyargcount] or name in self.scope.names:
            raise self.error(node, f"name {name!r} is already used")
        if not is_valid_unicode(sql):
            raise self.error(node, "SQL is not valid Unicode")

        arguments = [self.query_argument(arg) for arg in args]
        self.scope.names[name] = Value({"query": len(self.queries)}, Row | None if mode == "one" else list[Row])
        self.queries.append({"sql": sql, "mode": "maybe" if mode == "one" else "many", "args": arguments})

    def query_argument(self, node) -> dict:
        value = self.infer(node).ir
        if "input" not in value and not isinstance(value.get("lit"), str):
            raise self.error(node, 'a query argument must be an input, req.params["name"] or a string literal')
        return value

    def statement(self, node) -> list:
        match node:
            case ast.If():
                return self.if_statement(node)
            case ast.Return():
                return [self.respond(node)]
            case ast.Raise():
                return [self.raise_statement(node)]
            case ast.Assign():
                raise self.error(node, "queries must come before any other statement")
        raise self.error(node, "handler may only contain `if`, `return` and `raise`")

    def infer(self, node) -> Value:
        match node:
            case ast.Subscript(
                value=ast.Attribute(value=ast.Name(id=self.request_name), attr="params"), slice=ast.Constant(value=str(name)),
            ):
                return Value(self.param(node, name), str)
            case ast.Subscript(value=ast.Name(id=name) as result) if self.is_result(result):
                raise self.error(node, f"{name!r} can only be used whole: select just the columns you need and write `{name}`")
            case ast.Subscript(value=value):
                # Gives the reason why the value itself is refused.
                self.infer(value)
            case ast.Attribute(value=ast.Name(id=self.request_name), attr=name) if name in REQUEST_HINTS:
                raise self.error(node, f"{self.request_name}.{name} cannot be compiled: {REQUEST_HINTS[name]}")
            case ast.BoolOp() | ast.IfExp() | ast.Call() if any(map(self.is_result, ast.iter_child_nodes(node))):
                raise self.error(node, RESULT_HINT)
        return super().infer(node)

    def check_truth(self, node, value: Value) -> None:
        if self.is_result(node):
            raise self.error(node, RESULT_HINT)
        super().check_truth(node, value)

    def is_result(self, node) -> bool:
        return isinstance(node, ast.Name) and node.id in self.scope.names and "query" in self.scope.names[node.id].ir

    def param(self, node, name: str) -> dict:
        if name not in self.route.param_names:
            raise self.error(node, f"path {self.route.path!r} has no parameter {name!r}")
        if name not in self.params:
            self.params.append(name)
        return {"input": len(self.route.inputs.items) + self.params.index(name)}

    def respond(self, node) -> dict:
        call = node.value
        if not isinstance(call, ast.Call) or find_global(self.handler, call.func) is not Response:
            raise self.error(node, "handler must return a direct call to another's Response")

        options = {keyword.arg: keyword.value for keyword in call.keywords}
        if len(call.args) != 1 or not options.keys() <= {"status", "headers"}:
            raise self.error(call, "expected Response(<data>, status=..., headers=...)")

        body = self.json(call.args[0])
        status = self.status(options["status"]) if "status" in options else Status.HTTP_200_OK
        headers = self.headers(options["headers"]) if "headers" in options else []
        self.scope = None
        return {"respond": {"status": status, "headers": [["content-type", "application/json"], *headers], "body": body}}

    def json(self, node) -> list:
        """Returns the data as pieces of JSON text and values to write between them."""
        match node:
            case ast.Dict(keys=keys, values=values):
                if not all(isinstance(key, ast.Constant) and isinstance(key.value, str) for key in keys):
                    raise self.error(node, "the keys of response data must be string literals")
                # As in Python, the last of two equal keys wins.
                items = {key.value: value for key, value in zip(keys, values)}
                return self.wrap("{", [[{"json": f"{self.dump(node, key)}:"}, *self.json(value)] for key, value in items.items()], "}")
            case ast.List(elts=items) | ast.Tuple(elts=items):
                return self.wrap("[", [self.json(item) for item in items], "]")
            case ast.Constant(value=float(number)) | ast.UnaryOp(op=ast.USub(), operand=ast.Constant(value=float(number))):
                if not math.isfinite(number):
                    raise self.error(node, "number is too large for a float")
                return [{"json": self.dump(node, ast.literal_eval(node))}]
        return [self.infer(node).ir]

    def wrap(self, start: str, items: list, end: str) -> list:
        parts = [{"json": start}]
        for number, item in enumerate(items):
            parts += [{"json": ","}, *item] if number else item
        return [*parts, {"json": end}]

    def dump(self, node, value) -> str:
        if isinstance(value, str) and not is_valid_unicode(value):
            raise self.error(node, "string is not valid Unicode")
        return json.dumps(value, ensure_ascii=False)

    def raise_statement(self, node) -> dict:
        call = node.exc
        if node.cause or not isinstance(call, ast.Call) or find_global(self.handler, call.func) is not HTTPException:
            raise self.error(node, "only a direct call to another's HTTPException can be raised")
        if call.keywords or len(call.args) not in (1, 2):
            raise self.error(call, "expected HTTPException(<status>, <message>)")

        status = self.status(call.args[0])
        message = self.constant(call.args[1], "message") if len(call.args) == 2 else None
        if not isinstance(message, str | None) or not is_valid_unicode(message or ""):
            raise self.error(call, "message must be a string literal")
        self.scope = None
        return {"abort": {"status": status, "message": HTTPException(status, message).message}}

    def constant(self, node, name: str):
        try:
            return ast.literal_eval(node)
        except (TypeError, ValueError):
            raise self.error(node, f"{name} must be a literal") from None

    def status(self, node) -> int:
        if isinstance(node, ast.Attribute) and find_global(self.handler, node.value) is Status:
            status = getattr(Status, node.attr, None)
        else:
            status = self.constant(node, "status")
        if type(status) is not int or not 200 <= status <= 599:
            raise self.error(node, "status must be Status.X or an integer from 200 to 599")
        return status

    def headers(self, node) -> list:
        try:
            return read_headers(self.constant(node, "headers"))
        except SignatureError as e:
            raise self.error(node, str(e)) from None
