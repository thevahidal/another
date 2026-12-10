---
title: The built-in database
description: Store models in one file inside the engine, with nothing to install. Experimental.
---

:::caution
Experimental. It is small on purpose, and [Postgres](/another/connectors/postgres/) is the choice for production until it has run on real work. What it cannot do yet is listed at the end.
:::

An app that only calls [Models](/another/guides/models/) and names no database uses this one. The data goes to `another.data` in the directory where you start the server, and the server prints the path when it starts:

```python title="main.py"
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
$ python -m another run main:app
database: native, another.data
$ curl localhost:8000/notes -H "content-type: application/json" -d '{"title": "Buy milk"}'
{"id":1,"title":"Buy milk","done":false}
```

To choose the file, or to say it out loud, name it:

```python
from another.databases.native import Native

app = Another(database=Native("data/notes.data"))
```

`TestClient` always gives each test a fresh database in memory, whatever the app names, so tests never touch a file. `Native(":memory:")` does the same in a server.

## How it finds rows

A row is found by its key straight away. For any other column that your handlers compare with `==`, such as `Comment.post_id == id`, the database builds an index when it starts and keeps it up to date, so you write nothing and the lookup does not read the whole table. Comparisons with `<` or `>` and sorting still read every row of the table.

## How it keeps your data

- Each handler that writes is one transaction. The changes are appended to the file as one line, and the engine waits until the disk has it before it answers. Writes that arrive while the disk is busy share one flush, so many writers cost little more than one. If the disk refuses a flush, the log can no longer be trusted: further writes get a 500 until you restart, and the restart replays what is in the file. Another request can read a write for a moment before the disk has it. A handler that fails, or answers with an error, changes nothing.
- When the server starts it replays the file. A last line that was cut off, because the process was killed in the middle of a write, is dropped, also when it was cut in the middle of a character. A write that fails, such as on a full disk, is cut back out of the file, so the next one never follows half of it. Anything that was answered is there: a test kills a writer with `SIGKILL` and checks this.
- A damaged line in the middle of the file is not guessed at. The server refuses to start and says where.
- The file is locked, so a second process cannot open it and corrupt it. Run one server per file. Its workers are threads of that process, so `--workers` is fine.
- An `int` key that you do not give is the next number. A key that exists is a 409. A missing value for a column that cannot be null is a 422.

## What it cannot do yet

- **Drop or rename a column, or change its type.** If the models no longer match the file, the server refuses to start and says what differs. [`db apply`](/another/guides/migrations/) adds tables and columns.
- **Run SQL.** It runs calls on a Model, not `one(...)` or `many(...)`. The server says which query when it refuses.
- **Look anything up but the key fast.** `get` and `filter(Note.id == ...)` are a tree lookup. Any other filter reads the table. All of it lives in memory.
- **Compact the file.** It grows with every change.
- **Compare or sort by a `Decimal`** column, use one as the key, or change a key with `update`. The server refuses to start rather than sort them wrongly.
- **Let readers wait for nothing.** While a handler writes, other handlers wait for it.
