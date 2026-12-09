import sys
from types import SimpleNamespace

import pytest

from another import Another
from another.__main__ import main
from another.compiler import compile_app


def build_app():
    app = Another()

    @app.get("/")
    def index() -> str:
        return "hello"

    return app


def test_run_passes_the_compiled_app_to_the_engine(monkeypatch):
    app = build_app()
    calls = []
    monkeypatch.setattr("another_engine.serve", lambda *args: calls.append(args))
    monkeypatch.setitem(sys.modules, "fake_app", SimpleNamespace(app=app))
    monkeypatch.setattr(sys, "argv", ["another", "run", "fake_app:app", "--port", "9000"])

    main()

    assert calls == [(compile_app(app), "127.0.0.1", 9000, 0)]


def test_run_reports_engine_startup_errors(monkeypatch):
    def serve(*args):
        raise ValueError("GET /: bad SQL")

    monkeypatch.setattr("another_engine.serve", serve)
    monkeypatch.setitem(sys.modules, "fake_app", SimpleNamespace(app=build_app()))
    monkeypatch.setattr(sys, "argv", ["another", "run", "fake_app:app"])

    with pytest.raises(SystemExit, match="Cannot serve fake_app:app\nGET /: bad SQL"):
        main()


def test_run_needs_an_app(monkeypatch, capsys):
    monkeypatch.setattr(sys, "argv", ["another", "run", "fake_app:app"])
    monkeypatch.setitem(sys.modules, "fake_app", SimpleNamespace(app=None))

    with pytest.raises(SystemExit):
        main()
    assert "fake_app:app is not an Another app" in capsys.readouterr().err


def test_run_reports_compile_errors(monkeypatch):
    app = Another()

    @app.get("/")
    def handler() -> int:
        return {}

    monkeypatch.setattr(sys, "argv", ["another", "run", "fake_app:app"])
    monkeypatch.setitem(sys.modules, "fake_app", SimpleNamespace(app=app))

    with pytest.raises(SystemExit, match="Cannot compile fake_app:app"):
        main()


def test_run_reports_unsupported_signatures(monkeypatch, tmp_path):
    (tmp_path / "bad_signature.py").write_text(
        "from another import Another\napp = Another()\n@app.get('/')\ndef handler(page: complex) -> None: pass\n"
    )
    monkeypatch.syspath_prepend(tmp_path)
    monkeypatch.setattr(sys, "argv", ["another", "run", "bad_signature:app"])

    with pytest.raises(SystemExit, match=r"Cannot compile bad_signature:app\n.*bad_signature.py:3: query input 'page'"):
        main()
