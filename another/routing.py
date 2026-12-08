import re

from .exceptions import HTTPException, error_at
from .inputs import InputError, Inputs
from .status import Status

PARAM_PATTERN = re.compile(r"\{(\w+)\}")


def compile_path(path: str):
    parts = []
    param_names = []
    last_end = 0

    for match in PARAM_PATTERN.finditer(path):
        parts.append(re.escape(path[last_end:match.start()]))
        name = match.group(1)
        param_names.append(name)
        parts.append(f"(?P<{name}>[^/]+)")
        last_end = match.end()

    parts.append(re.escape(path[last_end:]))
    regex = re.compile("".join(parts))
    return regex, param_names


class Route():
    def __init__(self, method: str, path: str, handler) -> None:
        self.method = method
        self.path = path
        self.handler = handler
        self.regex, self.param_names = compile_path(path)
        try:
            self.inputs = Inputs(handler, self.param_names)
        except InputError as e:
            raise error_at(handler, str(e)) from None

    def match(self, path: str):
        result = self.regex.fullmatch(path)
        if result is None:
            return None
        return result.groupdict()


class Router():
    def __init__(self) -> None:
        self.routes = []

    def add(self, method: str, path: str, handler) -> None:
        self.routes.append(Route(method=method, path=path, handler=handler))

    def match(self, method: str, path: str):
        path_matched = False

        for route in self.routes:
            params = route.match(path)
            if params is None:
                continue

            path_matched = True
            if route.method == method:
                return route, params

        if path_matched:
            raise HTTPException(Status.HTTP_405_METHOD_NOT_ALLOWED, "Method Not Allowed")

        raise HTTPException(Status.HTTP_404_NOT_FOUND, "Not Found")
