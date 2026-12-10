import sys

from .engine import MAX_BODY, InProcessEngine
from .exceptions import CompileError

# The outer server sets its own.
DROPPED_HEADERS = {b"connection", b"date"}


async def run_lifespan(app, receive, send) -> None:
    await receive()
    # Not at import: the engine's threads would not survive a fork.
    try:
        app.engine = InProcessEngine(app)
    except (CompileError, ValueError) as e:
        await send({"type": "lifespan.startup.failed", "message": str(e)})
        return
    # The engine's thread needs the GIL to hand over each answer, and would wait out the default 5 ms.
    sys.setswitchinterval(0.0002)
    await send({"type": "lifespan.startup.complete"})

    await receive()
    app.engine.close()
    app.engine = None
    await send({"type": "lifespan.shutdown.complete"})


async def answer(engine, scope, receive, send) -> None:
    if engine is None:
        raise RuntimeError("the app was not started: turn on ASGI lifespan events in your server")

    body = await read_body(receive)
    if body is None:
        return

    import asyncio  # The engine's own server does not load it.

    future = engine.send(scope["method"], scope["path"], scope["query_string"], scope["headers"], body)
    status, headers, content = await asyncio.wrap_future(future)

    headers = [(name.lower(), value) for name, value in headers if name.lower() not in DROPPED_HEADERS]
    await send({"type": "http.response.start", "status": status, "headers": headers})
    await send({"type": "http.response.body", "body": content})


async def read_body(receive) -> bytes | None:
    """Returns None if the client left. A body over the limit is cut off, and the engine answers with a 413."""
    body = bytearray()
    while len(body) <= MAX_BODY:
        message = await receive()
        if message["type"] == "http.disconnect":
            return None
        body += message.get("body", b"")
        if not message.get("more_body", False):
            break
    return bytes(body)
