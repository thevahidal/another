import json
from dataclasses import dataclass

import pytest

import another
from another import Another, CompileError
from another.db import execute, many, maybe, one
from another.errors import HTTPError
from another.compiler import compile_app
from another.sql import skip_quoted, writes

LIMIT = 10


@dataclass
class User:
    id: int
    name: str
    bio: str | None = None


@dataclass
class Page:
    user: User
    names: list[str]


def compile_one(handler, method="get"):
    app = Another()
    getattr(app, method)("/{id}")(handler)
    return json.loads(compile_app(app))["routes"][0]


def fetch(local, sql, *args, mode="maybe", row=None, missing=None):
    args = [{"value": value, "type": hint} for value, hint in args]
    query = {"local": local, "mode": mode, "row": row or {"type": 0}, "sql": sql, "args": args, "at": f"{__file__}:"}
    return query if missing is None else {**query, "missing": missing}


def without_lines(code):
    """Leaves out the line number, which moves when this file changes."""
    for statement in code:
        for query in statement.get("fetch", []):
            query["at"] = query["at"].rsplit(":", 1)[0] + ":"
    return code


def test_queries_ir():
    def handler(id: int, tag: str | None = None) -> Page:
        if id < 0:
            raise HTTPError(422, "id must not be negative")
        user = one(User, t"select * from users where id = {id}")
        names = many(str, t"select name from users where {tag} is null or tag = {tag} limit {LIMIT}")
        return Page(user, names)

    route = compile_one(handler)
    assert route["locals"] == 2
    assert without_lines(route["code"]) == [
        {"if": {"condition": {"<": [{"input": 0}, {"lit": 0}]},
                "then": [{"abort": {"status": 422, "message": "id must not be negative"}}], "else": []}},
        {"fetch": [
            fetch(0, "select * from users where id = $1", ({"input": 0}, "int"),
                  missing={"status": 404, "message": "User not found"}),
            fetch(
                1, "select name from users where $1 is null or tag = $2 limit $3",
                ({"input": 1}, {"optional": "str"}), ({"input": 1}, {"optional": "str"}), ({"lit": 10}, "int"),
                mode="many", row="str",
            ),
        ]},
        {"return": {"new": {"type": 1, "values": [{"local": 0}, {"local": 1}]}}},
    ]


@pytest.mark.parametrize("body, returns, row, missing", [
    ("return one(int, t'select 1')", "int", "int", {"status": 404, "message": "Not Found"}),
    ("return one(User, t'select 1')", "User", {"type": 0}, {"status": 404, "message": "User not found"}),
    (
        "found = maybe(User, t'select 1')\n    if found is None:\n        raise HTTPError(410, 'Gone')\n    return found",
        "User", {"type": 0}, {"status": 410, "message": "Gone"},
    ),
    (
        "found = many(User, t'select 1')\n    if not found:\n        raise Gone()\n    return found",
        "list[User]", {"type": 0}, {"status": 410, "message": "Gone"},
    ),
    ("return many(User, t'select 1')", "list[User]", {"type": 0}, None),
])
def test_missing_rows(tmp_path, body, returns, row, missing):
    file = tmp_path / "app.py"
    file.write_text(
        "from another.db import many, maybe, one\n"
        "from another.errors import HTTPError\n"
        "from test_queries import User\n"
        "class Gone(HTTPError):\n    status = 410\n"
        f"def handler() -> {returns}:\n    {body}\n"
    )
    namespace = {}
    exec(compile(file.read_text(), str(file), "exec"), namespace)
    app = Another()
    app.get("/")(namespace["handler"])

    [route] = json.loads(compile_app(app))["routes"]
    [fetched, returned] = route["code"]
    [query] = fetched["fetch"]
    assert (query["row"], query.get("missing")) == (row, missing)
    assert returned == {"return": {"local": 0}}


def test_maybe_narrows_after_a_check():
    def handler(id: int) -> str:
        user = maybe(User, t"select * from users where id = {id}")
        if user is None:
            return "nobody"
        return user.name

    assert compile_one(handler)["code"][-1] == {"return": {"field": [{"local": 0}, 1]}}


@pytest.mark.parametrize("text, rest", [
    ("select 1", None),
    ("where name = 'it''s'", None),
    ("where name = '", "[^']*'"),
    ("-- a comment\n", None),
    ("-- a comment", r".*?\n"),
    ("/* a */ x /* b", "/*"),
    ("/* a /* b */ c", "/*"),
    ("/* a /* b */ c */ d", None),
    ("/* a /* b", "/*/*"),
    ("a$1 and b$c$ = x", None),
    ('"quoted ""name"""', None),
    ("e'\\'' and E'", r"(?:\\.|[^\\'])*'"),
    ("type'x'", None),
    ("$$ ' $$ $tag$ $$ ", r".*?\$tag\$"),
])
def test_quotes_and_comments(text, rest):
    assert skip_quoted(text, None) == rest


@pytest.mark.parametrize("text", ["where id = $1", "where id=$2", "($1)", "/* a */ $1"])
def test_numbered_parameters_are_refused(text):
    with pytest.raises(ValueError, match="instead of `\\$1`"):
        skip_quoted(text, None)


def shape(code):
    """Writes the statements in short: the queries of each fetch, and what else there is."""
    result = []
    for statement in code:
        [kind] = statement
        if kind == "fetch":
            result.append([query["local"] for query in statement["fetch"]])
        elif kind == "if":
            branches = statement["if"]["then"], statement["if"]["else"]
            result.append(("if", *[shape(branch) for branch in branches if branch]))
        else:
            result.append(kind)
    return result


def test_grouping():
    def together(id: int) -> Page:
        user = one(User, t"select * from users where id = {id}")
        names = many(str, t"select name from users where id <> {id}")
        return Page(user, names)

    def dependent(id: int) -> Page:
        user = one(User, t"select * from users where id = {id}")
        names = many(str, t"select name from users where id <> {user.id}")
        return Page(user, names)

    def computed(id: int) -> Page:
        user = one(User, t"select * from users where id = {id}")
        names = many(str, t"select name from users where id <> {id + 1}")
        return Page(user, names)

    def name_between(id: int) -> Page:
        user = one(User, t"select * from users where id = {id}")
        other = id
        names = many(str, t"select name from users where id <> {other}")
        return Page(user, names)

    def in_branch(id: int) -> Page:
        user = maybe(User, t"select * from users where id = {id}")
        if user is None:
            other = one(User, t"select * from users limit 1")
            return Page(other, [])
        names = many(str, t"select name from users where id <> {user.id}")
        if not names:
            raise HTTPError(404, "No one else")
        return Page(user, names)

    assert shape(compile_one(together)["code"]) == [[0, 1], "return"]
    assert shape(compile_one(dependent)["code"]) == [[0], [1], "return"]
    assert shape(compile_one(computed)["code"]) == [[0], [1], "return"]
    assert shape(compile_one(name_between)["code"]) == [[0], "let", [2], "return"]
    assert shape(compile_one(in_branch)["code"]) == [[0], ("if", [[1], "return"]), [2], "return"]


def test_three_in_a_group_keep_their_order():
    def three(id: int) -> list[str]:
        a = one(User, t"select * from users where id = {id}")
        b = maybe(User, t"select * from users where id = {id}")
        if b is None:
            raise HTTPError(410, "Gone")
        c = many(str, t"select name from users where id > {id}")
        return [a.name, b.name] if c else c

    [fetched, _] = compile_one(three)["code"]
    assert [query.get("missing") for query in fetched["fetch"]] == [
        {"status": 404, "message": "User not found"}, {"status": 410, "message": "Gone"}, None,
    ]


def test_values_are_computed_in_a_query():
    def handler(id: int) -> list[str]:
        user = one(User, t"select * from users where id = {id}")
        return many(str, t"select name from users where id between {user.id - 1} and {max(user.id, id)}")

    last = compile_one(handler)["code"][1]
    assert [arg["value"] for arg in last["fetch"][0]["args"]] == [
        {"-": [{"field": [{"local": 0}, 0]}, {"lit": 1}]}, {"max": [{"field": [{"local": 0}, 0]}, {"input": 0}]},
    ]


def rejected():
    def in_quotes(id: int) -> User:
        return one(User, t"select * from users where name like '%{id}%'")

    def in_comment(id: int) -> User:
        return one(User, t"select * from users -- {id}\n")

    def in_dollar_quotes(id: int) -> User:
        return one(User, t"select $x${id}$x$")

    def numbered(id: int) -> User:
        return one(User, t"select * from users where id = $1")

    def conversion(id: int) -> User:
        return one(User, t"select * from users where id = {id!r}")

    def format_spec(id: int) -> User:
        return one(User, t"select * from users where id = {id:d}")

    def f_string(id: int) -> User:
        return one(User, f"select * from users where id = {id}")

    def plain_string(id: int) -> User:
        return one(User, "select * from users")

    def none(id: int) -> User:
        return one(User, t"select * from users where id = {None}")

    def whole_row(id: int) -> User:
        user = one(User, t"select * from users where id = {id}")
        return one(User, t"select * from users where id = {user}")

    def maybe_row_field(id: int) -> User:
        user = maybe(User, t"select * from users where id = {id}")
        return one(User, t"select * from users where id = {user.id}")

    def nested(id: int) -> Page:
        return Page(one(User, t"select * from users where id = {id}"), [])

    def in_condition(id: int) -> int:
        if one(int, t"select 1"):
            return 1
        return 2

    def statement(id: int) -> None:
        one(int, t"select 1")

    def in_nested_comment(id: int) -> User:
        return one(User, t"select * from users /* a /* b */ where id = {id} */")

    def execute_or_other(id: int) -> None:
        execute(t"delete from users") or print("none")

    def optional_row(id: int) -> int:
        return one(int | None, t"select 1")

    def list_row(id: int) -> int:
        return one(list[int], t"select 1")

    def class_row(id: int) -> int:
        return one(Another, t"select 1")

    def wrong_type(id: int) -> int:
        return one(str, t"select 1")

    def optional_result(id: int) -> User:
        return maybe(User, t"select 1")

    return [
        (in_quotes, r"`\{id\}` is inside quotes or a comment"),
        (in_comment, "inside quotes or a comment"),
        (in_dollar_quotes, "inside quotes or a comment"),
        (numbered, r"instead of `\$1`"),
        (conversion, "`!r` and `:format`"),
        (format_spec, "`!r` and `:format`"),
        (f_string, "must be a t-string"),
        (plain_string, "must be a t-string"),
        (none, "must be one value"),
        (whole_row, "must be one value"),
        (maybe_row_field, "`user` can be None here"),
        (nested, "must stand alone"),
        (in_condition, "must stand alone"),
        (statement, "handler may only contain"),
        (in_nested_comment, "inside quotes or a comment"),
        (execute_or_other, "handler may only contain"),
        (optional_row, "row type must be"),
        (list_row, "row type must be"),
        (class_row, "row type must be"),
        (wrong_type, "expected int, got str"),
        (optional_result, r"expected User, got User \| None"),
    ]


@pytest.mark.parametrize("handler, reason", rejected())
def test_rejected(handler, reason):
    with pytest.raises(CompileError, match=reason):
        compile_one(handler)


@pytest.mark.parametrize("sql, expected", [
    ("select 1", False),
    ("  -- a\n /* b /* c */ */ insert into t values (1)", True),
    ("UPDATE t set a = 1", True),
    ("with x as (delete from t returning *) select * from x", False),
    ("/* unclosed insert", False),
    ("deleted", False),
])
def test_writes(sql, expected):
    assert writes(sql) == expected


@pytest.mark.parametrize("method", ["get", "head"])
def test_writes_in_get(method):
    def executes(id: int) -> None:
        execute(t"delete from users where id = {id}")

    def inserts(id: int) -> int:
        return one(int, t"insert into users (id) values ({id}) returning id")

    for handler, reason in [(executes, f"a {method.upper()} handler only reads, so it cannot write"), (inserts, "this SQL writes")]:
        with pytest.raises(CompileError, match=reason):
            compile_one(handler, method)


def test_groups_in_head():
    def handler(id: int) -> None:
        user = one(User, t"select * from users where id = {id}")
        names = many(str, t"select name from users")

    assert len(compile_one(handler, "head")["code"][0]["fetch"]) == 2


def test_execute():
    def handler(id: int) -> None:
        changed = execute(t"update users set name = 'x' where id = {id}")
        if not changed:
            raise HTTPError(404, "No user")
        execute(t"delete from users where id = {changed}")

    route = compile_one(handler, "post")
    assert without_lines(route["code"]) == [
        {"fetch": [{"local": 0, "mode": "execute", "sql": "update users set name = 'x' where id = $1",
                    "args": [{"value": {"input": 0}, "type": "int"}], "at": f"{__file__}:",
                    "missing": {"status": 404, "message": "No user"}}]},
        {"fetch": [{"local": 1, "mode": "execute", "sql": "delete from users where id = $1",
                    "args": [{"value": {"local": 0}, "type": "int"}], "at": f"{__file__}:"}]},
        {"return": None},
    ]


def test_execute_each():
    def handler(id: int) -> int:
        users = many(User, t"select * from users")
        return execute(t"insert into seen values ({id}, {user.id})" for user in users)

    [_, fetch, _] = compile_one(handler, "post")["code"]
    assert fetch["fetch"][0]["each"] == {"list": {"local": 0}, "local": 1}
    assert fetch["fetch"][0]["args"] == [
        {"value": {"input": 0}, "type": "int"}, {"value": {"field": [{"local": 1}, 0]}, "type": "int"},
    ]


def test_execute_each_refusals():
    def not_list(id: int) -> int:
        return execute(t"delete from users where id = {i}" for i in id)

    def filtered(id: int) -> int:
        users = many(User, t"select * from users")
        return execute(t"delete from users where id = {u.id}" for u in users if u.id == id)

    def name_taken(id: int) -> int:
        users = many(User, t"select * from users")
        return execute(t"delete from users where id = {id}" for id in users)

    def used_after(id: int) -> int:
        users = many(User, t"select * from users")
        execute(t"delete from users where id = {u.id}" for u in users)
        return u.id

    for handler, reason in [(not_list, "must be a list"), (filtered, "no `if`"), (name_taken, "'id' already has a value"),
                            (used_after, "'u'")]:
        with pytest.raises(CompileError, match=reason):
            compile_one(handler, "post")


def test_independent_queries_are_grouped_in_a_handler_that_writes_too():
    def handler(id: int) -> int:
        user = one(User, t"select * from users where id = {id}")
        return execute(t"insert into seen values ({id}, 1)")

    [group, _] = compile_one(handler, "post")["code"]
    assert [fetch["mode"] for fetch in group["fetch"]] == ["maybe", "execute"]


def test_a_write_that_needs_an_earlier_result_is_not_grouped():
    def handler(id: int) -> int:
        user = one(User, t"select * from users where id = {id}")
        return execute(t"insert into seen values ({id}, {user.id})")

    assert [len(statement["fetch"]) for statement in compile_one(handler, "post")["code"][:2]] == [1, 1]


@pytest.mark.parametrize("function", [one, maybe, many])
def test_queries_need_the_engine(function):
    with pytest.raises(RuntimeError, match="only works in a handler"):
        function(int, t"select 1")


def test_query_limit(tmp_path):
    lines = [f"    a{n} = one(int, t'select {n}')" for n in range(17)]
    file = tmp_path / "many_queries.py"
    file.write_text("from another.db import one\n\ndef handler() -> int:\n" + "\n".join(lines) + "\n    return a0\n")
    namespace = {}
    exec(compile(file.read_text(), str(file), "exec"), namespace)
    app = Another()
    app.get("/")(namespace["handler"])

    with pytest.raises(CompileError, match=r"many_queries.py:20: more than 16 queries in one handler"):
        compile_app(app)

    app = Another()
    file.write_text(file.read_text().replace(lines[-1] + "\n", ""))
    namespace = {}
    exec(compile(file.read_text(), str(file), "exec"), namespace)
    app.get("/")(namespace["handler"])
    assert sum(len(statement.get("fetch", [])) for statement in json.loads(compile_app(app))["routes"][0]["code"]) == 16


def test_branches_never_share_a_group():
    def handler(flag: bool) -> int | None:
        if flag:
            a = one(int, t"select 1")
        else:
            b = one(int, t"select 2")
            return b
        return a

    [branch, *_] = compile_one(handler)["code"]
    assert [len(statement["fetch"]) for statement in branch["if"]["then"]] == [1]
    assert [statement["fetch"][0]["sql"] for statement in branch["if"]["else"] if "fetch" in statement] == ["select 2"]
