---
title: 3. Add filters and paging
description: Use typed query inputs as arguments of a query.
---

Give `list_posts` four inputs and use them in the query:

```python title="app.py" {2,8-9,11,13,15}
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
```

```console
$ curl "localhost:8000/posts?search=engine&limit=5"
{"posts": [{"id": 1, "author_id": 1, "title": "Hello, engine", "published_on": "2026-01-05"}], "limit": 5, "offset": 0}
$ curl "localhost:8000/posts?author=2"
{"posts": [{"id": 3, "author_id": 2, "title": "Reading from Postgres", "published_on": "2026-03-15"}], "limit": 20, "offset": 0}
$ curl "localhost:8000/posts?limit=many"
{"error": "query.limit: expected int"}
```

Three things are going on:

- **The arguments after the SQL fill in `$1`, `$2` and so on.** They are sent to Postgres separately and never pasted into the SQL, so a search for `'; DROP TABLE posts` is only a strange search.
- **A missing filter is `NULL`.** `author` is `int | None`, and `$1::int8 IS NULL OR ...` makes the condition true when it is not given. The query is a constant, so this is how a filter becomes optional.
- **The limit is capped in SQL.** Handlers can't compare with `<` yet, but Postgres can: `least(greatest($3::int8, 0), 100)` keeps it between 0 and 100. The response still shows the limit that was asked for.

Next: [one post and its comments](/another/connectors/blog/one-post/).
