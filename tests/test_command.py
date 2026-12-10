import json
import os
import sys
from types import SimpleNamespace

import pytest

from another import Another
from another.__main__ import SERVE, main
from another.compiler import compile_app


def build_app():
    app = Another()

    @app.get("/")
    def index() -> str:
        return "hello"

    return app


def test_run_hands_the_compiled_app_to_a_process_that_serves_it(monkeypatch):
    app = build_app()
    calls = []
    monkeypatch.setattr("os.execv", lambda program, args: calls.append((program, args)))
    monkeypatch.setitem(sys.modules, "fake_app", SimpleNamespace(app=app))
    monkeypatch.setattr(sys, "argv", ["another", "run", "fake_app:app", "--port", "9000"])

    main()

    [(program, args)] = calls
    assert program == sys.executable
    assert args[:3] == [sys.executable, "-c", SERVE] and args[4] == "fake_app:app"
    with open(args[3]) as file:
        job = json.load(file)
    os.unlink(args[3])
    assert job == {"ir": compile_app(app), "host": "127.0.0.1", "port": 9000, "workers": 0, "arguments": {}}


def run_job(monkeypatch, tmp_path, serve):
    job = tmp_path / "job.json"
    job.write_text(json.dumps({"ir": "{}", "host": "127.0.0.1", "port": 9000, "workers": 0, "arguments": {}}))
    monkeypatch.setattr("another_engine.serve", serve)
    monkeypatch.setattr(sys, "argv", ["-c", str(job), "fake_app:app"])
    exec(SERVE, {})
    return job


def test_the_serving_process_passes_the_job_to_the_engine(monkeypatch, tmp_path):
    calls = []
    job = run_job(monkeypatch, tmp_path, lambda *args, **kwargs: calls.append((args, kwargs)))
    assert calls == [(("{}", "127.0.0.1", 9000, 0), {})]
    assert not job.exists()


def test_the_serving_process_reports_engine_startup_errors(monkeypatch, tmp_path):
    def serve(*args, **kwargs):
        raise ValueError("GET /: bad SQL")

    with pytest.raises(SystemExit, match="Cannot serve fake_app:app\nGET /: bad SQL"):
        run_job(monkeypatch, tmp_path, serve)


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
