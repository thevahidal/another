"""Compiles calls on a Model, like `User.filter(User.age >= 18).all()`, to SQL."""

import ast
import dataclasses
from dataclasses import dataclass

from .db import Model, asc, desc, execute, many, maybe, one
from .source import find_global
from .types import NO_DEFAULT, base, fields_of, is_optional, type_name, without_none

TERMINALS = {"get": one, "first": maybe, "all": many, "count": one, "create": one, "update": execute, "delete": execute}
BUILDERS = ("filter", "order_by", "limit", "offset")
OPERATORS = {ast.Eq: "=", ast.NotEq: "<>", ast.Lt: "<", ast.LtE: "<=", ast.Gt: ">", ast.GtE: ">="}
PLAN_OPERATORS = {"=": "eq", "<>": "ne", "<": "lt", "<=": "le", ">": "gt", ">=": "ge"}
MIRROR = {ast.Lt: ast.Gt, ast.LtE: ast.GtE, ast.Gt: ast.Lt, ast.GtE: ast.LtE}


def parse_chain(handler, node) -> tuple | None:
    """Returns the model and the calls of `Model.a(...).b(...)` as (name, call) pairs, or None."""
    steps = []
    while isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
        steps.append((node.func.attr, node))
        node = node.func.value
        model = find_global(handler, node)
        if isinstance(model, type) and issubclass(model, Model) and model is not Model:
            return model, steps[::-1]
    return None


@dataclass
class Condition:
    """A condition as SQL, and as the plan that the native database runs."""

    sql: str
    plan: dict


def join(word: str, parts: list) -> Condition:
    return Condition("(" + f" {word} ".join(part.sql for part in parts) + ")", {"c": word, "of": [part.plan for part in parts]})


def table_of(model, fields: list, types) -> dict:
    """The table the native database creates for a model."""
    columns = []
    for field in fields:
        column = {"name": field.sql_name, "type": types.type(field.type)}
        if field.default is not NO_DEFAULT and type(field.default) in (str, int, float, bool):
            column["default"] = field.default
        columns.append(column)
    key = next((field.sql_name for field in fields if field.name == model.__key__), None)
    return {"name": model.__table__, "key": key, "columns": columns}


def argument(marker: str) -> int:
    return int(marker[1:]) - 1


def selected(field) -> str:
    """The column, named as the attribute when the two differ."""
    return quote(field.sql_name) + (f" as {quote(field.name)}" if field.column else "")


def quote(name: str) -> str:
    return '"' + name.replace('"', '""') + '"'


class OrmCompiler:
    """Added to the handler compiler, which provides `infer`, `value`, `error` and `types`."""

    def orm(self, node) -> tuple | None:
        """Returns what `query` needs for a call on a Model: the function it acts like, the row type, the SQL and its arguments."""
        parsed = parse_chain(self.handler, node)
        if parsed is None:
            return None
        model, steps = parsed
        *builders, (terminal, call) = steps
        if terminal not in TERMINALS:
            names = ", ".join(f"`{name}()`" for name in ("all", "first", "count", "update", "delete"))
            raise self.error(node, f"a query on {model.__name__} must end with `get`, `create`, {names}")
        for name, step in builders:
            if name not in BUILDERS:
                raise self.error(step, f"`{name}` cannot come before the end of a query")
        if terminal in ("get", "create") and builders:
            raise self.error(call, f"`{terminal}` starts a query on its own")

        fields = fields_of(model)
        by_name = {field.name: field for field in fields}
        columns = ", ".join(selected(field) for field in fields)
        table, args = quote(model.__table__), []
        reads = terminal in ("all", "first", "count")
        self.types.tables[model] = table_of(model, fields, self.types)
        select_plan = {"op": "select", "table": model.__table__, "columns": [field.sql_name for field in fields]}

        def bind(ir: dict, hint) -> str:
            args.append({"value": ir, "type": self.types.type(hint)})
            return f"${len(args)}"

        if terminal == "get":
            [key] = self.arguments(call, 1, "a primary key")
            field = by_name.get(model.__key__)
            if field is None:
                raise self.error(call, f"{model.__name__} has no column {model.__key__!r}, its key: set `key=` on the class")
            value = self.infer(key)
            self.same_type(call, field, value)
            marker = bind(value.ir, value.type)
            sql = f"select {columns} from {table} where {quote(field.sql_name)} = {marker}"
            plan = {**select_plan, "filter": {"c": "cmp", "col": field.sql_name, "op": "eq", "arg": argument(marker)}}
            return one, model, sql, args, plan

        if terminal == "create":
            keywords = self.create_values(call)
            names, marks, sets = [], [], []
            for keyword in keywords:
                field = self.column_named(model, by_name, keyword.value, keyword.arg)
                names.append(quote(field.sql_name))
                marks.append(bind(self.value(keyword.value, field.type), field.type))
                sets.append([field.sql_name, argument(marks[-1])])
            body = f"({', '.join(names)}) values ({', '.join(marks)})" if names else "default values"
            plan = {"op": "insert", "table": model.__table__, "set": sets, "returning": select_plan["columns"]}
            return one, model, f"insert into {table} {body} returning {columns}", args, plan

        conditions = [argument for name, step in builders if name == "filter" for argument in step.args]
        if terminal in ("all", "first", "count"):
            conditions += call.args
        elif call.args:
            raise self.error(call, f"`{terminal}` takes only keyword arguments" if terminal == "update" else f"`{terminal}` takes no arguments")
        where = [self.condition_sql(model, by_name, test, args, reads) for test in conditions]
        sql_where = f" where {' and '.join(part.sql for part in where)}" if where else ""
        filter_plan = {"filter": where[0].plan if len(where) == 1 else join("and", where).plan} if where else {}

        if terminal in ("update", "delete"):
            if not where:
                raise self.error(call, f"`{terminal}` without a `filter` would change every row: add `filter(...)`, or write the SQL yourself")
            if any(name in ("order_by", "limit", "offset") for name, _ in builders):
                raise self.error(call, f"`{terminal}` does not take `order_by`, `limit` or `offset`")
            if terminal == "delete":
                if call.keywords:
                    raise self.error(call, "`delete` takes no arguments")
                plan = {"op": "delete", "table": model.__table__, **filter_plan}
                return execute, int, f"delete from {table}{sql_where}", args, plan
            if not call.keywords or any(keyword.arg is None for keyword in call.keywords):
                raise self.error(call, "write `update(name=value, ...)`")
            sets, set_plan = [], []
            for keyword in call.keywords:
                field = self.column_named(model, by_name, keyword.value, keyword.arg)
                marker = bind(self.value(keyword.value, field.type), field.type)
                sets.append(f"{quote(field.sql_name)} = {marker}")
                set_plan.append([field.sql_name, argument(marker)])
            plan = {"op": "update", "table": model.__table__, "set": set_plan, **filter_plan}
            return execute, int, f"update {table} set {', '.join(sets)}{sql_where}", args, plan

        if terminal == "count":
            if builders and any(name != "filter" for name, _ in builders):
                raise self.error(call, "`count` does not take `order_by`, `limit` or `offset`")
            plan = {"op": "count", "table": model.__table__, **filter_plan}
            return one, int, f"select count(*) from {table}{sql_where}", args, plan

        order, order_plan, limit, offset = [], [], None, None
        for name, step in builders:
            if name == "order_by":
                for item in step.args:
                    sql_item, plan_item = self.order_sql(model, by_name, item)
                    order.append(sql_item)
                    order_plan.append(plan_item)
            elif name in ("limit", "offset"):
                [count] = self.arguments(step, 1, "a count")
                value = self.infer(count)
                if value.type is not int:
                    raise self.error(step, f"`{name}` takes an int, not {type_name(value.type)}")
                marker = bind(value.ir, int)
                limit, offset = (marker, offset) if name == "limit" else (limit, marker)
        if terminal == "first":
            if limit:
                raise self.error(call, "`first` is one row already, so `limit` has no use: write `all()` for several")
            limit = "1"
        sql = f"select {columns} from {table}{sql_where}"
        sql += f" order by {', '.join(order)}" if order else ""
        sql += f" limit {limit}" if limit else ""
        sql += f" offset {offset}" if offset else ""
        plan = {**select_plan, **filter_plan}
        if order_plan:
            plan["order"] = order_plan
        if limit:
            plan["limit"] = {"value": 1} if limit == "1" and terminal == "first" else {"arg": argument(limit)}
        if offset:
            plan["offset"] = {"arg": argument(offset)}
        return (many if terminal == "all" else maybe), model, sql, args, plan

    def arguments(self, call, count: int, what: str) -> list:
        if len(call.args) != count or call.keywords:
            raise self.error(call, f"`{call.func.attr}` takes {what}")
        return call.args

    def create_values(self, call) -> list:
        """The columns to set, from `create(name=value, ...)` or from `create(user)`, which takes each field of `user`."""
        if not call.args and not any(keyword.arg is None for keyword in call.keywords):
            return call.keywords
        if len(call.args) == 1 and not call.keywords:
            source = self.infer(call.args[0]).type
            if dataclasses.is_dataclass(source):
                return [
                    ast.copy_location(ast.keyword(arg=field.name, value=ast.copy_location(
                        ast.Attribute(value=call.args[0], attr=field.name, ctx=ast.Load()), call)), call)
                    for field in fields_of(source)
                ]
        raise self.error(call, "write `create(name=value, ...)`, or `create(user)` with a dataclass")

    def column(self, model, by_name: dict, node):
        """The field of a `Model.column` expression, or None for anything else."""
        if not isinstance(node, ast.Attribute):
            return None
        owner = find_global(self.handler, node.value)
        if not (isinstance(owner, type) and issubclass(owner, Model)):
            return None
        if owner is not model:
            raise self.error(node, f"this query is on {model.__name__}, so {ast.unparse(node)} is a column of another table")
        if node.attr not in by_name:
            raise self.error(node, f"{model.__name__} has no column {node.attr!r}")
        return by_name[node.attr]

    def column_named(self, model, by_name: dict, node, name: str):
        if name not in by_name:
            raise self.error(node, f"{model.__name__} has no column {name!r}")
        return by_name[name]

    def same_type(self, node, field, value) -> None:
        kind = base(without_none(value.type))
        # Postgres compares a float column with an int.
        if kind != base(without_none(field.type)) and not (kind is int and without_none(field.type) is float):
            raise self.error(node, f"column {field.name!r} is {type_name(field.type)}, but this is {type_name(value.type)}")

    def order_sql(self, model, by_name: dict, node) -> tuple:
        direction = ""
        if isinstance(node, ast.Call) and find_global(self.handler, node.func) in (asc, desc) and len(node.args) == 1:
            direction = " desc" if find_global(self.handler, node.func) is desc else ""
            node = node.args[0]
        field = self.column(model, by_name, node)
        if field is None:
            raise self.error(node, "`order_by` takes columns, like `User.name` or `desc(User.created)`")
        return quote(field.sql_name) + direction, {"col": field.sql_name, "desc": bool(direction)}

    def condition_sql(self, model, by_name: dict, node, args: list, skip_none: bool) -> Condition:
        """Turns a condition on columns into SQL and a plan. A comparison with a None input is left out if `skip_none`."""
        def again(inner, skip: bool) -> Condition:
            return self.condition_sql(model, by_name, inner, args, skip)

        match node:
            # Left out under `and` only: under `or` or `not` it would change what the rest means.
            case ast.BoolOp(op=ast.And(), values=values):
                return join("and", [again(value, skip_none) for value in values])
            case ast.BoolOp(op=ast.Or(), values=values):
                return join("or", [again(value, False) for value in values])
            case ast.UnaryOp(op=ast.Not(), operand=operand):
                inner = again(operand, False)
                return Condition(f"not {inner.sql}", {"c": "not", "of": inner.plan})
            case ast.Compare(ops=[_, _, *_]):
                raise self.error(node, "compare once, like `User.age >= 18`: join two with `and`")
            case ast.Compare(left=left, ops=[op], comparators=[right]):
                field = self.column(model, by_name, left)
                if field is None:
                    field, left, right = self.column(model, by_name, right), right, left
                    op = MIRROR.get(type(op), type(op))()
                if field is None:
                    raise self.error(node, "a condition compares a column, like `User.age >= 18`")
                return self.column_comparison(node, field, op, right, args, skip_none)
        field = self.column(model, by_name, node)
        if field is not None and field.type is bool:
            return Condition(quote(field.sql_name), {"c": "flag", "col": field.sql_name})
        raise self.error(node, f"`{ast.unparse(node)}` cannot be a condition: compare a column, like `User.age >= 18`")

    def column_comparison(self, node, field, op, right, args: list, skip_none: bool) -> Condition:
        column = quote(field.sql_name)
        if isinstance(op, (ast.Is, ast.IsNot)):
            if not (isinstance(right, ast.Constant) and right.value is None):
                raise self.error(node, "`is` only works with None")
            negated = isinstance(op, ast.IsNot)
            return Condition(f"{column} is {'not ' if negated else ''}null", {"c": "null", "col": field.sql_name, "not": negated})
        if isinstance(right, ast.Constant) and right.value is None:
            raise self.error(node, f"write `{ast.unparse(node.left)} is None` to compare with None")

        if isinstance(op, (ast.In, ast.NotIn)):
            raise self.error(node, "`in` is not supported yet, because the engine cannot send a list as a value: write `or` conditions, or the SQL")
        value = self.infer(right)
        if type(op) not in OPERATORS:
            raise self.error(node, "this comparison is not supported")
        self.same_type(node, field, value)
        sql_op = OPERATORS[type(op)]
        entry = {"value": value.ir, "type": self.types.type(value.type)}
        if is_optional(value.type):
            if not (skip_none and "input" in value.ir):
                raise self.error(node, f"`{ast.unparse(right)}` can be None here: only an optional input directly in a read's `filter`, or joined by `and`, is skipped when None")
            args += [entry, entry]
            number = len(args)
            compared = {"c": "cmp", "col": field.sql_name, "op": PLAN_OPERATORS[sql_op], "arg": number - 1}
            return Condition(
                f"(${number - 1} is null or {column} {sql_op} ${number})",
                {"c": "or", "of": [{"c": "argnull", "arg": number - 2}, compared]},
            )
        args.append(entry)
        return Condition(f"{column} {sql_op} ${len(args)}", {"c": "cmp", "col": field.sql_name, "op": PLAN_OPERATORS[sql_op], "arg": len(args) - 1})
