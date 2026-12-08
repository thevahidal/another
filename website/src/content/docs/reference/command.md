---
title: Command and settings
description: Options of python -m another run and the environment variables the engine reads.
---

## `python -m another run`

```bash
python -m another run module:app [--host HOST] [--port PORT] [--workers N]
```

Imports `app` from `module`, compiles it, checks its queries and serves it until SIGINT or SIGTERM.

| Option | Default | Meaning |
|---|---|---|
| `--host` | `127.0.0.1` | Address to listen on. `0.0.0.0` accepts connections from other machines |
| `--port` | `8000` | Port to listen on |
| `--workers` | `0` | Number of worker threads. `0` means one per core |

The module is looked up from the current directory, like with `python -m`.

## Environment variables

| Variable | Default | Meaning |
|---|---|---|
| `DATABASE_URL` | none | Postgres to connect to, like `postgres://user:password@host:5432/name`. Needed only if a handler has queries |
| `DATABASE_POOL` | `2` | Database connections per worker |

There are no other settings. The timeouts and sizes in [Limits](/another/reference/limits/) are fixed.
