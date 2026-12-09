import weakref
from concurrent.futures import Future
from urllib.parse import quote

import another_engine

from .compiler import compile_app

MAX_BODY = 1024 * 1024  # Same as MAX_BODY in engine/src/http.rs.
# These describe the client's connection. The engine gets a complete request instead.
CONNECTION_HEADERS = {b"connection", b"content-length", b"expect", b"host", b"transfer-encoding"}


class InProcessEngine:
    def __init__(self, app, database: str | None = None) -> None:
        """`database` is a url that replaces the app's, with everything one transaction that is rolled back."""
        arguments = app.database.engine_arguments() if app.database else {}
        if database is not None:
            arguments = {"database": database, "rollback": True}
        self.engine = another_engine.Engine(compile_app(app), **arguments)
        # Also closes it when it is garbage collected and before Python exits.
        self.close = weakref.finalize(self, self.engine.close)

    def send(self, method: str, path: str, query: bytes, headers, body: bytes) -> Future:
        """The result is the status, the headers and the body."""
        request = encode_request(method, path, query, headers, body)
        future = Future()
        # A cancelled future would refuse the result.
        future.set_running_or_notify_cancel()
        self.engine.submit(request, lambda response: finish(future, response))
        return future


def finish(future: Future, response: bytes) -> None:
    if response:
        future.set_result(decode_response(response))
    else:
        future.set_exception(ConnectionError("the engine closed without answering"))


def encode_request(method: str, path: str, query: bytes, headers, body: bytes) -> bytes:
    target = quote(path, safe="/:@!$&'()*+,;=").encode() + (b"?" + query if query else b"")
    lines = [
        b"%s %s HTTP/1.1" % (method.encode(), target),
        b"host: another",
        b"connection: close",
        b"content-length: %d" % len(body),
        *[b"%s: %s" % (name, value) for name, value in headers if name.lower() not in CONNECTION_HEADERS],
    ]
    if any(b"\r" in line or b"\n" in line for line in lines):
        raise ValueError("a request cannot have a line break in its method, query or headers")
    return b"\r\n".join(lines) + b"\r\n\r\n" + body


def decode_response(response: bytes) -> tuple:
    head, _, body = response.partition(b"\r\n\r\n")
    status_line, *lines = head.split(b"\r\n")
    return int(status_line.split(b" ")[1]), [tuple(line.split(b": ", 1)) for line in lines], body
