---
title: 2. List the posts
description: Return rows from Postgres with db.all.
---

Add a route to `app.py` that returns every published post:

```python title="app.py"
@dataclass
class Summary:
    id: int
    author_id: int
    title: str
    published_on: str

@dataclass
class Posts:
    posts: list[Summary]

@app.get("/posts")
def list_posts() -> Posts:
    posts = many(Summary, t"""
        select id, author_id, title, published_on::text
        from posts
        where published_on is not null
        order by published_on desc, id desc
        """)
    return Posts(posts)
```

Restart the server and ask for them:

```console
$ curl localhost:8000/posts
{"posts":[{"id":3,"author_id":2,"title":"Reading from Postgres","published_on":"2026-03-15"},{"id":2,"author_id":1,"title":"Why 100% compiled?","published_on":"2026-02-10"},{"id":1,"author_id":1,"title":"Hello, engine","published_on":"2026-01-05"}]}
```

`many` gives a list of `Summary`, and each field reads the column with its name. Rows go from Postgres to the response in Rust, without becoming Python objects.

## Why `::text`?

The engine reads `bool`, integer and text columns. `published_on` is a `date`, so the query casts it. Without the cast, the server does not start:

```text
Cannot serve app:app
/app/app.py:24: Summary.published_on is str, but column "published_on" is date in "\n        select id, author_id, title, published_on\n        from posts\n        where published_on is not null\n        order by published_on desc, id desc\n        "
```

At startup the engine asks Postgres to prepare every query and checks its columns against the dataclass. A typo in a table or column name is caught in the same way.

Next: [filters and paging](/another/connectors/blog/filters/).
