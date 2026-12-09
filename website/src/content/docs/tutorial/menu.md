---
title: 1. Serve the menu
description: Create a café API and return its menu.
---

In this tutorial you build a small café API that shows a menu and takes orders. You only need another [installed](/another/getting-started/). It doesn't store anything, so there is nothing to set up.

Create `cafe.py`:

```python title="cafe.py"
from another import Another, Response

app = Another()

@app.get("/menu")
def menu(req):
    return Response({"drinks": ["espresso", "latte", "tea"]})
```

Start it in the same directory:

```bash
python -m another run cafe:app
```

It prints nothing when it starts. Ask for the menu from another terminal:

```console
$ curl localhost:8000/menu
{"drinks": ["espresso", "latte", "tea"]}
$ curl localhost:8000/cake
{"error": "Not Found"}
$ curl -X POST localhost:8000/menu
{"error": "Method Not Allowed"}
```

- `@app.get("/menu")` connects the function to a method and a path. The function is called a handler.
- A handler takes the request as its first argument, even when it doesn't use it.
- `Response` turns its data into JSON. You get `404` and `405` without writing them.

Next: [look up one drink](/another/tutorial/drink/).
