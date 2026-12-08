---
title: Getting started
description: Install another with its native engine and serve your first compiled handler.
---

You need Python 3.10 or later, on Linux or macOS.

## Install

```bash
pip install "another[native]"
```

The `native` extra adds the engine: the compiler backend and HTTP server, written in Rust.

## Write an app

```python title="main.py"
from another import Another, Response

app = Another()

@app.get("/hello")
def hello(req, name: str, excited: bool = False):
    if excited:
        return Response({"message": "HELLO!", "name": name})
    return Response({"message": "Hello.", "name": name})
```

`name` and `excited` are read from the query string, because they are not in the path. `name` has no default, so it is required.

## Run it

```bash
python -m another run main:app
```

The server starts without printing anything. Ask it something from another terminal:

```console
$ curl "localhost:8000/hello?name=Mads"
{"message": "Hello.", "name": "Mads"}
$ curl "localhost:8000/hello?name=Mads&excited=true"
{"message": "HELLO!", "name": "Mads"}
$ curl "localhost:8000/hello"
{"error": "query.name: required"}
```

Press Ctrl+C to stop it. There is no auto-reload, so restart the server after changing a file.

## Make it fail

Add a route that greets with an f-string:

```python title="main.py" {7}
from another import Another, Response

app = Another()

@app.get("/greet")
def greet(req, name: str):
    return Response({"message": f"Hello {name}"})
```

It does not start:

```text
Cannot compile main:app
/app/main.py:7: response data can only contain JSON literals, inputs, req.params["name"] and whole query results
```

This is the trade at the heart of the project. Handlers never run as Python, so they can only use [the part of Python that compiles](/another/reference/python/). You find out at startup, with a file and line.

## From a clone

To try the latest code, install [Rust](https://rustup.rs) and [uv](https://docs.astral.sh/uv/), then build the engine from the repository:

```bash
git clone https://github.com/thevahidal/another
cd another
uv sync --extra native
```

Put your `main.py` there and run it with `uv run --extra native python -m another run main:app`.

## Next

Build something with a database in the [tutorial](/another/tutorial/first-route/), or go straight to [typed inputs](/another/guides/inputs/).
