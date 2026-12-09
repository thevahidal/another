import inspect
import re
from annotationlib import Format
from types import NoneType

from .exceptions import error_at
from .inputs import Inputs, resolve_hint
from .request import Request
from .response import Response
from .types import SignatureError, check_type, is_valid_unicode

PARAM_PATTERN = re.compile(r"\{(\w+)\}")
MAX_PARAMS = 16  # Same as MAX_PARAMS in engine/src/compiler.rs.
HEADER_NAME = re.compile(r"[\w!#$%&'*+.^`|~-]+", re.ASCII)
SERVER_HEADERS = {"connection", "content-length", "date", "transfer-encoding"}
STATUSES_WITHOUT_BODY = (204, 205, 304)


class Route:
    def __init__(self, method: str, path: str, handler, status: int | None = None, headers: dict | None = None) -> None:
        if not inspect.isfunction(handler):
            raise error_at(handler, f"handler must be a plain function, got {handler!r}")

        self.method = method
        self.path = path
        self.handler = handler
        self.param_names = PARAM_PATTERN.findall(path)
        # Hints that do not resolve only matter on inputs.
        signature = inspect.signature(handler, follow_wrapped=False, annotation_format=Format.FORWARDREF)
        parameters = list(signature.parameters.values())
        self.returns = None
        try:
            check_path(path, self.param_names)
            self.is_legacy = is_legacy(handler, signature)
            if self.is_legacy:
                if method == "GET":
                    raise SignatureError("a GET handler takes typed inputs and has a return type, without `req` and `Response`")
                if status is not None or headers is not None:
                    raise SignatureError("`status=` and `headers=` on the route need a handler with a return type")
                parameters = [parameter for parameter in parameters[1:] if not is_ignored(parameter)]
            else:
                self.returns = read_return(handler, signature)
                self.status = read_status(status, self.returns)
                self.headers = read_headers(headers or {})
                if self.returns is not NoneType and "content-type" not in [name.lower() for name, _ in self.headers]:
                    self.headers.insert(0, ["content-type", "application/json"])
            self.inputs = Inputs(handler, parameters, self.param_names)
        except SignatureError as e:
            raise error_at(handler, str(e)) from None


def check_path(path: str, param_names: list) -> None:
    if not path.startswith("/"):
        raise SignatureError(f"path {path!r} must start with '/'")
    if not is_valid_unicode(path):
        raise SignatureError(f"path {path!r} is not valid Unicode")
    if len(param_names) > MAX_PARAMS:
        raise SignatureError(f"path {path!r} has more than {MAX_PARAMS} parameters")
    if len(set(param_names)) < len(param_names):
        raise SignatureError(f"path {path!r} uses a parameter name twice")

    for segment in path.split("/"):
        if ("{" in segment or "}" in segment) and not PARAM_PATTERN.fullmatch(segment):
            raise SignatureError(f"path {path!r} has a parameter that is not a whole segment, like '/{{name}}'")


def is_legacy(handler, signature) -> bool:
    """Whether the handler takes the request and returns a Response, as in 0.4."""
    if resolve_hint(handler, signature.return_annotation, "return") not in (signature.empty, Response):
        return False
    first = next(iter(signature.parameters.values()), None)
    if first is None:
        return False
    return first.name == "req" or resolve_hint(handler, first.annotation, first.name) in (first.empty, Request)


def is_ignored(parameter) -> bool:
    is_variadic = parameter.kind in (parameter.VAR_POSITIONAL, parameter.VAR_KEYWORD)
    return is_variadic or (parameter.annotation is parameter.empty and parameter.default is not parameter.empty)


def read_return(handler, signature):
    if signature.return_annotation is signature.empty:
        raise SignatureError("handler needs a return type, like `-> User`, or `-> None` for no body")
    hint = resolve_hint(handler, signature.return_annotation, "return")
    if hint in (None, NoneType):
        return NoneType
    check_type(hint)
    return hint


def read_status(status: int | None, returns) -> int:
    if status is None:
        return 204 if returns is NoneType else 200
    if type(status) is not int or not 200 <= status <= 399:
        raise SignatureError("status must be an integer from 200 to 399; use `abort` for errors")
    if status in STATUSES_WITHOUT_BODY and returns is not NoneType:
        raise SignatureError(f"a {status} response has no body, so the return type must be None")
    return status


def read_headers(headers: dict) -> list:
    if not isinstance(headers, dict):
        raise SignatureError("headers must be a dict")
    for name, value in headers.items():
        if not isinstance(name, str) or not HEADER_NAME.fullmatch(name):
            raise SignatureError(f"invalid header name {name!r}")
        if name.lower() in SERVER_HEADERS:
            raise SignatureError(f"header {name!r} is set by the server")
        if not str(value).isprintable():
            raise SignatureError(f"invalid value for header {name!r}")
    return [[name, str(value)] for name, value in headers.items()]
