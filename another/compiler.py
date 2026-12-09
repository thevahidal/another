import json

from .exceptions import error_at
from .expressions import Types
from .handler import HandlerCompiler

MAX_DEPTH = 125  # The engine reads 127 levels of JSON, and a route is inside two.


def compile_app(app) -> str:
    types = Types()
    routes = [compile_route(route, types) for route in app.routes]
    ir = {"version": 5, "types": types.items, "routes": routes}
    if types.tables:
        ir["schema"] = list(types.tables.values())
    return json.dumps(ir)


def compile_route(route, types: Types) -> dict:
    compiler = HandlerCompiler(route, types)
    try:
        ir = {"method": route.method, "path": route.path, **compiler.compile()}
        is_too_deep = depth(ir) > MAX_DEPTH
    except RecursionError:
        is_too_deep = True
    if is_too_deep:
        raise error_at(route.handler, "handler is too long or too deeply nested")
    return ir


def depth(ir) -> int:
    if not isinstance(ir, dict | list):
        return 0
    return 1 + max(map(depth, ir.values() if isinstance(ir, dict) else ir), default=0)
