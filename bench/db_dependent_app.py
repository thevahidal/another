import os
from dataclasses import dataclass

from another import Another
from another.databases.postgres import Postgres
from another.db import many, one

app = Another(database=Postgres(os.environ["DATABASE_URL"], pool=int(os.environ["DATABASE_POOL"])))


@dataclass
class User:
    id: int
    name: str
    email: str


@dataclass
class Post:
    id: int
    title: str


@dataclass
class Profile:
    user: User
    posts: list[Post]


@app.get("/profiles/{id}")
def get_profile(id: int) -> Profile:
    user = one(User, t"SELECT id, name, email FROM users WHERE id = {id}")
    posts = many(Post, t"SELECT id, title FROM posts WHERE user_id = {user.id} ORDER BY id")
    return Profile(user, posts)
