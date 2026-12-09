---
title: Other ASGI servers
description: Run another on Uvicorn or Granian, with the same compiled handlers.
---

`python -m another run` is the fastest way to serve an app. But `Another` is also an ASGI app, which helps if you need TLS or already deploy with an ASGI server.

```bash
pip install another uvicorn
uvicorn main:app
```

Or with Granian:

```bash
pip install another granian
granian --interface asgi main:app
```

Both listen on port 8000. They handle HTTP, and the engine runs your handlers in the same process. So [the same Python compiles](/another/reference/python/), and `db` works with the same [environment variables](/another/reference/command/#environment-variables).

## What is different

- **Speed.** Python passes on each request, so it is slower than the engine's own server.
- **Startup.** The app is compiled when the server sends the ASGI lifespan startup event. Uvicorn and Granian do that by default. With `--lifespan off`, every request fails.
- **Database connections.** Each server process has its own engine, so Postgres sees processes × `DATABASE_POOL` connections.
- **Chunked request bodies** work here.
- **Clients that leave.** The handler still runs to the end.

## Middleware

ASGI middleware can wrap the app from outside. It runs as Python, for every request.

```python title="main.py"
from another import Another, Response

api = Another()

@api.get("/private")
def private(req):
    return Response({"message": "Welcome."})

async def app(scope, receive, send):
    if scope["type"] == "http" and (b"authorization", b"secret") not in map(tuple, scope["headers"]):
        await send({"type": "http.response.start", "status": 401, "headers": []})
        await send({"type": "http.response.body", "body": b"Unauthorized"})
    else:
        await api(scope, receive, send)
```

```console
$ curl localhost:8000/private
Unauthorized
$ curl localhost:8000/private -H "authorization: secret"
{"message": "Welcome."}
```

`python -m another run` needs the `Another` app itself, so there it is `main:api`, without the middleware.
