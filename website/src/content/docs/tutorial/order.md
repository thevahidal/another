---
title: 3. Take an order
description: Read a JSON body into a dataclass, and see what the compiler refuses.
---

An order has several values, so it comes as JSON. Describe it with a dataclass and add a handler that takes one. This is the whole `cafe.py`, with the new parts marked:

```python title="cafe.py" {12-16,34-38}
from dataclasses import dataclass

from another import Another
from another.errors import NotFound, Unprocessable

app = Another()

@dataclass
class Drink:
    name: str
    price: int

@dataclass
class Order:
    drink: str
    cups: int = 1
    note: str | None = None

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

@app.post("/orders", status=201)
def create_order(order: Order) -> Order:
    if order.cups < 1:
        raise Unprocessable("Order at least one cup")
    return order
```

Restart the server and order something:

```console
$ curl localhost:8000/orders -H "content-type: application/json" -d '{"drink": "tea", "note": "No sugar"}'
{"drink":"tea","cups":1,"note":"No sugar"}
$ curl localhost:8000/orders -H "content-type: application/json" -d '{"drink": "tea", "cups": -2}'
{"error":"Order at least one cup"}
$ curl localhost:8000/orders -H "content-type: application/json" -d '{"cups": 2}'
{"error":"body.drink: required"}
$ curl localhost:8000/orders -H "content-type: application/json" -d '{"drink": "tea", "cups": "two"}'
{"error":"body.cups: expected int"}
```

An argument whose type is a dataclass is the JSON body. A field with a default is optional, and `status=201` on the route says that something was created. Nothing is saved, though: handlers can't keep data between requests.

## Ask for too much

It would be nice to say how many cups were ordered. Change the message to `f"{order.cups} cups is not enough"` and restart:

```text
Cannot compile cafe:app
/app/cafe.py:37: `f'{order.cups} cups is not enough'` is valid Python, but f-strings are not supported yet
```

Handlers are compiled and [only some of Python](/another/reference/python/) is supported. The server tells you at startup instead of failing on a request. Change it back to the plain message.

## Where to go from here

- [Typed inputs](/another/guides/inputs/) has all the rules for paths, queries and bodies.
- [Errors](/another/guides/errors/) lists the answers the engine gives by itself.
- [Postgres](/another/connectors/postgres/) connects your app to a database, and the [blog tutorial](/another/connectors/blog/setup/) builds a whole API on it.
