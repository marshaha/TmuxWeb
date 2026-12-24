"""Opt-in integration test. Use an absolute Codex CLI path, fake model and private tmux server."""
from http.server import ThreadingHTTPServer
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import time
from unittest.mock import patch

repo = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(repo))
import chat_ipc
from tmuxweb.agent_catalog import session_shell
from tests.codex_cli_smoke import Model


def scenario(binary):
    with tempfile.TemporaryDirectory(dir="/tmp", prefix="tw-sm-") as d, ThreadingHTTPServer(("127.0.0.1", 0), Model) as model:
        model.arguments = {"cmd": "echo isolated-fixture", "sandbox_permissions": "require_escalated",
                           "justification": "Run the isolated fixture?"}
        model.called = False
        threading.Thread(target=model.serve_forever, daemon=True).start()
        project = Path(d)/"work.dir"
        project.mkdir()
        root = Path(d)/".codex"
        root.mkdir()
        (root/"config.toml").write_text('model="fixture"\nmodel_provider="fixture"\ncheck_for_update_on_startup=false\n'
            'approval_policy="on-request"\nsandbox_mode="read-only"\n[model_providers.fixture]\nname="fixture"\n'
            f'wire_api="responses"\nbase_url="http://127.0.0.1:{model.server_port}/v1"\n')
        env = dict(HOME=d, CODEX_HOME=str(root), PATH=os.defpath, NO_PROXY="127.0.0.1,localhost",
                   HTTP_PROXY="http://127.0.0.1:1", HTTPS_PROXY="http://127.0.0.1:1", TERM="xterm-256color", LANG="C.UTF-8")

        def tmux(*args):
            return subprocess.check_output(["tmux", "-S", d+"/tmux.sock", *args], env=env, cwd=project, text=True)

        with patch.dict(os.environ, {"HOME": d}):
            cmd = session_shell([sys.executable, str(repo/"codex_shared.py"), binary], False, "codex", str(project))
            tmux("new-session", "-d", "-x", "110", "-y", "32", "-s", "fake", cmd+"; sleep 60")
            pane, pid = tmux("display-message", "-p", "#{pane_id} #{pane_pid}").split()
            def query(action):
                return chat_ipc.query(pid, pane, action, "codex")
            def wait(action, test):
                for _ in range(50):
                    response = query(action)
                    if test(response):
                        return response
                    time.sleep(.15)
                raise AssertionError((response, tmux("capture-pane", "-p")[:1400]))
            try:
                info = wait({"binding": True}, lambda data: data.get("session"))
                assert query({"prompt": "wrong", "session": "stale"})["status"] == "stale"
                assert query({"prompt": "fixture", "session": info["session"]})["status"] == "submitted"
                card = wait(None, lambda data: data.get("form"))["form"]
                assert "echo isolated-fixture" in card["questions"][0]["description"]
                assert "fixture" in tmux("capture-pane", "-p")
                assert query({"runtime": True})["provider"] == "codex"
                reply = {"revision": card["revision"], "answers": {"decision": {"indices": [1]}}}
                assert query(reply)["status"] == "resolved"
                final = wait({"binding": True}, lambda data: data.get("busy") is False)
                assert final["session"] == info["session"] and Path(final["path"]).exists()
                assert query(reply)["status"] == "closed"
            finally:
                tmux("kill-server")
                model.shutdown()
            for _ in range(40):
                if not chat_ipc.endpoint(pid, "codex").is_symlink():
                    break
                time.sleep(.1)
            assert not chat_ipc.endpoint(pid, "codex").is_symlink()
            print("Codex shared TUI, queue, approval, rejection, cleanup passed")


if __name__ == "__main__":
    scenario(sys.argv[1])
