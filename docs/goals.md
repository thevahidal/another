# Goals

Fast and efficient on real workloads, not on hello world.

## What we measure

- CPU time per request and peak memory, not only requests per second.
- p99 latency at a fixed load, the same for every server compared.
- From step 3: a scenario with auth, validation, database queries and JSON.

## Order

1. Constant responses
2. Path params, `if`, errors
3. Database
4. Validation and JSON from type hints
5. Safety limits and metrics
6. Cache, rate limiting, auth
7. Background jobs
