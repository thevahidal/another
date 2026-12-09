import importlib.util
import json
import re
from pathlib import Path

import another_engine

from another.compiler import compile_app
from another.testclient import TestClient

ROOT = Path(__file__).parent.parent


def test_readme_postgres_sample_compiles(tmp_path):
    section = (ROOT / "README.md").read_text().split("## With Postgres", 1)[1]
    code = re.search(r"```python\n(.*?)```", section, re.S).group(1)
    path = tmp_path / "main.py"
    path.write_text(code)
    spec = importlib.util.spec_from_file_location("readme_main", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)

    routes = json.loads(compile_app(module.app))["routes"]
    assert [(route["method"], route["path"]) for route in routes] == [("GET", "/authors/{id}"), ("DELETE", "/posts/{id}")]


def test_readme_native_sample_runs(tmp_path):
    section = (ROOT / "README.md").read_text().split("## With a database", 1)[1].split("## With Postgres")[0]
    code = re.search(r"```python\n(.*?)```", section, re.S).group(1)
    path = tmp_path / "readme_native.py"
    path.write_text(code)
    spec = importlib.util.spec_from_file_location("readme_native", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)

    with TestClient(module.app) as client:
        assert client.post("/notes", json_body={"title": "Buy milk"}).json() == {"id": 1, "title": "Buy milk", "done": False}
        assert client.get("/notes", query={"done": "true"}).json() == []
        assert client.post("/notes", json_body={"title": ""}).status_code == 422


def test_engine_signature_in_contract():
    assert "`another_engine.Engine(ir, database=None, pool=None, rollback=False)`" in (ROOT / "docs/engine-contract.md").read_text()
    another_engine.Engine(json.dumps({"version": 5, "types": [], "routes": []}), database=None, pool=None, rollback=False).close()
