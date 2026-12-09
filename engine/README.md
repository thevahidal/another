# another-engine

The native HTTP server for `another`. It takes the compiled routes once, at startup, and
compiles each handler to machine code with Cranelift, and
serves every request without running Python. See `docs/engine-contract.md`.

## Build

From the repository root, with Rust, uv and Python 3.14 installed:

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
| Queries in one handler | 16 |
| Inputs of one handler | 32 |
| Idle connection | 60 s |
| Receiving and answering one request | 30 s |
| Finishing open requests at shutdown | 5 s |

Only handlers with a body input keep and check the request body. Others discard it. JSON may be
nested as deeply as fits in the body, and an integer may have 4300 digits, as in Python.

`Transfer-Encoding` is rejected with 501.

`serve` must be called from the main thread, because it handles SIGINT and SIGTERM until it returns.

## In the same process

`Engine` answers requests from Python without a port, through the same HTTP code.

```python
engine = another_engine.Engine(ir)
engine.submit(b"GET /hello HTTP/1.1\r\nHost: a\r\nConnection: close\r\n\r\n", future.set_result)
engine.close()
```

`submit` returns at once. The function it is given is called once, in the engine's thread, with the bytes of the
response. They are empty if the request was incomplete, or if `close` gave up on it after 5 s.
`close` can also be called from that function, and then does not wait.
Create the engine after any fork, because its thread does not survive one. In a forked child, `submit` raises
`RuntimeError` and `close` does nothing.

## Database

Set `DATABASE_URL` when a handler has queries, and `DATABASE_POOL` to change the connections per
worker (2). A request waits up to 1 s for a connection, then uses any other free ones so that its
queries run in parallel. With only one connection they are sent together and run one by one.
Postgres stops a query after 5 s.

`tests/test_engine_database.py` starts its own Postgres 17 and is skipped when that is not installed.
