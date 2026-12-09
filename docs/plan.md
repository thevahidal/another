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

## Syntax redesign (proposed, not started)

Goal: handlers read as elegant Python. Dropping `abort`, `one`/`maybe`/`many` and the flat `another` imports. Breaking changes are fine.

Steps, each mergeable:

1. Windows wheel in the release workflow; check it installs.
2. `raise NotFound(...)` and `raise HTTPError(...)` instead of `abort`; imports split into `another.db`, `another.errors`, `another.http`.
3. Explicit inputs: `Query[T]`, `Body[T]`, `Header[T]`, `Cookie[T]`, `Headers`, a read-only `Request`; `Bearer` and other auth types.
4. Validation constraints with `Annotated` (`Length`, `Range`, ...), enforced by the engine.
5. `Model` ORM: `get`, `filter`, `first`, `all`, `create`, `update`, `delete`, FK traversal, `Model.raw(T, t"...")`.
6. Rewrite docs, blog example and tests.

Design decisions (from the order-system sketch):

- Unions of dataclasses are allowed only with a `Literal` field in every case as the tag; IR gets a `union` type.
- No `...` for required: a field without a default is required, and `@dataclass(kw_only=True)` lifts the ordering rule.
- `Patch[T]` is a body type for PATCH: the engine tells missing from `null`. In MVP it can only be passed to `Model.update`.
- Filters are typed expressions: `Order.placed >= since`. A comparison with an optional handler input that is `None` is skipped.
- Forward FK in a shape is one join; a reverse list is one extra batched query, never one per row.
- `Page[T]` is the only generic; `.page(limit, offset)` adds `total`. Own generics are a compile error.
- `create_many` compiles to the existing batched `execute`.

Decide before step 5: where the schema comes from (models and migrations, or SQL files checked at startup); relations without N+1; ORM writes inside the handler transaction; errors declared in the signature; dependency injection.

Considered, not scheduled: auth sessions and permissions, CORS, rate limits, pagination type, OpenAPI and docs from types, typed settings, logging and request ids, file upload and streaming, background tasks, WebSockets, SSE, model factories for tests, route groups, prefixes and versioning, dynamic response headers and cookies (`Set-Cookie`, `Location`, `ETag`), a defined allowed-Python subset or inlined helper functions, compiler error quality.

Open: escape hatch to real Python for work that cannot compile (Stripe, email), or "Python describes, Rust runs, no exceptions". Open: release 0.5 first, or redesign first.

## Later milestones (docs/goals.md)

- 0.6 Protect: auth, rate limits, CORS, timeouts.
- 0.7 Operate: logs, metrics, health, `another describe` and `another check`.
- 1.0 Connect: outbound HTTP, background jobs, native Rust plugin interface.
- After 1.0: built-in database, replication, MCP tools and request replay.

## Working rules

One step at a time. Each step: build, test, one review, document. Do not start the next while fixes are open.
