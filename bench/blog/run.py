"""Runs the blog app of every contender in containers with fixed resources and prints the medians.

    python bench/blog/run.py [--cpus 1] [--duration 10] [--runs 3] [--only name,name]
"""

import argparse
import json
import os
import random
import shutil
import statistics
import subprocess
import sys
import tempfile
import time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import data
import seed

# What limits each kind of container: cores of its own when the machine has enough, so a quota
# cannot freeze a threaded app until the end of its period. Otherwise a quota.
LIMITS = {}


def limits(app: int, load: int) -> dict:
    cores = int(docker("info", "--format", "{{.NCPU}}").stdout)
    if cores < 2 * app + load:
        return {"app": ["--cpus", str(app)], "db": ["--cpus", str(app)], "load": ["--cpus", str(load)]}
    span = lambda first, count: ["--cpuset-cpus", f"{first}-{first + count - 1}"]
    return {"app": span(0, app), "db": span(app, app), "load": span(2 * app, load)}
NETWORK, DB, URL = "blognet", "blogdb", "postgresql://bench:bench@blogdb/bench"
NATIVE = "native:/data/blog.data"

ASGI = {
    "uvicorn": "uvicorn {app} --host 0.0.0.0 --port 8000 --workers {n} --no-access-log --log-level warning",
    "granian": "granian --interface asgi {app} --host 0.0.0.0 --port 8000 --workers {n} --no-access-log",
    "hypercorn": "hypercorn {app} --bind 0.0.0.0:8000 --workers {n} --log-level warning",
}
WSGI = {
    "gunicorn": "gunicorn {app} --bind 0.0.0.0:8000 --workers {n} --threads {pool} --log-level warning",
    "granian": "granian --interface wsgi {app} --host 0.0.0.0 --port 8000 --workers {n} --blocking-threads {pool} --no-access-log",
}


def contenders(only):
    found = []
    for framework, app, servers in (("fastapi", "fastapi_app:app", ASGI), ("starlette", "starlette_app:app", ASGI),
                                    ("flask", "flask_app:app", WSGI), ("django", "django_blog.app:application", WSGI)):
        for server, command in servers.items():
            found.append((f"{framework} + {server}", URL, command.format(app=app, n="{n}", pool="{pool}")))
    for server, command in ASGI.items():
        found.append((f"another + {server}", URL, command.format(app="another_app:app", n="{n}", pool="{pool}")))
        found.append((f"another native + {server}", NATIVE, command.format(app="another_app:app", n="{n}", pool="{pool}")))
    found.append(("another (own server)", URL, "python -m another run another_app:app --host 0.0.0.0 --workers {n}"))
    found.append(("another native (own server)", NATIVE, "python -m another run another_app:app --host 0.0.0.0 --workers {n}"))
    found.append(("actix-web (own server)", URL, "/app/blog-actix"))
    return [item for item in found if not only or item[0] in only]


def docker(*args, check=True, **options):
    return subprocess.run(["docker", *args], check=check, capture_output=True, text=True, **options)


def start_database(cpus: int) -> None:
    docker("rm", "-f", DB, check=False)
    docker("run", "-d", "--name", DB, "--network", NETWORK, *LIMITS["db"], "--memory", "2g", "-e", "POSTGRES_USER=bench",
           "-e", "POSTGRES_PASSWORD=bench", "-e", "POSTGRES_DB=bench", "postgres:17", "-c", "max_connections=200")
    # Over TCP, because the temporary server of the first start only listens on the socket.
    for _ in range(60):
        if docker("exec", DB, "pg_isready", "-h", "127.0.0.1", "-U", "bench", check=False).returncode == 0:
            break
        time.sleep(1)
    seed.postgres(DB)


def start(name: str, database: str, command: str, cpus: int, container: str) -> None:
    image = "blog-actix" if command == "/app/blog-actix" else "blog-app"
    docker("rm", "-f", container, check=False)
    env = ["-e", f"BLOG_DATABASE={database}", "-e", "BLOG_POOL=" + str(max(2, cpus * 2)), "-e", f"BLOG_HOST={DB}", "-e", "PYTHONUNBUFFERED=1", "-e", f"BLOG_WORKERS={cpus}"]
    docker("run", "-d", "--name", container, "--network", NETWORK, *LIMITS["app"], "--memory", "1g", *env, image,
           "sh", "-c", ("mkdir -p /data && python seed.py native /data/blog.data && " if database == NATIVE else "") + command.format(n=cpus, pool=max(2, cpus * 2)))


def load(container: str, *args) -> str:
    return docker("run", "--rm", "--network", NETWORK, *LIMITS["load"], "blog-load", "curl", *args).stdout


def wait(container: str) -> None:
    for _ in range(90):
        try:
            if load("-s", "-o", "/dev/null", "-w", "%{http_code}", f"http://{container}:8000/posts?limit=1").strip() == "200":
                return
        except subprocess.CalledProcessError:
            pass
        time.sleep(1)
    raise RuntimeError(f"{container} did not start:\n{docker('logs', container, check=False).stderr[-2000:]}")


def ask(container: str, method: str, path: str, body: str | None = None, token: str | None = "bench-token") -> tuple[int, object]:
    args = ["-s", "-w", "\n%{http_code}", "-X", method, f"http://{container}:8000{path}"]
    if token:
        args += ["-H", f"Authorization: Bearer {token}"]
    if body is not None:
        args += ["-H", "Content-Type: application/json", "-d", body]
    text, _, status = load(*args).rpartition("\n")
    try:
        return int(status), json.loads(text)
    except json.JSONDecodeError:
        return int(status), text


GOOD = json.dumps({"post_id": 7, "author": "Zed", "text": "hello"})
# method, path, body, token, the status every contender must give
CASES = [
    ("GET", "/posts?limit=3", None, None, 200),
    ("GET", "/posts?tag=rust&limit=2&offset=1", None, None, 200),
    ("GET", "/posts?tag=nothing", None, None, 200),
    ("GET", "/posts/7", None, None, 200),
    ("GET", "/posts/999999", None, None, 404),
    ("GET", "/posts/abc", None, None, 422),
    ("GET", "/posts?limit=0", None, None, 422),
    ("GET", "/posts?limit=51", None, None, 422),
    ("GET", "/posts?limit=abc", None, None, 422),
    ("GET", "/posts?offset=-1", None, None, 422),
    ("POST", "/comments", GOOD, "nope", 401),
    ("POST", "/comments", GOOD, None, 401),
    ("POST", "/comments", json.dumps({"post_id": 7, "author": "Zed", "text": ""}), "bench-token", 422),
    ("POST", "/comments", json.dumps({"post_id": 7, "author": "Zed", "text": "x" * 501}), "bench-token", 422),
    ("POST", "/comments", json.dumps({"post_id": 7, "text": "no author"}), "bench-token", 422),
    ("POST", "/comments", json.dumps({"post_id": 999999, "author": "Zed", "text": "x"}), "bench-token", 404),
    ("POST", "/comments", GOOD, "bench-token", 201),
]


def conformance(container: str) -> list:
    """Every contender must give these statuses, and the same bodies as the others on the successful requests."""
    answers = []
    for method, path, body, token, expected in CASES:
        status, answer = ask(container, method, path, body, token=token)
        if status != expected:
            raise RuntimeError(f"{method} {path} {body or ''}: expected {expected}, got {status}")
        if status in (200, 201):
            answer = {key: value for key, value in answer.items() if key != "id"} if isinstance(answer, dict) and status == 201 else answer
            answers.append(answer)
    return answers


def build_wheels() -> str:
    """Linux wheels of this checkout, so a laptop measures the code it has and not what is on PyPI."""
    repo = os.path.abspath(os.path.join(HERE, "..", ".."))
    out = os.path.join(repo, "bench", "blog", "wheels-source")
    shutil.rmtree(out, ignore_errors=True)
    os.makedirs(out)
    subprocess.run(["uv", "build", "--wheel", "--out-dir", out, repo], check=True)
    subprocess.run(["docker", "run", "--rm", "-v", f"{repo}:/io", "-w", "/io/engine", "ghcr.io/pyo3/maturin", "build", "--release", "--locked",
                    "-i", "python3.14", "--out", "/io/bench/blog/wheels-source"], check=True)
    return out


COMMENTS = 20000


def cgroup(container: str, file: str) -> int:
    """A counter of the container's cgroup, v2 first."""
    for path in (f"/sys/fs/cgroup/{file}", "/sys/fs/cgroup/memory/memory.max_usage_in_bytes"):
        done = docker("exec", container, "cat", path, check=False)
        if done.returncode == 0:
            text = done.stdout.strip()
            return int(text.split("usage_usec")[1].split()[0]) if file == "cpu.stat" else int(text)
    raise RuntimeError(f"cannot read {file} of {container}")


def measure(container: str, duration: int, connections: int, container_database: str) -> dict:
    rng = random.Random(3)
    urls = "\n".join(f"http://{container}:8000/posts/{rng.randrange(1, data.POSTS + 1)}" for _ in range(5000))
    with tempfile.NamedTemporaryFile("w", suffix=".txt", delete=False) as file:
        file.write(urls)
    scenarios = {
        "list": [f"http://{container}:8000/posts?tag=python&limit=20"],
        "page": ["--urls-from-file", "/urls.txt"],
        "comment": ["-m", "POST", "-H", "Authorization: Bearer bench-token", "-H", "Content-Type: application/json",
                    "-d", json.dumps({"post_id": 7, "author": "Zed", "text": "benchmark comment"}), f"http://{container}:8000/comments"],
    }
    out = {}
    for name, target in scenarios.items():
        mounts = ["-v", f"{file.name}:/urls.txt"]
        native = container_database == NATIVE
        used = cgroup(container, "cpu.stat"), 0 if native else cgroup(DB, "cpu.stat")
        # Every contender stores the same number of comments, so a faster one does not hold more data.
        length = ["-n", str(COMMENTS)] if name == "comment" else ["-z", f"{duration}s"]
        raw = docker("run", "--rm", "--network", NETWORK, *LIMITS["load"], *mounts, "blog-load", "oha", *length, "-c", str(connections),
                     "--no-tui", "--output-format", "json", *target).stdout
        used = cgroup(container, "cpu.stat") - used[0], 0 if native else cgroup(DB, "cpu.stat") - used[1]
        report = json.loads(raw)
        requests = sum(report["statusCodeDistribution"].values())
        ok = report["summary"]["successRate"]
        if ok < 1:
            raise RuntimeError(f"{name}: {1 - ok:.1%} of the requests failed under load")
        out[name] = {"rps": report["summary"]["requestsPerSec"], "p50_ms": report["latencyPercentiles"]["p50"] * 1000,
                     "p99_ms": report["latencyPercentiles"]["p99"] * 1000, "cpu_us": used[0] / requests, "db_cpu_us": used[1] / requests}
    os.unlink(file.name)
    return out


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--cpus", type=int, default=1)
    parser.add_argument("--duration", type=int, default=10)
    parser.add_argument("--runs", type=int, default=3)
    parser.add_argument("--connections", type=int, default=32)
    parser.add_argument("--only", default="")
    parser.add_argument("--load-cpus", default="1", help="CPUs of the load generator")
    parser.add_argument("--wheels", help="a folder with wheels of another and another-engine, instead of the ones on PyPI")
    parser.add_argument("--source", action="store_true", help="build another and the engine from this checkout, for Linux, instead of using PyPI")
    args = parser.parse_args()

    LIMITS.update(limits(args.cpus, int(args.load_cpus)))
    only = [item for item in args.only.split(",") if item]
    docker("network", "create", NETWORK, check=False)
    if args.source:
        args.wheels = build_wheels()
    wheels = os.path.join(HERE, "wheels")
    shutil.rmtree(wheels, ignore_errors=True)
    shutil.copytree(args.wheels, wheels) if args.wheels else os.makedirs(wheels)
    docker("build", "-q", "-t", "blog-app", "-f", os.path.join(HERE, "Dockerfile.app"), *(["--build-arg", "ANOTHER=/wheels/*.whl"] if args.wheels else []), HERE)
    if not only or any("actix" in item for item in only):
        docker("build", "-q", "-t", "blog-actix", "-f", os.path.join(HERE, "Dockerfile.actix"), HERE)
    docker("build", "-q", "-t", "blog-load", "-f", os.path.join(HERE, "Dockerfile.load"), HERE)
    versions = docker("run", "--rm", "blog-app", "cat", "/versions.txt").stdout
    start_database(args.cpus)

    results, reference = {}, None
    for name, database, command in contenders(only):
        container = "blogapp"
        print(f"== {name}", flush=True)
        try:
            if database != NATIVE:
                start_database(args.cpus)
            start(name, database, command, args.cpus, container)
            wait(container)
            answers = conformance(container)
            if reference is None:
                reference = answers
            elif answers != reference:
                print(f"   DIFFERENT ANSWERS from the first contender:\n   {answers}\n   {reference}", file=sys.stderr)
                continue
            measure(container, 2, args.connections, database)
            runs = [measure(container, args.duration, args.connections, database) for _ in range(args.runs)]
            results[name] = {scenario: {key: statistics.median(run[scenario][key] for run in runs) for key in runs[0][scenario]}
                             for scenario in runs[0]}
            results[name]["memory_mb"] = cgroup(container, "memory.current") / 2**20
            if database != NATIVE:
                results[name]["db_memory_mb"] = cgroup(DB, "memory.current") / 2**20
            print("  ", {scenario: round(value["rps"]) for scenario, value in results[name].items() if isinstance(value, dict)},
                  f"{results[name]['memory_mb']:.0f} MB", flush=True)
        except Exception as error:
            print(f"   FAILED: {error}", file=sys.stderr)
        finally:
            docker("rm", "-f", container, check=False)
            docker("exec", DB, "psql", "-U", "bench", "-c", "delete from comments where id > 10000", check=False)

    print(json.dumps({"cpus_per_container": args.cpus, "duration_s": args.duration, "runs": args.runs, "connections": args.connections,
                      "versions": versions.split(), "results": results}, indent=1))


if __name__ == "__main__":
    main()
