---
title: 2. List the posts
description: Return rows from Postgres with db.all.
---

Add a route to `app.py` that returns every published post:

```python title="app.py"
@app.get("/posts")
def list_posts(req):
    posts = db.all(
        """
        SELECT id, author_id, title, published_on::text
        FROM posts
        WHERE published_on IS NOT NULL
        ORDER BY published_on DESC, id DESC
        """
    )
    return Response({"posts": posts})
```

Restart the server and ask for them:

```console
$ curl localhost:8000/posts
{"posts": [{"id": 3, "author_id": 2, "title": "Reading from Postgres", "published_on": "2026-03-15"}, {"id": 2, "author_id": 1, "title": "Why 100% compiled?", "published_on": "2026-02-10"}, {"id": 1, "author_id": 1, "title": "Hello, engine", "published_on": "2026-01-05"}]}
```

`db.all` gives a list of rows, and each row becomes a JSON object with its columns in the order you selected them. Rows go from Postgres to the response in Rust, without becoming Python objects.

## Why `::text`?

The engine reads `bool`, integer and text columns. `published_on` is a `date`, so the query casts it. Without the cast, the server does not start:

```python title="app.py"
@app.get("/posts")
def list_posts(req):
    posts = db.all("SELECT id, published_on FROM posts")
    return Response({"posts": posts})
```

```text
Cannot serve app:app
GET /posts: unsupported type date for column "published_on" in "SELECT id, published_on FROM posts"
```

At startup the engine asks Postgres to prepare every query. A typo in a table or column name is caught in the same way.

Next: [filters and paging](/another/connectors/blog/filters/).
