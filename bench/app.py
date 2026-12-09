from dataclasses import dataclass

from another import Another


app = Another()


@dataclass
class Hello:
    message: str


@dataclass
class Name:
    name: str


@app.get("/hello")
def hello() -> Hello:
    return Hello("hello world")


@app.get("/users/{id}")
def get_user(id: int) -> Name:
    return Name("Ada")
