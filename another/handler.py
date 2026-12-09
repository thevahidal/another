import ast
import inspect
from dataclasses import is_dataclass
from http import HTTPStatus
from types import NoneType
from typing import get_args, get_origin

from .exceptions import CompileError
from .language import abort
from .source import find_function, find_global, statements
from .types import (
    NO_DEFAULT, SCALARS, SignatureError, check_type, fields_of, is_optional, is_valid_literal, type_name, without_none,
)

NOT_YET = {
    ast.BinOp: "arithmetic is",
    ast.UnaryOp: "arithmetic is",
    ast.BoolOp: "`and` and `or` are",
    ast.Compare: "this comparison is",
    ast.IfExp: "`a if condition else b` is",
    ast.JoinedStr: "f-strings are",
}


class Types:
    """The dataclasses of an app, which the IR refers to by number."""

    def __init__(self) -> None:
        self.items = []
        self.numbers = {}

    def number(self, cls) -> int:
        if cls not in self.numbers:
            fields = [[field.name, self.type(field.type)] for field in fields_of(cls)]
            self.numbers[cls] = len(self.items)
            self.items.append({"name": cls.__name__, "fields": fields})
        return self.numbers[cls]

    def type(self, hint):
        if is_optional(hint):
            return {"optional": self.type(without_none(hint))}
        if get_origin(hint) is list:
            return {"list": self.type(*get_args(hint))}
        return hint.__name__ if hint in SCALARS else {"type": self.number(hint)}

    def new(self, cls, values: list) -> tuple:
        return {"new": {"type": self.number(cls), "values": values}}, cls

    def input(self, item) -> dict:
        ir = {"in": item.source, "name": item.name, "type": self.type(item.type)}
        return ir if item.default is NO_DEFAULT else {**ir, "default": item.default}


class HandlerCompiler:
    def __init__(self, route, types: Types) -> None:
        self.route = route
        self.handler = route.handler
        self.inputs = route.inputs
        self.returns = route.returns
        self.types = types
        # Inputs that cannot be None at this point, or None where no code can run.
        self.not_none = frozenset()

    def compile(self) -> dict:
        function = find_function(self.handler)
        code = self.block(statements(function))
        if self.not_none is not None:
            if self.returns is not NoneType:
                raise self.error(function.body[-1], "every path must end in `return` or `abort`")
            code.append({"return": None})
        return {
            "status": self.route.status,
            "headers": self.route.headers,
            "inputs": [self.types.input(item) for item in self.inputs.items],
            "code": code,
        }

    def error(self, node, reason: str) -> CompileError:
        return CompileError(self.handler.__code__.co_filename, node.lineno, reason)

    def block(self, nodes: list) -> list:
        code = []
        for node in nodes:
            if self.not_none is None:
                raise self.error(node, "this code can never run")
            code += self.statement(node)
        return code

    def statement(self, node) -> list:
        match node:
            case ast.If():
                return self.if_statement(node)
            case ast.Return():
                return [self.return_statement(node)]
            case ast.Expr(value=ast.Call() as call) if find_global(self.handler, call.func) is abort:
                return [self.abort(call)]
            case ast.Raise():
                raise self.error(node, 'write `abort(404, "message")` instead of `raise`')
        raise self.error(node, "handler may only contain `if`, `return` and `abort`")

    def if_statement(self, node) -> list:
        test = self.condition(node.test)
        when_true, when_false = self.facts(node.test)
        before = self.not_none

        self.not_none = before | when_true
        then = self.block(node.body)
        after_then = self.not_none

        self.not_none = before | when_false
        otherwise = self.block(node.orelse)

        if after_then is None:
            # Keeps a long `elif` chain flat.
            return [{"if": {"condition": test, "then": then, "else": []}}, *otherwise]
        self.not_none = after_then if self.not_none is None else after_then & self.not_none
        return [{"if": {"condition": test, "then": then, "else": otherwise}}]

    def facts(self, node) -> tuple:
        """Returns the inputs that are not None if the condition is true, and if it is false."""
        match node:
            case ast.UnaryOp(op=ast.Not(), operand=operand):
                return self.facts(operand)[::-1]
            case ast.Compare(left=left, ops=[ast.Is() | ast.IsNot() as op], comparators=[ast.Constant(value=None)]):
                facts = frozenset(), frozenset([self.input_index(left)])
                return facts if isinstance(op, ast.Is) else facts[::-1]
        return frozenset(), frozenset()

    def return_statement(self, node) -> dict:
        if self.returns is NoneType:
            if node.value is not None and not is_none(node.value):
                raise self.error(node, "the return type is None, so write `return` without a value")
            value = None
        elif node.value is None:
            raise self.error(node, f"expected a value of type {type_name(self.returns)}")
        else:
            value = self.value(node.value, self.returns)
        self.not_none = None
        return {"return": value}

    def abort(self, call) -> dict:
        arguments = self.bind(call, abort)
        status = arguments["status"]
        if not isinstance(status, ast.Constant) or type(status.value) is not int or not 400 <= status.value <= 599:
            raise self.error(call, "the status of `abort` must be an integer from 400 to 599")

        message = arguments.get("message")
        if message is not None:
            if not isinstance(message, ast.Constant) or type(message.value) is not str or not is_valid_literal(message.value):
                raise self.error(call, "the message of `abort` must be a string literal")
            message = message.value
        elif status.value in HTTPStatus:
            message = HTTPStatus(status.value).phrase
        else:
            raise self.error(call, f"{status.value} is not a standard status, so `abort` needs a message")

        self.not_none = None
        return {"abort": {"status": status.value, "message": message}}

    def bind(self, call, function) -> dict:
        """Returns the syntax tree of each argument by name."""
        if any(isinstance(arg, ast.Starred) for arg in call.args) or any(keyword.arg is None for keyword in call.keywords):
            raise self.error(call, "`*` and `**` are not supported in calls")
        try:
            return inspect.signature(function).bind(*call.args, **{item.arg: item.value for item in call.keywords}).arguments
        except TypeError as e:
            raise self.error(call, f"{function.__name__}: {e}") from None

    def condition(self, node) -> dict:
        value, hint = self.infer(node)
        if without_none(hint) is not bool:
            raise self.error(node, f"a condition must be a bool, not {type_name(hint)}: write a comparison")
        return value

    def value(self, node, expected) -> dict:
        """Compiles an expression that must have the expected type."""
        if isinstance(node, ast.List) and get_origin(without_none(expected)) is list:
            [item_type] = get_args(without_none(expected))
            return {"list": [self.value(item, item_type) for item in node.elts]}

        value, hint = self.infer(node)
        if hint != expected and not (is_optional(expected) and hint in (NoneType, without_none(expected))):
            raise self.error(node, f"expected {type_name(expected)}, got {type_name(hint)}")
        return value

    def infer(self, node) -> tuple:
        """Compiles an expression and returns it with its type."""
        match node:
            case ast.Constant(value=None | str() | int()) | ast.UnaryOp(op=ast.USub(), operand=ast.Constant(value=int())):
                return self.literal(node)
            case ast.Name(id=name) if name == self.inputs.body_name:
                fields = [self.input(self.inputs.index(field.name, True)) for field in fields_of(self.inputs.body_class)]
                return self.types.new(self.inputs.body_class, [value for value, _ in fields])
            case ast.Name() | ast.Attribute() if (index := self.input_index(node)) is not None:
                return self.input(index)
            case ast.UnaryOp(op=ast.Not(), operand=operand):
                return {"not": self.condition(operand)}, bool
            case ast.Compare(ops=[ast.Is() | ast.IsNot() | ast.Eq() | ast.NotEq()]):
                return self.comparison(node), bool
            case ast.Call():
                return self.new(node)
            case ast.Dict():
                raise self.error(node, "a dict has no type: make a dataclass and write `Name(...)`")
            case ast.List():
                raise self.error(node, "a list is only supported where the type is `list[...]`")
            case ast.Attribute(value=ast.Name(id=name), attr=attribute) if name == self.inputs.body_name:
                raise self.error(node, f"{self.inputs.body_class.__name__} has no field {attribute!r}")
            case ast.Name(id=name):
                raise self.error(node, f"{name!r} is not an input of this handler")

        if type(node) in NOT_YET:
            raise self.error(node, f"`{ast.unparse(node)}` is valid Python, but {NOT_YET[type(node)]} not supported yet")
        raise self.error(node, f"`{ast.unparse(node)}` cannot be compiled")

    def literal(self, node) -> tuple:
        value = ast.literal_eval(node)
        if value is not None and not is_valid_literal(value):
            raise self.error(node, "string is not valid Unicode, or integer does not fit in 64 bits")
        return {"lit": value}, type(value)

    def input_index(self, node) -> int | None:
        match node:
            case ast.Name(id=name):
                return self.inputs.index(name, in_body=False)
            case ast.Attribute(value=ast.Name(id=body), attr=name) if body == self.inputs.body_name:
                return self.inputs.index(name, in_body=True)
        return None

    def input(self, index: int) -> tuple:
        hint = self.inputs.items[index].type
        return {"input": index}, without_none(hint) if index in self.not_none else hint

    def comparison(self, node) -> dict:
        [op], [right_node] = node.ops, node.comparators
        left, left_type = self.infer(node.left)

        if isinstance(op, (ast.Is, ast.IsNot)):
            if not is_none(right_node):
                raise self.error(node, "`is` only works with None: use `==`")
            if not is_optional(left_type):
                raise self.error(node, "this value is never None")
            test = {"is_none": left}
            return test if isinstance(op, ast.Is) else {"not": test}

        right, right_type = self.infer(right_node)
        if NoneType in (left_type, right_type):
            raise self.error(node, "compare with None using `is None` or `is not None`")
        if without_none(left_type) not in SCALARS or without_none(left_type) != without_none(right_type):
            raise self.error(node, f"cannot compare {type_name(left_type)} with {type_name(right_type)}")
        return {"==" if isinstance(op, ast.Eq) else "!=": [left, right]}

    def new(self, call) -> tuple:
        cls = find_global(self.handler, call.func)
        if not isinstance(cls, type) or not is_dataclass(cls):
            raise self.error(call, f"`{ast.unparse(call.func)}` cannot be called here: only module-level dataclasses can")
        try:
            check_type(cls)
        except SignatureError as e:
            raise self.error(call, str(e)) from None

        arguments = self.bind(call, cls)
        values = [
            self.value(arguments[field.name], field.type) if field.name in arguments else {"lit": field.default}
            for field in fields_of(cls)
        ]
        return self.types.new(cls, values)


def is_none(node) -> bool:
    return isinstance(node, ast.Constant) and node.value is None
