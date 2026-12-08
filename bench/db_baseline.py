import asyncio
import os

import asyncpg

from another import Another, HTTPException, Response


app = Another()
pool_task = None


async def keep_session(connection):
    pass


async def get_pool():
    global pool_task
    if pool_task is None:
        size = int(os.environ["DATABASE_POOL"])
        # asyncpg's default reset costs an extra round trip per query, which the engine does not pay
        pool_task = asyncio.ensure_future(asyncpg.create_pool(
            os.environ["DATABASE_URL"], min_size=size, max_size=size, reset=keep_session))
    return await pool_task


@app.get("/users/{id}")
async def get_user(req):
    pool = await get_pool()
    user_id = int(req.params["id"])
    user, posts = await asyncio.gather(
        pool.fetchrow("SELECT id, name, email FROM users WHERE id = $1", user_id),
        pool.fetch("SELECT id, title FROM posts WHERE user_id = $1 ORDER BY id", user_id),
    )
    if user is None:
        raise HTTPException(404, "User not found")
    return Response({"user": dict(user), "posts": [dict(post) for post in posts]})
