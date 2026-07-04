import asyncio
import json
from urllib.parse import urlencode


class TestResponse():
    def __init__(self, status_code: int, body: bytes, headers: dict) -> None:
        self.status_code = status_code
        self.body = body
        self.headers = headers

    def json(self):
        return json.loads(self.body.decode())


class TestClient():
    __test__ = False

    def __init__(self, app) -> None:
        self.app = app

    def request(self, method: str, path: str, query: dict = None, json_body: dict = None, headers: dict = None) -> TestResponse:
        query_string = urlencode(query or {}).encode()

        raw_headers = [
            [key.lower().encode(), str(value).encode()]
            for key, value in (headers or {}).items()
        ]

        body = b''
        if json_body is not None:
            body = json.dumps(json_body).encode()
            if not any(key == b'content-type' for key, _ in raw_headers):
                raw_headers.append([b'content-type', b'application/json'])

        scope = {
            'type': 'http',
            'method': method,
            'path': path,
            'query_string': query_string,
            'headers': raw_headers,
        }

        received = {'body': body, 'sent': False}

        async def receive():
            if received['sent']:
                return {'type': 'http.request', 'body': b'', 'more_body': False}
            received['sent'] = True
            return {'type': 'http.request', 'body': body, 'more_body': False}

        messages = []

        async def send(message):
            messages.append(message)

        asyncio.run(self.app(scope, receive, send))

        start = next(m for m in messages if m['type'] == 'http.response.start')
        body_message = next(m for m in messages if m['type'] == 'http.response.body')

        headers = {
            key.decode(): value.decode()
            for key, value in start['headers']
        }

        return TestResponse(status_code=start['status'], body=body_message['body'], headers=headers)

    def get(self, path, query=None, headers=None):
        return self.request('GET', path, query=query, headers=headers)

    def post(self, path, query=None, json_body=None, headers=None):
        return self.request('POST', path, query=query, json_body=json_body, headers=headers)

    def put(self, path, query=None, json_body=None, headers=None):
        return self.request('PUT', path, query=query, json_body=json_body, headers=headers)

    def patch(self, path, query=None, json_body=None, headers=None):
        return self.request('PATCH', path, query=query, json_body=json_body, headers=headers)

    def delete(self, path, query=None, headers=None):
        return self.request('DELETE', path, query=query, headers=headers)

    def options(self, path, query=None, headers=None):
        return self.request('OPTIONS', path, query=query, headers=headers)

    def head(self, path, query=None, headers=None):
        return self.request('HEAD', path, query=query, headers=headers)
