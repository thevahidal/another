import json
from urllib.parse import parse_qsl

from .exceptions import HTTPException
from .status import Status


class Request():
    method: str
    query: dict
    body: dict
    params: dict
    path: str
    headers: dict

    def __init__(self, scope, message, strict_json: bool = False) -> None:
        self.method = scope['method']
        self.path = scope['path']
        self.params = {}
        self.headers = Request.parse_headers(scope.get('headers', []))
        self.query = Request.parse_query(scope['query_string'].decode())
        self.body = Request.parse_body(message.get('body', b''), self.headers, strict_json)

    @staticmethod
    def parse_headers(raw_headers) -> dict:
        return {
            key.decode().lower(): value.decode()
            for key, value in raw_headers
        }

    @staticmethod
    def parse_query(raw_query: str) -> dict:
        if raw_query == '':
            return {}

        return dict(parse_qsl(raw_query, keep_blank_values=True))

    @staticmethod
    def parse_body(raw_body: bytes, headers: dict, strict: bool = False) -> dict:
        if not raw_body:
            return {}

        content_type = headers.get('content-type', '')
        if 'application/json' not in content_type:
            return {}

        try:
            return json.loads(raw_body.decode(), parse_constant=reject_constant if strict else None)
        except (ValueError, RecursionError):
            raise HTTPException(Status.HTTP_400_BAD_REQUEST, "Invalid JSON body")


def reject_constant(name: str):
    raise ValueError(f"{name} is not valid JSON")
