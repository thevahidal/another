# Plan

State of 0.5 (draft PR #8, branch `syntax`, not released):

- Built, tested and reviewed: steps 1 to 7 of `docs/syntax.md`. Both step 6 and step 7 review fixes are being merged.
- Step 8 (float, Decimal, date, datetime, UUID, Literal, arrays): Python side committed on `v05-compiler` (ce94e6f), engine side unfinished on `v05-server`. Not merged.

## To do, in order

1. Finish step 8: engine side, joint run, review, merge into `syntax`.
2. Update the home page "It's early" section and the benchmark numbers for 0.5.
3. Prove the release workflow with Python 3.14 builds (`-i python3.14`), which has never run.
4. Merge PR #8 (breaking: `feat!:`). release-please then proposes 0.5.0; merge it and check both packages on PyPI.
5. Client disconnects do not cancel requests, so abandoned slow requests hold the pool (found in the step 5 review).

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
