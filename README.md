# another

**Write Python. Serve native.**

"Another" Python backend framework. It reads your handlers once, compiles them to machine code and answers requests from a Rust server. If a handler can't be compiled, the server doesn't start and tells you the file and line.

**[Documentation](https://thevahidal.github.io/another/)** · [Tutorial](https://thevahidal.github.io/another/tutorial/menu/) · [What compiles](https://thevahidal.github.io/another/reference/python/) · [Roadmap](https://thevahidal.github.io/another/project/roadmap/)

## Install

```bash
pip install another
```

You need Python 3.14 or later, on Linux or macOS.

## Example

```python
# main.py
from dataclasses import dataclass

from another import Another, abort

app = Another()

@dataclass
class Room:
    id: int
    guest: str | None

@app.get("/rooms/{id}")
def get_room(id: int, guest: str | None = None) -> Room:
    if id == 13:
        abort(404, "There is no room 13")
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

The [tutorial](https://thevahidal.github.io/another/tutorial/menu/) builds a small café API and needs nothing but this install. To use a database, add the [Postgres connector](https://thevahidal.github.io/another/connectors/postgres/).

## Before you use it

This is an early version, and the way handlers write to the database will still change in 0.5. Only a small subset of Python compiles, and there are no transactions, authentication or TLS yet. See the [limits](https://thevahidal.github.io/another/reference/limits/).

## Other servers

The app is also an ASGI app, for example if you need TLS or already deploy that way. The engine still runs your handlers, in the same process.

```bash
pip install another uvicorn
uvicorn main:app
```

[Granian](https://thevahidal.github.io/another/guides/asgi/) works too.

## Contributing

`uv run pytest` builds the engine and runs the tests. [Contributing](https://thevahidal.github.io/another/project/contributing/) covers the setup, the docs and releases.
