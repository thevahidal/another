# another

**Write Python. Serve native.**

"Another" Python backend framework. It reads your handlers once, compiles them to machine code and answers requests from a Rust server. If a handler can't be compiled, the server doesn't start and tells you the file and line.

**[Documentation](https://thevahidal.github.io/another/)** · [Tutorial](https://thevahidal.github.io/another/tutorial/menu/) · [What compiles](https://thevahidal.github.io/another/reference/python/) · [Roadmap](https://thevahidal.github.io/another/project/roadmap/)

## Install

```bash
pip install another
```

You need Python 3.14 or later, on Linux, macOS or Windows.

## Example

```python
# main.py
from dataclasses import dataclass

from another import Another
from another.errors import NotFound

app = Another()

@dataclass
class Room:
    id: int
    guest: str | None

@app.get("/rooms/{id}")
def get_room(id: int, guest: str | None = None) -> Room:
    if id == 13:
        raise NotFound("There is no room 13")
    return Room(id, guest)
```

```bash
python -m another run main:app
```

```console
$ curl "localhost:8000/rooms/7?guest=Mads"
{"id":7,"guest":"Mads"}
$ curl localhost:8000/rooms/seven
{"error":"path.id: expected int"}
```

The [tutorial](https://thevahidal.github.io/another/tutorial/menu/) builds a small café API and needs nothing but this install.

## With Postgres

```python
# main.py
from dataclasses import dataclass

from another import Another
from another.db import execute, many, one
from another.errors import NotFound

app = Another()

@dataclass
class Writer:
    id: int
    name: str

@dataclass
class Post:
    id: int
    title: str

@dataclass
class Author:
    id: int
    name: str
    posts: list[Post]

@app.get("/authors/{id}")
def get_author(id: int) -> Author:
    author = one(Writer, t"select id, name from authors where id = {id}")
    posts = many(Post, t"select id, title from posts where author_id = {author.id}")
    return Author(author.id, author.name, posts)

@app.delete("/posts/{id}")
def delete_post(id: int) -> None:
    deleted = execute(t"delete from posts where id = {id}")
    if not deleted:
        raise NotFound("No such post")
```

Tables can also be classes, which compile to the same checked SQL:

```python
from another.db import Model

class Author(Model):
    id: int
    name: str

@app.get("/authors/{id}")
def get_author(id: int) -> Author:
    return Author.get(id)
```

Queries in SQL are [t-strings](https://docs.python.org/3.14/library/string.templatelib.html), so `{id}` is always a parameter and never text in the SQL. At startup each query is prepared and its columns are checked against the dataclass. A missing author is a 404, and a handler that writes is one transaction. See [Models](https://thevahidal.github.io/another/guides/models/) and the [Postgres connector](https://thevahidal.github.io/another/connectors/postgres/).

## Before you use it

This is an early version. Only a small subset of Python compiles, there is no authentication or TLS yet, and the way handlers are written can still change before 1.0. See the [limits](https://thevahidal.github.io/another/reference/limits/).

## Other servers

The app is also an ASGI app, for example if you need TLS or already deploy that way. The engine still runs your handlers, in the same process.

```bash
pip install another uvicorn
uvicorn main:app
```

[Granian](https://thevahidal.github.io/another/guides/asgi/) works too.

## Contributing

`uv run pytest` builds the engine and runs the tests. [Contributing](https://thevahidal.github.io/another/project/contributing/) covers the setup, the docs and releases.
