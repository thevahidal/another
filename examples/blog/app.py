import os
from dataclasses import dataclass
from datetime import date

from another import Another
from another.databases.postgres import Postgres
from another.db import Model, execute, many, maybe, one
from another.errors import NotFound

app = Another(database=Postgres(os.environ.get("DATABASE_URL", "postgresql://localhost/blog")))

MAX_LIMIT = 100


@dataclass
class Summary:
    id: int
    author_id: int
    title: str
    published_on: date


@dataclass
class Posts:
    posts: list[Summary]
    limit: int
    offset: int


@dataclass
class Post:
    id: int
    title: str
    content: str
    published_on: date
    author_id: int
    author_name: str


class Comment(Model):
    id: int
    name: str
    content: str


@dataclass
class NewComment:
    content: str
    name: str = "Anonymous"


@dataclass
class NewPost:
    author_id: int
    title: str
    content: str
    comments: list[NewComment]


@dataclass
class Created:
    id: int
    comments: int


@dataclass
class PostPage:
    post: Post
    comments: list[Comment]


class Author(Model):
    id: int
    name: str
    bio: str | None


@dataclass
class AuthorPage:
    author: Author
    posts: list[Summary]


@app.get("/health")
def health() -> str:
    return "ok"


@app.get("/posts")
def list_posts(
    author: int | None = None, search: str | None = None, since: date | None = None, limit: int = 20, offset: int = 0,
) -> Posts:
    posts = many(Summary, t"""
        select id, author_id, title, published_on
        from posts
        where published_on is not null
          and ({author} is null or author_id = {author})
          and ({search} is null or strpos(lower(title), lower({search})) > 0)
          and ({since} is null or published_on >= {since})
        order by published_on desc, id desc
        limit least(greatest({limit}, 0), {MAX_LIMIT}) offset greatest({offset}, 0)
        """)
    return Posts(posts, limit, offset)


@app.get("/posts/{id}")
def get_post(id: int) -> PostPage:
    post = maybe(Post, t"""
        select posts.id, title, content, published_on, author_id, authors.name as author_name
        from posts join authors on authors.id = author_id
        where posts.id = {id} and published_on is not null
        """)
    if post is None:
        raise NotFound("Post not found")
    comments = many(Comment, t"select id, name, content from comments where post_id = {id} order by id")
    return PostPage(post, comments)


@app.get("/authors/{id}")
def get_author(id: int) -> AuthorPage:
    author = Author.get(id)
    posts = many(Summary, t"""
        select id, author_id, title, published_on
        from posts
        where author_id = {author.id} and published_on is not null
        order by published_on desc, id desc
        """)
    return AuthorPage(author, posts)


@app.post("/posts", status=201)
def create_post(post: NewPost) -> Created:
    id = one(int, t"""
        insert into posts (author_id, title, content, published_on)
        values ({post.author_id}, {post.title}, {post.content}, current_date)
        returning id
        """)
    comments = execute(
        t"insert into comments (post_id, name, content) values ({id}, {comment.name}, {comment.content})"
        for comment in post.comments
    )
    return Created(id, comments)


@app.post("/posts/{id}/comments", status=201)
def add_comment(id: int, comment: NewComment) -> Comment:
    added = maybe(Comment, t"""
        insert into comments (post_id, name, content)
        select id, {comment.name}, {comment.content} from posts where id = {id} and published_on is not null
        returning id, name, content
        """)
    if added is None:
        raise NotFound("Post not found")
    return added


@app.delete("/comments/{id}")
def delete_comment(id: int) -> None:
    deleted = Comment.filter(Comment.id == id).delete()
    if not deleted:
        raise NotFound("Comment not found")
