import json
from concurrent.futures import Future

import pytest

from test_engine import dump, give, handler, make_ir, new, typed, value

import another_engine

LINE = {"name": "Line", "fields": [["product", "str"], ["quantity", "int"], ["note", {"optional": "str"}]]}
ADDRESS = {"name": "Address", "fields": [["city", "str"], ["lines", {"list": "str"}]]}
ORDER = {"name": "Order", "fields": [
    ["customer", "str"], ["lines", {"list": {"type": 0}}], ["address", {"optional": {"type": 1}}],
    ["grid", {"optional": {"list": {"list": "int"}}}], ["count", "int"],
]}
INPUTS = [
    typed("body", "customer", "str"),
    typed("body", "lines", {"list": {"type": 0}}),
    typed("body", "address", {"optional": {"type": 1}}, default=None),
    typed("body", "grid", {"optional": {"list": {"list": "int"}}}, default=None),
]
ROUTE = handler(
    "POST", "/orders",
    give(new(2, value(0), value(1), value(2), value(3), {"len": value(1)})),
    inputs=INPUTS,
)
TYPES = [LINE, ADDRESS, ORDER]


@pytest.fixture(scope="module")
def engine():
    engine = another_engine.Engine(json.dumps(make_ir(ROUTE, types=TYPES)))
    yield engine
    engine.close()


def ask(engine, body):
    body = body if isinstance(body, bytes) else dump(body).encode()
    head = f"POST /orders HTTP/1.1\r\nHost: a\r\nContent-Type: application/json\r\nContent-Length: {len(body)}\r\n\r\n"
    future = Future()
    engine.submit(head.encode() + body, future.set_result)
    head, _, body = future.result(10).partition(b"\r\n\r\n")
    return int(head[9:12]), json.loads(body)


ORDER_IN = {
    "customer": "Ada",
    "lines": [{"product": "tea", "quantity": 2, "note": None, "extra": [1]}, {"product": "é", "quantity": -1, "note": "x"}],
    "address": {"city": "Oslo", "lines": ["a", "b"]},
    "grid": [[1, 2], [], [3]],
}


def test_nested_values_are_read(engine):
    expected = dict(ORDER_IN, lines=[{"product": "tea", "quantity": 2, "note": None}, ORDER_IN["lines"][1]], count=2)
    assert ask(engine, ORDER_IN) == (200, expected)
    assert ask(engine, {"customer": "Bo", "lines": []}) == (
        200, {"customer": "Bo", "lines": [], "address": None, "grid": None, "count": 0},
    )


@pytest.mark.parametrize("change, error", [
    ({"lines": {}}, "body.lines: expected list"),
    ({"lines": [1]}, "body.lines[0]: expected object"),
    ({"lines": [{"product": "a", "quantity": 1, "note": None}, {"product": "b", "quantity": "1", "note": None}]},
     "body.lines[1].quantity: expected int"),
    ({"lines": [{"product": "a", "quantity": True, "note": None}]}, "body.lines[0].quantity: expected int"),
    ({"lines": [{"product": None, "quantity": 1, "note": None}]}, "body.lines[0].product: expected str"),
    ({"lines": [{"product": "a", "quantity": 1}]}, "body.lines[0].note: required"),
    ({"lines": [{"quantity": "x"}]}, "body.lines[0].quantity: expected int"),
    ({"address": {"city": 1, "lines": [2]}}, "body.address.city: expected str"),
    ({"address": []}, "body.address: expected object"),
    ({"grid": [[1], [2, "3"]]}, "body.grid[1][1]: expected int"),
    ({"grid": [[1.5]]}, "body.grid[0][0]: expected int"),
    ({"lines": [{"product": "a", "quantity": 1, "note": None}] * 10_001}, "body.lines: at most 10000 items"),
    ({"customer": 1, "lines": 1}, "body.customer: expected str"),
])
def test_errors_name_the_place(engine, change, error):
    assert ask(engine, ORDER_IN | change) == (422, {"error": error})


def test_most_items_are_accepted(engine):
    lines = [{"product": "a", "quantity": n, "note": None} for n in range(10_000)]
    assert ask(engine, ORDER_IN | {"lines": lines})[1]["count"] == 10_000


def test_invalid_json_after_a_wrong_value_is_400(engine):
    assert ask(engine, b'{"customer": 1, "lines": [1, }') == (400, {"error": "Invalid JSON body"})
    assert ask(engine, b'{"customer": "a", "lines": [[[[[[]]]]]]}') == (422, {"error": "body.lines[0]: expected object"})


DEEP = "int"
for _ in range(33):
    DEEP = {"list": DEEP}


@pytest.mark.parametrize("input, message", [
    (typed("query", "ids", {"list": "int"}), "unsupported type"),
    (typed("body", "me", {"type": 0}), "nested too deeply"),
    (typed("body", "deep", DEEP), "nested too deeply"),
])
def test_unsupported_inputs_stop_the_server(input, message):
    itself = {"name": "Node", "fields": [["next", {"optional": {"type": 0}}]]}
    route = handler("POST", "/x", give(value(0)), inputs=[input])
    with pytest.raises(ValueError, match=message):
        another_engine.Engine(json.dumps(make_ir(route, types=[itself])))


def test_missing_fields_take_their_defaults():
    item = {"name": "Item", "fields": [["name", "str"], ["count", "int", 1], ["tag", {"optional": "str"}, None]]}
    route = handler("POST", "/orders", give(value(0)), inputs=[typed("body", "items", {"list": {"type": 0}})])
    engine = another_engine.Engine(json.dumps(make_ir(route, types=[item])))
    try:
        assert ask(engine, {"items": [{"name": "a"}, {"name": "b", "count": 3, "tag": "x"}]}) == (
            200, [{"name": "a", "count": 1, "tag": None}, {"name": "b", "count": 3, "tag": "x"}],
        )
        assert ask(engine, {"items": [{"count": 2}]}) == (422, {"error": "body.items[0].name: required"})
    finally:
        engine.close()


@pytest.mark.parametrize("default", ["1", None])
def test_a_default_must_fit(default):
    item = {"name": "Item", "fields": [["count", "int", default]]}
    route = handler("POST", "/x", give(value(0)), inputs=[typed("body", "item", {"type": 0})])
    with pytest.raises(ValueError, match="the default of Item.count does not fit"):
        another_engine.Engine(json.dumps(make_ir(route, types=[item])))
