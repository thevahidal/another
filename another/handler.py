import ast
from dataclasses import replace
from http import HTTPStatus
from types import NoneType

from .expressions import ExpressionCompiler, Scope, Types, Value
from .language import abort
from .source import find_function, find_global, statements
from .types import type_name


class HandlerCompiler(ExpressionCompiler):
    """Compiles the statements of a handler. The scope is None where no code can run."""

    def __init__(self, route, types: Types) -> None:
        super().__init__(route, types)
        self.route = route
        self.returns = route.returns
        # The number and type of each name.
        self.locals = {}

    def compile(self) -> dict:
        function = find_function(self.handler)
        code = self.block(statements(function))
        if self.scope is not None:
            if self.returns is not NoneType:
                raise self.error(function.body[-1], "every path must end in `return` or `abort`")
            code.append({"return": None})
        return {
            "status": self.route.status,
            "headers": self.route.headers,
            "inputs": [self.types.input(item) for item in self.route.inputs.items],
            "locals": len(self.locals),
            "code": code,
        }

    def block(self, nodes: list) -> list:
        code = []
        for node in nodes:
            if self.scope is None:
                raise self.error(node, "this code can never run")
            code += self.statement(node)
        return code

    def statement(self, node) -> list:
        match node:
            case ast.Assign(targets=[ast.Name(id=name)], value=value):
                return self.assign(node, name, self.infer(value))
            case ast.If():
                return self.if_statement(node)
            case ast.Return():
                return [self.return_statement(node)]
            case ast.Expr(value=ast.Call() as call) if find_global(self.handler, call.func) is abort:
                return [self.abort(call)]
            case ast.Raise():
                raise self.error(node, 'write `abort(404, "message")` instead of `raise`')
            case ast.Assign() | ast.AnnAssign() | ast.AugAssign():
                raise self.error(node, "an assignment must look like `name = value`, with a new name")
        raise self.error(node, "handler may only contain `name = value`, `if`, `return` and `abort`")

    def assign(self, node, name: str, value: Value) -> list:
        if name in self.scope.names:
            raise self.error(node, f"{name!r} already has a value: use a new name")

        # Both branches of an `if` use the same local.
        number, hint = self.locals.get(name, (len(self.locals), value.type))
        self.locals[name] = number, self.join(node, hint, value.type)
        self.scope = replace(self.scope, names={**self.scope.names, name: Value({"local": number}, value.type)})
        return [{"let": {"local": number, "value": value.ir}}]

    def if_statement(self, node) -> list:
        test = self.condition(node.test)
        with self.knowing(test.when_true):
            then = self.block(node.body)
            after_then = self.scope
        with self.knowing(test.when_false):
            otherwise = self.block(node.orelse)
            after_else = self.scope
        self.scope = self.merge(node, after_then, after_else)

        if after_then is None:
            # Keeps a long `elif` chain flat.
            return [{"if": {"condition": test.ir, "then": then, "else": []}}, *otherwise]
        return [{"if": {"condition": test.ir, "then": then, "else": otherwise}}]

    def merge(self, node, left: Scope | None, right: Scope | None) -> Scope | None:
        if left is None or right is None:
            return left or right

        names = {}
        for name in left.names | right.names:
            a, b = left.names.get(name), right.names.get(name)
            names[name] = replace(a, type=self.join(node, a.type, b.type)) if a and b else None
        return Scope(names, left.not_none & right.not_none)

    def return_statement(self, node) -> dict:
        if self.returns is NoneType:
            if not isinstance(node.value, ast.Constant | None) or (node.value and node.value.value is not None):
                raise self.error(node, "the return type is None, so write `return` without a value")
            value = None
        elif node.value is None:
            raise self.error(node, f"expected a value of type {type_name(self.returns)}")
        else:
            value = self.value(node.value, self.returns)
        self.scope = None
        return {"return": value}

    def abort(self, call) -> dict:
        arguments = {name: self.infer(node).ir.get("lit") for name, node in self.bind(call, abort).items()}
        status = arguments["status"]
        if type(status) is not int or not 400 <= status <= 599:
            raise self.error(call, "the status of `abort` must be a constant integer from 400 to 599")
        if "message" in arguments:
            message = arguments["message"]
            if type(message) is not str:
                raise self.error(call, "the message of `abort` must be a constant string")
        elif status in HTTPStatus:
            message = HTTPStatus(status).phrase
        else:
            raise self.error(call, f"{status} is not a standard status, so `abort` needs a message")

        self.scope = None
        return {"abort": {"status": status, "message": message}}
