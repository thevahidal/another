import os
from dataclasses import dataclass
from typing import Annotated

from another import Another
from another.databases.native import Native
from another.databases.postgres import Postgres
from another.db import Create, Model, desc
from another.errors import Unauthorized
from another.http import Bearer
from another.validate import Length, Range

database = os.environ["BLOG_DATABASE"]
if database.startswith("native:"):
    app = Another(database=Native(database.removeprefix("native:")))
else:
    app = Another(database=Postgres(database, pool=int(os.environ.get("BLOG_POOL", "2"))))


class Post(Model):
    id: int
    author_name: str
    title: str
    tag: str
    body: str


class Comment(Model):
    id: int
    post_id: int
    author: str
    text: Annotated[str, Length(1, 500)]


@dataclass
class PostPage:
    post: Post
    comments: list[Comment]


@app.get("/posts")
def posts(tag: str | None = None, limit: Annotated[int, Range(1, 50)] = 20, offset: Annotated[int, Range(0, None)] = 0) -> list[Post]:
    return Post.filter(Post.tag == tag).order_by(desc(Post.id)).limit(limit).offset(offset).all()


@app.get("/posts/{id}")
def post_page(id: int) -> PostPage:
    post = Post.get(id)
    comments = Comment.filter(Comment.post_id == id).order_by(Comment.id).limit(20).all()
    return PostPage(post, comments)


@app.post("/comments", status=201)
def add_comment(token: Bearer, comment: Create[Comment]) -> Comment:
    if token != "bench-token":
        raise Unauthorized("Bad token")
    post = Post.get(comment.post_id)
    return Comment.create(comment)
