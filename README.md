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

## With a database

The built-in database needs nothing installed. Name a model and the data goes to a file next to where you start the server:

```python
# main.py
from typing import Annotated

from another import Another
from another.db import Create, Model
from another.validate import Length

app = Another()

class Note(Model):
    id: int
    title: Annotated[str, Length(1, 80)]
    done: bool = False

@app.post("/notes", status=201)
def add_note(note: Create[Note]) -> Note:
    return Note.create(note)

@app.get("/notes")
def list_notes(done: bool | None = None) -> list[Note]:
    return Note.filter(Note.done == done).all()
```

```console
$ curl localhost:8000/notes -H "content-type: application/json" -d '{"title": "Buy milk"}'
{"id":1,"title":"Buy milk","done":false}
```

`Create[Note]` is the body for a new note: the model's fields and checks, without the `id`. The title is checked once, on the model. Each change is on disk before the answer. It is experimental, [and small on purpose](https://thevahidal.github.io/another/guides/native/).

## With Postgres

```python
# main.py
from dataclasses import dataclass

from another import Another
from another.databases.postgres import Postgres
from another.db import Model
from another.errors import NotFound

app = Another(database=Postgres("postgresql://user:password@localhost:5432/blog"))

class Author(Model):
    id: int
    name: str

class Post(Model):
    id: int
    author_id: int
    title: str

@dataclass
class AuthorPage:
    author: Author
    posts: list[Post]

@app.get("/authors/{id}")
def get_author(id: int) -> AuthorPage:
    author = Author.get(id)
    posts = Post.filter(Post.author_id == author.id).all()
    return AuthorPage(author, posts)

@app.delete("/posts/{id}")
def delete_post(id: int) -> None:
    deleted = Post.filter(Post.id == id).delete()
    if not deleted:
        raise NotFound("No such post")
```

The database is a setting of the app, in the code where you can see it:

```python
from another.databases.postgres import Postgres

app = Another(database=Postgres("postgresql://user:password@localhost:5432/blog", pool=4))
```

`pool` is the connections each worker keeps (default 2). There is no environment variable: an app with queries and no `database=` refuses to start and says what to add. If you keep the password out of the file, read it yourself, with `os.environ[...]`, so it is visible there too.

A model is a class for a table, and each call on it compiles to SQL. For joins and anything else a model can't say, write the SQL yourself with `one`, `maybe`, `many` and `execute` from `another.db`; they take [t-strings](https://docs.python.org/3.14/library/string.templatelib.html), so `{id}` is always a parameter and never text in the SQL. At startup each query is prepared and its columns are checked against the dataclass. A missing author is a 404, and a handler that writes is one transaction. See [Models](https://thevahidal.github.io/another/guides/models/) and the [Postgres connector](https://thevahidal.github.io/another/connectors/postgres/).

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
