import json
import operator
import os
import random
import subprocess
import sys

import another_engine
import pytest

from test_engine import dump, give, handler, lit, make_ir, new, typed, value

INPUTS = [typed("body", "a", "int"), typed("body", "b", "int"), typed("body", "s", "str"), typed("body", "t", "str")]
TYPES = [{"name": "Pair", "fields": [["x", "int"], ["y", "str"]]}]
LIMIT = 2**63
NUMBERS = [0, 1, -1, 2, -2, 3, -7, 10, 2**31, LIMIT - 1, -LIMIT, -LIMIT + 1]
TEXTS = ["", "a", "b", "ab", "é", "￿", "\U0001f600"]
FAILED = object()

ARITHMETIC = {
    "+": operator.add, "-": operator.sub, "*": operator.mul, "//": operator.floordiv, "%": operator.mod,
    "min": min, "max": max,
}
COMPARISONS = {
    "<": operator.lt, "<=": operator.le, ">": operator.gt, ">=": operator.ge, "==": operator.eq, "!=": operator.ne,
}


def run(node, inputs):
    """What Python gives for the node, with 64-bit integers."""
    (name, args), = node.items()
    if name == "input":
        return inputs[args]
    if name == "lit":
        return args
    if name == "len":
        return len(run(args, inputs))
    if name == "not":
        return not run(args, inputs)
    if name == "list":
        return [run(item, inputs) for item in args]
    if name == "and":
        return run(args[0], inputs) and run(args[1], inputs)
    if name == "or":
        return run(args[0], inputs) or run(args[1], inputs)
    if name == "if":
        return run(args[1], inputs) if run(args[0], inputs) else run(args[2], inputs)
    result = (ARITHMETIC | COMPARISONS)[name](run(args[0], inputs), run(args[1], inputs))
    if type(result) is int and not -LIMIT <= result < LIMIT:
        raise OverflowError
    return result


def generate(choose, kind, depth):
    def make(kind):
        return generate(choose, kind, depth - 1)

    if depth == 0:
        if kind == "bool":
            return lit(choose([True, False]))
        numbers = [value(0), value(1), lit(choose(NUMBERS))]
        return choose(numbers if kind == "int" else [value(2), value(3), lit(choose(TEXTS))])
    shape = choose(["if", "and", "or", "own", "own", "own"])
    if shape == "if":
        return {"if": [make(choose(["int", "str", "bool"])), make(kind), make(kind)]}
    if shape != "own":
        return {shape: [make(kind), make(kind)]}
    if kind == "str":
        return {choose(["min", "max"]): [make("str"), make("str")]}
    if kind == "bool":
        side = choose(["int", "str"])
        return choose([{"not": make(side)}, {choose([*COMPARISONS]): [make(side), make(side)]}])
    return choose([
        {choose([*ARITHMETIC]): [make("int"), make("int")]},
        {choose([*ARITHMETIC]): [make("int"), make("int")]},
        {"len": choose([make("str"), {"list": [make("int")] * choose([0, 1, 2])}])},
    ])


def submit(engine, path, data):
    body = json.dumps(data).encode()
    head = f"POST {path} HTTP/1.1\r\nHost: a\r\nContent-Type: application/json\r\nContent-Length: {len(body)}\r\n\r\n"
    responses = []
    engine.submit(head.encode() + body, responses.append)
    return responses


def test_random_expressions_match_python():
    choose = random.Random(0).choice
    nodes = [generate(choose, choose(["int", "str", "bool"]), choose([1, 2, 3, 4])) for _ in range(1500)]
    routes = [handler("POST", f"/{index}", give(node), inputs=INPUTS) for index, node in enumerate(nodes)]
    engine = another_engine.Engine(json.dumps(make_ir(*routes)))

    cases = []
    for index, node in enumerate(nodes):
        for _ in range(10):
            inputs = [choose(NUMBERS), choose(NUMBERS), choose(TEXTS), choose(TEXTS)]
            try:
                expected = run(node, inputs)
            except (OverflowError, ZeroDivisionError):
                expected = FAILED
            cases.append((node, inputs, expected, submit(engine, f"/{index}", dict(zip("abst", inputs)))))
    engine.close()

    for node, inputs, expected, responses in cases:
        head, _, body = responses[0].partition(b"\r\n\r\n")
        if expected is FAILED:
            assert (head[9:12], body) == (b"500", b'{"error":"Internal Server Error"}'), (node, inputs)
        else:
            assert (head[9:12], body.decode()) == (b"200", dump(expected)), (node, inputs)
    failures = sum(expected is FAILED for _, _, expected, _ in cases)
    assert len(cases) / 20 < failures < len(cases) / 2


@pytest.mark.parametrize("node, problem", [
    ({"+": [value(0), value(1)]}, "+ failed: a result over 64 bits"),
    ({"//": [value(0), lit(0)]}, "// failed: division by zero or a result over 64 bits"),
    ({"%": [value(0), lit(0)]}, "% failed: division by zero"),
    ({"<": [value(0), lit(None)]}, "< failed: unexpected types"),
    ({"field": [new(0, value(0), value(2)), 2]}, "field failed: unexpected types"),
])
@pytest.mark.parametrize("has_stderr", [True, False])
def test_failures_are_logged_and_survived(node, problem, has_stderr):
    ir = make_ir(
        handler("POST", "/fail", give(node), inputs=INPUTS),
        handler("POST", "/fine", give({"max": [value(0), lit(1)]}), inputs=INPUTS),
        types=TYPES,
    )
    code = """
import json, os, sys
sys.path.insert(0, sys.argv[1])
import another_engine
from test_engine_expressions import submit
if sys.argv[2] == "broken":
    reader, writer = os.pipe()
    os.close(reader)
    os.dup2(writer, 2)
engine = another_engine.Engine(sys.stdin.read())
data = {"a": 2**63 - 1, "b": 1, "s": "", "t": ""}
responses = [submit(engine, path, data) for path in ["/fail", "/fine", "/fail", "/fine"]]
engine.close()
print([response[0][9:12].decode() for response in responses])
"""
    command = [sys.executable, "-c", code, os.path.dirname(__file__), "open" if has_stderr else "broken"]
    result = subprocess.run(command, input=json.dumps(ir), text=True, capture_output=True, timeout=20)

    assert result.stdout == "['500', '200', '500', '200']\n"
    assert result.stderr == (f"POST /fail: {problem}\n" * 2 if has_stderr else "")
