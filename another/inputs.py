import dataclasses
import inspect
import re
import sys
import types
import typing
from dataclasses import dataclass
from functools import partial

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
    options = {}
    if sys.version_info >= (3, 14):
        from annotationlib import Format
        # Hints that do not resolve, such as the request's, only matter on inputs.
        options["annotation_format"] = Format.FORWARDREF

    try:
        parameters = list(inspect.signature(handler, follow_wrapped=False, **options).parameters.values())[1:]
    except ValueError:
        # Some callables written in C have no signature.
        return []

    bound = handler.keywords if isinstance(handler, partial) else {}
    inputs = []
    for parameter in parameters:
        has_hint = parameter.annotation is not parameter.empty
        has_default = parameter.default is not parameter.empty
        is_variadic = parameter.kind in (parameter.VAR_POSITIONAL, parameter.VAR_KEYWORD)
        if is_variadic or parameter.name in bound or (has_default and not has_hint):
            continue
        if not has_hint:
            raise InputError(f"input {parameter.name!r} needs a type hint")
        if parameter.kind is parameter.POSITIONAL_ONLY:
            raise InputError(f"input {parameter.name!r} cannot be positional-only")
        inputs.append(parameter)
    return inputs


def read_hint(handler, parameter):
    hint = parameter.annotation
    if isinstance(hint, typing.ForwardRef):
        hint = hint.__forward_arg__
    if not isinstance(hint, str):
        return hint
    try:
        return eval(hint, getattr(handler, "__globals__", {}))
    except Exception as e:
        raise InputError(f"cannot read the type hint of {parameter.name!r}: {e}") from None


def body_inputs(body_class) -> list:
    fields = dataclasses.fields(body_class)
    try:
        hints = typing.get_type_hints(body_class)
        arguments = list(inspect.signature(body_class).parameters)
    except NameError as e:
        raise InputError(f"cannot read the type hints of {body_class.__name__}: {e}") from None

    has_all_fields = sorted(arguments) == sorted(field.name for field in fields)
    if not fields or not has_all_fields or has_custom_code(body_class):
        raise InputError(f"{body_class.__name__} must be a plain dataclass with at least one field")

    items = []
    for field in fields:
        if field.default_factory is not dataclasses.MISSING:
            raise InputError(f"field {field.name!r} cannot use default_factory")
        default = [] if field.default is dataclasses.MISSING else [field.default]
        items.append(make_input("body", field.name, hints[field.name], *default))
    return items


def has_custom_code(body_class) -> bool:
    """Whether creating an object or reading its fields runs code the engine would skip."""
    for name in ("__new__", "__init__", "__setattr__", "__getattribute__"):
        method = getattr(body_class, name)
        # Methods written by @dataclass come from a string, not from a file.
        is_generated = getattr(getattr(method, "__code__", None), "co_filename", None) == "<string>"
        if method is not getattr(object, name) and not is_generated:
            return True
    return hasattr(body_class, "__post_init__")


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
