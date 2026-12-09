"""What a handler can call. The compiler replaces these, so they never run."""

from collections.abc import Iterable
from string.templatelib import Template
from typing import NoReturn

NOT_IN_PYTHON = "only works in a handler that the engine runs, not when you call the handler yourself"


def abort(status: int, message: str | None = None) -> NoReturn:
    raise RuntimeError(f"abort {NOT_IN_PYTHON}")


def one[T](row: type[T], query: Template) -> T:
    """Returns the only row, or answers 404 if there is none."""
    raise RuntimeError(f"one {NOT_IN_PYTHON}")


def maybe[T](row: type[T], query: Template) -> T | None:
    """Returns the only row, or None."""
    raise RuntimeError(f"maybe {NOT_IN_PYTHON}")


def many[T](row: type[T], query: Template) -> list[T]:
    raise RuntimeError(f"many {NOT_IN_PYTHON}")


def execute(query: Template | Iterable[Template]) -> int:
    """Returns the number of rows the statement changed, for each item of a generator together."""
    raise RuntimeError(f"execute {NOT_IN_PYTHON}")
