import asyncio
import json
import os

import asyncpg


async def keep_session(connection):
    pass


async def lifespan(receive, send):
    global pool
    await receive()
    size = int(os.environ["DATABASE_POOL"])
    # asyncpg's default reset costs an extra round trip per query, which the engine does not pay
    pool = await asyncpg.create_pool(os.environ["DATABASE_URL"], min_size=size, max_size=size, reset=keep_session)
    await send({"type": "lifespan.startup.complete"})
    await receive()
    await pool.close()
    await send({"type": "lifespan.shutdown.complete"})


async def get_user(user_id):
    user, posts = await asyncio.gather(
        pool.fetchrow("SELECT id, name, email FROM users WHERE id = $1", user_id),
        pool.fetch("SELECT id, title FROM posts WHERE user_id = $1 ORDER BY id", user_id),
    )
    if user is None:
        return 404, {"error": "User not found"}
    return 200, {"user": dict(user), "posts": [dict(post) for post in posts]}


async def app(scope, receive, send):
    if scope["type"] == "lifespan":
        await lifespan(receive, send)
        return

    status, data = await get_user(int(scope["path"].removeprefix("/users/")))
    body = json.dumps(data).encode()
    await send({"type": "http.response.start", "status": status,
                "headers": [(b"content-type", b"application/json"), (b"content-length", b"%d" % len(body))]})
    await send({"type": "http.response.body", "body": body})
