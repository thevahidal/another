---
title: Command and settings
description: Options of python -m another run and the environment variables the engine reads.
---

## `python -m another db`

```bash
python -m another db diff|apply|check module:app
```

Compares the tables of the app's models with its database and shows (`diff`), makes (`apply`) or checks (`check`) the difference. See [Changing tables](/another/guides/migrations/).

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

## Settings

The command reads no environment variables. The database is part of the app: `Another(database=Postgres(url, pool=2))`.

There are no other settings. The timeouts and sizes in [Limits](/another/reference/limits/) are fixed.
