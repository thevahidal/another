import subprocess
import sys

FORK = """
import os
import sys
from another import Another, Response
from another.testclient import TestClient

app = Another()

@app.get("/")
def handler(req):
    return Response({"ok": True})

client = TestClient(app)
if os.fork() == 0:
    sys.exit(0)
print(os.waitstatus_to_exitcode(os.wait()[1]), client.get("/").json())
"""


def test_forked_child_exits_quietly(tmp_path):
    file = tmp_path / "fork.py"
    file.write_text(FORK)

    result = subprocess.run([sys.executable, "-W", "ignore", file], capture_output=True, text=True, timeout=30)

    assert (result.stdout, result.stderr) == ("0 {'ok': True}\n", "")
