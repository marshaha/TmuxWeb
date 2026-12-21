from concurrent.futures import ThreadPoolExecutor
import json
import os
from pathlib import Path
import shlex
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

from tmuxweb import hermes_sleep as hs, snapshot_identity, sleep_owner, snapshots
from tmuxweb import snapshot_transport

SID = "local-" + "a" * 64
HINT = "Check yesterday's test results"
COMPOSER = "──────────────\n❯ \033[3m" + HINT + "\033[0m\n──────────────\n ☤ test"
FAKE = """import os,time,json,sys
from pathlib import Path
home=Path.home()
with (home/'runs').open("a") as log:
    print(json.dumps(sys.argv[1:]),file=log)
tty=os.ttyname(0).strip("/").replace("/","-")
sid=SID if "--resume" not in sys.argv else sys.argv[sys.argv.index("--resume")+1]
(home/".hermes/terminal-sessions"/("tty-"+tty)).write_text(json.dumps(dict(session_id=sid,cwd=str(home),ts=time.time())))
print("\\x1b[2J\\x1b[H"+COMPOSER+"\\x1b[2;3H",end="",flush=True)
time.sleep(120)
"""


class HermesSleepTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        home = self.root / ".hermes"
        (home / "terminal-sessions").mkdir(parents=True)
        locales = home / "hermes-agent/locales"
        locales.mkdir(parents=True)
        (locales / "en.yaml").write_text('tips:\n  placeholder:\n    p01: "' + HINT + '"\n')
        for ctx in (
            patch.dict(os.environ, HOME=str(self.root)),
            patch.object(snapshot_identity, "HOME", self.root),
        ):
            ctx.start()
            self.addCleanup(ctx.stop)
        self.db = db = sqlite3.connect(home / "state.db")
        self.addCleanup(db.close)
        db.executescript("""
        PRAGMA journal_mode=WAL;
        CREATE TABLE sessions(id,cwd,archived,parent_session_id,source,ended_at,last_activity_at);
        CREATE TABLE messages(id,role,content,timestamp,tool_calls,finish_reason,active,session_id);
        CREATE TABLE session_turn_leases(conversation_id,expires_at);
        CREATE TABLE compression_locks(session_id,expires_at);
        CREATE TABLE worker_executions(session_id,status);
        CREATE TABLE async_delegations(parent_session_id,origin_session_id,origin_ui_session_id,origin_session,state,delivery_state);
        """)
        db.execute("INSERT INTO sessions VALUES(?,?,0,'old-parent','cli',NULL,10)", (SID, str(self.root)))
        db.execute("INSERT INTO messages VALUES(1,'assistant','archived answer',10,NULL,'stop',1,?)", (SID,))
        db.commit()

    def test_database_vetoes_including_parent_wal_and_undelivered_results(self):
        def facts():
            return hs.database(SID, str(self.root), time.time())

        self.assertFalse(facts()["children"])
        for table, values in [
            ("session_turn_leases", ("old-parent", time.time() + 30)),
            ("compression_locks", (SID, time.time() + 50)),
            ("worker_executions", (SID, "running")),
            ("async_delegations", (SID, None, None, None, "completed", "pending")),
        ]:
            self.db.execute("INSERT INTO " + table + " VALUES(" + ",".join("?" * len(values)) + ")", values)
            self.db.commit()
            self.assertTrue(facts()["children"], table)
            self.db.execute("DELETE FROM " + table)
            self.db.commit()
        self.db.execute("UPDATE messages SET tool_calls='[1]'")
        self.db.commit()
        self.assertIsNone(facts()["completed"])
        self.assertFalse(hs.database(SID, "/other", time.time()))

    def test_editor_and_wake_identity(self):
        self.assertIs(hs.draft(COMPOSER, 2, 1), False)
        for screen in (
            COMPOSER.replace("\033[3m", ""),
            COMPOSER.replace(HINT, "approval required"),
            COMPOSER.replace("☤", "?"),
            COMPOSER.replace(HINT, "hello\nuser input"),
        ):
            self.assertIsNot(hs.draft(screen, 2, 1), False)
        self.assertTrue(hs.draft(COMPOSER, 3, 1))
        with patch.object(hs, "inspect", return_value=dict(session="other")):
            self.assertFalse(hs.verified_ready({}, dict(session=SID, phase="restoring"), None, SID))
        self.assertEqual(
            sleep_owner.without_resume("hermes", ["hermes", "--yolo", "-r", SID]), ["hermes", "--yolo"]
        )

    @unittest.skipUnless(shutil.which("tmux"), "requires private tmux")
    def test_roundtrip(self):
        self.roundtrip(remote=True)

    @unittest.skipUnless(shutil.which("tmux"), "requires private tmux")
    def test_local_owner(self):
        self.roundtrip(remote=False)

    def roundtrip(self, remote):
        from tmux_web import TmuxBackend, TmuxError

        root = self.root
        binary = shutil.which("tmux")
        shim = root / "tmux"
        shim.write_text(
            "#!/bin/sh\nexec " + shlex.join([binary, "-S", str(root / "sock"), "-f", "/dev/null"]) + ' "$@"\n'
        )
        shim.chmod(0o700)
        os.environ.update(
            TMUX_BIN=str(shim), TMUX_TMPDIR=str(root), PATH=str(root) + ":" + os.environ["PATH"]
        )
        for key in ("TMUX", "TMUX_PANE", "HERMES_HOME"):
            os.environ.pop(key, None)
        fake = root / "hermes"
        fake.write_text(
            "#!" + sys.executable + "\nSID=" + repr(SID) + "\nCOMPOSER=" + repr(COMPOSER) + "\n" + FAKE
        )
        fake.chmod(0o700)

        def tm(*args):
            return subprocess.check_output([str(shim), *args], cwd=root, text=True, timeout=4).rstrip("\n")

        archive = snapshots.launch_supervisor("test-controller", "hermes")

        def wait(predicate):
            until = time.monotonic() + 10
            while time.monotonic() < until:
                if predicate():
                    return
                time.sleep(0.08)
            self.fail("Timed out waiting for private fixture")

        supervisor = archive if remote else TmuxBackend.sleep_supervisor(["hermes", "--yolo"])
        pane = tm(
            "new-session",
            "-d",
            "-P",
            "-F",
            "#{pane_id}",
            "-c",
            str(root),
            *supervisor,
            str(fake),
            "--yolo",
            "--resume",
            SID
        )
        try:
            pid = tm("display-message", "-pt", pane, "#{pane_pid}")
            target = dict(id=pane, pane_pid=pid)

            def invoke(action, *args, advance=False):
                clock = "import sys,runpy,time;t=time.time();time.time=lambda:t+172800;sys.argv=sys.argv[1:];runpy.run_path(sys.argv[0],run_name='__main__')"
                prefix = [sys.executable, "-I"] + (["-c", clock] if advance else [])
                return json.loads(
                    subprocess.check_output(
                        [*prefix, archive[2], action, pane, pid, *args], cwd=root, text=True, timeout=8
                    )
                )

            wait(lambda: (root / "runs").exists() and "☤" in tm("capture-pane", "-pt", pane))
            owner = sleep_owner.exchange(target, "status")
            self.assertEqual(hs.inspect(target, owner, tm).get("session"), SID, hs.inspect(target, owner, tm))
            if remote:
                self.assertEqual(invoke("park", "test-controller")["reason"], "idle_window")
            else:
                backend = TmuxBackend()
                target.update(sleep_session=SID, sleep_owner="hermes", path=str(root))

                def checked(*args, **kwargs):
                    self.assertIn(args[0], ("display-message", "capture-pane"))
                    return tm(*args)

                backend._run = checked
                args = dict(
                    child=owner["child"],
                    activity=int(tm("display-message", "-pt", pane, "#{window_activity}")),
                )
                self.assertEqual(
                    sleep_owner.exchange(target, "park", session=SID, **args)["phase"], "parking"
                )
                wait(lambda: sleep_owner.exchange(target, "status")["phase"] == "asleep")
                self.assertEqual(
                    backend.transcript(pane, 1, pane=target)["messages"][-1]["text"], "archived answer"
                )
                with self.assertRaises(TmuxError):
                    backend.send_key(pane, "Enter", pane=target)
                wait(lambda: backend.wake_sleeping(target)["phase"] == "awake")
                self.assertEqual(len((root / "runs").read_text().splitlines()), 2)
                return
            self.assertEqual(
                sleep_owner.exchange(
                    target,
                    "park",
                    session="wrong-session",
                    child=owner["child"],
                    activity=int(tm("display-message", "-pt", pane, "#{window_activity}")),
                )["phase"],
                "awake",
            )
            answer = invoke("park", "test-controller", advance=True)
            self.assertEqual(answer["phase"], "parking", answer)
            wait(lambda: sleep_owner.exchange(target, "status")["phase"] == "asleep")
            self.assertEqual(invoke("read", SID, "10")["messages"][-1]["text"], "archived answer")
            with ThreadPoolExecutor(3) as pool:
                list(pool.map(lambda _: invoke("wake"), range(3)))
            wait(lambda: invoke("wake")["phase"] == "awake")
            self.assertEqual(
                [json.loads(l) for l in (root / "runs").read_text().splitlines()],
                [["--yolo", "--resume", SID]] * 2,
            )
            self.assertEqual(tm("display-message", "-pt", pane, "#{@tmuxweb_sleep}"), "hermes/")
            # A simultaneous input reserves the child. Even an expired idle
            # window may not release it while the writer is active.
            self.assertEqual(sleep_owner.exchange(target, "input")["phase"], "awake")
            self.assertEqual(invoke("park", "test-controller", advance=True)["phase"], "awake")
            # The temporary snapshot runner is gone by the time the restored CLI runs.
            info = snapshot_transport.run(None, dict(action="save", label="fixture"))
            self.assertEqual(info["bound"], 1)
            tm("new-session", "-d", "-s", "other")
            name = tm("display-message", "-pt", pane, "#{session_name}")
            tm("kill-session", "-t", "=" + name)
            result = snapshot_transport.run(
                None, dict(action="restore", id=info["id"], sessions=[name], confirm=True)
            )
            self.assertEqual(result["results"][0]["status"], "created", result)
            new = result["results"][0]["mapping"][0]["new"]
            wait(lambda: tm("display-message", "-pt", new, "#{@tmuxweb_sleep}") == "hermes/")
            wait(lambda: len((root / "runs").read_text().splitlines()) == 3)
        finally:
            subprocess.run([str(shim), "kill-server"], capture_output=True)
