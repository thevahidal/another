---
title: 3. Add filters and paging
description: Use typed query inputs as arguments of a query.
---

Give `list_posts` four inputs and use them in the query:

```python title="app.py" {5,9,12-13,15-16,19}
MAX_LIMIT = 100

@dataclass
class Posts:
    posts: list[Summary]
    limit: int
    offset: int

@app.get("/posts")
def list_posts(author: int | None = None, search: str | None = None, limit: int = 20, offset: int = 0) -> Posts:
    posts = many(Summary, t"""
        select id, author_id, title, published_on::text
        from posts
        where published_on is not null
          and ({author} is null or author_id = {author})
          and ({search} is null or strpos(lower(title), lower({search})) > 0)
        order by published_on desc, id desc
        limit least(greatest({limit}, 0), {MAX_LIMIT}) offset greatest({offset}, 0)
        """)
    return Posts(posts, limit, offset)
```

```console
$ curl "localhost:8000/posts?search=engine&limit=5"
{"posts":[{"id":1,"author_id":1,"title":"Hello, engine","published_on":"2026-01-05"}],"limit":5,"offset":0}
$ curl "localhost:8000/posts?author=2"
{"posts":[{"id":3,"author_id":2,"title":"Reading from Postgres","published_on":"2026-03-15"}],"limit":20,"offset":0}
$ curl "localhost:8000/posts?limit=many"
{"error":"query.limit: expected int"}
```

Three things are going on:

- **`{author}` is a value, not text.** The query is a t-string, so each `{...}` is sent to Postgres separately and never pasted into the SQL. A search for `'; drop table posts` is only a strange search.
- **A missing filter is `null`.** `author` is `int | None`, and `{author} is null or ...` makes the condition true when it is not given.
- **The limit is capped in SQL.** A value in a query is an input or a constant such as `MAX_LIMIT`, and Postgres does the rest: `least(greatest({limit}, 0), {MAX_LIMIT})` keeps it between 0 and 100. The response still shows the limit that was asked for.

Next: [one post and its comments](/another/connectors/blog/one-post/).
