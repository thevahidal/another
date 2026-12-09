"""What a handler can ask the database. The compiler replaces these, so they never run."""

from collections.abc import Iterable
from string.templatelib import Template

NOT_IN_PYTHON = "only works in a handler that the engine runs, not when you call the handler yourself"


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
