import asyncio
import os
from contextlib import asynccontextmanager
from typing import Annotated

import asyncpg
from fastapi import Depends, FastAPI, Header, HTTPException, Query
from pydantic import BaseModel, Field


class Post(BaseModel):
    id: int
    author_name: str
    title: str
    tag: str
    body: str


class Comment(BaseModel):
    id: int
    post_id: int
    author: str
    text: str


class NewComment(BaseModel):
    post_id: int
    author: str
    text: Annotated[str, Field(min_length=1, max_length=500)]


class PostPage(BaseModel):
    post: Post
    comments: list[Comment]


async def keep_session(connection):
    return True  # skips asyncpg's reset query, so it makes no extra round trips


@asynccontextmanager
async def lifespan(app):
    size = int(os.environ.get("BLOG_POOL", "2"))
    app.state.pool = await asyncpg.create_pool(os.environ["BLOG_DATABASE"], min_size=size, max_size=size, reset=keep_session)
    yield
    await app.state.pool.close()


app = FastAPI(lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)


@app.get("/posts", response_model=list[Post])
async def posts(tag: str | None = None, limit: Annotated[int, Query(ge=1, le=50)] = 20, offset: Annotated[int, Query(ge=0)] = 0):
    rows = await app.state.pool.fetch(
        "select id, author_name, title, tag, body from posts where ($1::text is null or tag = $1) order by id desc limit $2 offset $3",
        tag, limit, offset,
    )
    return [dict(row) for row in rows]


@app.get("/posts/{id}", response_model=PostPage)
async def post_page(id: int):
    post, comments = await asyncio.gather(
        app.state.pool.fetchrow("select id, author_name, title, tag, body from posts where id = $1", id),
        app.state.pool.fetch("select id, post_id, author, text from comments where post_id = $1 order by id limit 20", id),
    )
    if post is None:
        raise HTTPException(404, "Post not found")
    return {"post": dict(post), "comments": [dict(row) for row in comments]}


@app.post("/comments", status_code=201, response_model=Comment)
async def add_comment(comment: NewComment, authorization: Annotated[str | None, Header()] = None):
    if authorization is None:
        raise HTTPException(401, "Bearer token required")
    if authorization != "Bearer bench-token":
        raise HTTPException(401, "Bad token")
    async with app.state.pool.acquire() as connection:
        if await connection.fetchval("select 1 from posts where id = $1", comment.post_id) is None:
            raise HTTPException(404, "Post not found")
        row = await connection.fetchrow(
            "insert into comments (post_id, author, text) values ($1, $2, $3) returning id, post_id, author, text",
            comment.post_id, comment.author, comment.text,
        )
        return dict(row)
