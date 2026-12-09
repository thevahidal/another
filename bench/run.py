import argparse
import importlib.util
import json
import os
import signal
import socket
import subprocess
import sys
import time
from contextlib import nullcontext
from pathlib import Path

from postgres import throwaway_postgres

ROOT = Path(__file__).resolve().parent.parent
HOST = "127.0.0.1"
PATHS = ["/hello", "/users/42"]
NATIVE_APPS = {None: "bench.app:app", "users": "bench.db_app:app", "profiles": "bench.db_dependent_app:app"}


def server_command(side, port, workers, db):
    if side == "baseline":
        app = "bench.baseline:app" if db is None else "bench.db_baseline:app"
        command = ["uvicorn", app, "--no-access-log", "--log-level", "warning", "--lifespan", "on"]
    else:
        command = ["another", "run", NATIVE_APPS[db]]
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


def usage(process):
    """Total CPU seconds and RSS in KB of a process, its group and its children."""
    output = subprocess.check_output(["ps", "-A", "-o", "pid=,ppid=,pgid=,rss=,time="], text=True)
    cpu, rss = 0.0, 0
    for line in output.splitlines():
        pid, parent, group, kilobytes, clock = line.split()
        # Postgres backends leave the group but stay children
        if process.pid in (int(pid), int(parent), int(group)):
            rss += int(kilobytes)
            seconds = 0.0
            for part in clock.split(":"):
                seconds = seconds * 60 + float(part)
            cpu += seconds
    return cpu, rss


def load(server, database, url, seconds, connections, rate=None):
    command = ["oha", "--no-tui", "--output-format", "json", "-w",
               "-z", f"{seconds}s", "-c", str(connections), url]
    if database:
        command.append("--rand-regex-url")
    if rate:
        command += ["-q", str(rate), "--latency-correction"]
    cpu_before, peak_rss = usage(server)
    database_before = usage(database)[0] if database else 0
    oha = subprocess.Popen(command, stdout=subprocess.PIPE)
    while True:
        try:
            output, _ = oha.communicate(timeout=0.2)
            break
        except subprocess.TimeoutExpired:
            peak_rss = max(peak_rss, usage(server)[1])
    if oha.returncode:
        sys.exit(f"oha exited with code {oha.returncode}")
    database_cpu = usage(database)[0] - database_before if database else None
    return json.loads(output), usage(server)[0] - cpu_before, database_cpu, peak_rss


def report(side, path, mode, result, cpu, database_cpu):
    latency = result["latencyPercentiles"]
    statuses = result["statusCodeDistribution"]
    requests = sum(statuses.values())
    non_2xx = sum(count for status, count in statuses.items() if not status.startswith("2"))
    errors = sum(result["errorDistribution"].values())
    if not requests:
        sys.exit(f"no responses from {side} {path}: {result['errorDistribution']}")
    database_column = "" if database_cpu is None else f"{database_cpu / requests * 1e6:>11.1f}"
    print(f"{side:<10}{path:<13}{mode:<7}{result['summary']['requestsPerSec']:>10,.0f}"
          f"{latency['p50'] * 1000:>9.2f}{latency['p99'] * 1000:>9.2f}{cpu / requests * 1e6:>12.1f}"
          f"{non_2xx:>9}{errors:>8}{database_column}", flush=True)


def bench(side, args, database):
    if is_listening(args.port):
        sys.exit(f"port {args.port} is already in use")
    server = subprocess.Popen(server_command(side, args.port, args.workers, args.db), cwd=ROOT, start_new_session=True)
    try:
        wait_until_ready(server, args.port)
        peak_rss = 0
        # in the database scenario oha expands the digits into a random id from 1000 to 9999 for every request
        for path in [f"/{args.db}/[1-9][0-9]{{3}}"] if args.db else PATHS:
            url = f"http://{HOST}:{args.port}{path}"
            load(server, database, url, args.warmup, args.connections)
            label = f"/{args.db}/{{id}}" if args.db else path
            for mode, rate in [("max", None), ("fixed", args.rate)]:
                result, cpu, database_cpu, rss = load(
                    server, database, url, args.duration, args.connections, rate)
                peak_rss = max(peak_rss, rss)
                report(side, label, mode, result, cpu, database_cpu)
        print(f"{side:<10}peak RSS {peak_rss / 1024:.0f} MB", flush=True)
    finally:
        stop(server)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--only", choices=["baseline", "native"])
    parser.add_argument("--db", nargs="?", const="users", choices=["users", "profiles"],
                        help="run a database scenario: users (independent queries, the default) or profiles (dependent)")
    parser.add_argument("--pool", type=int, default=2, help="database connections per worker")
    parser.add_argument("--workers", type=int, default=4)
    parser.add_argument("--connections", type=int, default=64)
    parser.add_argument("--rate", type=int, help="requests/sec for the fixed run (5000, with --db 2000)")
    parser.add_argument("--duration", type=int, default=10, help="seconds per run")
    parser.add_argument("--warmup", type=int, default=2, help="seconds per path")
    parser.add_argument("--port", type=int, default=8765)
    args = parser.parse_args()
    args.rate = args.rate or (2000 if args.db else 5000)
    if args.workers < 1:
        parser.error("--workers must be at least 1, so both sides get the same count")

    # exit through `finally` so the server is stopped
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(1))

    extras = [name for name in ("uvloop", "httptools") if importlib.util.find_spec(name)]
    print(f"{os.cpu_count()} cores, {args.workers} workers, {args.connections} connections, "
          f"{args.duration}s per run, fixed rate {args.rate}/s, uvicorn extras: {', '.join(extras) or 'none'}"
          + (f", {args.pool} database connections per worker" if args.db else ""))
    database_title = f"{'pg us/req':>11}" if args.db else ""
    print(f"{'server':<10}{'path':<13}{'load':<7}{'req/s':>10}{'p50 ms':>9}{'p99 ms':>9}{'cpu us/req':>12}"
          f"{'non-2xx':>9}{'errors':>8}{database_title}", flush=True)

    with throwaway_postgres() if args.db else nullcontext((None, None)) as (database, url):
        if args.db:
            os.environ.update(DATABASE_URL=url, DATABASE_POOL=str(args.pool))
        for side in [args.only] if args.only else ["baseline", "native"]:
            bench(side, args, database)


if __name__ == "__main__":
    main()
