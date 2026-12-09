import dataclasses
import inspect
import types
import typing
from annotationlib import Format
from dataclasses import dataclass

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


def input_parameters(handler) -> list:
    # Hints that do not resolve, such as the request's, only matter on inputs.
    signature = inspect.signature(handler, follow_wrapped=False, annotation_format=Format.FORWARDREF)
    parameters = list(signature.parameters.values())[1:]

    inputs = []
    for parameter in parameters:
        has_hint = parameter.annotation is not parameter.empty
        has_default = parameter.default is not parameter.empty
        is_variadic = parameter.kind in (parameter.VAR_POSITIONAL, parameter.VAR_KEYWORD)
        if is_variadic or (has_default and not has_hint):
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
        return eval(hint, handler.__globals__)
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


def is_valid_literal(value) -> bool:
    if isinstance(value, str):
        return is_valid_unicode(value)
    return -2**63 <= value < 2**63


def is_valid_unicode(text: str) -> bool:
    return not any("\ud800" <= character <= "\udfff" for character in text)
