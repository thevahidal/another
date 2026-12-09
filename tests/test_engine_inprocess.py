import asyncio
import json
import subprocess
import sys
import threading
from concurrent.futures import Future

import pytest

another_engine = pytest.importorskip("another_engine")

from test_engine import IR, Client, dump, give, handler, start_engine, typed, value

APP = {**IR, "routes": [
    *IR["routes"],
    handler("POST", "/text", give(value(0)), inputs=[typed("body", "text", "str")]),
]}


@pytest.fixture(scope="module")
def engine():
    engine = another_engine.Engine(json.dumps(APP))
    yield engine
    engine.close()


def encode(method, target, body=b"", headers="Connection: close\r\n"):
    head = f"{method} {target} HTTP/1.1\r\nHost: a\r\nContent-Type: application/json\r\n{headers}Content-Length: {len(body)}\r\n\r\n"
    return head.encode() + body


def send(engine, request):
    future = Future()
    future.set_running_or_notify_cancel()
    engine.submit(request, future.set_result)
    return future


def ask(engine, *request, **options):
    head, _, body = send(engine, encode(*request, **options)).result(10).partition(b"\r\n\r\n")
    return int(head.split()[1]), body.decode()


def test_answers_like_the_server(engine):
    process, port = start_engine(ir=APP)
    requests = [
        encode("GET", "/hello"), encode("HEAD", "/hello"), encode("DELETE", "/hello"), encode("GET", "/nope"),
        encode("PUT", "/hello"), encode("GET", "/echo/%C3%A9"), encode("GET", "/big"),
        encode("POST", "/text", b'{"text": 1}'), b"nonsense\r\n\r\n",
    ]
    try:
        for request in requests:
            with Client(port) as client:
                client.send(request)
                over_network = client.file.read()
            in_process = send(engine, request).result(10)
            without_date = [
                [line for line in response.split(b"\r\n") if not line.startswith(b"date: ")]
                for response in (over_network, in_process)
            ]
            assert without_date[0] == without_date[1] != [b""]
    finally:
        process.kill()
        process.communicate()


def test_large_bodies(engine):
    text = "x" * 1_000_000
    assert ask(engine, "POST", "/text", json.dumps({"text": text}).encode()) == (200, dump(text))
    assert ask(engine, "POST", "/text", b"x" * 1_100_000)[0] == 413


def test_does_not_need_connection_close(engine):
    assert ask(engine, "GET", "/hello", headers="") == (200, '{"a":1}')


def test_incomplete_request_has_no_response(engine):
    assert send(engine, b"").result(1) == b""
    assert send(engine, encode("GET", "/hello")[:-1]).result(1) == b""
    assert send(engine, encode("POST", "/text", b'{"text": "a"}')[:-1]).result(1) == b""


def test_many_threads_and_tasks(engine):
    def check(name):
        for index in range(200):
            text = f"{name}-{index}"
            assert ask(engine, "GET", f"/echo/{text}") == (200, dump(text))

    async def check_async():
        async def one(index):
            response = await asyncio.wrap_future(send(engine, encode("GET", f"/echo/{index}")))
            assert response.endswith(f'\r\n\r\n"{index}"'.encode())
        await asyncio.gather(*map(one, range(500)))

    errors = []

    def run(check, *args):
        try:
            check(*args)
        except BaseException as error:
            errors.append(error)

    threads = [threading.Thread(target=run, args=(check, name)) for name in range(4)]
    threads.append(threading.Thread(target=run, args=(lambda: asyncio.run(check_async()),)))
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert errors == []


def test_close():
    engine = another_engine.Engine(json.dumps(APP))
    futures = [send(engine, encode("GET", "/hello")) for _ in range(100)]
    engine.close()
    assert all(future.done() and future.result().endswith(b'{"a":1}') for future in futures)
    engine.close()
    with pytest.raises(RuntimeError, match="closed"):
        engine.submit(encode("GET", "/hello"), print)


def test_close_from_the_engine_thread():
    engine = another_engine.Engine(json.dumps(APP))
    closed = Future()
    others = []

    def close(response):
        others.extend(send(engine, encode("GET", "/hello")) for _ in range(10))
        engine.close()
        closed.set_result(response)

    engine.submit(encode("GET", "/hello"), close)
    assert closed.result(5).endswith(b'{"a":1}')
    assert all(other.result(5).endswith(b'{"a":1}') for other in others)
    with pytest.raises(RuntimeError, match="closed"):
        engine.submit(encode("GET", "/hello"), print)


def test_error_in_done_does_not_stop_the_engine(engine, monkeypatch):
    seen = []
    monkeypatch.setattr(sys, "unraisablehook", lambda error: seen.append(error.exc_type))
    engine.submit(encode("GET", "/hello"), lambda response: 1 / 0)
    assert ask(engine, "GET", "/hello")[0] == 200
    assert seen == [ZeroDivisionError]


@pytest.mark.parametrize("ir, message", [
    ("{", "invalid IR"),
    (json.dumps({**IR, "routes": [handler("GET", "/", give(value(0)))]}), "unknown input"),
])
def test_invalid_ir(ir, message):
    with pytest.raises(ValueError, match=message):
        another_engine.Engine(ir)


def test_request_must_be_bytes(engine):
    with pytest.raises(TypeError):
        engine.submit("GET / HTTP/1.1\r\n\r\n", print)


def test_python_can_exit_without_close():
    code = (
        "import sys, another_engine\n"
        "engine = another_engine.Engine(sys.stdin.read())\n"
        "for _ in range(1000): engine.submit(b'GET /hello HTTP/1.1\\r\\nHost: a\\r\\n\\r\\n', lambda response: None)\n"
    )
    for _ in range(5):
        result = subprocess.run([sys.executable, "-c", code], input=json.dumps(APP), text=True, capture_output=True, timeout=20)
        assert (result.returncode, result.stderr) == (0, "")


@pytest.mark.parametrize("action", ["del engine", "engine.close()", "refused()"])
def test_forked_child_leaves_the_engine_alone(action):
    code = f"""
import os, sys, time, another_engine

def refused():
    try:
        engine.submit(request, print)
    except RuntimeError as error:
        assert "another process" in str(error)
    else:
        raise AssertionError("not refused")

request = b"GET /hello HTTP/1.1\\r\\nHost: a\\r\\n\\r\\n"
engine = another_engine.Engine(sys.stdin.read())
# The fork only goes wrong once the engine's thread is waiting.
time.sleep(0.1)
if os.fork() == 0:
    {action}
    sys.exit()
assert os.wait()[1] == 0
engine.submit(request, lambda response: print(response[-7:].decode()))
engine.close()
"""
    command = [sys.executable, "-W", "ignore", "-c", code]
    result = subprocess.run(command, input=json.dumps(APP), text=True, capture_output=True, timeout=20)
    assert (result.returncode, result.stdout, result.stderr) == (0, '{"a":1}\n', "")
