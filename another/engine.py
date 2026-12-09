import json
import weakref
from concurrent.futures import Future
from urllib.parse import quote

import another_engine

from .compiler import compile_app
from .databases.native import MEMORY, Native

MAX_BODY = 1024 * 1024  # Same as MAX_BODY in engine/src/http.rs.
# These describe the client's connection. The engine gets a complete request instead.
CONNECTION_HEADERS = {b"connection", b"content-length", b"expect", b"host", b"transfer-encoding"}


def fetches(ir) -> list:
    """Every query in the compiled app."""
    if isinstance(ir, dict):
        found = [item for item in ir.get("fetch", []) if isinstance(item, dict)]
        return found + [item for value in ir.values() for item in fetches(value)]
    if isinstance(ir, list):
        return [item for value in ir for item in fetches(value)]
    return []


def engine_arguments(app, ir: str, testing: bool = False) -> dict:
    """What tells the engine which database to use. An app that only calls Models and names none gets a Native one."""
    database = app.database
    if database is None:
        queries = fetches(json.loads(ir))
        if not queries or any("plan" not in query for query in queries):
            return {}
        database = Native()
    if testing and isinstance(database, Native):
        database = Native(MEMORY)
    return database.engine_arguments()


class InProcessEngine:
    def __init__(self, app, database: str | None = None, testing: bool = False) -> None:
        """`database` is a url that replaces the app's, with everything one transaction that is rolled back."""
        ir = compile_app(app)
        if database is not None:
            arguments = {"database": database, "rollback": True}
        else:
            arguments = engine_arguments(app, ir, testing)
        self.engine = another_engine.Engine(ir, **arguments)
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
