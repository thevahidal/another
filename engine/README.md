# another-engine

The native HTTP server for `another`. It takes the compiled routes once, at startup, and
compiles each handler to machine code with Cranelift, and
serves every request without running Python. See `docs/engine-contract.md`.

## Build

From the repository root, with Rust and uv installed:

```bash
uv run uvx maturin develop --uv --release -m engine/Cargo.toml
```

This installs `another_engine` into `.venv`. Run it again after changing the Rust code.

## Test

```bash
(cd engine && cargo test)
uv run pytest
```

`tests/test_engine.py` is skipped when the engine is not built.

## Limits

| What | Limit |
|---|---|
| Request line and headers | 16 KiB |
| Request body | 1 MiB |
| Parameters in one path | 16 |
| Idle connection | 60 s |
| Receiving and answering one request | 30 s |
| Finishing open requests at shutdown | 5 s |

Request bodies are read and discarded. Unlike the Python framework, the engine never validates
request JSON, because handlers cannot read the body yet.

`Transfer-Encoding` is rejected with 501.

`serve` must be called from the main thread, because it handles SIGINT and SIGTERM until it returns.
