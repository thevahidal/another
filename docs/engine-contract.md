# Native engine, step 1: constant responses

Python reads the app once at startup. Rust serves every request.

## Layout and ownership

| Path | Owner |
|---|---|
| `another/compiler.py`, `another/__main__.py`, `tests/test_compiler.py` | compiler |
| `engine/` (Cargo + maturin, module `another_engine`), `tests/test_engine.py` | server |
| `bench/` | benchmark |

## Interface

- `another.compiler.compile_app(app) -> str` returns the IR as JSON.
- `another.compiler.CompileError` names the file and line.
- `another_engine.serve(ir: str, host: str, port: int, workers: int = 0) -> None`
  blocks until SIGINT or SIGTERM. `0` workers means one per core.
- `python -m another run module:app [--host 127.0.0.1] [--port 8000] [--workers 0]`

## IR

```json
{
  "version": 1,
  "routes": [
    {
      "method": "GET",
      "path": "/users/{id}",
      "response": {"status": 200, "headers": [["content-type", "application/json"]], "body": "{\"a\": 1}"}
    }
  ]
}
```

Routes keep registration order. `headers` is complete except for what the server
adds itself (`content-length`, `date`, `connection`).

## Behavior

Must match the current Python framework (`another/another.py`, `another/routing.py`):

- Body bytes equal `json.dumps(data or {})`.
- `{name}` matches one non-empty segment. The first match in order wins.
- The path is percent-decoded and the query string ignored when matching.
- Unknown path: 404 `{"error": "Not Found"}`. Known path, wrong method:
  405 `{"error": "Method Not Allowed"}`.

## Accepted handlers

A sync function whose body is an optional docstring and one
`return Response(<literal>, status=<int or Status.X>, headers=<literal dict>)`,
where `status` and `headers` are optional. Everything else, including any
middleware, is a `CompileError`. There is no fallback to Python.
