import ast
from dataclasses import is_dataclass, replace
from http import HTTPStatus
from types import NoneType
from typing import get_args, get_origin

from .expressions import ARITHMETIC, ExpressionCompiler, Scope, Types, Value, can_join
from .db import execute, many, maybe, one
from .errors import HTTPError
from .orm import TERMINALS, OrmCompiler, parse_chain, quote, selected
from .source import find_function, find_global, statements
from .sql import skip_quoted, writes
from .types import fields_of, SCALARS, SignatureError, check_type, is_scalar, type_name, without_none

QUERIES = (one, maybe, many, execute)
MODES = {one: "maybe", maybe: "maybe", many: "many", execute: "execute"}
MAX_QUERIES = 16  # The engine's limit for one handler.


class HandlerCompiler(ExpressionCompiler, OrmCompiler):
    """Compiles the statements of a handler. The scope is None where no code can run."""

    def __init__(self, route, types: Types) -> None:
        super().__init__(route, types)
        self.route = route
        self.returns = route.returns
        self.local_count = 0
        self.query_count = 0
        # The local and type of each name.
        self.locals = {}
        # The last fetch statement, while more queries can join it.
        self.group = None
        # By local: what a `get` selected, and its key, to select only that when nothing uses the row.
        self.gets = {}

    def compile(self) -> dict:
        function = find_function(self.handler)
        code = self.block(statements(function))
        if self.scope is not None:
            if self.returns is not NoneType:
                raise self.error(function.body[-1], "every path must end in `return` or `raise`")
            code.append({"return": None})
        self.trim_unused_gets(code)
        return {
            "status": self.route.status,
            "headers": self.route.headers,
            "inputs": [self.types.input(item) for item in self.route.inputs.items],
            "locals": self.local_count,
            "code": code,
        }

    def block(self, nodes: list) -> list:
        code = []
        skip = False
        for node, following in zip(nodes, [*nodes[1:], None]):
            if skip:
                skip = False
                continue
            if self.scope is None:
                raise self.error(node, "this code can never run")
            self.joinable, self.group = self.group, None
            missing = self.missing_check(node, following)
            code += self.statement(node, missing)
            skip = missing is not None
        return code

    def query_function(self, node):
        """The db function that a query call acts like, or None if the call is not a query."""
        match node:
            case ast.Call(func=function) if find_global(self.handler, function) in QUERIES:
                return find_global(self.handler, function)
            case ast.Call():
                parsed = parse_chain(self.handler, node)
                if parsed:
                    return TERMINALS.get(parsed[1][-1][0], one)
        return None

    def missing_check(self, node, following) -> dict | None:
        """For a query followed by `if x is None: raise ...` or `if not x: raise ...`, returns what that raise answers."""
        match node, following:
            case ast.Assign(targets=[ast.Name(id=name)], value=ast.Call(func=function)), ast.If(
                test=test, body=[ast.Raise() as stop], orelse=[],
            ):
                query = self.query_function(node.value)
                is_none = ast.Compare(ast.Name(name), [ast.Is()], [ast.Constant(None)])
                is_empty = ast.UnaryOp(ast.Not(), ast.Name(name))
                if (query is maybe and ast.dump(test) == ast.dump(is_none)) or (
                    query in (many, execute) and ast.dump(test) == ast.dump(is_empty)
                ):
                    before = self.scope
                    answer = self.answer(stop)
                    self.scope = before
                    return answer
        return None

    def statement(self, node, missing: dict | None = None) -> list:
        match node:
            case ast.Assign(targets=[ast.Name(id=name)], value=value) if (query := self.query(value, missing)):
                code, value = query
                self.name_value(node, name, value)
                return code
            case ast.Assign(targets=[ast.Name(id=name)], value=value):
                return self.assign(node, name, self.infer(value))
            case ast.Return(value=value) if self.returns is not NoneType and (query := self.query(value)):
                code, value = query
                self.scope = None
                return [*code, {"return": self.expect(node, value, self.returns)}]
            case ast.If():
                return self.if_statement(node)
            case ast.Return():
                return [self.return_statement(node)]
            case ast.Expr(value=ast.Call() as value) if self.query_function(value) is execute:
                code, _ = self.query(value)
                return code
            case ast.Raise():
                return [{"abort": self.answer(node)}]
            case ast.Assign() | ast.AnnAssign() | ast.AugAssign():
                raise self.error(node, "an assignment must look like `name = value`, with a new name")
        raise self.error(node, "handler may only contain `name = value`, `if`, `return` and `raise`")

    def assign(self, node, name: str, value: Value) -> list:
        # Both branches of an `if` use the same local.
        number, hint = self.locals.get(name, (None, value.type))
        if number is None or not can_join(hint, value.type):
            # Otherwise the earlier value was in a branch that has ended.
            number, hint = self.new_local(), value.type
        self.name_value(node, name, Value({"local": number}, value.type))
        self.locals[name] = number, self.join(node, hint, value.type)
        return [{"let": {"local": number, "value": value.ir}}]

    def new_local(self) -> int:
        self.local_count += 1
        return self.local_count - 1

    def name_value(self, node, name: str, value: Value) -> None:
        if name in self.scope.names:
            raise self.error(node, f"{name!r} already has a value: use a new name")
        self.scope = replace(self.scope, names={**self.scope.names, name: value})

    def query(self, node, missing: dict | None = None) -> tuple | None:
        """Compiles `db.one(...)`, `db.maybe(...)`, `db.many(...)`, `db.execute(...)` or a call on a Model."""
        function = self.query_function(node)
        if function is None:
            return None
        call = node
        is_get = self.route.method in ("GET", "HEAD")
        if function is execute and is_get:
            raise self.error(node, f"a {self.route.method} handler only reads, so it cannot write: use another method")
        self.query_count += 1
        if self.query_count > MAX_QUERIES:
            raise self.error(node, f"more than {MAX_QUERIES} queries in one handler")

        each = plan = None
        if find_global(self.handler, call.func) in QUERIES:
            arguments = self.bind(call, function)
            row = find_global(self.handler, arguments["row"]) if "row" in arguments else int
            if row not in SCALARS and not (isinstance(row, type) and is_dataclass(row)):
                raise self.error(call, "the row type must be a module-level dataclass, or a type like str or int for one column")
            try:
                check_type(row)
            except SignatureError as e:
                raise self.error(call, str(e)) from None
            if function is execute and isinstance(arguments["query"], ast.GeneratorExp):
                each, sql, args = self.each(arguments["query"])
            else:
                sql, args = self.sql(arguments["query"])
        else:
            _, row, sql, args, plan = self.orm(call)
        if is_get and writes(sql):
            raise self.error(call, f"this SQL writes, but a {self.route.method} handler only reads: use another method")

        number = self.new_local()
        local = {"local": number}
        fetch = {
            "local": number, "mode": MODES[function],
            "sql": sql, "args": args, "at": f"{self.handler.__code__.co_filename}:{call.lineno}",
        }
        if plan and plan["op"] == "select" and function is one:
            fields = fields_of(row)
            key = next(field for field in fields if field.name == row.__key__)
            self.gets[number] = (f"select {', '.join(selected(field) for field in fields)} from ", key)
        if function is not execute:
            fetch["row"] = self.types.type(row)
        if each:
            fetch["each"] = each
        if plan:
            fetch["plan"] = plan

        hint = list[row] if function is many else row
        before = self.scope
        if missing:
            fetch["missing"] = missing
        elif function is one:
            message = f"{row.__name__} not found" if is_dataclass(row) else "Not Found"
            fetch["missing"] = {"status": 404, "message": message}
        elif function is maybe:
            hint = row | None
        self.scope = before

        group = self.joinable
        # An `each` goes through its list, which is not one of the arguments.
        used = args + [each["list"]] if each else args
        if group and not reads_locals(used, group["fetch"]) and not can_fail(used):
            # Sent together with the queries before it.
            group["fetch"].append(fetch)
            code = []
        else:
            group = {"fetch": [fetch]}
            code = [group]
        self.group = group
        return code, Value(local, hint)

    def trim_unused_gets(self, code: list) -> None:
        """A `get` whose row is never used is only there to answer a missing row, so it selects the key."""
        used = {node["local"] for node in parts(code) if node.keys() == {"local"}}
        for node in parts(code):
            if "mode" in node and node["local"] in self.gets and node["local"] not in used:
                prefix, key = self.gets[node["local"]]
                node["sql"] = f"select {quote(key.sql_name)} from " + node["sql"].removeprefix(prefix)
                node["row"] = self.types.type(key.type)
                node["plan"] = {**node["plan"], "columns": [key.sql_name]}

    def each(self, node) -> tuple:
        """Compiles `t"..." for item in items`, which runs the statement once for each item."""
        match node.generators:
            case [ast.comprehension(target=ast.Name(id=name), ifs=[], is_async=0, iter=items)]:
                pass
            case _:
                raise self.error(node, "write `execute(t\"...\" for item in items)`, with one `for` and no `if`")
        items = self.infer(items)
        if get_origin(items.type) is not list:
            raise self.error(node, f"`{ast.unparse(node.generators[0].iter)}` must be a list")
        number = self.new_local()
        before = self.scope
        self.name_value(node, name, Value({"local": number}, get_args(items.type)[0]))
        sql, args = self.sql(node.elt)
        self.scope = before
        return {"list": items.ir, "local": number}, sql, args

    def sql(self, node) -> tuple:
        """Turns a t-string into SQL with numbered parameters, and their values."""
        if not isinstance(node, ast.TemplateStr):
            raise self.error(node, 'a query must be a t-string, like t"select * from users where id = {id}"')

        sql, args, rest = "", [], None
        for part in node.values:
            if isinstance(part, ast.Constant):
                try:
                    rest = skip_quoted(part.value, rest)
                except ValueError as e:
                    raise self.error(node, str(e)) from None
                sql += part.value
                continue
            if part.conversion != -1 or part.format_spec:
                raise self.error(node, "`!r` and `:format` do not work in a query")
            if rest is not None:
                name = ast.unparse(part.value)
                raise self.error(node, f"`{{{name}}}` is inside quotes or a comment, so it is not a value: write `'%' || {{{name}}} || '%'`, not `'%{{{name}}}%'`")
            value = self.infer(part.value)
            kind = without_none(value.type)
            if get_origin(kind) is list:
                kind = without_none(*get_args(kind))
            if not is_scalar(kind):
                raise self.error(node, f"`{ast.unparse(part.value)}` in a query must be one value, like a str or int, or a list of them")
            args.append({"value": value.ir, "type": self.types.type(value.type)})
            sql += f"${len(args)}"
        return sql, args

    def if_statement(self, node) -> list:
        test = self.condition(node.test)
        self.group = None
        with self.knowing(test.when_true):
            then = self.block(node.body)
            after_then = self.scope
        self.group = None
        with self.knowing(test.when_false):
            otherwise = self.block(node.orelse)
            after_else = self.scope
        self.group = None
        self.scope = self.merge(node, after_then, after_else)

        if after_then is None:
            # Keeps a long `elif` chain flat.
            return [{"if": {"condition": test.ir, "then": then, "else": []}}, *otherwise]
        return [{"if": {"condition": test.ir, "then": then, "else": otherwise}}]

    def merge(self, node, left: Scope | None, right: Scope | None) -> Scope | None:
        if left is None or right is None:
            return left or right

        names = {}
        for name in left.names | right.names:
            a, b = left.names.get(name), right.names.get(name)
            names[name] = replace(a, type=self.join(node, a.type, b.type)) if a and b else None
        return Scope(names, left.not_none & right.not_none)

    def return_statement(self, node) -> dict:
        if self.returns is NoneType:
            if not isinstance(node.value, ast.Constant | None) or (node.value and node.value.value is not None):
                raise self.error(node, "the return type is None, so write `return` without a value")
            value = None
        elif node.value is None:
            raise self.error(node, f"expected a value of type {type_name(self.returns)}")
        else:
            value = self.value(node.value, self.returns)
        self.scope = None
        return {"return": value}

    def answer(self, node) -> dict:
        """Compiles `raise NotFound("message")` and `raise HTTPError(status, "message")`."""
        match node:
            case ast.Raise(exc=ast.Call(func=function) as call, cause=None):
                pass
            case ast.Raise(exc=ast.Name() | ast.Attribute() as function, cause=None):
                call = ast.Call(func=function, args=[], keywords=[])
            case _:
                raise self.error(node, "write `raise NotFound(...)`, or another HTTPError, with no `from`")
        error = find_global(self.handler, function)
        if not (isinstance(error, type) and issubclass(error, HTTPError)):
            raise self.error(node, "only an HTTPError, like `NotFound`, can be raised in a handler")

        arguments = {name: self.infer(item).ir.get("lit") for name, item in self.bind(call, error).items()}
        status = arguments["status"] if error is HTTPError else getattr(error, "status", None)
        if type(status) is not int or not 400 <= status <= 599:
            raise self.error(call, "the status of an HTTPError must be a constant integer from 400 to 599, and a subclass needs a class attribute `status`")
        if "message" in arguments:
            message = arguments["message"]
            if type(message) is not str:
                raise self.error(call, "the message of an HTTPError must be a constant string")
        elif status in HTTPStatus:
            message = HTTPStatus(status).phrase
        else:
            raise self.error(call, f"{status} is not a standard status, so an HTTPError needs a message")

        self.scope = None
        return {"status": status, "message": message}


def parts(ir):
    """Returns every node of an IR tree."""
    if isinstance(ir, dict):
        yield ir
        ir = list(ir.values())
    if isinstance(ir, list):
        for item in ir:
            yield from parts(item)


def reads_locals(args: list, queries: list) -> bool:
    locals = {query["local"] for query in queries}
    return any(node.get("local") in locals for node in parts(args))


def can_fail(args: list) -> bool:
    return any(node.keys() & set(ARITHMETIC.values()) for node in parts(args))
