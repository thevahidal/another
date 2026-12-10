import os

from flask import Flask, jsonify, request
from psycopg_pool import ConnectionPool
from psycopg.rows import dict_row

app = Flask(__name__)
size = int(os.environ.get("BLOG_POOL", "2"))
pool = ConnectionPool(os.environ["BLOG_DATABASE"], min_size=size, max_size=size, kwargs={"row_factory": dict_row, "autocommit": True}, open=True)
POST = "select id, author_name, title, tag, body from posts"


def error(status, message):
    return jsonify(detail=message), status


@app.get("/posts")
def posts():
    try:
        limit, offset = int(request.args.get("limit", 20)), int(request.args.get("offset", 0))
    except ValueError:
        return error(422, "Invalid input")
    if not 1 <= limit <= 50 or offset < 0:
        return error(422, "Invalid input")
    with pool.connection() as connection:
        rows = connection.execute(f"{POST} where (%(tag)s::text is null or tag = %(tag)s) order by id desc limit %(limit)s offset %(offset)s",
                                  {"tag": request.args.get("tag"), "limit": limit, "offset": offset}).fetchall()
    return jsonify(rows)


@app.get("/posts/<id>")
def post_page(id):
    try:
        id = int(id)
    except ValueError:
        return error(422, "Invalid input")
    with pool.connection() as connection:
        post = connection.execute(f"{POST} where id = %s", (id,)).fetchone()
        if post is None:
            return error(404, "Post not found")
        comments = connection.execute("select id, post_id, author, text from comments where post_id = %s order by id limit 20", (id,)).fetchall()
    return jsonify(post=post, comments=comments)


@app.post("/comments")
def add_comment():
    header = request.headers.get("authorization")
    if header is None:
        return error(401, "Bearer token required")
    if header != "Bearer bench-token":
        return error(401, "Bad token")
    try:
        body = request.get_json(force=True)
        post_id, author, text = int(body["post_id"]), str(body["author"]), str(body["text"])
    except (ValueError, KeyError, TypeError):
        return error(422, "Invalid input")
    if not 1 <= len(text) <= 500:
        return error(422, "Invalid input")
    with pool.connection() as connection:
        if connection.execute("select 1 from posts where id = %s", (post_id,)).fetchone() is None:
            return error(404, "Post not found")
        row = connection.execute("insert into comments (post_id, author, text) values (%s, %s, %s) returning id, post_id, author, text",
                                 (post_id, author, text)).fetchone()
    return jsonify(row), 201
