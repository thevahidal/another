import asyncio
import json
import os

import asyncpg

USER = "SELECT id, name, email FROM users WHERE id = $1"
POSTS = "SELECT id, title FROM posts WHERE user_id = $1 ORDER BY id"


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


def profile(user, posts):
    if user is None:
        return 404, {"error": "User not found"}
    return 200, {"user": dict(user), "posts": [dict(post) for post in posts]}


async def get_user(user_id):
    user, posts = await asyncio.gather(pool.fetchrow(USER, user_id), pool.fetch(POSTS, user_id))
    return profile(user, posts)


async def get_profile(user_id):
    user = await pool.fetchrow(USER, user_id)
    posts = await pool.fetch(POSTS, user["id"]) if user else None
    return profile(user, posts)


async def app(scope, receive, send):
    if scope["type"] == "lifespan":
        await lifespan(receive, send)
        return

    _, route, user_id = scope["path"].split("/")
    status, data = await (get_user if route == "users" else get_profile)(int(user_id))
    body = json.dumps(data, separators=(",", ":"), ensure_ascii=False).encode()
    await send({"type": "http.response.start", "status": status,
                "headers": [(b"content-type", b"application/json"), (b"content-length", b"%d" % len(body))]})
    await send({"type": "http.response.body", "body": body})
