import json
from dataclasses import dataclass

import pytest

import another
from another import Another, CompileError, abort, many, maybe, one
from another.compiler import compile_app
from another.sql import skip_quoted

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


def fetch(local, sql, *args, mode="maybe", row=None):
    args = [{"value": value, "type": hint} for value, hint in args]
    at = f"{__file__}:"
    return {"local": local, "mode": mode, "row": row or {"type": 0}, "sql": sql, "args": args, "at": at}


def without_lines(code):
    """Leaves out the line number, which moves when this file changes."""
    for statement in code:
        for query in statement.get("fetch", []):
            query["at"] = query["at"].rsplit(":", 1)[0] + ":"
    return code


def test_queries_ir():
    def handler(id: int, tag: str | None = None) -> Page:
        if id < 0:
            abort(422, "id must not be negative")
        user = one(User, t"select * from users where id = {id}")
        names = many(str, t"select name from users where {tag} is null or tag = {tag} limit {LIMIT}")
        return Page(user, names)

    route = compile_one(handler)
    assert route["locals"] == 2
    assert without_lines(route["code"]) == [
        {"if": {"condition": {"<": [{"input": 0}, {"lit": 0}]},
                "then": [{"abort": {"status": 422, "message": "id must not be negative"}}], "else": []}},
        {"fetch": [fetch(0, "select * from users where id = $1", ({"input": 0}, "int"))]},
        {"if": {"condition": {"is_none": {"local": 0}},
                "then": [{"abort": {"status": 404, "message": "User not found"}}], "else": []}},
        {"fetch": [fetch(
            1, "select name from users where $1 is null or tag = $2 limit $3",
            ({"input": 1}, {"optional": "str"}), ({"input": 1}, {"optional": "str"}), ({"lit": 10}, "int"),
            mode="many", row="str",
        )]},
        {"return": {"new": {"type": 1, "values": [{"local": 0}, {"local": 1}]}}},
    ]


@pytest.mark.parametrize("query, row, check", [
    ("one(int, t'select 1')", "int", {"is_none": {"local": 0}}),
    ("maybe(User, t'select 1') or abort(410, 'Gone')", {"type": 0}, {"is_none": {"local": 0}}),
    ("many(User, t'select 1') or abort(410, 'Gone')", {"type": 0}, {"not": {"local": 0}}),
])
def test_missing_rows(tmp_path, query, row, check):
    file = tmp_path / "app.py"
    returns = "list[User]" if query.startswith("many") else "int" if "int" in query else "User"
    file.write_text(
        "from another import Another, abort, many, maybe, one\n"
        "from test_queries import User\n"
        f"def handler() -> {returns}:\n    return {query}\n"
    )
    namespace = {}
    exec(compile(file.read_text(), str(file), "exec"), namespace)
    app = Another()
    app.get("/")(namespace["handler"])

    [route] = json.loads(compile_app(app))["routes"]
    [_, missing, returned] = route["code"]
    assert route["code"][0]["fetch"][0]["row"] == row
    assert missing["if"]["condition"] == check
    message = "Gone" if "abort" in query else "Not Found"
    assert missing["if"]["then"] == [{"abort": {"status": 410 if "abort" in query else 404, "message": message}}]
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

    def computed(id: int) -> User:
        return one(User, t"select * from users where id = {id + 1}")

    def name(id: int) -> list[User]:
        user = one(User, t"select * from users where id = {id}")
        return many(User, t"select * from users where id > {user.id}")

    def none(id: int) -> User:
        return one(User, t"select * from users where id = {None}")

    def in_if(id: int) -> User:
        if id > 1:
            return one(User, t"select * from users where id = {id}")
        abort(404)

    def nested(id: int) -> Page:
        return Page(one(User, t"select * from users where id = {id}"), [])

    def in_condition(id: int) -> int:
        if one(int, t"select 1"):
            return 1
        return 2

    def statement(id: int) -> None:
        one(int, t"select 1")

    def one_int_or_abort(id: int) -> int:
        return one(int, t"select 0") or abort(410)

    def one_str_or_abort(id: int) -> str:
        return one(str, t"select ''") or abort(410)

    def one_row_or_abort(id: int) -> User:
        return one(User, t"select * from users") or abort(410)

    def in_nested_comment(id: int) -> User:
        return one(User, t"select * from users /* a /* b */ where id = {id} */")

    def maybe_int_or_abort(id: int) -> int:
        return maybe(int, t"select count(*) from users") or abort(404)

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
        (computed, "must be an input or a constant: compute it in SQL"),
        (name, "must be an input or a constant"),
        (none, "must be an input or a constant"),
        (in_if, "inside `if` is not supported yet"),
        (nested, "must stand alone"),
        (in_condition, "must stand alone"),
        (statement, "handler may only contain"),
        (one_int_or_abort, "`one` answers 404 by itself"),
        (one_str_or_abort, "`one` answers 404 by itself"),
        (one_row_or_abort, "`one` answers 404 by itself"),
        (in_nested_comment, "inside quotes or a comment"),
        (maybe_int_or_abort, "stored as 0 would be false"),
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


@pytest.mark.parametrize("method", ["post", "put", "patch", "delete"])
def test_queries_only_in_get(method):
    def handler(id: int) -> int:
        return one(int, t"select 1")

    with pytest.raises(CompileError, match="only work in GET handlers"):
        compile_one(handler, method)


def test_0_4_handlers_only_outside_get():
    def handler(req):
        return another.Response({})

    with pytest.raises(CompileError, match="a GET handler takes typed inputs"):
        Another().get("/")(handler)


@pytest.mark.parametrize("function", [one, maybe, many])
def test_queries_need_the_engine(function):
    with pytest.raises(RuntimeError, match="only works in a handler"):
        function(int, t"select 1")
