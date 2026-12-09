import json

# No framework and prebuilt bodies: about as little work as Python can do per request
RESPONSES = {
    "/hello": json.dumps({"message": "hello world"}, separators=(",", ":")).encode(),
    "/users": json.dumps({"name": "Ada"}, separators=(",", ":")).encode(),
}


async def app(scope, receive, send):
    if scope["type"] == "lifespan":
        await receive()
        await send({"type": "lifespan.startup.complete"})
        await receive()
        await send({"type": "lifespan.shutdown.complete"})
        return

    path = scope["path"]
    body = RESPONSES["/users" if path.startswith("/users/") else path]
    await send({"type": "http.response.start", "status": 200,
                "headers": [(b"content-type", b"application/json"), (b"content-length", b"%d" % len(body))]})
    await send({"type": "http.response.body", "body": body})
