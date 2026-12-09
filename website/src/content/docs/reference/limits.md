---
title: Limits
description: What the native engine does not do yet, and its fixed sizes and timeouts.
---

This is an early version. Know these before you use the engine.

## Not there yet

- **Security.** No TLS, neither for clients nor for Postgres. No authentication, rate limiting or CORS.
- **Operations.** No access log, metrics, built-in health check or auto-reload.
- **HTTP.** Only HTTP/1.1 and 1.0. Chunked request bodies are refused. No WebSockets, streaming, static files or responses other than JSON.
- **Database.** Only Postgres, with [six column types](/another/connectors/postgres/#types). No transactions over several queries.
- **Stability.** The way handlers are written will change in 0.5, so pin the version you use.
- **Python.** Only [a small subset](/another/reference/python/) compiles, without a fallback.
- **Platforms.** Linux and macOS. Not Windows.

The [roadmap](/another/project/roadmap/) says which of these are planned.

## Sizes

| What | Limit |
|---|---|
| Request line and headers | 16 KiB |
| Request body | 1 MiB |
| Parameters in one path | 16 |
| Queries in one handler | 16 |
| Inputs of one handler | 32 |
| Nested `if`s | About 39 |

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
