import os
import signal
import socket
import subprocess
import sys
import tempfile
import time
from contextlib import contextmanager
from pathlib import Path

BIN = Path(os.environ.get("PG_BIN", "/opt/homebrew/opt/postgresql@17/bin"))
SCHEMA = Path(__file__).with_name("schema.sql")


def free_port():
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


@contextmanager
def throwaway_postgres():
    """Yield the process and URL of a seeded server that is deleted afterwards."""
    if not (BIN / "initdb").exists():
        sys.exit(f"no Postgres in {BIN}, set PG_BIN")
    # macOS Postgres can refuse to start under some locales
    env = {**os.environ, "LC_ALL": "C"}
    with tempfile.TemporaryDirectory() as directory:
        data, log = Path(directory) / "data", Path(directory) / "log"
        subprocess.run([BIN / "initdb", "-D", data, "-U", "bench", "--auth=trust", "-E", "UTF8"],
                       check=True, env=env, stdout=subprocess.DEVNULL)
        port = free_port()
        with log.open("w") as output:
            server = subprocess.Popen(
                [BIN / "postgres", "-D", data, "-h", "127.0.0.1", "-p", str(port), "-k", ""],
                env=env, stderr=output, start_new_session=True)
        try:
            url = f"postgresql://bench@127.0.0.1:{port}/postgres"
            deadline = time.monotonic() + 15
            while subprocess.run([BIN / "pg_isready", "-q", "-d", url]).returncode:
                if server.poll() is not None or time.monotonic() > deadline:
                    sys.exit(f"Postgres did not start:\n{log.read_text()}")
                time.sleep(0.1)
            subprocess.run([BIN / "psql", "-q", "-v", "ON_ERROR_STOP=1", "-f", SCHEMA, url], check=True, env=env)
            yield server, url
        finally:
            # SIGINT is Postgres's fast shutdown
            server.send_signal(signal.SIGINT)
            server.wait(timeout=30)
