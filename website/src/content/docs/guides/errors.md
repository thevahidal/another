---
title: Errors
description: Return errors from a handler, and the errors the engine returns itself.
---

Raise `HTTPException` with a status and a message:

```python title="main.py"
from another import Another, HTTPException, Response, Status

app = Another()

@app.get("/rooms/{id}")
def get_room(req, id: int):
    if id == 13:
        raise HTTPException(Status.HTTP_404_NOT_FOUND, "There is no room 13")
    return Response({"id": id})
```

```console
$ curl localhost:8000/rooms/13
{"error": "There is no room 13"}
```

Statuses can be numbers or names from `Status`. On the engine, the status and the message must be constants.

For another shape of error, return a `Response` with a status:

```python title="main.py"
from another import Another, Response

app = Another()

@app.get("/rooms/{id}")
def get_room(req, id: int):
    if id == 13:
        return Response({"code": "no_room", "id": id}, status=404)
    return Response({"id": id})
```

```console
$ curl localhost:8000/rooms/13
{"code": "no_room", "id": 13}
```

## Errors you don't write

The engine answers these itself, always as `{"error": "..."}`:

| Status | When |
|---|---|
| `400` | The HTTP request or its JSON is malformed, or a `req.params` value doesn't fit its query |
| `404` | No route has this path |
| `405` | The path exists, but not with this method |
| `413` | The body is larger than 1 MiB |
| `422` | An [input](/another/guides/inputs/#errors) is missing or has the wrong type |
| `431` | The request line and headers are larger than 16 KiB |
| `500` | A query failed or took more than 5 seconds. The reason is logged, not sent |
| `501` | The request uses `Transfer-Encoding`, such as a chunked body |
| `503` | No database connection was free within 1 second |
| `505` | The HTTP version is not 1.0 or 1.1 |

## Errors at startup

`Cannot compile` means a handler uses Python that is [not supported](/another/reference/python/). It names the file and line.

`Cannot serve` usually means a problem with the database, such as a missing `DATABASE_URL` or a query that Postgres rejects. It names the route and the query if there is one.
