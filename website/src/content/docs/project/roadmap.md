---
title: Roadmap
description: What works today and what is planned up to 1.0 and after.
---

No one has to use this, but it should be significant. The goal is to contain what 80% of backends need and reach the other 20% through plugins, fast and efficient on real workloads rather than on hello world.

| Version | Status | Contents |
|---|---|---|
| 0.4 Read | **Built** | Routing, typed input, Postgres reads, releases |
| 0.5 Write | **In progress** | Typed handlers and queries checked at startup, comparisons and arithmetic, writes in transactions. Still to come: lists and nested data in the input, more column types |
| 0.6 Protect | Planned | Auth, rate limits, CORS, timeouts |
| 0.7 Operate | Planned | Logs, metrics, health checks, `another describe` and `another check` |
| 1.0 Connect | Planned | Outbound HTTP, background jobs, a plugin interface in native Rust |

Planned means it does not work yet. There are no dates.

0.5 replaces the way handlers are written: `req`, `Response`, `HTTPException` and `db` are gone. Code for 0.4 needs to be rewritten in the [new syntax](/another/reference/python/).

## Ideas for after 1.0

- A built-in database, so an app can store data without Postgres: in memory, with a write-ahead log, transactions and indexes
- Replication: read replicas, writes confirmed by a follower, Raft failover
- Routes as MCP tools, and request replay

## Rules

- One milestone at a time. Done means built, tested, reviewed and documented.
- One [example app](https://github.com/thevahidal/another/tree/main/examples/blog) grows with every milestone. If it can't be written, the milestone isn't done.
- Pieces are compiled into the handler, checked at startup and measured against a realistic alternative.
- No language model on the request path.

The working version of this plan is [docs/goals.md](https://github.com/thevahidal/another/blob/main/docs/goals.md).
