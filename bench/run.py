import argparse
import importlib.util
import json
import os
import signal
import socket
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
HOST = "127.0.0.1"
PATHS = ["/hello", "/users/42"]


def server_command(side, port, workers):
    if side == "baseline":
        command = ["uvicorn", "bench.app:app", "--no-access-log", "--log-level", "warning"]
    else:
        command = ["another", "run", "bench.app:app"]
    return [sys.executable, "-m", *command, "--host", HOST, "--port", str(port), "--workers", str(workers)]


def is_listening(port):
    with socket.socket() as sock:
        return sock.connect_ex((HOST, port)) == 0


def wait_until_ready(server, port):
    deadline = time.monotonic() + 15
    while time.monotonic() < deadline:
        if server.poll() is not None:
            sys.exit(f"server exited with code {server.returncode}")
        if is_listening(port):
            # uvicorn opens the port before its workers have booted
            time.sleep(2)
            return
        time.sleep(0.1)
    sys.exit(f"server did not listen on port {port} within 15s")


def stop(server):
    # signal the whole process group so no worker is left behind
    try:
        os.killpg(server.pid, signal.SIGTERM)
        server.wait(timeout=5)
    except (ProcessLookupError, PermissionError, subprocess.TimeoutExpired):
        pass
    try:
        os.killpg(server.pid, signal.SIGKILL)
    except (ProcessLookupError, PermissionError):
        pass
    server.wait()


def load(url, seconds, connections):
    command = ["oha", "--no-tui", "--output-format", "json", "-w",
               "-z", f"{seconds}s", "-c", str(connections), url]
    return json.loads(subprocess.check_output(command))


def report(side, path, result):
    latency = result["latencyPercentiles"]
    statuses = result["statusCodeDistribution"]
    non_2xx = sum(count for status, count in statuses.items() if not status.startswith("2"))
    errors = sum(result["errorDistribution"].values())
    if not statuses:
        sys.exit(f"no responses from {side} {path}: {result['errorDistribution']}")
    print(f"{side:<10}{path:<12}{result['summary']['requestsPerSec']:>12,.0f}"
          f"{latency['p50'] * 1000:>10.2f}{latency['p99'] * 1000:>10.2f}{non_2xx:>9}{errors:>8}", flush=True)


def bench(side, args):
    if is_listening(args.port):
        sys.exit(f"port {args.port} is already in use")
    server = subprocess.Popen(server_command(side, args.port, args.workers), cwd=ROOT, start_new_session=True)
    try:
        wait_until_ready(server, args.port)
        for path in PATHS:
            url = f"http://{HOST}:{args.port}{path}"
            load(url, args.warmup, args.connections)
            report(side, path, load(url, args.duration, args.connections))
    finally:
        stop(server)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--only", choices=["baseline", "native"])
    parser.add_argument("--workers", type=int, default=4)
    parser.add_argument("--connections", type=int, default=64)
    parser.add_argument("--duration", type=int, default=10, help="seconds per path")
    parser.add_argument("--warmup", type=int, default=2, help="seconds per path")
    parser.add_argument("--port", type=int, default=8765)
    args = parser.parse_args()
    if args.workers < 1:
        parser.error("--workers must be at least 1, so both sides get the same count")

    # exit through `finally` so the server is stopped
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(1))

    extras = [name for name in ("uvloop", "httptools") if importlib.util.find_spec(name)]
    print(f"{os.cpu_count()} cores, {args.workers} workers, {args.connections} connections, "
          f"{args.duration}s per path, uvicorn extras: {', '.join(extras) or 'none'}")
    print(f"{'server':<10}{'path':<12}{'req/s':>12}{'p50 ms':>10}{'p99 ms':>10}{'non-2xx':>9}{'errors':>8}", flush=True)

    for side in [args.only] if args.only else ["baseline", "native"]:
        bench(side, args)


if __name__ == "__main__":
    main()
