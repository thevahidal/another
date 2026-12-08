# Benchmark

Load tests `bench/app.py` with [oha](https://github.com/hatoo/oha) on uvicorn (baseline) and on the native engine, with equal worker counts.

From the repo root (the native side needs `another_engine` installed in the environment):

```bash
uv run --with 'uvicorn[standard]' python bench/run.py
uv run --with 'uvicorn[standard]' python bench/run.py --only baseline
```

`--with 'uvicorn[standard]'` gives the baseline uvloop and httptools. Without it uvicorn is much slower; the first output line shows which are in use.

Options: `--only baseline|native`, `--workers` (4), `--connections` (64), `--rate` (5000), `--duration` (10), `--warmup` (2), `--port` (8765).

Each path is run twice: `max` (as fast as possible) and `fixed` (`--rate` requests/sec, the same for both servers).

- `req/s`: responses per second; on a `fixed` row, lower than `--rate` means the server did not keep up.
- `p50 ms` / `p99 ms`: half / 99% of requests finished within this time; compare latency on the `fixed` rows.
- `cpu us/req`: CPU microseconds used by all server processes, divided by the number of responses.
- `peak RSS`: highest memory summed over all server processes, sampled during the runs (shared pages count once per process).
- `non-2xx` / `errors`: responses with another status / requests that got no response.

The machine has 8 cores and the load generator shares them with the server, so compare the two sides on the same run rather than reading the numbers as either server's maximum.
