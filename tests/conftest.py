"""Tests set DATABASE_URL and DATABASE_POOL. The engine only takes arguments, so these pass them on."""

import functools
import os

import another_engine

engine, serve = another_engine.Engine, another_engine.serve


def from_environment(call):
    @functools.wraps(call)
    def wrapper(*args, **options):
        if "database" not in options and "DATABASE_URL" in os.environ:
            options["database"] = os.environ["DATABASE_URL"]
        if "pool" not in options and "DATABASE_POOL" in os.environ:
            options["pool"] = int(os.environ["DATABASE_POOL"])
        return call(*args, **options)

    return wrapper


another_engine.Engine = from_environment(engine)
another_engine.serve = from_environment(serve)
