import argparse
import importlib
import sys

from .compiler import CompileError, compile_app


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
        ir = compile_app(getattr(module, app_name))
    except CompileError as e:
        sys.exit(f"Cannot compile {args.app}\n{e}")

    import another_engine

    try:
        another_engine.serve(ir, args.host, args.port, args.workers)
    except ValueError as e:
        sys.exit(f"Cannot serve {args.app}\n{e}")


if __name__ == "__main__":
    main()
