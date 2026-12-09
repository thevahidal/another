---
title: 3. Take an order
description: Read a JSON body into a dataclass, and see what the compiler refuses.
---

An order has several values, so it comes as JSON. Describe it with a dataclass and add a handler that takes one. This is the whole `cafe.py`, with the new parts marked:

```python title="cafe.py" {1,7-11,29-33}
from dataclasses import dataclass

from another import Another, HTTPException, Response

app = Another()

@dataclass
class Order:
    drink: str
    cups: int = 1
    note: str | None = None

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

@app.post("/orders")
def create_order(req, order: Order):
    if order.cups == 0:
        raise HTTPException(422, "Order at least one cup")
    return Response({"drink": order.drink, "cups": order.cups, "note": order.note}, status=201)
```

Restart the server and order something:

```console
$ curl localhost:8000/orders -H "content-type: application/json" -d '{"drink": "tea", "note": "No sugar"}'
{"drink": "tea", "cups": 1, "note": "No sugar"}
$ curl localhost:8000/orders -H "content-type: application/json" -d '{"drink": "tea", "cups": 0}'
{"error": "Order at least one cup"}
$ curl localhost:8000/orders -H "content-type: application/json" -d '{"cups": 2}'
{"error": "body.drink: required"}
$ curl localhost:8000/orders -H "content-type: application/json" -d '{"drink": "tea", "cups": "two"}'
{"error": "body.cups: expected int"}
```

An argument whose type is a dataclass is the JSON body. A field with a default is optional, and `status=201` says that something was created. Nothing is saved, though: handlers can't keep data between requests.

## Ask for too much

What about a negative number of cups? Change the first condition to `order.cups < 1` and restart:

```text
Cannot compile cafe:app
/app/cafe.py:31: condition must be a single `==` or `!=`, a bool input, or `is None` on a db.one result or input
```

`<` is ordinary Python, but handlers are compiled and [only some of Python](/another/reference/python/) is supported. The server tells you at startup instead of failing on a request. Comparisons like this are [planned for 0.5](/another/project/roadmap/). Change it back to `== 0`.

## Where to go from here

- [Typed inputs](/another/guides/inputs/) has all the rules for paths, queries and bodies.
- [Errors](/another/guides/errors/) lists the answers the engine gives by itself.
- [Postgres](/another/connectors/postgres/) connects your app to a database, and the [blog tutorial](/another/connectors/blog/setup/) builds a whole API on it.
