# Benchmark

Load tests `bench/app.py` with [oha](https://github.com/hatoo/oha) on uvicorn (baseline) and on the native engine, with equal worker counts.

From the repo root (the native side needs `another_engine` installed in the environment):

```bash
uv run --with 'uvicorn[standard]' python bench/run.py
uv run --with 'uvicorn[standard]' python bench/run.py --only baseline
```

`--with 'uvicorn[standard]'` gives the baseline uvloop and httptools. Without it uvicorn is much slower; the first output line shows which are in use.

Options: `--only baseline|native`, `--workers` (4), `--connections` (64), `--duration` (10), `--warmup` (2), `--port` (8765).

The machine has 8 cores and the load generator shares them with the server, so compare the two sides on the same run rather than reading the numbers as either server's maximum.
