"""Run an installed Claude Code against a loopback model fixture in its own tmux server."""
import json
import os
from pathlib import Path
import shlex
import sqlite3
from contextlib import closing
import subprocess
import sys
import tempfile
import threading
import time
from http.server import ThreadingHTTPServer
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import claude_chat
from tmuxweb import chat_handoff
import transcript_reader
import chat_ipc
from tests.fixtures.claude_model import Model


def main(binary):
    tool_results = []
    question = {"questions": [{"question": "Fixture colors?", "header": "Colors", "multiSelect": True,
                               "options": [{"label": c, "description": c} for c in ("Blue", "Green")]}]}

    with tempfile.TemporaryDirectory(dir="/tmp",prefix="cchat-") as directory, ThreadingHTTPServer(("127.0.0.1",0),Model) as server:
        server.received_messages = []
        server.question = question
        server.tool_results = tool_results
        threading.Thread(target=server.serve_forever, daemon=True).start()
        tmux = ["tmux", "-S", directory+"/tmux.sock", "-f", "/dev/null"]
        env = {"HOME":directory, "PATH":os.defpath, "ANTHROPIC_BASE_URL":f"http://127.0.0.1:{server.server_port}",
               "ANTHROPIC_API_KEY":"fixture", "CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC":"1",
               "NO_PROXY":"127.0.0.1,localhost", "HTTPS_PROXY":"http://127.0.0.1:1",
               "HTTP_PROXY":"http://127.0.0.1:1", "TMPDIR":directory}
        launch = shlex.join([sys.executable, claude_chat.__file__, binary])
        with patch.dict(os.environ,env,clear=True):
            pane, pid = subprocess.check_output(tmux+["new-session","-d","-P","-F","#{pane_id} #{pane_pid}",
                                               "-c",directory,launch],text=True).split()
            def until(fn):
                end = time.monotonic()+35
                while time.monotonic() < end:
                    if result := fn():
                        return result
                    time.sleep(.08)
                screen = subprocess.run(tmux+["capture-pane","-p","-t",pane],capture_output=True,text=True)
                raise AssertionError("fixture timed out: " + screen.stdout.strip()[-1000:])
            def query(action=None):
                return chat_ipc.query(pid,pane,action,provider="claude")
            try:
                until(lambda: query({"binding": True}).get("session"))
                session = query({"binding":True})["session"]
                rollout = json.dumps({"type":"response_item","payload":{"type":"message","role":"assistant",
                    "content":[{"type":"output_text","text":"Fixture RTL passed compilation."}]}})
                source = transcript_reader.parse_codex([rollout], 10, "codex-fixture")
                plan = chat_handoff.prepare(b"fixture", "%99", pane, source,
                    {"provider":"claude", "session_id":session}, "Ask the fixture question")
                handoff = {"session":session, "handoff":plan["revision"], "text":plan["text"]}
                assert query(dict(handoff, session="old"))["status"] == "stale"
                assert query(handoff)["status"] == "submitted"
                assert query(handoff)["status"] == "submitted"
                form = until(lambda: query().get("form"))
                seen = json.dumps(server.received_messages, ensure_ascii=False)
                assert "Fixture RTL passed compilation." in seen and "Ask the fixture question" in seen
                assert form["questions"][0]["title"] == "Fixture colors?"
                def has_notice():
                    store = Path(directory)/".config/tmuxweb-agent/interactions.sqlite3"
                    if not store.exists():
                        return False
                    with closing(sqlite3.connect(store)) as db:
                        return db.execute("SELECT COUNT(*) FROM waits WHERE pane=? AND pid=? AND title!=''",
                                          (pane, pid)).fetchone()[0]
                until(has_notice)
                action = {"revision":form["revision"],"answers":{"0":{"indices":[0,1]}}}
                for _ in range(2):
                    assert query(action)["status"] == "resolved"
                until(lambda: tool_results)
                until(lambda: not has_notice())
                assert "Blue, Green" in json.dumps(tool_results) and not tool_results[0].get("is_error")
                print("PASS Claude Code CLI → AskUserQuestion → Chat → native tool_result; private tmux + loopback API")
            finally:
                subprocess.run(tmux+["kill-server"],capture_output=True)
                server.shutdown()


if __name__ == "__main__":
    main(sys.argv[1])
