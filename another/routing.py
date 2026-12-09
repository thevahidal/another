import inspect
import re

from .exceptions import error_at
from .inputs import InputError, Inputs, is_valid_unicode

PARAM_PATTERN = re.compile(r"\{(\w+)\}")
MAX_PARAMS = 16  # Same as MAX_PARAMS in engine/src/compiler.rs.


class Route:
    def __init__(self, method: str, path: str, handler) -> None:
        if not inspect.isfunction(handler):
            raise error_at(handler, f"handler must be a plain function, got {handler!r}")

        self.method = method
        self.path = path
        self.handler = handler
        self.param_names = PARAM_PATTERN.findall(path)
        self.check_path()
        try:
            self.inputs = Inputs(handler, self.param_names)
        except InputError as e:
            raise error_at(handler, str(e)) from None

    def check_path(self) -> None:
        if not self.path.startswith("/"):
            raise self.path_error("must start with '/'")
        if not is_valid_unicode(self.path):
            raise self.path_error("is not valid Unicode")
        if len(self.param_names) > MAX_PARAMS:
            raise self.path_error(f"has more than {MAX_PARAMS} parameters")
        if len(set(self.param_names)) < len(self.param_names):
            raise self.path_error("uses a parameter name twice")

        for segment in self.path.split("/"):
            if ("{" in segment or "}" in segment) and not PARAM_PATTERN.fullmatch(segment):
                raise self.path_error("has a parameter that is not a whole segment, like '/{name}'")

    def path_error(self, problem: str):
        return error_at(self.handler, f"path {self.path!r} {problem}")
