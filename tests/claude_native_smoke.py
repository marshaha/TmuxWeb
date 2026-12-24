"""Exercise native permission hooks and both mode switches on a disposable tmux server."""
from http.server import ThreadingHTTPServer
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import time
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import chat_ipc
import tmux_web
from tests.fixtures.claude_model import Model
from tmuxweb import agent_catalog, sleep_owner


def scenario(binary, *, approval=False, bot=False, terminal=False):
    with tempfile.TemporaryDirectory(dir="/tmp", prefix="tw-cc-") as d, ThreadingHTTPServer(("127.0.0.1",0), Model) as model:
        model.tool_results = []
        model.tool_name = "Bash" if approval else "AskUserQuestion"
        model.question = ({"command":"touch fixture-test", "description":"Create fixture file"} if approval else
                          {"questions":[{"question":"Color?", "header":"Color", "multiSelect":False,
                                         "options":[{"label":c,"description":c} for c in ("Blue","Green")]}]})
        threading.Thread(target=model.serve_forever, daemon=True).start()
        env = dict(HOME=d, PATH=os.defpath, ANTHROPIC_BASE_URL=f"http://127.0.0.1:{model.server_port}",
                   ANTHROPIC_API_KEY="fixture", CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC="1",
                   NO_PROXY="127.0.0.1,localhost", HTTPS_PROXY="http://127.0.0.1:1", HTTP_PROXY="http://127.0.0.1:1",
                   TMPDIR=d, TERM="xterm-256color", LANG="C.UTF-8")
        work = Path(d)/"work"
        work.mkdir()
        config = Path(d)
        if bot:
            config = Path(d)/"bot/.claude"
            config.mkdir(parents=True)
            env["CLAUDE_CONFIG_DIR"] = str(config)
        (config/".claude.json").write_text(json.dumps({
            "hasCompletedOnboarding":True, "lastOnboardingVersion":"2.1.347", "theme":"dark",
            "customApiKeyResponses":{"approved":["fixture"]}, "projects":{str(work):{"hasTrustDialogAccepted":True}}}))

        def tm(*args):
            return subprocess.check_output(["tmux", "-S", d+"/tm.sock", "-f", "/dev/null", *args],
                                           env=env, text=True, cwd=work)

        class Terminal:
            def capture(self, *args, **kwargs):
                return tm("capture-pane","-p")

        command = [binary, "--permission-mode", "default"]
        cmd = agent_catalog.session_shell(command, False, "claude", str(work),
                                          supervisor=tmux_web.TmuxBackend.sleep_supervisor(command))
        pane, pid = tm("new-session","-d","-x","110","-y","36","-P","-F","#{pane_id} #{pane_pid}",cmd+"; sleep 20").split()
        desc = {"id":pane, "pane_pid":pid, "sleep_owner":"claude", "path":str(work)}

        def state(action="status", **kwargs):
            return sleep_owner.exchange(desc, action, **kwargs)

        def wait(fn):
            for _ in range(100):
                try:
                    result = fn()
                    if result:
                        return result
                except (OSError, ValueError):
                    pass
                time.sleep(.15)
            raise AssertionError("timeout: "+tm("capture-pane","-p")[-900:])

        def ready(dest):
            status = state()
            if status["phase"] != "restoring" or not tmux_web.claude_interface_ready(desc, status, Terminal()):
                return False
            assert status["session"] == sid and status["claude_mode"] == dest
            return state("ready", session=sid, child=status["child"])["phase"] == "awake"

        try:
            with patch.dict(os.environ, env, clear=True):
                sid = wait(lambda: state("claude-mode").get("session"))
                wait(lambda: "❯" in tm("capture-pane","-p"))
                time.sleep(.5)
                tm("send-keys","-l","Run the fixture")
                time.sleep(.3)
                tm("send-keys","Enter")
                form = wait(lambda: chat_ipc.query(pid, pane, None, "claude_hook").get("form"))
                info = state("claude-mode")
                assert state("to-structured", session=sid, child=info["child"])["phase"] == "awake"
                answer = {"revision":form["revision"],"answers":{"decision" if approval else "0":{"indices":[1]}}}
                assert chat_ipc.query(pid, pane, dict(answer, revision="wrong"), "claude_hook")["status"] == "closed"
                if terminal:
                    time.sleep(1)
                    tm("send-keys","Down")
                    time.sleep(.4)
                    tm("send-keys","Up")
                    time.sleep(.4)
                    tm("send-keys","Enter")
                    time.sleep(.8)
                    wait(lambda: model.tool_results)
                    assert chat_ipc.query(pid, pane, answer, "claude_hook")["status"] != "resolved"
                    assert "Blue" in json.dumps(model.tool_results) and "Green" not in json.dumps(model.tool_results)
                    print("PASS native answer wins, stale Chat answer rejected")
                    return
                assert chat_ipc.query(pid, pane, answer, "claude_hook")["status"] == "resolved"
                wait(lambda: model.tool_results)
                if approval:
                    assert model.tool_results[0]["is_error"] and not (work/"fixture-test").exists()
                    print("PASS denied Bash permission")
                    return
                assert "Green" in json.dumps(model.tool_results)
                assert state("claude-mode")["child"] == info["child"]
                if bot:
                    print("PASS Bot profile question")
                    return
                time.sleep(.8)
                assert state("to-structured", session="stale", child=info["child"])["phase"] == "awake"
                tm("send-keys","-l","unsent draft")
                time.sleep(.4)
                assert state("to-structured", session=sid, child=info["child"])["phase"] == "awake"
                tm("send-keys","C-u")
                time.sleep(.6)
                assert state("to-structured", session=sid, child=info["child"])["phase"] == "parking"
                wait(lambda: ready("structured"))
                before = len(model.tool_results)
                assert chat_ipc.query(pid,pane,{"prompt":"Continue"},"claude")["status"] == "submitted"
                wait(lambda: len(model.tool_results)>before)
                wait(lambda: chat_ipc.query(pid,pane,{"mode_status":True},"claude").get("completed"))
                info = state("claude-mode")
                assert state("to-native", session=sid, child=info["child"])["phase"] == "parking"
                wait(lambda: ready("native"))
                time.sleep(.8)
                info = state("claude-mode")
                activity = int(tm("display-message","-p","#{window_activity}"))
                assert state("park",session=sid,child=info["child"],activity=activity)["phase"] == "parking"
                wait(lambda: state()["phase"] == "asleep")
                state("wake", session=sid)
                wait(lambda: ready("native"))
                assert state("claude-mode")["session"] == sid
                print("PASS native question, busy/draft guards, bidirectional resume, sleep/wake")
        finally:
            subprocess.run(["tmux","-S",d+"/tm.sock","kill-server"], env=env, capture_output=True)
            model.shutdown()


if __name__ == "__main__":
    for options in ({"bot":True}, {"terminal":True}, {}, {"approval":True}):
        scenario(str(Path(sys.argv[1]).absolute()), **options)
