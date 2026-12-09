import json
import random
from dataclasses import dataclass

import pytest

from another import Another, CompileError
from another.errors import HTTPError
from another.compiler import compile_app
from another.testclient import TestClient

MAX_PAGE = 100
GREETING = "hej"
DEBUG = False


@dataclass
class Page:
    limit: int
    offset: int
    label: str | None = None


@dataclass
class Book:
    pages: list[Page]
    best: Page | None


app = Another()


@app.get("/double")
def double(n: int) -> int:
    return n * 2


@app.get("/page")
def page(number: int = 1, size: int | None = None, label: str | None = None) -> Page:
    if size is not None and not 1 <= size <= MAX_PAGE:
        raise HTTPError(422, GREETING)
    limit = size or 20
    result = Page(limit, (max(number, 1) - 1) * limit, label and label)
    if result.offset >= 1000:
        kind = "far"
        note = None
    else:
        kind = "near"
        note = "x"
    if note is None:
        return Page(result.limit, result.offset, kind)
    if DEBUG:
        return Page(len(note), 0)
    return result


@app.get("/book")
def book(n: int) -> Book:
    first = Page(n, n * n)
    both = Book([first, Page(first.offset + 1, 0, "b")], None)
    if both.best or not both.pages:
        raise HTTPError(500, "never")
    size = len(both.pages)
    best = Page(size, n) if n % 2 == 0 else both.best
    if best is None and first.label is None:
        last = first
    else:
        last = best or Page(0, 0)
    return Book(both.pages if n > 1 else [last], best)


@app.get("/narrowed")
def narrowed(a: int | None = None, b: int | None = None) -> int:
    if a is None or b is None:
        return -1
    return a - b


@app.get("/unused")
def unused(n: int) -> str:
    inverse = 10 // n
    return "ok"


@app.get("/retyped")
def retyped(n: int) -> str:
    if n > 0:
        label = n * 2
        return "big" if label > 5 else "small"
    label = "other"
    return label


@pytest.fixture(scope="module")
def client():
    return TestClient(app)


@pytest.mark.parametrize("handler, arguments", [
    (double, {"n": 21}),
    (double, {"n": -(2**62)}),
    *[(page, {"number": number}) for number in (-5, 1, 3, 51, 52)],
    *[(page, {"number": 11, "size": size}) for size in (1, 99, 100)],
    (page, {"label": ""}),
    (page, {"label": "é"}),
    *[(book, {"n": n}) for n in (-2, 1, 2, 3, 4)],
    (narrowed, {}), (narrowed, {"a": 1}), (narrowed, {"b": 1}), (narrowed, {"a": 0, "b": 5}),
    (unused, {"n": 3}),
    *[(retyped, {"n": n}) for n in (-1, 1, 3)],
])
def test_handlers_match_python(client, handler, arguments):
    response = client.get(f"/{handler.__name__}", query=arguments)

    expected = json.dumps(handler(**arguments), default=vars)
    assert (response.status_code, response.json()) == (200, json.loads(expected))


def test_constant_message(client):
    for size in (0, -1, 101):
        response = client.get("/page", query={"size": size})
        assert (response.status_code, response.json()) == (422, {"error": GREETING})


@pytest.mark.parametrize("path, n", [
    ("/double", 2**62), ("/double", -(2**62) - 1), ("/book", 2**32), ("/unused", 0),
])
def test_overflow_and_division_by_zero_are_500(client, path, n):
    response = client.get(path, query={"n": n})

    assert (response.status_code, response.json()) == (500, {"error": "Internal Server Error"})


class Generator:
    """Writes random expressions that a type checker accepts."""

    def __init__(self, seed: int) -> None:
        self.random = random.Random(seed)

    def pick(self, *options):
        return self.random.choice(options)

    def int(self, depth: int) -> str:
        if depth == 0:
            return self.pick("a", "b", "c", "0", "1", "-3", "7", "MAX_PAGE")
        left, right = self.int(depth - 1), self.int(depth - 1)
        return self.pick(
            f"({left} {self.pick('+', '-', '*', '//', '%')} {right})",
            f"(-{left})",
            f"{self.pick('min', 'max')}({left}, {right}, {self.int(0)})",
            f"len({self.str(depth - 1)})",
            f"({left} {self.pick('and', 'or')} {right})",
            f"(m or {right})",
            f"(m if m is not None else {right})",
            f"({left} if {self.any(depth - 1)} else {right})",
        )

    def str(self, depth: int) -> str:
        if depth == 0:
            return self.pick("s", "u", "''", "'b'", "'é'", "GREETING")
        left, right = self.str(depth - 1), self.str(depth - 1)
        return self.pick(
            f"{self.pick('min', 'max')}({left}, {right})",
            f"({left} {self.pick('and', 'or')} {right})",
            f"(t or {right})",
            f"({left} if {self.any(depth - 1)} else {right})",
        )

    def bool(self, depth: int) -> str:
        if depth == 0:
            return self.pick("f", "True", "DEBUG", "t is None", "m is not None", "t == s", "m != a")
        kind = self.pick(self.int, self.str)
        left, right = kind(depth - 1), kind(depth - 1)
        compare = ("<", "<=", ">", ">=", "==", "!=")
        return self.pick(
            f"({left} {self.pick(*compare)} {right})",
            f"({left} {self.pick(*compare)} {right} {self.pick(*compare)} {kind(0)})",
            f"({self.bool(depth - 1)} {self.pick('and', 'or')} {self.bool(depth - 1)})",
            f"(not {self.any(depth - 1)})",
            f"(m is not None and m < {self.int(depth - 1)})",
            f"(t is None or t >= {self.str(depth - 1)})",
            f"(not t or len(t) == {self.int(depth - 1)})",
        )

    def any(self, depth: int) -> str:
        """An expression of which only the truth matters."""
        expression = self.pick(self.int, self.str, self.bool)(depth)
        return self.pick(expression, expression, "m", "t", f"(t and {expression})", f"({expression} or m)")


ARGUMENTS = [
    {"a": a, "b": b, "c": c, "s": s, "u": u, "f": f, "t": t, "m": m}
    for a, b, c, s, u, f, t, m in [
        (0, 0, 0, "", "", False, None, None),
        (1, -1, 2, "a", "b", True, "", 0),
        (-7, 2, 3, "é", "e", False, "é", -1),
        (7, -2, -3, "😀", "\uffff", True, "hej", 5),
        (13, 5, 100, "hej", "hejsan", False, "z", None),
    ]
]


def random_handler(file, generator):
    kind = generator.pick("int", "str", "bool")
    expression = getattr(generator, kind)(generator.pick(1, 2, 3))
    file.write_text(
        "def handler(a: int, b: int, c: int, s: str, u: str, f: bool, t: str | None = None, m: int | None = None)"
        f" -> {kind}:\n    result = {expression}\n    return result\n"
    )
    namespace = {"MAX_PAGE": MAX_PAGE, "GREETING": GREETING, "DEBUG": DEBUG}
    exec(compile(file.read_text(), str(file), "exec"), namespace)
    return expression, namespace["handler"]


def test_random_expressions_match_python(tmp_path):
    generator = Generator(1)
    app = Another()
    handlers = []
    for number in range(1000):
        expression, handler = random_handler(tmp_path / f"handler{number}.py", generator)
        one = Another()
        one.get("/")(handler)
        try:
            compile_app(one)
        except CompileError as e:
            # Some expressions check twice for None.
            assert e.reason == "this value is never None", expression
            continue
        app.get(f"/{len(handlers)}")(handler)
        handlers.append((expression, handler))
    assert len(handlers) > 500

    client = TestClient(app)
    for number, (expression, handler) in enumerate(handlers):
        for arguments in ARGUMENTS:
            try:
                expected = 200, handler(**arguments)
            except ZeroDivisionError:
                expected = 500, {"error": "Internal Server Error"}
            if type(expected[1]) is int and abs(expected[1]) >= 2**63:
                continue
            query = {name: json.dumps(value) if isinstance(value, bool) else value for name, value in arguments.items()}
            response = client.get(f"/{number}", query={name: value for name, value in query.items() if value is not None})
            assert (response.status_code, response.json()) == expected, (expression, arguments)


def test_names_ir():
    app = Another()

    @app.get("/")
    def handler(n: int, label: str | None = None) -> Page:
        size = n + 1
        result = Page(size, -n, label)
        if size > 5:
            kind = "big"
        else:
            kind = label
        return Page(result.offset, result.limit, kind)

    route = json.loads(compile_app(app))["routes"][0]
    assert route["locals"] == 3
    assert route["code"] == [
        {"let": {"local": 0, "value": {"+": [{"input": 0}, {"lit": 1}]}}},
        {"let": {"local": 1, "value": {"new": {"type": 0, "values": [
            {"local": 0}, {"-": [{"lit": 0}, {"input": 0}]}, {"input": 1},
        ]}}}},
        {"if": {
            "condition": {">": [{"local": 0}, {"lit": 5}]},
            "then": [{"let": {"local": 2, "value": {"lit": "big"}}}],
            "else": [{"let": {"local": 2, "value": {"input": 1}}}],
        }},
        {"return": {"new": {"type": 0, "values": [
            {"field": [{"local": 1}, 1]}, {"field": [{"local": 1}, 0]}, {"local": 2},
        ]}}},
    ]
