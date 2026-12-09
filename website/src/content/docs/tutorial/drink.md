---
title: 2. Look up a drink
description: Read typed values from the path and the query, and answer with an error.
---

Add a route with the name of the drink in its path. Change the import and add the handler below `menu`:

```python title="cafe.py"
from another import Another, HTTPException, Response

app = Another()

@app.get("/menu")
def menu(req):
    return Response({"drinks": ["espresso", "latte", "tea"]})

@app.get("/menu/{drink}")
def get_drink(req, drink: str, large: bool = False):
    if drink == "espresso":
        return Response({"drink": drink, "price": 3})
    elif drink == "latte":
        if large:
            return Response({"drink": drink, "price": 5})
        return Response({"drink": drink, "price": 4})
    elif drink == "tea":
        return Response({"drink": drink, "price": 2})
    raise HTTPException(404, "We don't serve that")
```

Stop the server with Ctrl+C, start it again and try it:

```console
$ curl localhost:8000/menu/latte
{"drink": "latte", "price": 4}
$ curl "localhost:8000/menu/latte?large=true"
{"drink": "latte", "price": 5}
$ curl localhost:8000/menu/cola
{"error": "We don't serve that"}
$ curl "localhost:8000/menu/latte?large=very"
{"error": "query.large: expected bool"}
```

- `drink` is in the path, so it is read from there. `large` is not, so it is read from the query string. Its default makes it optional.
- The type hints are checked before the handler runs. You never see a `large` that isn't a `bool`.
- `raise HTTPException` stops the handler and answers with that status and message.
- Every path through a handler must end in `return` or `raise`. Without the last line, the server would refuse to start.

Next: [take an order](/another/tutorial/order/).
