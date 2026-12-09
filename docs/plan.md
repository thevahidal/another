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

## Later milestones (docs/goals.md)

- 0.6 Protect: auth, rate limits, CORS, timeouts.
- 0.7 Operate: logs, metrics, health, `another describe` and `another check`.
- 1.0 Connect: outbound HTTP, background jobs, native Rust plugin interface.
- After 1.0: built-in database, replication, MCP tools and request replay.

## Working rules

One step at a time. Each step: build, test, one review, document. Do not start the next while fixes are open.
