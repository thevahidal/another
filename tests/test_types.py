import json
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal
from typing import Literal
from uuid import UUID

import pytest

from another import Another, CompileError, abort, many, maybe
from another.compiler import compile_app

Status = Literal["draft", "published"]
SHIPPING = 4.5


@dataclass
class Item:
    id: UUID
    price: Decimal
    weight: float
    made: date
    sold: datetime | None
    status: Status = "draft"
    tags: list[str] | None = None


def compile_one(handler, method="get"):
    app = Another()
    getattr(app, method)("/items/{id}")(handler)
    return json.loads(compile_app(app))


def test_type_names():
    def handler(id: UUID, since: date, status: Status = "published") -> list[Item]:
        return many(Item, t"select * from items where id = {id} and made >= {since} and status = {status}")

    ir = compile_one(handler)
    assert ir["types"] == [{"name": "Item", "fields": [
        ["id", "uuid"], ["price", "decimal"], ["weight", "float"], ["made", "date"], ["sold", {"optional": "datetime"}],
        ["status", {"choice": ["draft", "published"]}, "draft"], ["tags", {"optional": {"list": "str"}}, None],
    ]}]
    [route] = ir["routes"]
    assert route["inputs"] == [
        {"in": "path", "name": "id", "type": "uuid"},
        {"in": "query", "name": "since", "type": "date"},
        {"in": "query", "name": "status", "type": {"choice": ["draft", "published"]}, "default": "published"},
    ]
    assert [arg["type"] for arg in route["code"][0]["fetch"][0]["args"]] == [
        "uuid", "date", {"choice": ["draft", "published"]},
    ]


def test_floats():
    def handler(id: int, weight: float) -> float:
        if weight > 2 and -weight < SHIPPING:
            return max(weight * 2, float(id), 0.5)
        return 0.0

    [route] = compile_one(handler)["routes"]
    [branch, returned] = route["code"]
    assert branch["if"]["condition"] == {"and": [
        {">": [{"input": 1}, {"lit": 2.0}]},
        {"<": [{"*": [{"lit": -1.0}, {"input": 1}]}, {"lit": 4.5}]},
    ]}
    assert branch["if"]["then"] == [{"return": {"max": [
        {"max": [{"*": [{"input": 1}, {"lit": 2.0}]}, {"float": {"input": 0}}]}, {"lit": 0.5},
    ]}}]
    assert returned == {"return": {"lit": 0.0}}
    assert '{"lit": 2.0}' in json.dumps(route)


def test_literals():
    def handler(id: int, status: Status) -> Status:
        if status == "draft" or len(status) > 9:
            return "published"
        return status

    [route] = compile_one(handler)["routes"]
    assert route["code"][-1] == {"return": {"input": 1}}


def test_arrays_as_arguments():
    def handler(id: int) -> list[Item]:
        ids = many(UUID, t"select id from items")
        return many(Item, t"select * from items where id = any({ids})")

    [route] = compile_one(handler)["routes"]
    assert route["code"][1]["fetch"][0]["args"] == [{"value": {"local": 0}, "type": {"list": "uuid"}}]


def refused():
    def int_and_float(id: int, weight: float) -> float:
        return id * weight

    def big_int_and_float(id: int, weight: float) -> bool:
        return weight > 9007199254740993

    def float_floor_division(id: int, weight: float) -> float:
        return weight // 2

    def int_for_float(id: int) -> float:
        return 1

    def date_truth(id: int, made: date) -> bool:
        return not made

    def decimal_order(id: int, price: Decimal, other: Decimal) -> Decimal:
        return max(price, other)

    def date_arithmetic(id: int, made: date) -> date:
        return made + made

    def uuid_order(id: UUID, other: UUID) -> bool:
        return id < other

    def other_member(id: int) -> Status:
        return "archived"

    def str_for_literal(id: int, name: str) -> Status:
        return name

    def float_of_str(id: int, name: str) -> float:
        return float(name)

    def decimal_and_float(id: int, price: Decimal, weight: float) -> bool:
        return price < weight

    def maybe_decimal_or_abort(id: int) -> Decimal:
        return maybe(Decimal, t"select 1::numeric") or abort(404)

    return [
        (int_and_float, "does not work with int and float"),
        (big_int_and_float, "does not work with float and int"),
        (float_floor_division, "`//` with a float"),
        (int_for_float, "expected float, got int"),
        (date_truth, "say what you mean about this date"),
        (decimal_order, "does not work with Decimal and Decimal"),
        (date_arithmetic, "does not work with date and date"),
        (uuid_order, "does not work with UUID and UUID"),
        (other_member, "expected Literal\\['draft', 'published'\\], got str"),
        (str_for_literal, "expected Literal\\['draft', 'published'\\], got str"),
        (float_of_str, "`float` takes one int"),
        (decimal_and_float, "does not work with Decimal and float"),
        (maybe_decimal_or_abort, "would be false"),
    ]


@pytest.mark.parametrize("handler, reason", [pytest.param(*case, id=case[0].__name__) for case in refused()])
def test_refused(handler, reason):
    with pytest.raises(CompileError, match=reason):
        compile_one(handler)


@pytest.mark.parametrize("hint, default, reason", [
    (Decimal, Decimal("1"), "does not match"),
    (date, date(2026, 1, 1), "does not match"),
    (float, 1, "does not match"),
    (float, float("inf"), "does not match"),
    (Status, "archived", "does not match"),
    (Literal[1, 2], 1, "may only hold strings"),
])
def test_refused_defaults(hint, default, reason):
    def handler(id: int, value=default) -> None:
        return

    handler.__annotations__["value"] = hint
    with pytest.raises(CompileError, match=reason):
        compile_one(handler)
