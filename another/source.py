"""Finds a handler's syntax tree and the objects its names refer to."""

import ast
import builtins
import linecache
import types
from functools import lru_cache

from .exceptions import error_at


def find_function(handler) -> ast.FunctionDef:
    # inspect.getsource would look through functools.wraps and miss the wrapper.
    code = handler.__code__
    linecache.checkcache(code.co_filename)
    source = "".join(linecache.getlines(code.co_filename, handler.__globals__))
    if not source:
        raise error_at(handler, "handler source code is not available")

    function = functions_by_line(source).get(code.co_firstlineno)
    if function is None or function.name != code.co_name:
        raise error_at(handler, "handler must be defined with `def`")
    if isinstance(function, ast.AsyncFunctionDef):
        raise error_at(handler, "async handlers are not supported")
    return function


@lru_cache
def functions_by_line(source: str) -> dict:
    # A code object's first line is its first decorator, if it has one.
    return {
        min([node.lineno] + [decorator.lineno for decorator in node.decorator_list]): node
        for node in ast.walk(ast.parse(source))
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
    }


def changed_globals(handler) -> set:
    """Returns the names that a function in the handler's module assigns with `global`."""
    return global_statements("".join(linecache.getlines(handler.__code__.co_filename, handler.__globals__)))


@lru_cache
def global_statements(source: str) -> set:
    return {name for node in ast.walk(ast.parse(source)) if isinstance(node, ast.Global) for name in node.names}


def statements(function: ast.FunctionDef) -> list:
    return function.body[1:] if ast.get_docstring(function) is not None else function.body


def find_global(handler, node):
    """Returns the module-level object or builtin a name refers to, or None. `module.name` works too."""
    if isinstance(node, ast.Attribute):
        owner = find_global(handler, node.value)
        return getattr(owner, node.attr, None) if isinstance(owner, type | types.ModuleType) else None
    code = handler.__code__
    if not isinstance(node, ast.Name) or node.id in code.co_varnames + code.co_freevars:
        return None
    return handler.__globals__.get(node.id, getattr(builtins, node.id, None))
