import argparse
import importlib
import sys

import another_engine

from . import migrate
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

    database = commands.add_parser("db", help="compare the models with the database, and make what is missing")
    database.add_argument("action", choices=["diff", "apply", "check"])
    database.add_argument("app", metavar="module:app")
    args = parser.parse_args()

    app, ir = load(parser, args.app)
    if args.command == "db":
        sys.exit(change_database(args, app, ir))

    try:
        arguments = engine_arguments(app, ir)
        if arguments.get("database", "").startswith("native:"):
            print(f"database: native, {arguments['database'].removeprefix('native:')}", file=sys.stderr)
        another_engine.serve(ir, args.host, args.port, args.workers, **arguments)
    except ValueError as e:
        sys.exit(f"Cannot serve {args.app}\n{e}")


def load(parser, target: str) -> tuple:
    module_name, _, app_name = target.partition(":")
    if not module_name or not app_name:
        parser.error("app must look like module:app")

    try:
        module = importlib.import_module(module_name)
        if not hasattr(module, app_name):
            parser.error(f"module {module_name!r} has no attribute {app_name!r}")
        app = getattr(module, app_name)
        if not isinstance(app, Another):
            parser.error(f"{target} is not an Another app")
        return app, compile_app(app)
    except CompileError as e:
        sys.exit(f"Cannot compile {target}\n{e}")


def change_database(args, app, ir: str) -> int:
    database = engine_arguments(app, ir).get("database")
    models = migrate.wanted(ir)
    if database is None or not models:
        print("This app has no models in a database: nothing to compare.", file=sys.stderr)
        return 1
    try:
        changes, problems = migrate.plan(models, migrate.present(database))
        for line in migrate.render(database, changes):
            print(line)
        for problem in problems:
            print(f"problem: {problem}", file=sys.stderr)
        if args.action == "diff":
            if not changes and not problems:
                print("The database has what the models say.")
            return 0
        if args.action == "check":
            return 1 if changes or problems else 0
        if problems:
            print("Nothing was changed. Fix these first, or change the table yourself.", file=sys.stderr)
            return 1
        if changes:
            migrate.apply(database, changes)
            print(f"Made {len(changes)} change{'s' * (len(changes) != 1)}.")
        else:
            print("The database has what the models say.")
        return 0
    except ValueError as e:
        print(f"Cannot change the database\n{e}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    main()
