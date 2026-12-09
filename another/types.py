import dataclasses
import inspect
import math
import typing
from dataclasses import MISSING, dataclass
from datetime import date, datetime
from decimal import Decimal
from functools import lru_cache
from types import NoneType, UnionType
from uuid import UUID

import another_engine

from .db import Column
from .validate import Email, Length, Pattern, Range

SCALARS = (str, int, bool, float, Decimal, date, datetime, UUID)
NAMES = {Decimal: "decimal", UUID: "uuid"}
NO_DEFAULT = inspect.Parameter.empty


class SignatureError(Exception):
    """The handler's signature is not supported."""


@dataclass
class Field:
    name: str
    type: object
    default: object = NO_DEFAULT
    # What the engine checks on input, from `Annotated[...]`.
    check: dict | None = None
    # The column's name in a table, when it is not the field's.
    column: str | None = None

    @property
    def sql_name(self) -> str:
        return self.column or self.name

    def __post_init__(self) -> None:
        if self.default is not NO_DEFAULT and not is_literal_of(self.default, self.type):
            raise SignatureError(f"the default of {self.name!r} does not match its type")


def unwrap(hint) -> tuple:
    """Returns the type inside `Annotated[...]`, also inside `... | None`, and its markers."""
    marks = ()
    while True:
        if typing.get_origin(hint) is typing.Annotated:
            hint, marks = hint.__origin__, marks + hint.__metadata__
        elif is_optional(hint) and typing.get_origin(inner := without_none(hint)) is typing.Annotated:
            hint, marks = inner.__origin__ | None, marks + inner.__metadata__
        else:
            return hint, marks


def build_check(name: str, hint, marks: tuple) -> dict | None:
    """Turns `Length`, `Range`, `Pattern` and `Email` into what the IR carries."""
    check = {}
    base = without_none(hint)

    def put(mark, key: str, value) -> None:
        if key in check:
            raise SignatureError(f"{name!r} has two {type(mark).__name__} constraints")
        check[key] = value

    def require(mark, applies: bool) -> None:
        if not applies:
            raise SignatureError(f"{type(mark).__name__} does not apply to {type_name(hint)}, the type of {name!r}")

    for mark in marks:
        if mark is Email or isinstance(mark, Email):
            require(Email(), base is str)
            put(Email(), "email", True)
        elif isinstance(mark, Length):
            require(mark, base is str or typing.get_origin(base) is list)
            if type(mark.min) is not int or mark.min < 0 or (mark.max is not None and (type(mark.max) is not int or mark.max < mark.min)):
                raise SignatureError(f"the Length of {name!r} must be ints with 0 <= min <= max")
            if mark.min:
                put(mark, "min_length", mark.min)
            if mark.max is not None:
                put(mark, "max_length", mark.max)
        elif isinstance(mark, Range):
            require(mark, base in (int, float))
            bounds = [bound for bound in (mark.min, mark.max) if bound is not None]
            if any(type(bound) not in (int, float) or not is_valid_literal(bound) for bound in bounds) or (
                len(bounds) == 2 and bounds[1] < bounds[0]
            ):
                raise SignatureError(f"the Range of {name!r} must be finite numbers with min <= max")
            if base is int and any(type(bound) is float for bound in bounds):
                raise SignatureError(f"{name!r} is an int, so the bounds of its Range must be ints")
            for key, bound in (("min", mark.min), ("max", mark.max)):
                if bound is not None:
                    put(mark, key, bound)
        elif isinstance(mark, Pattern):
            require(mark, base is str)
            if problem := another_engine.check_pattern(mark.regex):
                raise SignatureError(f"the Pattern of {name!r} is not a regular expression for the engine: {problem}")
            put(mark, "pattern", mark.regex)
    return check or None


def is_optional(hint) -> bool:
    return isinstance(hint, UnionType) and NoneType in typing.get_args(hint)


def without_none(hint):
    if not is_optional(hint):
        return hint
    return typing.Union[tuple(option for option in typing.get_args(hint) if option is not NoneType)]


def is_literal(hint) -> bool:
    return typing.get_origin(hint) is typing.Literal


def is_scalar(hint) -> bool:
    return hint in SCALARS or is_literal(hint)


def base(hint):
    """A Literal works as a str."""
    return str if is_literal(hint) else hint


def type_name(hint) -> str:
    if is_literal(hint):
        return f"Literal[{', '.join(map(repr, typing.get_args(hint)))}]"
    if is_optional(hint):
        return f"{type_name(without_none(hint))} | None"
    if typing.get_origin(hint) is list:
        return f"list[{type_name(*typing.get_args(hint))}]"
    return hint.__name__ if type(hint) is type else str(hint)


def is_literal_of(value, hint) -> bool:
    if value is None:
        return is_optional(hint)
    if is_literal(without_none(hint)):
        return type(value) is str and value in typing.get_args(without_none(hint))
    return type(value) is without_none(hint) and is_valid_literal(value)


def is_valid_literal(value) -> bool:
    """Only str, int, bool and float can be written in the IR."""
    if isinstance(value, str):
        return is_valid_unicode(value)
    if isinstance(value, float):
        return math.isfinite(value)
    return isinstance(value, int) and -2**63 <= value < 2**63


def is_valid_unicode(text: str) -> bool:
    return not any("\ud800" <= character <= "\udfff" for character in text)


def check_type(hint, inside: tuple = ()) -> None:
    hint = without_none(hint)
    if typing.get_origin(hint) is typing.Annotated:
        raise SignatureError("constraints like Length go on a field or an input, not inside list[...]")
    if typing.get_origin(hint) is list:
        check_type(*typing.get_args(hint), inside)
    elif is_literal(hint):
        members = typing.get_args(hint)
        if not all(type(member) is str and is_valid_unicode(member) for member in members):
            raise SignatureError(f"{type_name(hint)} is not supported: a Literal may only hold strings")
    elif hint in inside:
        raise SignatureError(f"{hint.__name__} cannot contain itself")
    elif dataclasses.is_dataclass(hint) and isinstance(hint, type):
        for field in fields_of(hint):
            check_type(field.type, (*inside, hint))
    elif hint not in SCALARS:
        raise SignatureError(
            f"{type_name(hint)} is not supported: use str, int, bool, float, Decimal, date, datetime, UUID, a Literal of strings,"
            " a dataclass, or `list[...]` or `... | None` of these",
        )


@lru_cache
def fields_of(cls) -> list[Field]:
    try:
        hints = typing.get_type_hints(cls, include_extras=True)
        arguments = inspect.signature(cls).parameters
    except NameError as e:
        raise SignatureError(f"cannot read the type hints of {cls.__name__}: {e}") from None

    fields = dataclasses.fields(cls)
    if not fields or arguments.keys() != {field.name for field in fields} or has_custom_code(cls):
        raise SignatureError(f"{cls.__name__} must be a plain dataclass with at least one field")
    for field in fields:
        if field.default_factory is not MISSING:
            raise SignatureError(f"field {field.name!r} cannot use default_factory")
    result = []
    for field in fields:
        hint, marks = unwrap(hints[field.name])
        column = next((mark.name for mark in marks if isinstance(mark, Column)), None)
        result.append(Field(field.name, hint, arguments[field.name].default, build_check(field.name, hint, marks), column))
    return result


def has_custom_code(cls) -> bool:
    """Whether creating an object or reading its fields runs code the engine would skip."""
    if type(cls).__call__ is not type.__call__:
        return True
    for field in dataclasses.fields(cls):
        attribute = inspect.getattr_static(cls, field.name, None)
        # With `slots=True` each field is a member descriptor.
        if inspect.isdatadescriptor(attribute) and not inspect.ismemberdescriptor(attribute):
            return True
    for name in ("__new__", "__init__", "__setattr__", "__getattribute__"):
        method = getattr(cls, name)
        # Methods written by @dataclass come from a string, not from a file.
        is_generated = getattr(getattr(method, "__code__", None), "co_filename", None) == "<string>"
        if method is not getattr(object, name) and not is_generated:
            return True
    return any(hasattr(cls, name) for name in ("__post_init__", "__bool__", "__len__"))
