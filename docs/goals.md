# Goals

Fast and efficient on real workloads, not on hello world.

## What we measure

- CPU time per request and peak memory, not only requests per second.
- p99 latency at a fixed load, the same for every server compared.
- From step 3: a scenario with auth, validation, database queries and JSON.

## Order

1. Constant responses
2. Path params, `if`, errors
3. Database (Postgres)
4. Validation and JSON from type hints
5. Type safety: typed queries (`db.one(User, ...)` only), columns and arguments checked against
   Postgres at startup, unhandled `None` and wrong return types refused
6. Built-in database: in memory, then write-ahead log, transactions, indexes
7. Replication: read replicas, then writes confirmed by a follower, then Raft failover
8. Safety limits and metrics
9. Cache, rate limiting, auth
10. Background jobs

The write-ahead log is designed from the start to be what replicas receive.

## Agent native

Agents should be able to write, inspect and operate an app. No language model on the request path.

1. `another describe`: routes, inputs, errors and queries as one machine-readable file
2. `another check`: compile errors as JSON, with what to write instead
3. Routes served as MCP tools; writes only when explicitly allowed
4. Replay and explain a failed request
