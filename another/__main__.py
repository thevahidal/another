import argparse
import importlib
import sys

import another_engine

from .app import Another
from .compiler import compile_app
from .engine import engine_arguments
from .exceptions import CompileError


def main() -> None:
    parser = argparse.ArgumentParser(prog="python -m another")
    commands = parser.add_subparsers(dest="command", required=True)

    run = commands.add_parser("run", help="compile an app and serve it with the native engine")
    run.add_argument("app", metavar="module:app")
    run.add_argument("--host", default="127.0.0.1")
    run.add_argument("--port", type=int, default=8000)
    run.add_argument("--workers", type=int, default=0, help="0 means one per core")
    args = parser.parse_args()

    module_name, _, app_name = args.app.partition(":")
    if not module_name or not app_name:
        parser.error("app must look like module:app")

    try:
        module = importlib.import_module(module_name)
        if not hasattr(module, app_name):
            parser.error(f"module {module_name!r} has no attribute {app_name!r}")
        app = getattr(module, app_name)
        if not isinstance(app, Another):
            parser.error(f"{args.app} is not an Another app")
        ir = compile_app(app)
    except CompileError as e:
        sys.exit(f"Cannot compile {args.app}\n{e}")

    try:
        arguments = engine_arguments(app, ir)
        if arguments.get("database", "").startswith("native:"):
            print(f"database: native, {arguments['database'].removeprefix('native:')}", file=sys.stderr)
        another_engine.serve(ir, args.host, args.port, args.workers, **arguments)
    except ValueError as e:
        sys.exit(f"Cannot serve {args.app}\n{e}")


if __name__ == "__main__":
    main()
