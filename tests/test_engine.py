import json
import random
import re
import signal
import socket
import subprocess
import sys
import time
from email.utils import parsedate_to_datetime
from urllib.parse import unquote

import pytest

another_engine = pytest.importorskip("another_engine")

JSON = [["content-type", "application/json"]]
BIG_BODY = json.dumps("x" * 100_000)


def respond(*body, status=200, headers=JSON):
    return {"return": {"status": status, "headers": headers, "body": body}}


def when(left, op, right, *then):
    return {"if": {"left": left, "op": op, "right": right, "then": then}}


def lit(text):
    return {"lit": text}


def param(name):
    return {"param": name}


def handler(method, path, *code, inputs=(), queries=()):
    return {"method": method, "path": path, "inputs": inputs, "queries": queries, "code": code}


def route(method, path, body, **options):
    return handler(method, path, respond(lit(body), **options))


IR = {
    "version": 4,
    "routes": [
        route("GET", "/hello", '{"a": 1}'),
        route("HEAD", "/hello", '{"a": 1}'),
        route("POST", "/hello", '{"made": true}', status=201, headers=JSON + [["x-extra", "yes"]]),
        route("GET", "/users/{id}", '{"user": 1}'),
        route("GET", "/users/me", '{"never": "reached"}'),
        route("GET", "/caf\u00e9 bar", '{"decoded": 1}'),
        route("DELETE", "/hello", "{}", status=204),
        route("GET", "/big", BIG_BODY),
        route("GET", "/cached", '{"a": 1}', status=304),
        route("GET", "/headers", "{}", headers=JSON + [["X-Version", "1"], ["Content-Type", "text/plain"]]),
        handler("GET", "/echo/{text}", respond(param("text"))),
        handler("HEAD", "/echo/{text}", respond(param("text"))),
        handler("DELETE", "/echo/{text}", respond(param("text"), status=204)),
        handler("GET", "/repeat/{text}", respond(lit("["), *[param("text"), lit(", ")] * 50, lit("0]"))),
        handler(
            "GET", "/pairs/{a}/{b}",
            when(param("a"), "==", param("b"), respond(lit('"same"'))),
            when(param("a"), "!=", lit("caf\u00e9"), respond(lit('{"error": "No"}'), status=404)),
            respond(lit('{"b": '), param("b"), lit("}"), status=201),
        ),
        handler(
            "GET", "/nested/{a}/{b}",
            when(
                param("a"), "==", lit("1"),
                when(param("b"), "!=", lit("1"), when(param("b"), "==", lit("2"), respond(lit('"inner"')))),
                when(lit(""), "==", lit("x"), respond(lit('"never"'))),
            ),
            when(param("b"), "==", lit("3"), respond(lit('"after"'))),
            respond(lit('"end"')),
        ),
    ],
}

GET_HELLO = b"GET /hello HTTP/1.1\r\nHost: a\r\n\r\n"


def free_port():
    with socket.create_server(("127.0.0.1", 0)) as server:
        return server.getsockname()[1]


def start_engine(workers=2, ir=IR, env=None):
    port = free_port()
    code = (
        "import sys, another_engine\n"
        "another_engine.serve(sys.stdin.read(), '127.0.0.1', int(sys.argv[1]), workers=int(sys.argv[2]))\n"
        "print('stopped')\n"
    )
    process = subprocess.Popen(
        [sys.executable, "-c", code, str(port), str(workers)],
        stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, env=env,
    )
    process.stdin.write(json.dumps(ir))
    process.stdin.close()
    process.stdin = None

    for _ in range(200):
        try:
            socket.create_connection(("127.0.0.1", port)).close()
            return process, port
        except ConnectionRefusedError:
            time.sleep(0.05)
    process.kill()
    pytest.fail(f"engine did not start: {process.communicate()[1]}")


@pytest.fixture(scope="module")
def port():
    process, port = start_engine()
    yield port
    process.kill()
    process.communicate()


class Client:
    def __init__(self, port):
        self.socket = socket.create_connection(("127.0.0.1", port), timeout=5)
        self.file = self.socket.makefile("rb")

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.file.close()
        self.socket.close()

    def send(self, data):
        self.socket.sendall(data)

    def receive(self, head_only=False):
        status = int(self.file.readline().split()[1])
        headers = {}
        while (line := self.file.readline()) != b"\r\n":
            name, value = line.decode().rstrip("\r\n").split(": ", 1)
            headers[name] = value
        length = 0 if head_only else int(headers.get("content-length", 0))
        return status, headers, self.file.read(length).decode()

    def request(self, data):
        self.send(data)
        return self.receive()

    def is_closed(self):
        return self.file.read(1) == b""


@pytest.fixture
def client(port):
    with Client(port) as client:
        yield client


def test_constant_response(client):
    status, headers, body = client.request(GET_HELLO)

    assert (status, body) == (200, '{"a": 1}')
    assert list(headers) == ["content-type", "content-length", "date"]
    assert re.fullmatch(r"\w{3}, \d\d \w{3} \d{4} \d\d:\d\d:\d\d GMT", headers["date"])
    assert abs(parsedate_to_datetime(headers["date"]).timestamp() - time.time()) < 2


@pytest.mark.parametrize("method, target, status, body", [
    ("GET", "/hello?a=/b", 200, '{"a": 1}'),
    ("GET", "/%68ello", 200, '{"a": 1}'),
    ("GET", "/caf%C3%A9%20bar", 200, '{"decoded": 1}'),
    ("GET", "http://host/hello", 200, '{"a": 1}'),
    ("GET", "/users/me", 200, '{"user": 1}'),
    ("GET", "/users/a%2Fb", 404, '{"error": "Not Found"}'),
    ("GET", "/users/", 404, '{"error": "Not Found"}'),
    ("GET", "/hello/", 404, '{"error": "Not Found"}'),
    ("PUT", "/hello", 405, '{"error": "Method Not Allowed"}'),
    ("BREW", "/users/1", 405, '{"error": "Method Not Allowed"}'),
])
def test_routing(client, method, target, status, body):
    response = client.request(f"{method} {target} HTTP/1.1\r\nHost: a\r\n\r\n".encode())

    assert (response[0], response[2]) == (status, body)


@pytest.mark.parametrize("path, status, body", [
    ("/pairs/x/x", 200, '"same"'),
    ("/pairs/%78/x", 200, '"same"'),
    ("/pairs/%FF/%FE", 200, '"same"'),
    ("/pairs/x/y", 404, '{"error": "No"}'),
    ("/nested/1/2", 200, '"inner"'),
    ("/nested/1/3", 200, '"after"'),
    ("/nested/1/1", 200, '"end"'),
    ("/nested/2/2", 200, '"end"'),
    ("/nested/2/3", 200, '"after"'),
    ("/pairs/caf%C3%A9/%22", 201, '{"b": "\\""}'),
])
def test_compiled_branches(client, path, status, body):
    response = client.request(f"GET {path} HTTP/1.1\r\nHost: a\r\n\r\n".encode())

    assert (response[0], response[2]) == (status, body)


def test_params_are_written_like_json_dumps(client):
    generator = random.Random(0)
    pieces = [f"%{byte:02X}" for byte in range(256) if byte != ord("/")]
    pieces += [f"%{byte:02x}" for byte in "\u00e9\u20ac\U0001f600\ufffd".encode()]
    pieces += ["a", "~", '"', "\\", "+", "%", "%zz", "%E2%82%AC", "%F0%9F%98%80", "%ED%A0%80", "%F0%9F"]

    for _ in range(5000):
        raw = "".join(generator.choices(pieces, k=generator.randint(1, 12)))
        if "/" in unquote(raw):
            continue
        status, _, body = client.request(f"GET /echo/{raw} HTTP/1.1\r\nHost: a\r\n\r\n".encode())
        assert (status, body) == (200, json.dumps(unquote(raw))), raw


def test_written_body_is_left_out_of_head_and_no_content(client):
    client.send(b"HEAD /echo/abc HTTP/1.1\r\nHost: a\r\n\r\n")
    status, headers, _ = client.receive(head_only=True)
    assert (status, headers["content-length"]) == (200, "5")

    status, headers, _ = client.request(b"DELETE /echo/abc HTTP/1.1\r\nHost: a\r\n\r\n")
    assert status == 204
    assert "content-length" not in headers

    assert client.request(GET_HELLO)[2] == '{"a": 1}'


def test_large_written_bodies(client):
    raw = "%01" * 5000
    client.send(f"GET /repeat/{raw} HTTP/1.1\r\nHost: a\r\n\r\n".encode() * 3)

    for _ in range(3):
        assert json.loads(client.receive()[2]) == ["\x01" * 5000] * 50 + [0]


def test_headers_are_sent_as_given(client):
    client.send(b"GET /headers HTTP/1.0\r\n\r\n")

    assert client.file.read().split(b"\r\n")[1:4] == [
        b"content-type: application/json", b"X-Version: 1", b"Content-Type: text/plain",
    ]


def test_pipelining_keeps_order(client):
    post = b"POST /hello HTTP/1.1\r\nHost: a\r\nContent-Length: 5\r\n\r\n12345"
    client.send((GET_HELLO + post) * 500)

    for _ in range(500):
        assert client.receive()[2] == '{"a": 1}'
        status, headers, body = client.receive()
        assert (status, headers["x-extra"], body) == (201, "yes", '{"made": true}')


def test_partial_reads(client):
    for byte in GET_HELLO:
        client.send(bytes([byte]))
        time.sleep(0.001)

    assert client.receive()[0] == 200


def test_head_and_no_content_have_no_body(client):
    client.send(GET_HELLO.replace(b"GET", b"HEAD"))
    status, headers, _ = client.receive(head_only=True)
    assert (status, headers["content-length"]) == (200, "8")

    status, headers, _ = client.request(GET_HELLO.replace(b"GET", b"DELETE"))
    assert status == 204
    assert "content-length" not in headers

    assert client.request(GET_HELLO.replace(b"/hello", b"/cached"))[0] == 304

    assert client.request(GET_HELLO)[2] == '{"a": 1}'


def test_large_body_is_consumed(client):
    body = b"GET /big HTTP/1.1\r\n\r\n" * 10_000
    head = b"POST /hello HTTP/1.1\r\nHost: a\r\nContent-Length: %d\r\n\r\n" % len(body)
    client.send(head + body + GET_HELLO)

    assert client.receive()[0] == 201
    assert client.receive()[2] == '{"a": 1}'


def test_expect_continue(client):
    client.send(b"POST /hello HTTP/1.1\r\nHost: a\r\nContent-Length: 2\r\nExpect: 100-continue\r\n\r\n")
    assert client.receive()[0] == 100

    client.send(b"{}" + GET_HELLO)
    assert client.receive()[0] == 201
    assert client.receive()[0] == 200


def test_large_responses(client):
    client.send(GET_HELLO.replace(b"/hello", b"/big") * 20)

    for _ in range(20):
        assert client.receive()[2] == BIG_BODY


def test_connection_close(client):
    status, headers, _ = client.request(b"GET /hello HTTP/1.1\r\nHost: a\r\nConnection: close\r\n\r\n" + GET_HELLO)

    assert (status, headers["connection"]) == (200, "close")
    assert client.is_closed()


def test_http10(client):
    keep_alive = b"GET /hello HTTP/1.0\r\nConnection: keep-alive\r\n\r\n"
    assert client.request(keep_alive)[1]["connection"] == "keep-alive"
    assert client.request(b"GET /hello HTTP/1.0\r\n\r\n")[1]["connection"] == "close"
    assert client.is_closed()


@pytest.mark.parametrize("headers, status", [
    (b"Transfer-Encoding: chunked\r\n", 501),
    (b"Transfer-Encoding: chunked\r\nContent-Length: 5\r\n", 501),
    (b"Content-Length: 5\r\nContent-Length: 6\r\n", 400),
    (b"Content-Length: 1048577\r\n", 413),
    (b"X: " + b"a" * 20_000 + b"\r\n", 431),
])
def test_rejected_requests_close_the_connection(client, headers, status):
    client.send(b"POST /hello HTTP/1.1\r\nHost: a\r\n" + headers + b"\r\n" + b"0\r\n\r\n" + GET_HELLO)

    response = client.receive()
    assert response[0] == status
    assert response[1]["connection"] == "close"
    assert client.is_closed()


@pytest.mark.parametrize("stop", [signal.SIGINT, signal.SIGTERM])
def test_signal_stops_cleanly(stop):
    process, port = start_engine()
    with Client(port) as idle:
        idle.request(GET_HELLO)
        process.send_signal(stop)
        assert process.communicate(timeout=3) == ("stopped\n", "")
        assert process.returncode == 0
        assert idle.is_closed()


def test_shutdown_finishes_a_started_request():
    process, port = start_engine()
    with Client(port) as client:
        client.send(GET_HELLO[:10])
        time.sleep(0.2)
        process.send_signal(signal.SIGTERM)
        time.sleep(0.2)
        assert client.request(GET_HELLO[10:])[0] == 200
        assert process.communicate(timeout=3)[0] == "stopped\n"


@pytest.mark.parametrize("ir, message", [
    ("{", "invalid IR"),
    (json.dumps({"version": 0, "routes": []}), "version"),
    (json.dumps({"version": 4, "routes": [handler("GET", "/{a}", respond(param("b")))]}), "unknown param"),
    (json.dumps({"version": 4, "routes": [handler("GET", "/", respond({"input": 0}))]}), "unknown input"),
    (json.dumps({"version": 4, "routes": [handler("GET", "/")]}), "must end in a return"),
    (json.dumps({"version": 4, "routes": [route("GET", "/", "\ud800")]}), "invalid IR"),
])
def test_invalid_ir(ir, message):
    with pytest.raises(ValueError, match=message):
        another_engine.serve(ir, "127.0.0.1", 0)


def test_port_in_use():
    with socket.create_server(("127.0.0.1", 0)) as taken:
        with pytest.raises(OSError):
            another_engine.serve(json.dumps(IR), "127.0.0.1", taken.getsockname()[1])


@pytest.mark.parametrize("code", [
    """
try:
    another_engine.serve(ir, "127.0.0.1", taken.getsockname()[1])
except OSError:
    pass
""",
    """
threading.Timer(0.3, os.kill, (os.getpid(), signal.SIGTERM)).start()
another_engine.serve(ir, "127.0.0.1", port)
""",
    """
for stop in (signal.SIGTERM, signal.SIGINT, signal.SIGTERM):
    threading.Timer(0.3, os.kill, (os.getpid(), stop)).start()
    another_engine.serve(ir, "127.0.0.1", port)
""",
], ids=["failed bind", "clean stop", "served again"])
def test_signal_handlers_are_restored(code):
    setup = f"""
import os, signal, socket, threading, time, another_engine
ir = '{{"version": 4, "routes": []}}'
port = {free_port()}
taken = socket.create_server(("127.0.0.1", 0))
before = signal.getsignal(signal.SIGINT), signal.getsignal(signal.SIGTERM)
"""
    check = """
assert before == (signal.getsignal(signal.SIGINT), signal.getsignal(signal.SIGTERM))
assert signal.set_wakeup_fd(-1) == -1
print("returned", flush=True)
os.kill(os.getpid(), signal.SIGTERM)
time.sleep(1)
print("SIGTERM was ignored")
"""
    process = subprocess.run([sys.executable, "-c", setup + code + check], capture_output=True, text=True, timeout=20)

    assert (process.stdout, process.stderr) == ("returned\n", "")
    assert process.returncode == -signal.SIGTERM
