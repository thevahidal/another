import dataclasses
import typing
from dataclasses import dataclass

from .http import From, Name
from .types import NO_DEFAULT, Field, SignatureError, check_type, fields_of, is_optional, is_scalar, without_none

MAX_INPUTS = 32
SOURCES = ("path", "query", "header", "cookie", "bearer", "body")
MAX_DEPTH = 32  # Same as MAX_DEPTH in engine/src/inputs.rs.


@dataclass(kw_only=True)
class Input(Field):
    source: str
    # The name of a header or cookie, if it is not the argument's name.
    wire: str | None = None

    def __post_init__(self) -> None:
        if self.source == "body":
            check_type(self.type)
            if depth(self.type) > MAX_DEPTH:
                raise SignatureError(f"body input {self.name!r} is nested more than {MAX_DEPTH} levels deep")
        elif not is_scalar(without_none(self.type)):
            raise SignatureError(f"{self.source} input {self.name!r} must be one value, like a str, int or date, not a list or dataclass")
        else:
            check_type(self.type)
        super().__post_init__()


class Inputs:
    def __init__(self, handler, parameters: list, path_names: list) -> None:
        self.items = []
        self.body_name = None
        self.body_class = None

        for parameter in parameters:
            self.add(parameter.name, read_hint(handler, parameter), parameter.default, path_names)

        self.items.sort(key=lambda item: SOURCES.index(item.source))
        if len(self.items) > MAX_INPUTS:
            raise SignatureError(f"more than {MAX_INPUTS} inputs")

    def add(self, name: str, hint, default, path_names: list) -> None:
        has_default = default is not NO_DEFAULT
        hint, marks = unwrap(hint)
        source = next((mark.source for mark in marks if isinstance(mark, From)), None)
        wire = next((mark.value for mark in marks if isinstance(mark, Name)), None)
        is_dataclass = isinstance(hint, type) and dataclasses.is_dataclass(hint)

        if name in path_names:
            if source not in (None, "path") or has_default or is_optional(hint):
                raise SignatureError(f"path input {name!r} cannot have a default, be None or come from elsewhere")
            self.items.append(Input(name, hint, source="path"))
        elif source == "body" or (source is None and is_dataclass):
            if not is_dataclass:
                raise SignatureError(f"body input {name!r} must be a dataclass")
            if self.body_class or has_default:
                raise SignatureError(f"body input {name!r} must be the only one and have no default")
            self.body_name = name
            self.body_class = hint
            self.items += [Input(field.name, field.type, field.default, source="body") for field in fields_of(hint)]
        else:
            source = source or "query"
            if source == "bearer" and (hint is not str or has_default):
                raise SignatureError(f"bearer input {name!r} must be a str with no default")
            if source == "header":
                wire = (wire or name.replace("_", "-")).lower()
            elif source == "cookie":
                wire = wire or name
            elif source == "bearer":
                wire = "authorization"
            item = Input(name, hint, default, source=source, wire=wire)
            if is_optional(hint) and item.default is not None:
                raise SignatureError(f"{source} input {name!r} can only be None if its default is None")
            self.items.append(item)


def unwrap(hint) -> tuple:
    """Returns the type inside `Annotated[...]` and its markers."""
    if typing.get_origin(hint) is typing.Annotated:
        return hint.__origin__, hint.__metadata__
    return hint, ()


def depth(hint) -> int:
    """Each list and each step into a dataclass is a level. `| None` is not."""
    hint = without_none(hint)
    if typing.get_origin(hint) is list:
        return 1 + depth(*typing.get_args(hint))
    if dataclasses.is_dataclass(hint):
        return 1 + max(depth(field.type) for field in fields_of(hint))
    return 0


def read_hint(handler, parameter):
    if parameter.annotation is parameter.empty:
        raise SignatureError(f"input {parameter.name!r} needs a type hint")
    if parameter.kind not in (parameter.POSITIONAL_OR_KEYWORD, parameter.KEYWORD_ONLY):
        raise SignatureError(f"input {parameter.name!r} cannot be positional-only, *args or **kwargs")
    return resolve_hint(handler, parameter.annotation, parameter.name)


def resolve_hint(handler, hint, name: str):
    if isinstance(hint, typing.ForwardRef):
        hint = hint.__forward_arg__
    if not isinstance(hint, str):
        return hint
    try:
        return eval(hint, handler.__globals__)
    except Exception as e:
        raise SignatureError(f"cannot read the type hint of {name!r}: {e}") from None
