# another

**We had Django.<br>
We had Flask.<br>
We had FastAPI.<br>
And now, another.**

Nobody asked. Here it is anyway.

"Another" Python backend framework. It reads your handlers once, compiles them to machine code and answers requests from a Rust server. If a handler can't be compiled, the server doesn't start and tells you the file and line.

**[Documentation](https://thevahidal.github.io/another/)** · [Tutorial](https://thevahidal.github.io/another/tutorial/menu/) · [What compiles](https://thevahidal.github.io/another/reference/python/) · [Roadmap](https://thevahidal.github.io/another/project/roadmap/)

## Install

```bash
pip install "another[native]"
```

You need Python 3.10 or later, on Linux or macOS.

## Example

```python
# main.py
from another import Another, HTTPException, Response

app = Another()

@app.get("/rooms/{id}")
def get_room(req, id: int, guest: str | None = None):
    if id == 13:
        raise HTTPException(404, "There is no room 13")
    return Response({"room": id, "guest": guest})
```

```bash
python -m another run main:app
```

```console
$ curl "localhost:8000/rooms/7?guest=Mads"
{"room": 7, "guest": "Mads"}
$ curl localhost:8000/rooms/seven
{"error": "path.id: expected int"}
```

The [tutorial](https://thevahidal.github.io/another/tutorial/menu/) builds a small café API and needs nothing but this install. To use a database, add the [Postgres connector](https://thevahidal.github.io/another/connectors/postgres/).

## Before you use it

This is an early version, and the way handlers are written will change in 0.5. Only a small subset of Python compiles, and there are no transactions, authentication or TLS yet. See the [limits](https://thevahidal.github.io/another/reference/limits/).

## Other servers

If your handlers need ordinary Python, run the app on an ASGI server instead. Nothing is compiled there, and `db` is not available.

```bash
pip install another uvicorn
uvicorn main:app
```

[Granian](https://thevahidal.github.io/another/guides/asgi/) works too.

## Contributing

`uv run pytest` runs the Python tests. [Contributing](https://thevahidal.github.io/another/project/contributing/) covers the engine, the docs and releases.
