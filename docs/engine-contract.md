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

# Step 2: path params, `if`, errors

Replaces IR version 1 and "Accepted handlers" above.

## IR version 2

A route has `method`, `path` and `code`, a list of statements that always ends in a `return`.

```json
{"version": 2, "routes": [{"method": "GET", "path": "/users/{id}", "code": [
  {"if": {"left": {"param": "id"}, "op": "==", "right": {"lit": "0"}, "then": [
    {"return": {"status": 404, "headers": [["content-type", "application/json"]],
                "body": [{"lit": "{\"error\": \"User not found\"}"}]}}]}},
  {"return": {"status": 200, "headers": [["content-type", "application/json"]],
              "body": [{"lit": "{\"id\": "}, {"param": "id"}, {"lit": "}"}]}}
]}]}
```

- `op` is `==` or `!=`, comparing the decoded text of two operands, each a `param` or `lit`.
- A `param` body part is written as a quoted JSON string, byte for byte as `json.dumps` would.

## Accepted handlers

A sync function with an optional docstring, then:

- `if a == b:` or `!=`, where each side is `req.params["name"]` or a string literal.
  `elif` and `else` are allowed. Every path must end in `return` or `raise`.
- `return Response(...)` as in step 1, where `req.params["name"]` may be any value
  (not a key) inside the data.
- `raise HTTPException(status, message)` with literals, `message` optional.

An unknown param name is a `CompileError`.

## Engine

Each route's `code` is compiled to machine code with Cranelift at startup.
No heap allocation per request on the hot path.

A `then` list may end without a `return`; execution then continues after the `if`.
