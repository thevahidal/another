import ast
import inspect
from contextlib import contextmanager
from dataclasses import dataclass, field, is_dataclass, replace
from datetime import date, datetime
from decimal import Decimal
from types import NoneType
from typing import get_args, get_origin
from uuid import UUID

from .exceptions import CompileError
from .db import execute, many, maybe, one
from .orm import parse_chain
from .source import changed_globals, find_global
from .types import (
    NAMES, NO_DEFAULT, SCALARS, SignatureError, base, check_type, fields_of, is_literal, is_optional, is_scalar,
    is_valid_literal, type_name, without_none,
)

ARITHMETIC = {ast.Add: "+", ast.Sub: "-", ast.Mult: "*", ast.FloorDiv: "//", ast.Mod: "%"}
EQUALITY = {ast.Eq: "==", ast.NotEq: "!="}
ORDER = {ast.Lt: "<", ast.LtE: "<=", ast.Gt: ">", ast.GtE: ">="}
ORDERED = (int, str, float, date, datetime)
# Larger ints would not compare with a float as Python compares them.
EXACT_FLOAT = 2**53
NOTHING = frozenset()


class Types:
    """The dataclasses of an app, which the IR refers to by number."""

    def __init__(self) -> None:
        self.items = []
        self.numbers = {}
        # The Models whose tables the native database creates.
        self.tables = {}

    def number(self, cls) -> int:
        if cls not in self.numbers:
            fields = [
                [field.name, self.type(field.type), *([] if field.default is NO_DEFAULT else [field.default])]
                for field in fields_of(cls)
            ]
            checks = [field.check for field in fields_of(cls)]
            self.numbers[cls] = len(self.items)
            self.items.append({"name": cls.__name__, "fields": fields, **({"checks": checks} if any(checks) else {})})
        return self.numbers[cls]

    def type(self, hint):
        if is_optional(hint):
            return {"optional": self.type(without_none(hint))}
        if get_origin(hint) is list:
            return {"list": self.type(*get_args(hint))}
        if is_literal(hint):
            return {"choice": list(get_args(hint))}
        if hint in SCALARS:
            return NAMES.get(hint, hint.__name__)
        return {"type": self.number(hint)}

    def new(self, cls, values: list) -> "Value":
        return Value({"new": {"type": self.number(cls), "values": values}}, cls)

    def input(self, item) -> dict:
        ir = {"in": item.source, "name": item.wire or item.name, "type": self.type(item.type)}
        if item.check:
            ir["check"] = item.check
        return ir if item.default is NO_DEFAULT else {**ir, "default": item.default}


@dataclass
class Value:
    ir: dict
    type: object
    # What is not None if this value is true, and if it is false.
    when_true: frozenset = NOTHING
    when_false: frozenset = NOTHING


@dataclass
class Scope:
    """What is known at one point of a handler."""

    # A name is None if it has no value on some path to this point.
    names: dict = field(default_factory=dict)
    not_none: frozenset = NOTHING


class ExpressionCompiler:
    def __init__(self, route, types: Types) -> None:
        self.handler = route.handler
        self.types = types
        self.scope = Scope()

        fields = {}
        for index, item in enumerate(route.inputs.items):
            target = fields if item.source == "body" else self.scope.names
            target[item.name] = Value({"input": index}, item.type)
        if route.inputs.body_class:
            values = [value.ir for value in fields.values()]
            self.scope.names[route.inputs.body_name] = types.new(route.inputs.body_class, values)

    def error(self, node, reason: str) -> CompileError:
        return CompileError(self.handler.__code__.co_filename, node.lineno, reason)

    @contextmanager
    def knowing(self, not_none: frozenset):
        before = self.scope
        self.scope = replace(before, not_none=before.not_none | not_none)
        yield
        self.scope = before

    def value(self, node, expected) -> dict:
        """Compiles an expression that must have the expected type."""
        match node:
            case ast.List(elts=items) if get_origin(without_none(expected)) is list:
                [item_type] = get_args(without_none(expected))
                return {"list": [self.value(item, item_type) for item in items]}
            case ast.IfExp():
                return self.choice(node, lambda branch: self.value(branch, expected))

        return self.expect(node, self.infer(node), expected)

    def expect(self, node, value: Value, expected) -> dict:
        given, wanted = value.type, without_none(expected)
        if given == expected or (is_optional(expected) and given in (NoneType, wanted)):
            return value.ir
        if is_literal(given) and wanted is str:
            return value.ir
        if is_literal(wanted) and value.ir.get("lit") in get_args(wanted) and given is str:
            return value.ir
        raise self.error(node, f"expected {type_name(expected)}, got {type_name(given)}")

    def condition(self, node) -> Value:
        """Compiles an expression of which only the truth matters."""
        match node:
            case ast.BoolOp():
                return self.and_or(node, self.condition)
            case ast.UnaryOp(op=ast.Not(), operand=operand):
                value = self.condition(operand)
                return Value({"not": value.ir}, bool, value.when_false, value.when_true)

        value = self.infer(node)
        self.check_truth(node, value)
        return replace(value, type=bool)

    def check_truth(self, node, value: Value) -> None:
        if is_dataclass(value.type):
            raise self.error(node, f"{type_name(value.type)} is always true here")
        if without_none(value.type) in (date, datetime, UUID):
            raise self.error(node, f"say what you mean about this {type_name(without_none(value.type))}, like `is None` or `== ...`")

    def infer(self, node) -> Value:
        """Compiles an expression and finds its type."""
        match node:
            case ast.Constant(value=None | str() | int() | float() as value):
                return self.literal(node, value)
            case ast.UnaryOp(op=ast.USub(), operand=ast.Constant(value=value)) if type(value) in (int, float):
                return self.literal(node, -value)
            case ast.Name():
                return self.name(node)
            case ast.Attribute(value=ast.Name() | ast.Attribute()):
                return self.attribute(node)
            case ast.UnaryOp(op=ast.Not()):
                return self.condition(node)
            case ast.UnaryOp(op=ast.USub(), operand=operand):
                value = self.infer(operand)
                if value.type is float:
                    # Unlike `0.0 - x`, this keeps -0.0 as Python does.
                    return self.arithmetic(node, "*", Value({"lit": -1.0}, float), value)
                return self.arithmetic(node, "-", Value({"lit": 0}, int), value)
            case ast.BinOp(left=left, op=op, right=right) if type(op) in ARITHMETIC:
                return self.arithmetic(node, ARITHMETIC[type(op)], self.infer(left), self.infer(right))
            case ast.BinOp(op=ast.Div()):
                raise self.error(node, "`/` is not supported yet: use `//` for ints, or `*` with a float")
            case ast.BoolOp():
                return self.and_or(node, self.infer)
            case ast.Compare():
                return self.comparison(node)
            case ast.IfExp():
                values = []
                ir = self.choice(node, lambda branch: values.append(self.infer(branch)) or values[-1].ir)
                return Value(ir, self.join(node, values[0].type, values[1].type))
            case ast.Call():
                return self.call(node)
            case ast.Dict():
                raise self.error(node, "a dict has no type: make a dataclass and write `Name(...)`")
            case ast.List():
                raise self.error(node, "a list is only supported where the type is `list[...]`")
            case ast.JoinedStr():
                raise self.error(node, f"`{ast.unparse(node)}` is valid Python, but f-strings are not supported yet")
        raise self.error(node, f"`{ast.unparse(node)}` cannot be compiled")

    def literal(self, node, value) -> Value:
        if value is not None and not is_valid_literal(value):
            raise self.error(node, "string is not valid Unicode, integer does not fit in 64 bits, or float is not finite")
        return Value({"lit": value}, type(value))

    def name(self, node) -> Value:
        if node.id in self.scope.names:
            value = self.scope.names[node.id]
            if value is None:
                raise self.error(node, f"{node.id!r} does not have a value on every path to this line")
            return self.read(value)

        constant = find_global(self.handler, node)
        if node.id in changed_globals(self.handler):
            raise self.error(node, f"{node.id!r} is changed with `global` in its module, so it is not a constant")
        if type(constant) not in (str, int, bool, float):
            raise self.error(node, f"{node.id!r} is not an input, a name assigned before, or a module-level str, int, bool or float")
        return self.literal(node, constant)

    def attribute(self, node) -> Value:
        value = self.infer(node.value)
        if is_optional(value.type):
            raise self.error(node, f"`{ast.unparse(node.value)}` can be None here: check it first")
        if not is_dataclass(value.type):
            raise self.error(node, f"`{ast.unparse(node)}` cannot be compiled")
        for number, field in enumerate(fields_of(value.type)):
            if field.name == node.attr:
                # Only the body is not in a local.
                ir = value.ir["new"]["values"][number] if "new" in value.ir else {"field": [value.ir, number]}
                return self.read(Value(ir, field.type))
        raise self.error(node, f"{value.type.__name__} has no field {node.attr!r}")

    def read(self, value: Value) -> Value:
        """Adds what is known about None to a name or field."""
        if not is_optional(value.type):
            return value
        key = str(value.ir)
        if key in self.scope.not_none:
            return Value(value.ir, without_none(value.type))
        return replace(value, when_true=frozenset([key]))

    def join(self, node, left, right):
        """Returns the type of a value that is one of two."""
        if not can_join(left, right):
            raise self.error(node, f"this can be {type_name(left)} or {type_name(right)}: use one type")
        if left == right:
            return left
        return ({without_none(left), without_none(right)} - {NoneType}).pop() | None

    def choice(self, node, compile_branch) -> dict:
        test = self.condition(node.test)
        with self.knowing(test.when_true):
            then = compile_branch(node.body)
        with self.knowing(test.when_false):
            otherwise = compile_branch(node.orelse)
        return {"if": [test.ir, then, otherwise]}

    def and_or(self, node, compile_operand) -> Value:
        """As in Python, the result is one of the operands."""
        first_node, *others = node.values
        first = compile_operand(first_node)
        is_and = isinstance(node.op, ast.And)
        rest = others[0] if len(others) == 1 else ast.copy_location(ast.BoolOp(node.op, others), node)
        with self.knowing(first.when_true if is_and else first.when_false):
            second = compile_operand(rest)

        self.check_truth(node, first)
        if is_and:
            hint = self.join(node, first.type, second.type)
            when_true = first.when_true | second.when_true
            when_false = first.when_false & (first.when_true | second.when_false)
        else:
            hint = self.join(node, without_none(first.type), second.type)
            when_true = first.when_true & (first.when_false | second.when_true)
            when_false = first.when_false | second.when_false
        return Value({"and" if is_and else "or": [first.ir, second.ir]}, hint, when_true, when_false)

    def comparison(self, node) -> Value:
        match node:
            case ast.Compare(left=left, ops=[ast.Is() | ast.IsNot() as op], comparators=[ast.Constant(value=None)]):
                value = self.infer(left)
                if not is_optional(value.type):
                    raise self.error(node, "this value is never None")
                test = {"is_none": value.ir}
                known = frozenset([str(value.ir)])
                if isinstance(op, ast.Is):
                    return Value(test, bool, when_false=known)
                return Value({"not": test}, bool, when_true=known)

        values = floats([self.infer(operand) for operand in [node.left, *node.comparators]])
        *tests, test = [self.compare(node, op, *pair) for op, pair in zip(node.ops, zip(values, values[1:]))]
        for earlier in reversed(tests):
            test = {"and": [earlier, test]}
        return Value(test, bool)

    def compare(self, node, op, left: Value, right: Value) -> dict:
        if isinstance(op, (ast.Is, ast.IsNot)):
            raise self.error(node, "`is` only works with None: use `==`")
        if type(op) not in EQUALITY | ORDER:
            raise self.error(node, "`in` is not supported yet")
        if type(op) in ORDER:
            self.check_operands(node, ORDERED, left, right)
            return {ORDER[type(op)]: [left.ir, right.ir]}

        if NoneType in (left.type, right.type):
            raise self.error(node, "compare with None using `is None` or `is not None`")
        kind = base(without_none(left.type))
        if not is_scalar(kind) or kind != base(without_none(right.type)):
            raise self.error(node, f"cannot compare {type_name(left.type)} with {type_name(right.type)}")
        return {EQUALITY[type(op)]: [left.ir, right.ir]}

    def arithmetic(self, node, operator: str, left: Value, right: Value) -> Value:
        if operator == "+" and str in (left.type, right.type):
            raise self.error(node, f"`{ast.unparse(node)}` is valid Python, but joining strings is not supported yet")
        left, right = floats([left, right])
        if float in (left.type, right.type) and operator in ("//", "%"):
            raise self.error(node, f"`{operator}` with a float is not supported yet")
        self.check_operands(node, (int, float), left, right)
        return Value({operator: [left.ir, right.ir]}, left.type)

    def check_operands(self, node, allowed: tuple, *values: Value) -> None:
        types = {base(value.type) for value in values}
        if any(is_optional(hint) for hint in types):
            raise self.error(node, f"a value in `{ast.unparse(node)}` can be None here: check it first")
        if len(types) > 1 or not types <= set(allowed):
            names = " and ".join(type_name(value.type) for value in values)
            raise self.error(node, f"`{ast.unparse(node)}` does not work with {names}")

    def call(self, node) -> Value:
        function = find_global(self.handler, node.func)
        if function is float:
            [value] = [self.infer(arg) for arg in node.args] if len(node.args) == 1 and not node.keywords else [None]
            if value is None or value.type is not int:
                raise self.error(node, "`float` takes one int")
            return Value({"float": value.ir}, float)
        if function in (min, max, len):
            if node.keywords or any(isinstance(arg, ast.Starred) for arg in node.args):
                raise self.error(node, f"`{function.__name__}` only takes plain arguments")
            values = [self.infer(arg) for arg in node.args]
            return self.length(node, values) if function is len else self.smallest(node, function.__name__, values)
        if isinstance(function, type) and is_dataclass(function):
            return self.new(node, function)
        if function in (one, maybe, many, execute) or parse_chain(self.handler, node):
            raise self.error(node, "a query must stand alone, as in `name = one(...)` or `return many(...)`")
        raise self.error(
            node, f"`{ast.unparse(node.func)}` cannot be called here: only min, max, len, float and module-level dataclasses can",
        )

    def length(self, node, values: list) -> Value:
        if len(values) != 1:
            raise self.error(node, "`len` takes one argument")
        [value] = values
        if get_origin(value.type) is not list:
            self.check_operands(node, (str,), value)
        return Value({"len": value.ir}, int)

    def smallest(self, node, name: str, values: list) -> Value:
        if len(values) < 2:
            raise self.error(node, f"`{name}` needs at least two arguments")
        values = floats(values)
        self.check_operands(node, ORDERED, *values)
        ir = values[0].ir
        for value in values[1:]:
            ir = {name: [ir, value.ir]}
        return Value(ir, values[0].type)

    def new(self, node, cls) -> Value:
        try:
            check_type(cls)
        except SignatureError as e:
            raise self.error(node, str(e)) from None

        arguments = self.bind(node, cls)
        return self.types.new(cls, [
            self.value(arguments[field.name], field.type) if field.name in arguments else {"lit": field.default}
            for field in fields_of(cls)
        ])

    def bind(self, call, function) -> dict:
        """Returns the syntax tree of each argument by name."""
        if any(isinstance(arg, ast.Starred) for arg in call.args) or any(keyword.arg is None for keyword in call.keywords):
            raise self.error(call, "`*` and `**` are not supported in calls")
        try:
            return inspect.signature(function).bind(*call.args, **{item.arg: item.value for item in call.keywords}).arguments
        except TypeError as e:
            raise self.error(call, f"{function.__name__}: {e}") from None


def floats(values: list) -> list:
    """Makes int literals beside a float into floats, as Python would compute with them."""
    if not any(value.type is float for value in values):
        return values
    return [
        Value({"lit": float(value.ir["lit"])}, float)
        if value.type is int and abs(value.ir.get("lit", EXACT_FLOAT + 1)) <= EXACT_FLOAT else value
        for value in values
    ]


def can_join(left, right) -> bool:
    return left == right or len({without_none(left), without_none(right)} - {NoneType}) <= 1
