# Benchmark

The comparison with FastAPI, Starlette, Flask and Django on a blog app, in containers with fixed resources, is in `bench/blog` (`python bench/blog/run.py`, needs Docker). The rest of this file describes the older engine-versus-baseline load test.

Load tests the same routes with [oha](https://github.com/hatoo/oha) on the native engine (`app.py`) and on a baseline, with equal worker counts.

The baseline (`baseline.py`) is a plain ASGI app on uvicorn: no framework, no `another`, and almost no routing or checks. A real Python framework would do more work per request.

From the repo root, with Rust installed to build the engine:

```bash
uv run --with 'uvicorn[standard]' python bench/run.py
uv run --with 'uvicorn[standard]' python bench/run.py --only baseline
```

`--with 'uvicorn[standard]'` gives the baseline uvloop and httptools. Plain `uvicorn` is much slower; the first output line shows which are in use.

## Database scenario

```bash
uv run --with 'uvicorn[standard]' --with asyncpg python bench/run.py --db
```

`--db profiles` runs a second route whose second query uses the first one's result (`where user_id = {user.id}`), so the queries cannot be sent together. The engine cannot compile it until dependent queries are built, so use `--db profiles --only baseline` for now.

Starts a temporary Postgres on a free port (from `PG_BIN`, the directory with `initdb`), seeds 10,000 users with 10 posts each (`schema.sql`), and requests random users. `db_app.py` (and `db_dependent_app.py`) run on the engine and `db_baseline.py` is a plain ASGI app doing the same with asyncpg: same queries, sent concurrently (one after the other for `profiles`), same pool size per worker. The baseline skips asyncpg's reset query on release, so it makes no extra round trips.

Options: `--db [users|profiles]`, `--pool` (2), `--only baseline|native`, `--workers` (4), `--connections` (64), `--rate` (5000, with `--db` 2000), `--duration` (10), `--warmup` (2), `--port` (8765).

## Metrics

Each path is run twice: `max` (as fast as possible) and `fixed` (`--rate` requests/sec, the same for both servers).

- `req/s`: responses per second; on a `fixed` row, lower than `--rate` means the server did not keep up.
- `p50 ms` / `p99 ms`: half / 99% of requests finished within this time; compare latency on the `fixed` rows.
- `cpu us/req`: CPU microseconds used by all server processes, divided by the number of responses.
- `pg us/req` (`--db` only): CPU microseconds used by Postgres per response.
- `peak RSS`: highest memory summed over all server processes, sampled during the runs (shared pages count once per process).
- `non-2xx` / `errors`: responses with another status / requests that got no response.

The load generator shares the machine's cores with the server, so compare the two sides on the same run rather than reading the numbers as either server's maximum.
