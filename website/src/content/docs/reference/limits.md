---
title: Limits
description: What the native engine does not do yet, and its fixed sizes and timeouts.
---

This is an early version. Know these before you use the engine.

## Not there yet

- **Security.** No TLS, neither for clients nor for Postgres. No authentication, rate limiting or CORS.
- **Operations.** No access log, metrics, built-in health check or auto-reload.
- **HTTP.** Only HTTP/1.1 and 1.0. Chunked request bodies are refused. No WebSockets, streaming, static files or responses other than JSON.
- **Database.** Only Postgres, with [these column types](/another/connectors/postgres/#types).
- **Stability.** Until 1.0, a release can change the way handlers are written, so pin the version you use.
- **Python.** Only [a small subset](/another/reference/python/) compiles, without a fallback.
- **Platforms.** Linux, macOS and Windows. The tests run on Linux and macOS, and CI only builds and imports the Windows wheel.

The [roadmap](/another/project/roadmap/) says which of these are planned.

## Sizes

| What | Limit |
|---|---|
| Request line and headers | 16 KiB |
| Request body | 1 MiB |
| Parameters in one path | 16 |
| Queries in one handler | 16 |
| Inputs of one handler | 32 |
| Levels of lists and dataclasses in a body | 32 |
| Items in one list of a body | 10,000 |
| Nested `if`s | About 39 |

A body over 1 MiB is answered with `413` before its items are counted, so 10,000 items only fit when each is about 100 bytes or less.

## Timeouts

| What | Limit |
|---|---|
| Connecting to the database at startup | 5 s |
| Waiting for a database connection | 1 s |
| One query | 5 s |
| Receiving and answering one request | 30 s |
| Idle connection | 60 s |
| Finishing open requests at shutdown | 5 s |

None of these can be changed yet.
