"""Execute the same isolated snapshot helper locally or via an authenticated transport."""

import json
import shlex
import subprocess
import sys

from tmuxweb.sleep_bundle import archive

_BOOTSTRAP = """import tempfile, sys, runpy
from pathlib import Path
with tempfile.TemporaryDirectory() as folder:
    path = Path(folder)/'snapshot.pyz'
    path.write_bytes(sys.stdin.buffer.read())
    sys.argv = [str(path),'api',sys.argv[1]]
    runpy.run_path(str(path),run_name='__main__')
"""


def run(runner, payload):
    if runner is not None and payload["action"] in ("configure","restore"):
        payload = dict(payload, controller=runner.host["id"])
    args = ["-I", "-c", _BOOTSTRAP, json.dumps(payload, separators=(",", ":"))]
    body = archive(True)[1]
    if runner is None:
        proc = subprocess.run([sys.executable, *args], input=body, capture_output=True, timeout=80)
    else:
        command = 'PATH="$PATH:/opt/homebrew/bin:/usr/local/bin" ' + shlex.join(["python3", *args])
        proc = runner.run(command, input_bytes=body, timeout=80)
    if proc.returncode:
        raise RuntimeError("snapshot worker failed")
    result = json.loads(proc.stdout)
    if "error" in result:
        raise ValueError(result["error"])
    return result
