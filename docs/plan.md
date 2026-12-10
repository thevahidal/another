# Plan

State: 0.7 is released (database set in code with `Another(database=...)`, no environment variables; `Column`). Merged after it: `Create[Model]` bodies and the built-in native database.

## Slices

Each release is a thin slice through every layer, never one area finished before the next. Released and not yet built, per layer:

- **Database config:** `Postgres(url, pool)` and `Native(path)`; an app with only Model calls and no database gets `Native()`. Not built: pluggable backends from other packages (the engine needs a Rust driver for each), SQLite, MySQL.
- **Native database v1:** a log of commits that is synced, replayed at start, locked; transactions per handler; key lookups in a tree; indexes on every column that a query compares with `==`, chosen at startup from the app's queries (no syntax); plans compiled from Model calls. Writes share disk flushes (group commit) and fail-stop if a flush fails. Not built: range and ordered index scans, compaction, readers that do not wait for writers, SQL, schema changes, replication, running with more than one process.
- **Validation and shapes:** `Create[Model]`. Not built: `Patch`, shapes with relations.
- **Migrations v1:** `python -m another db diff|apply|check` compares the models with the live database (Postgres or native) and creates tables and adds columns, in one transaction; the database is the source of truth, there is no history file. Not built: drop, rename and type changes, with renames written on the model and a check that no handler still reads what a change drops; indexes and constraints; online (non-blocking) forms for big tables; `db apply` while the native server runs.
- **Benchmark (`bench/blog`, `python bench/blog/run.py`):** blog app for Another, FastAPI, Starlette, Flask and Django on uvicorn, granian, hypercorn and gunicorn, in containers; 18 fixed-status checks, contenders dropped on any failed request, equal pools and threads; reports requests/s, p50, p99, CPU per request (app and Postgres) and peak memory. The release workflow runs it on GitHub's runner against the code being released and commits `website/src/data/blog-benchmark.json` to the release PR (`benchmark` job in `release.yml`, built from local wheels with `--wheels`). Until the first CI run lands, the numbers on the site are from a 2-CPU Docker on a laptop.

## Syntax redesign (built on branch `redesign`)

Done, each with tests: Windows wheel and a portable stop signal in the engine; `raise` with `HTTPError` subclasses in place of `abort`, and `another.db`, `another.errors`, `another.http`, `another.validate` in place of imports from `another`; `Query`, `Body`, `Header`, `Cookie` and `Bearer` inputs; `Length`, `Range`, `Pattern` and `Email` constraints; `Model` with `get`, `first`, `all`, `count`, `create`, `filter`, `order_by`, `limit`, `offset`, `update` and `delete`, raw SQL beside it. The engine also no longer fails a prepare inside `TestClient`'s transaction after startup (the blog's `GET /posts` returned 500 there).

Not built, in the order I would take them:

1. List values in SQL (the engine cannot send arrays), then `in` in the ORM and `Header[list[str]]`.
2. Relations: a foreign key in a shape is one join, a reverse list one batched query, never one per row. `Shape` classes derived from a `Model`. `create_many`.
3. `Patch[T]` bodies (missing differs from `null`) and unions of dataclasses with a `Literal` tag. Both need engine input changes.
4. `Page[T]` with `.page(limit, offset)` and its `total`.
5. Validation: all problems at once, `Decimal` and date ranges, cross-field validators, constraints inside `list[...]`.
6. `Headers` and `Request` (read-only), and the response side: `Set-Cookie`, `Location`, `ETag`, redirects.
7. Auth beyond `Bearer` (sessions, permissions), CORS, rate limits, a general dependency mechanism for `CurrentUser`.
8. Migrations, or a decision to check models against SQL files only.

Considered, not scheduled: OpenAPI and docs from types, typed settings, logging and request ids, file upload and streaming, background tasks, WebSockets, SSE, model factories for tests, route groups, prefixes and versioning, a defined allowed-Python subset or inlined helper functions, errors declared in the signature.

Open: an escape hatch to real Python for work that cannot compile (Stripe, email), or "Python describes, Rust runs, no exceptions".

## Later milestones (docs/goals.md)

- 0.6 Protect: auth, rate limits, CORS, timeouts.
- 0.7 Operate: logs, metrics, health, `another describe` and `another check`.
- 1.0 Connect: outbound HTTP, background jobs, native Rust plugin interface.
- After 1.0: built-in database, replication, MCP tools and request replay.

## Working rules

One step at a time. Each step: build, test, one review, document. Do not start the next while fixes are open.
