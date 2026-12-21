"""Run explicitly with python3 tests/fixtures/kimi_native_sleep.py /absolute/path/to/kimi.

Real Kimi Code TUI, loopback-only dummy provider and a private tmux server.
Only the probe's clock is advanced to exercise the 24-hour eligibility gate.
"""
from concurrent.futures import ThreadPoolExecutor
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import shlex
import shutil
import subprocess
import sys
import tempfile
import threading
import os
import time

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from tmuxweb import sleep_bundle, kimi_presence
import remote_hosts

ANSWER = "KIMI-PRIVATE-ANSWER"


class Model(BaseHTTPRequestHandler):
    def do_POST(self):
        request = json.loads(self.rfile.read(int(self.headers['Content-Length'])))
        stream = request.get("stream")
        choice = {"index": 0, "finish_reason": "stop",
                  "delta" if stream else "message": {"role": "assistant", "content": ANSWER}}
        data = json.dumps(dict(model="dummy", id="private", choices=[choice],
                               usage=dict(prompt_tokens=18, completion_tokens=4, total_tokens=22)))
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream" if stream else "application/json")
        self.end_headers()
        self.wfile.write((f"data: {data}\n\ndata: [DONE]\n\n" if stream else data).encode())


def run(kimi, home, port):
    work = home / "work"
    work.mkdir()
    (home / ".kimi-code").mkdir()
    (home / ".kimi-code/config.toml").write_text(f"""default_model = "test/dummy"
[providers.test]
type = "openai"
base_url = "http://127.0.0.1:{port}/v1"
api_key = "test"
[models."test/dummy"]
provider = "test"
model = "dummy"
max_context_size = 64000
""")
    shim = home / "tmux"
    shim.write_text("#!/bin/sh\nexec " + shlex.join([shutil.which("tmux"), "-S", str(home/"sock")]) + ' "$@"\n')
    shim.chmod(0o700)
    env = dict(HOME=str(home), TMUX_TMPDIR=str(home), TMUX_BIN=str(shim), TERM="xterm-256color",
               LANG="C.UTF-8", PATH=str(home)+":/usr/bin:/bin", NO_PROXY="127.0.0.1,localhost",
               HTTPS_PROXY="http://127.0.0.1:1", HTTP_PROXY="http://127.0.0.1:1")

    def call(*args):
        return subprocess.check_output(args, env=env, cwd=work, text=True, stderr=subprocess.PIPE, timeout=20).strip()

    print(call(kimi, "--version"), flush=True)
    call(kimi, "-p", "isolated sleep fixture")
    folder, = (home/".kimi-code/sessions").glob("wd_*/session_*")
    sid = folder.name
    decoy = folder.with_name("session_12345678-1234-1234-1234-123456789012")
    shutil.copytree(folder, decoy, ignore=shutil.ignore_patterns("presence"))
    state = json.loads((decoy/"state.json").read_text())
    state.update(id=decoy.name, updatedAt=int(time.time()*1000)+99999999)
    (decoy/"state.json").write_text(json.dumps(state))
    (decoy/"agents/main/wire.jsonl").write_text("")
    controller = "1234567890abcdef"
    digest, body = sleep_bundle.archive()
    if len(sys.argv) > 2:
        # Optional: keep an earlier, trusted supervisor and upgrade only its probe.
        old = Path(sys.argv[2])
        digest, body = old.stem, old.read_bytes()
    archive = home/(digest+".pyz")
    archive.write_bytes(body)
    pane = call(shim, "-f", "/dev/null", "new-session", "-d", "-P", "-F", "#{pane_id}", "-x", "85",
                "-y", "35", "-c", work, sys.executable, "-I", archive, "own", controller, "kimi",
                '["--session","{session_id}"]', kimi, "--auto", "--session", sid)
    try:
        pid = call(shim, "display-message", "-pt", pane, "#{pane_pid}")
        def screen():
            return call(shim, "capture-pane", "-p", "-t", pane)
        def wait(check):
            until = time.monotonic()+15
            while time.monotonic() < until:
                if check():
                    return
                time.sleep(.15)
            raise AssertionError(screen())
        def ready():
            view = screen()
            if "trust" in view.lower() and "enter" in view.lower():
                call(shim, "send-keys", "-t", pane, "Enter")
                time.sleep(.6)
                return False
            return ANSWER in view and "╰─" in view
        wait(ready)
        call(shim, "resize-window", "-t", pane, "-y", "12")
        time.sleep(.5)
        clock = ("import sys,runpy,time;t=time.time();time.time=lambda:t+172800;"
                 "sys.argv=sys.argv[1:];runpy.run_path(sys.argv[0],run_name='__main__')")
        def invoke(action, *args, advance=False):
            prefix = [sys.executable, "-I"]+(["-c", clock] if advance else [])
            return json.loads(call(*prefix, archive, action, pane, pid, *args))
        def park():
            return runner.park_idle(target)
        def denied(*args):
            try:
                invoke(*args, advance=True)
            except subprocess.CalledProcessError:
                return
            raise AssertionError("unexpected success")
        assert "Welcome to Kimi Code!" not in screen()
        def remote(*args, **kwargs):
            command = args[0]
            if " park " in command and "python3 -I " in command:
                command = command.replace("python3 -I ", "python3 -I -c "+shlex.quote(clock)+" ")
            return subprocess.run(["sh","-c",command], env=env, cwd=work, capture_output=True,
                                  input=kwargs.get("input_bytes"), timeout=15)
        runner = remote_hosts.SSHRunner({"id": controller})
        target = dict(pane_id=pane, pane_pid=pid, sleep_owner="kimi",
                      sleep_controller=controller, sleep_build=digest)
        directory = home/".local/share/tmuxweb/sleep"
        directory.mkdir(mode=0o700, parents=True, exist_ok=True)
        shutil.copyfile(archive, directory/archive.name)
        runner.run = remote
        for limit in (300, 500):
            data = runner.transcript(pane, limit, pane=dict(pane_pid=pid, path=str(work)))
            assert data["session_id"] == sid and data["messages"][-1]["text"] == ANSWER
        print("SSH Chat matched the live session at 300/500", flush=True)
        assert invoke("park", controller)["reason"] == "idle_window"
        denied("park", "1111111111111111")
        call(shim, "send-keys", "-t", pane, "-l", "draft")
        wait(lambda: "draft" in screen())
        result = park()
        assert result["phase"] == "awake" and "draft" in result["reason"], result
        call(shim, "send-keys", "-t", pane, "C-u")
        wait(lambda: "draft" not in screen())
        for cycle in range(2):
            before = kimi_presence.locate(home, str(work), pid)
            assert before[0] == sid
            answer = park()
            assert answer["phase"] == "parking", answer
            wait(lambda: "此对话已休眠" in screen())
            try:
                os.kill(int(before[2]), 0)
            except ProcessLookupError:
                pass
            else:
                raise AssertionError("worker remained active")
            denied("read", decoy.name, "500")
            data = invoke("read", sid, "500")
            assert data["session_id"] == sid and data["messages"][-1]["text"] == ANSWER
            with ThreadPoolExecutor(3) as pool:
                wakes = list(pool.map(lambda _: runner.wake_sleeping(target), range(3)))
            assert len({r["child"] for r in wakes}) == 1
            assert all(r["phase"] in ("restoring", "awake") for r in wakes)
            wait(lambda: runner.wake_sleeping(target)["phase"] == "awake")
            wait(lambda: "│ >" in screen())
            after = kimi_presence.locate(home, str(work), pid)
            assert after[0] == sid and after[2] != before[2]
            print("round", cycle+1, "exact session, private history, single wake verified", flush=True)
        assert invoke("input")["phase"] == "awake"
        assert park()["reason"] == "owner_refused"
    finally:
        subprocess.run([shim, "kill-server"], env=env, capture_output=True)


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as tmp, ThreadingHTTPServer(("127.0.0.1", 0), Model) as server:
        threading.Thread(target=server.serve_forever, daemon=True).start()
        run(str(Path(sys.argv[1]).absolute()), Path(tmp).resolve(), server.server_port)
