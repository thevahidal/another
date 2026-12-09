---
title: Errors
description: Answer with an error from a handler, and the errors the engine returns itself.
---

Call `abort` with a status and a message:

```python title="main.py"
from another import Another, abort

app = Another()

@app.get("/rooms/{id}")
def get_room(id: int) -> int:
    if id == 13:
        abort(404, "There is no room 13")
    return id
```

```console
$ curl localhost:8000/rooms/13
{"error":"There is no room 13"}
```

The handler stops there, so you don't write `return` or `raise`. The status is a number from 400 to 599. Without a message it is the standard one, such as `Not Found`. Both must be literals or [constants](/another/reference/python/#values).

In a [0.4 handler](/another/reference/python/#handlers-of-04), write `raise HTTPException(404, "...")` instead.

## Errors you don't write

The engine answers these itself, always as `{"error":"..."}`:

| Status | When |
|---|---|
| `400` | The HTTP request or its JSON is malformed |
| `404` | No route has this path |
| `405` | The path exists, but not with this method |
| `413` | The body is larger than 1 MiB |
| `422` | An [input](/another/guides/inputs/#errors) is missing, has the wrong type or doesn't fit its query |
| `431` | The request line and headers are larger than 16 KiB |
| `500` | A query failed or took more than 5 seconds, a number didn't fit in 64 bits, or something was divided by zero. The reason is logged, not sent |
| `501` | The request uses `Transfer-Encoding`, such as a chunked body |
| `503` | No database connection was free within 1 second |
| `505` | The HTTP version is not 1.0 or 1.1 |

## Errors at startup

`Cannot compile` means a handler uses Python that is [not supported](/another/reference/python/). It names the file and line.

`Cannot serve` usually means a problem with the database, such as a missing `DATABASE_URL` or a query that Postgres rejects. It names the route and the query if there is one.
