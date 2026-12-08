---
title: Other ASGI servers
description: Run another on Uvicorn or Granian, where handlers can be any Python.
---

`Another` is also an ordinary ASGI app. On an ASGI server your handlers run as Python, so you can use all of it: `async`, libraries, loops, f-strings. You give up what the engine is for, and `db` doesn't work.

| | Native engine | ASGI server |
|---|---|---|
| Handlers | [A subset of Python](/another/reference/python/), compiled | Any Python |
| Middleware and `async def` | No | Yes |
| `req.query`, `req.body`, `req.headers` | No, use [typed inputs](/another/guides/inputs/) | Yes |
| `db` | Yes | No, bring your own library |
| Typed inputs, `HTTPException` | Yes | Yes |

## Install and run

```bash
pip install "another[uvicorn]"
uvicorn main:app
```

Or with Granian:

```bash
pip install "another[granian]"
granian --interface asgi main:app
```

Both listen on port 8000.

## Example

```python title="main.py"
from another import Another, Request, Response

app = Another()

@app.get("/greet/{name}")
async def greet(req: Request):
    greeting = req.query.get("greeting", "Hello")
    return Response({"message": f"{greeting}, {req.params['name']}!"})
```

```console
$ curl "localhost:8000/greet/Mads?greeting=Hej"
{"message": "Hej, Mads!"}
```

Handlers can be `def` or `async def`. A `def` handler runs on the event loop, so slow work in it blocks other requests.

## Middleware

A middleware gets the request before the handler. It returns the request to continue, or a `Response` to stop there. They run in the order they were added.

```python title="main.py"
from another import Another, Request, Response

app = Another()

@app.use()
def auth_guard(req: Request):
    if req.headers.get("authorization") != "secret":
        return Response({"error": "unauthorized"}, status=401)
    return req

@app.get("/private")
def private(req: Request):
    return Response({"message": "Welcome."})
```

```console
$ curl localhost:8000/private
{"error": "unauthorized"}
$ curl localhost:8000/private -H "authorization: secret"
{"message": "Welcome."}
```

Middleware only runs for paths that match a route.

## Errors

`HTTPException` works in handlers and middleware. Any other exception is logged and answered with `500` `{"error": "Internal Server Error"}`.

## Moving to the engine

Replace `req.query` and `req.body` with typed inputs, queries with `db`, and middleware with your proxy. Then start it with `python -m another run main:app` and fix what it refuses. An app moves as a whole: there is no way to compile only some of its routes.
