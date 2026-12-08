# Goals

Extreme: no one has to use it, but it should be significant. Contain what 80% of backends
need; reach the other 20% through plugins. Fast and efficient on real workloads, not hello world.

## Rules

- One milestone at a time. Done means built, tested, reviewed and documented.
- One example app grows with every milestone. If it can't be written, the milestone isn't done.
- Pieces are compiled into the handler, checked at startup and measured against a realistic alternative.
- No language model on the request path.

## Milestones

| Version | Contents |
|---|---|
| 0.4 Read | routing, typed input, Postgres reads, releases |
| 0.5 Write | transactions, lists and nested data, comparisons and arithmetic, typed queries checked at startup |
| 0.6 Protect | auth, rate limits, CORS, timeouts |
| 0.7 Operate | logs, metrics, health checks, `another describe` and `another check` |
| 1.0 Connect | outbound HTTP, background jobs, plugin interface (native Rust) |

Auth and rate limiting use the plugin interface internally, to prove it.

## After 1.0

- Built-in database: in memory, write-ahead log, transactions, indexes
- Replication: read replicas, writes confirmed by a follower, Raft failover
- Routes as MCP tools, request replay

## What we measure

CPU time per request, peak memory, and p99 latency at a fixed load equal for every server compared.
