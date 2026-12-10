import asyncio
import os
from contextlib import asynccontextmanager

import asyncpg
from starlette.applications import Starlette
from starlette.responses import JSONResponse
from starlette.routing import Route

POST = "select id, author_name, title, tag, body from posts"


def error(status, message):
    return JSONResponse({"detail": message}, status_code=status)


async def posts(request):
    query = request.query_params
    try:
        limit, offset = int(query.get("limit", 20)), int(query.get("offset", 0))
    except ValueError:
        return error(422, "Invalid input")
    if not 1 <= limit <= 50 or offset < 0:
        return error(422, "Invalid input")
    rows = await request.app.state.pool.fetch(
        f"{POST} where ($1::text is null or tag = $1) order by id desc limit $2 offset $3", query.get("tag"), limit, offset)
    return JSONResponse([dict(row) for row in rows])


async def post_page(request):
    try:
        id = int(request.path_params["id"])
    except ValueError:
        return error(422, "Invalid input")
    pool = request.app.state.pool
    post, comments = await asyncio.gather(
        pool.fetchrow(f"{POST} where id = $1", id),
        pool.fetch("select id, post_id, author, text from comments where post_id = $1 order by id limit 20", id))
    if post is None:
        return error(404, "Post not found")
    return JSONResponse({"post": dict(post), "comments": [dict(row) for row in comments]})


async def add_comment(request):
    header = request.headers.get("authorization")
    if header is None:
        return error(401, "Bearer token required")
    if header != "Bearer bench-token":
        return error(401, "Bad token")
    try:
        body = await request.json()
        post_id, author, text = int(body["post_id"]), str(body["author"]), str(body["text"])
    except (ValueError, KeyError, TypeError):
        return error(422, "Invalid input")
    if not 1 <= len(text) <= 500:
        return error(422, "Invalid input")
    async with request.app.state.pool.acquire() as connection:
        if await connection.fetchval("select 1 from posts where id = $1", post_id) is None:
            return error(404, "Post not found")
        row = await connection.fetchrow(
            "insert into comments (post_id, author, text) values ($1, $2, $3) returning id, post_id, author, text", post_id, author, text)
    return JSONResponse(dict(row), status_code=201)


async def keep_session(connection):
    return True


@asynccontextmanager
async def lifespan(app):
    size = int(os.environ.get("BLOG_POOL", "2"))
    app.state.pool = await asyncpg.create_pool(os.environ["BLOG_DATABASE"], min_size=size, max_size=size, reset=keep_session)
    yield
    await app.state.pool.close()


app = Starlette(routes=[Route("/posts", posts), Route("/posts/{id}", post_page), Route("/comments", add_comment, methods=["POST"])], lifespan=lifespan)
