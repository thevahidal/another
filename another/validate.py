"""Constraints for `Annotated`, which the engine checks on input: `Annotated[str, Length(1, 80)]`."""

from dataclasses import dataclass

__all__ = ["Email", "Length", "Pattern", "Range"]


@dataclass(frozen=True)
class Length:
    """The number of characters of a str, or of items of a list."""

    min: int = 0
    max: int | None = None


@dataclass(frozen=True)
class Range:
    """The smallest and largest value of an int or float, both included."""

    min: int | float | None = None
    max: int | float | None = None


@dataclass(frozen=True)
class Pattern:
    """A str that matches a regular expression, in the syntax of Rust's `regex` crate."""

    regex: str


class Email:
    """A str that looks like an email address."""
