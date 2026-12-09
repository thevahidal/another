---
title: Contributing
description: Set up the repository, run the tests and work on these docs.
---

You need [uv](https://docs.astral.sh/uv/), and [Rust](https://rustup.rs) for the engine.

## Where things are

| Path | Contents |
|---|---|
| `another/` | The framework and the compiler, in Python |
| `engine/` | The server, in Rust |
| `tests/` | Tests for both |
| `examples/blog/` | The app from the [blog tutorial](/another/connectors/blog/setup/) |
| `bench/` | [Benchmarks](/another/project/benchmarks/) |
| `docs/` | Goals and design notes |
| `website/` | This site |

## Run the tests

The Python part alone:

```bash
uv run pytest
```

With the engine, which `uv` builds first. Database tests start their own Postgres. `PG_BIN` is the directory that contains `initdb`, by default Homebrew's `/opt/homebrew/opt/postgresql@17/bin`. If there is no Postgres there, these tests are skipped:

```bash
PG_BIN=/usr/lib/postgresql/17/bin uv run --extra native pytest
```

The Rust tests:

```bash
cd engine
cargo test
```

`uv` rebuilds the engine when its source changes.

## Work on the docs

You need [Node.js](https://nodejs.org) 22.23.4 or later. The site is made with [Starlight](https://starlight.astro.build), and each page is a Markdown file in `website/src/content/docs`.

```bash
cd website
npm ci
npm run dev
```

Open `http://localhost:4321/another/`. `npm run build` also checks every internal link. Links start with `/another/`, because that is where the site is served.

Run every code sample before you publish it.

## Commit messages

Use [conventional commits](https://www.conventionalcommits.org), such as `fix: reject empty paths`. [They decide the next version](/another/project/releasing/#commit-messages).
