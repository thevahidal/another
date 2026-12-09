from __future__ import annotations

from dataclasses import dataclass

from another import Another
from another.testclient import TestClient


@dataclass
class Greeting:
    text: str


def test_string_hints():
    app = Another()

    @app.post("/greet")
    def greet(greeting: Greeting, name: str = "you") -> Greeting | None:
        return greeting if name == "you" else None

    response = TestClient(app).post("/greet", json_body={"text": "hi"})
    assert response.json() == {"text": "hi"}
