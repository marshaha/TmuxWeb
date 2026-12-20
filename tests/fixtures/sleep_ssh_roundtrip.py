"""Private tmux/CLI fixtures for the SSH sleep archive, also runnable on macOS."""
from concurrent.futures import ThreadPoolExecutor
import json
import os
from pathlib import Path
import shlex
import shutil
import subprocess
import sys
import tempfile
import time


def run(archive, tmux):
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp).resolve()
        archive = str(Path(archive).resolve())
        env = dict(os.environ, HOME=str(root), TMUX_TMPDIR=str(root))
        env.pop("TMUX", None)
        env.pop("TMUX_PANE", None)
        shim = root / "tmux"
        shim.write_text("#!/bin/sh\nexec " + shlex.quote(tmux) + " -S " + shlex.quote(str(root/"sock")) + ' "$@"\n')
        shim.chmod(0o700)
        env["TMUX_BIN"] = str(shim)
        def call(*args):
            return subprocess.check_output(args, env=env, cwd=root, text=True, stderr=subprocess.PIPE, timeout=12).strip()
        sid = "session_12345678-1234-1234-1234-123456789012"
        agent = root/"kimi"
        agent.write_text("#!"+sys.executable+"\nimport os,sys,time\nfrom pathlib import Path\n"
                         "with Path('runs').open('a') as f: print(repr(sys.argv[1:]),file=f)\n"
                         "print(" + repr("\n".join(["│  ▐█▛█▛█▌  Welcome to Kimi Code! │", "│ Directory: "+str(root)+" │",
                             "│ Session: "+sid+" │","│ Model: demo │","│ Version: demo │","╭────────────────╮","│ ›              │","╰────────────────╯"])) + ",flush=True)\n"
                         "time.sleep(120)\n")
        agent.chmod(0o700)
        directory = root/".kimi-code"/"sessions"/"wd_123"/sid
        wire = directory/"agents/main/wire.jsonl"
        wire.parent.mkdir(parents=True)
        (directory/"state.json").write_text(json.dumps(dict(id=sid,cwd=str(root),agents={"main":{}})))
        row=dict(type="agent.message.appended",message=dict(meta=dict(source="llm"),message=dict(role="assistant",content="archived answer")))
        wire.write_text(json.dumps(row)+"\n"+json.dumps(dict(type="prompt.completed"))+"\n")
        controller = "1234567890abcdef"
        pane = call(str(shim),"-f","/dev/null","new-session","-d","-P","-F","#{pane_id}","-c",str(root),
                    sys.executable,"-I",archive,"own",controller,"kimi",'["--session","{session_id}"]',str(agent))
        try:
            pid = call(str(shim),"display-message","-pt",pane,"#{pane_pid}")
            def wait(check):
                end=time.monotonic()+10
                while time.monotonic()<end:
                    if check():
                        return
                    time.sleep(.05)
                raise AssertionError("private sleep fixture timed out")
            wait(lambda: (root/"runs").exists())
            # Advance only the short-lived probe's clock. Production keeps its full 24h gate.
            clock = "import sys,runpy,time;t=time.time();time.time=lambda:t+172800;sys.argv=sys.argv[1:];runpy.run_path(sys.argv[0],run_name='__main__')"
            def invoke(action,*args,advance=False):
                prefix=[sys.executable,"-I"]+(["-c",clock] if advance else [])
                return json.loads(call(*prefix,archive,action,pane,pid,*args))
            assert invoke("park",controller)["phase"]=="awake"
            assert invoke("park",controller,"0")["reason"]=="idle_window"
            try:
                invoke("park","1111111111111111",advance=True)
            except subprocess.CalledProcessError:
                pass
            else:
                raise AssertionError("wrong controller parked a pane")
            answer=invoke("park",controller,advance=True)
            assert answer["phase"]=="parking", answer
            wait(lambda: "此对话已休眠" in call(str(shim),"capture-pane","-p","-t",pane))
            data=invoke("read",sid,"500")
            assert data["session_id"]==sid and data["messages"][-1]["text"]=="archived answer"
            with ThreadPoolExecutor(3) as pool:
                wakes = list(pool.map(lambda _: invoke("wake"), range(3)))
            assert all(r["phase"] in ("restoring","awake") for r in wakes)
            wait(lambda: len((root/"runs").read_text().splitlines())==2)
            assert invoke("wake")["phase"]=="awake"
            assert (root/"runs").read_text().splitlines()[1]==repr(["--session",sid])
            print("SSH sleep fixture passed: recent/foreign controller held, stale CLI released, native history read, exact session resumed")
        finally:
            subprocess.run([str(shim),"kill-server"],env=env,capture_output=True)


if __name__ == "__main__":
    run(sys.argv[1],sys.argv[2] if len(sys.argv)>2 else shutil.which("tmux"))
