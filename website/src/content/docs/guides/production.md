---
title: Running in production
description: Workers, database connections, timeouts, logs and stopping.
---

:::caution
This is an early version of a project made for fun. Read the [limits](/another/reference/limits/) first.
:::

```bash
DATABASE_URL=postgres://user:password@db:5432/blog \
python -m another run app:app --host 0.0.0.0 --port 8000
```

The default host is `127.0.0.1`, which only accepts connections from the same machine.

## Put a proxy in front

The engine has no TLS, authentication, rate limiting, CORS or access log. Run it behind a reverse proxy that does what you need. The proxy must:

- speak HTTP/1.1 or 1.0 to the engine;
- send request bodies with `Content-Length`, because chunked bodies are answered with `501`.

## Workers

Workers are threads in one process, one per core unless you pass `--workers`. New connections go to the worker with the fewest open ones. You don't need a process manager to use all cores.

If you limit CPU in a container, check that the number of workers is what you expect, or set it yourself.

## Database connections

`DATABASE_POOL` is the number of connections **per worker** (2). So 8 workers can open 16 connections, and Postgres must allow that many for every copy of your app.

A request with several queries uses several connections if they are free. If none is free for 1 second, the response is `503`. Postgres stops a query after 5 seconds, and the response is `500`. These limits are fixed.

The engine reconnects when a connection drops. The database must be up when the server starts, though.

## Health checks

Nothing is built in yet. Write a route:

```python title="main.py"
from another import Another, Response, db

app = Another()

@app.get("/health")
def health(req):
    return Response({"status": "ok"})

@app.get("/ready")
def ready(req):
    database = db.one("SELECT true AS ok")
    return Response({"database": database})
```

```console
$ curl localhost:8000/health
{"status": "ok"}
$ curl localhost:8000/ready
{"database": {"ok": true}}
```

`/ready` answers `503` or `500` when the database can't.

## Logs

The engine writes database errors to standard error, with the route. It prints nothing else: no startup message, no access log and no metrics.

## Stopping

On SIGTERM or SIGINT the server stops accepting connections and gives open requests up to 5 seconds to finish.

## Deploying a change

The app is compiled each time the server starts. A deploy with unsupported code or wrong SQL exits with an error instead of listening, so keep the old version running until the new one answers.

Migrate the database before starting code that needs the new tables, because queries are checked at startup.
