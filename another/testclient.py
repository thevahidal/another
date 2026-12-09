import json
from urllib.parse import urlencode

from .engine import InProcessEngine


class TestResponse:
    __test__ = False

    def __init__(self, status_code: int, body: bytes, headers: dict) -> None:
        self.status_code = status_code
        self.body = body
        self.headers = headers

    def json(self):
        return json.loads(self.body)


class TestClient:
    __test__ = False

    def __init__(self, app, database: str | None = None) -> None:
        """With `database`, everything until `close()` is one transaction that is rolled back."""
        self.engine = InProcessEngine(app, database, testing=True)

    def __enter__(self):
        return self

    def __exit__(self, *exception) -> None:
        self.close()

    def close(self) -> None:
        self.engine.close()

    def request(self, method: str, path: str, query: dict = None, json_body=None, headers: dict = None) -> TestResponse:
        headers = {name.lower(): str(value) for name, value in (headers or {}).items()}
        body = b""
        if json_body is not None:
            body = json.dumps(json_body).encode()
            headers.setdefault("content-type", "application/json")

        raw_headers = [(name.encode(), value.encode()) for name, value in headers.items()]
        future = self.engine.send(method, path, urlencode(query or {}).encode(), raw_headers, body)
        # Longer than the engine's own 10 seconds, so a test never waits forever.
        status, response_headers, content = future.result(timeout=30)
        return TestResponse(status, content, {name.decode(): value.decode() for name, value in response_headers})

    def get(self, path, query=None, headers=None):
        return self.request("GET", path, query=query, headers=headers)

    def post(self, path, query=None, json_body=None, headers=None):
        return self.request("POST", path, query=query, json_body=json_body, headers=headers)

    def put(self, path, query=None, json_body=None, headers=None):
        return self.request("PUT", path, query=query, json_body=json_body, headers=headers)

    def patch(self, path, query=None, json_body=None, headers=None):
        return self.request("PATCH", path, query=query, json_body=json_body, headers=headers)

    def delete(self, path, query=None, headers=None):
        return self.request("DELETE", path, query=query, headers=headers)

    def options(self, path, query=None, headers=None):
        return self.request("OPTIONS", path, query=query, headers=headers)

    def head(self, path, query=None, headers=None):
        return self.request("HEAD", path, query=query, headers=headers)
