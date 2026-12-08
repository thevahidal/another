import dataclasses
import inspect
import re
import types
import typing
from dataclasses import dataclass

from .exceptions import HTTPException
from .status import Status

MAX_INPUTS = 32
TYPES = (str, int, bool)


class InputError(Exception):
    """The handler's signature is not supported."""


@dataclass
class Input:
    source: str
    name: str
    type: type
    nullable: bool = False
    required: bool = True
    default: object = None

    def error(self, problem: str) -> HTTPException:
        return HTTPException(Status.HTTP_422_UNPROCESSABLE_ENTITY, f"{self.source}.{self.name}: {problem}")

    def read(self, values: dict):
        if self.name not in values:
            if self.required:
                raise self.error("required")
            return self.default

        value = values[self.name]
        if self.source != "body":
            value = parse_text(value, self.type)
        if not self.accepts(value):
            raise self.error(f"expected {self.type.__name__}")
        return value

    def accepts(self, value) -> bool:
        if value is None:
            return self.nullable
        return type(value) is self.type and is_valid_literal(value)


class Inputs:
    def __init__(self, handler, path_names: list) -> None:
        self.items = []
        self.body_name = None
        self.body_class = None

        for parameter in input_parameters(handler):
            self.add(parameter, read_hint(handler, parameter), path_names)

        self.items.sort(key=lambda item: ("path", "query", "body").index(item.source))
        if len(self.items) > MAX_INPUTS:
            raise InputError(f"more than {MAX_INPUTS} inputs")

    def add(self, parameter, hint, path_names: list) -> None:
        name = parameter.name
        has_default = parameter.default is not parameter.empty

        if name in path_names:
            item = make_input("path", name, hint)
            if has_default or item.nullable:
                raise InputError(f"path input {name!r} cannot have a default or be None")
            self.items.append(item)
        elif isinstance(hint, type) and dataclasses.is_dataclass(hint):
            if self.body_class or has_default:
                raise InputError(f"body input {name!r} must be the only one and have no default")
            self.body_name = name
            self.body_class = hint
            self.items += body_inputs(hint)
        else:
            item = make_input("query", name, hint, *([parameter.default] if has_default else []))
            if item.nullable and (item.required or item.default is not None):
                raise InputError(f"query input {name!r} can only be None if its default is None")
            self.items.append(item)

    def read(self, request) -> dict:
        """Returns the handler's keyword arguments, or raises a 422."""
        sources = {"path": request.params, "query": request.query, "body": request.body}
        arguments = {}
        fields = {}

        for item in self.items:
            if item.source == "body" and not isinstance(request.body, dict):
                raise HTTPException(Status.HTTP_422_UNPROCESSABLE_ENTITY, "body: expected object")
            target = fields if item.source == "body" else arguments
            target[item.name] = item.read(sources[item.source])

        if self.body_class:
            arguments[self.body_name] = self.body_class(**fields)
        return arguments


def input_parameters(handler) -> list:
    # A handler that only takes the request may have hints that do not resolve.
    code = getattr(handler, "__code__", None)
    if code and code.co_argcount + code.co_kwonlyargcount <= 1:
        return []

    try:
        parameters = list(inspect.signature(handler, follow_wrapped=False).parameters.values())[1:]
    except NameError as e:
        raise InputError(f"cannot read the type hints: {e}") from None

    parameters = [p for p in parameters if p.kind not in (p.VAR_POSITIONAL, p.VAR_KEYWORD)]
    for parameter in parameters:
        if parameter.kind is parameter.POSITIONAL_ONLY:
            raise InputError(f"input {parameter.name!r} cannot be positional-only")
        if parameter.annotation is parameter.empty:
            raise InputError(f"input {parameter.name!r} needs a type hint")
    return parameters


def read_hint(handler, parameter):
    if not isinstance(parameter.annotation, str):
        return parameter.annotation
    try:
        return eval(parameter.annotation, getattr(handler, "__globals__", {}))
    except Exception as e:
        raise InputError(f"cannot read the type hint of {parameter.name!r}: {e}") from None


def body_inputs(body_class) -> list:
    fields = dataclasses.fields(body_class)
    try:
        hints = typing.get_type_hints(body_class)
        arguments = list(inspect.signature(body_class).parameters)
    except NameError as e:
        raise InputError(f"cannot read the type hints of {body_class.__name__}: {e}") from None

    is_plain = sorted(arguments) == sorted(field.name for field in fields) and not hasattr(body_class, "__post_init__")
    if not fields or not is_plain:
        raise InputError(f"{body_class.__name__} must be a plain dataclass with at least one field")

    items = []
    for field in fields:
        if field.default_factory is not dataclasses.MISSING:
            raise InputError(f"field {field.name!r} cannot use default_factory")
        default = [] if field.default is dataclasses.MISSING else [field.default]
        items.append(make_input("body", field.name, hints[field.name], *default))
    return items


def make_input(source: str, name: str, hint, *default) -> Input:
    nullable = False
    if typing.get_origin(hint) in (typing.Union, types.UnionType):
        options = [option for option in typing.get_args(hint) if option is not type(None)]
        nullable = len(options) < len(typing.get_args(hint))
        hint = options[0] if len(options) == 1 else None

    if hint not in TYPES:
        raise InputError(f"{source} input {name!r} must be a str, int or bool")

    item = Input(source, name, hint, nullable)
    if default:
        item.required = False
        item.default = default[0]
        if not item.accepts(item.default):
            raise InputError(f"the default of {name!r} does not match its type")
    return item


def parse_text(text: str, expected: type):
    """Returns the text unchanged when it does not match the type."""
    if expected is bool:
        return {"true": True, "false": False}.get(text, text)
    # int() refuses very long numbers.
    if expected is int and re.fullmatch("-?[0-9]+", text) and len(text) <= 4000:
        return int(text)
    return text


def is_valid_literal(value) -> bool:
    if isinstance(value, str):
        return is_valid_unicode(value)
    return -2**63 <= value < 2**63


def is_valid_unicode(text: str) -> bool:
    return not any("\ud800" <= character <= "\udfff" for character in text)
