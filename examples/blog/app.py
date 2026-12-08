from another import Another, HTTPException, Response, db


app = Another()


@app.get("/health")
def health(req):
    return Response({"status": "ok"})


@app.get("/posts")
def list_posts(req, author: int | None = None, search: str | None = None, limit: int = 20, offset: int = 0):
    posts = db.all(
        """
        SELECT id, author_id, title, published_on::text
        FROM posts
        WHERE published_on IS NOT NULL
          AND ($1::int8 IS NULL OR author_id = $1)
          AND ($2::text IS NULL OR strpos(lower(title), lower($2)) > 0)
        ORDER BY published_on DESC, id DESC
        LIMIT least(greatest($3::int8, 0), 100) OFFSET greatest($4::int8, 0)
        """,
        author, search, limit, offset,
    )
    return Response({"posts": posts, "limit": limit, "offset": offset})


@app.get("/posts/{id}")
def get_post(req, id: int):
    post = db.one(
        """
        SELECT posts.id, title, content, published_on::text, author_id, authors.name AS author_name
        FROM posts JOIN authors ON authors.id = author_id
        WHERE posts.id = $1 AND published_on IS NOT NULL
        """,
        id,
    )
    comments = db.all("SELECT id, name, content FROM comments WHERE post_id = $1 ORDER BY id", id)
    if post is None:
        raise HTTPException(404, "Post not found")
    return Response({"post": post, "comments": comments})


@app.get("/authors/{id}")
def get_author(req, id: int):
    author = db.one("SELECT id, name, bio FROM authors WHERE id = $1", id)
    if author is None:
        raise HTTPException(404, "Author not found")
    return Response(author)
