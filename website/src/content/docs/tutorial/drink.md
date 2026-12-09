---
title: 2. Look up a drink
description: Read typed values from the path and the query, and answer with an error.
---

Add a route with the name of the drink in its path. It returns a name and a price, so describe them with a dataclass:

```python title="cafe.py"
from dataclasses import dataclass

from another import Another
from another.errors import NotFound

app = Another()

@dataclass
class Drink:
    name: str
    price: int

@app.get("/menu")
def menu() -> list[str]:
    return ["espresso", "latte", "tea"]

@app.get("/menu/{name}")
def get_drink(name: str, large: bool = False) -> Drink:
    if name == "espresso":
        return Drink(name, 3)
    elif name == "latte":
        if large:
            return Drink(name, 5)
        return Drink(name, 4)
    elif name == "tea":
        return Drink(name, 2)
    raise NotFound("We don't serve that")
```

Stop the server with Ctrl+C, start it again and try it:

```console
$ curl localhost:8000/menu/latte
{"name":"latte","price":4}
$ curl "localhost:8000/menu/latte?large=true"
{"name":"latte","price":5}
$ curl localhost:8000/menu/cola
{"error":"We don't serve that"}
$ curl "localhost:8000/menu/latte?large=very"
{"error":"query.large: expected bool"}
```

- `name` is in the path, so it is read from there. `large` is not, so it is read from the query string. Its default makes it optional.
- The type hints are checked before the handler runs. You never see a `large` that isn't a `bool`.
- The fields of `Drink` become the fields of the JSON object, in the same order.
- `raise NotFound(...)` stops the handler and answers with a 404 and that message.
- Every path through a handler must end in `return` or `raise`. Without the last line, the server would refuse to start.

Next: [take an order](/another/tutorial/order/).
