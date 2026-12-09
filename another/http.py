"""Says where an input comes from: `Query[int]`, `Header[str]`, `Cookie[str]`, `Body[Order]` or `Bearer`."""

from dataclasses import dataclass
from typing import TYPE_CHECKING, Annotated

__all__ = ["Bearer", "Body", "Cookie", "Header", "Name", "Query"]


@dataclass(frozen=True)
class From:
    source: str


@dataclass(frozen=True)
class Name:
    """The name of a header or cookie, when it is not the argument's name."""

    value: str


if TYPE_CHECKING:
    type Query[T] = T
    type Body[T] = T
    type Header[T] = T
    type Cookie[T] = T
    type Bearer = str
else:

    class Source:
        def __init__(self, source: str) -> None:
            self.marker = From(source)

        def __getitem__(self, hint):
            return Annotated[hint, self.marker]

    Query, Body, Header, Cookie = Source("query"), Source("body"), Source("header"), Source("cookie")
    Bearer = Annotated[str, From("bearer")]
