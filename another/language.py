"""What a handler can call. The compiler replaces these, so they never run."""

from typing import NoReturn


def abort(status: int, message: str | None = None) -> NoReturn:
    raise RuntimeError("abort only works in a handler that the engine runs, not when you call the handler yourself")
