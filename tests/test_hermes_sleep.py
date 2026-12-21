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
(Path(os.environ.get("HERMES_HOME",home/".hermes"))/"terminal-sessions"/("tty-"+tty)).write_text(json.dumps(dict(session_id=sid,cwd=os.getcwd(),ts=time.time())))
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

    @unittest.skipUnless(Path("/proc/self/stat").is_file(), "Linux process identity")
    def test_gateway_command_blocks_sleep_for_family_only_not_wake(self):
        checkpoint = self.root/".hermes/processes.json"
        ticks = int(Path("/proc/self/stat").read_bytes().rsplit(b")", 1)[1].split()[19])
        row = dict(parent_session_id="old-parent", pid_scope="host", pid=os.getpid(),
                   host_start_time=ticks, command="private")
        def check(**changes):
            checkpoint.write_text(json.dumps([dict(row, **changes)]))
            return hs.database(SID, str(self.root), time.time())
        self.assertEqual(check()["reason"], "hermes_background")
        self.assertTrue(check(parent_session_id=SID)["children"])
        self.assertFalse(check(parent_session_id=SID+"x")["children"])
        self.assertFalse(check(host_start_time=ticks+1)["children"])
        self.assertEqual(check(pid_scope="sandbox")["reason"], "hermes_background_unknown")
        self.assertIsNone(check(pid=True)["children"])
        self.assertIsNone(check(host_start_time=None)["children"])
        self.assertEqual(hs.database(SID, str(self.root), time.time(), ready=True), {"session": SID})

    def test_process_checkpoint_bad_data_is_never_idle(self):
        home = self.root/".hermes"
        checkpoint = home/"processes.json"
        for raw in ("{", "{}", "[null]", "[{}]", " "*(2*1024*1024)+"[]"):
            checkpoint.write_text(raw)
            self.assertIsNone(hs.background_processes(home, {SID}))
        checkpoint.unlink()
        checkpoint.symlink_to(home/"state.db")
        self.assertIsNone(hs.background_processes(home, {SID}))

    def test_legacy_database_cannot_certify_no_workers(self):
        self.db.execute("DROP TABLE worker_executions")
        self.db.commit()
        facts = hs.database(SID, str(self.root), time.time())
        self.assertEqual(facts["reason"], "hermes_workers_unknown")
        self.assertIsNone(facts["children"])
        self.assertEqual(hs.database(SID, str(self.root), time.time(), ready=True)["session"], SID)
        self.db.execute("INSERT INTO session_turn_leases VALUES(?,?)", (SID, time.time()+30))
        self.db.commit()
        self.assertTrue(hs.database(SID, str(self.root), time.time())["children"])

    def test_bot_draft_requires_bound_profile_and_italic_hint_at_edge(self):
        profile = self.root/("tmuxweb-"+"a"*24+"-"+"b"*12)
        prefix = profile.name+" "
        cursor = len(prefix)+2
        def editor(hint, extra=0):
            edge = "─"*(cursor+len(hint)+extra)
            return edge+"\n"+prefix+"❯ \033[3m"+hint+"\033[0m\n"+edge+"\n ☤ test"
        clipped = editor(HINT[:18])
        self.assertIs(hs.draft(clipped, cursor, 1, profile=profile), False)
        self.assertIs(hs.draft(editor(HINT), cursor, 1, profile=profile), False)
        self.assertIs(hs.draft(clipped, cursor, 1, profile=self.root), None)
        self.assertIs(hs.draft(clipped, cursor+1, 1, profile=profile), True)
        self.assertIs(hs.draft(clipped.replace("\033[3m",""), cursor, 1, profile=profile), True)
        self.assertIsNone(hs.draft(editor(HINT[:18],1),cursor,1,profile=profile))

    @unittest.skipUnless(hasattr(time, "CLOCK_BOOTTIME"), "Linux takeover")
    def test_legacy_requires_database_handle_live_turns_and_no_breadcrumb(self):
        from tmuxweb import sleep_adoption as adoption
        from unittest.mock import Mock
        proc = self.root/"proc"
        home = self.root/".hermes"
        (proc/"23/fd").mkdir(parents=True)
        (proc/"23/cwd").symlink_to(self.root)
        pane = dict(id="%17",pane_pid="22",path=str(self.root))
        tm = Mock()
        self.db.execute("ALTER TABLE sessions ADD COLUMN end_reason")
        self.db.execute("UPDATE sessions SET last_activity_at=?",(time.time(),))
        self.db.commit()
        def probe():
            return adoption.older_hermes(tm,pane,home,proc)
        with (patch.object(adoption.hermes_forms,"foreground_cli",return_value=("/dev/pts/1","23","1",[])),
              patch.object(snapshot_identity.Native,"screen_id",return_value=SID) as screen):
            self.assertFalse(probe()[1])
            (proc/"23/fd/8").symlink_to(home/"state.db")
            self.assertEqual(probe()[1]["session_id"], SID)
            screen.return_value=None
            self.assertFalse(probe()[1])
            screen.return_value=SID
            self.db.execute("UPDATE sessions SET ended_at=1,end_reason='agent_close'")
            self.db.commit()
            self.assertFalse(probe()[1])
            self.db.execute("UPDATE sessions SET end_reason='startup_orphan_reap'")
            self.db.commit()
            self.assertEqual(probe()[1]["session_id"], SID)
            (home/"terminal-sessions/tty-dev-pts-1").write_text("{}")
            self.assertEqual(probe()[0],"hermes_conflict")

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

    @unittest.skipUnless(shutil.which("tmux"), "requires private tmux")
    def test_bot_native_profile_roundtrip(self):
        self.roundtrip(remote=False, bot=True)

    @unittest.skipUnless(shutil.which("tmux") and Path("/proc/self/stat").exists(), "requires Linux tmux")
    def test_explicit_takeover_and_guarded_resume(self):
        self.roundtrip(remote=False, bot=True, adopt=True)

    def roundtrip(self, remote, bot=False, adopt=False):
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
        cwd = root
        if bot:
            from tmuxweb import bot_home
            ident, chat = "a"*24, "b"*24
            cwd = bot_home.chat_path(ident, chat)
            cwd.mkdir(parents=True)
            base = bot_home.directory(ident)
            (base/"bot.json").write_text(json.dumps(dict(id=ident,agent="hermes",name="fake")))
            profile = root/".hermes/profiles"/("tmuxweb-"+ident+"-12345678")
            (profile/"terminal-sessions").mkdir(parents=True)
            (base/".hermes").symlink_to(profile)
            with sqlite3.connect(profile/"state.db") as other:
                self.db.backup(other)
                other.execute("UPDATE sessions SET cwd=?", (str(cwd),))
            self.db.execute("DELETE FROM messages")
            self.db.commit()
            os.environ["HERMES_HOME"] = str(profile)
        fake = root / (".local/bin/hermes" if adopt else "hermes")
        fake.parent.mkdir(exist_ok=True, parents=True)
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
        if adopt:
            supervisor = []
        pane = tm(
            "new-session",
            "-d",
            "-P",
            "-F",
            "#{pane_id}",
            "-c",
            str(cwd),
            *supervisor,
            str(fake),
            "--yolo",
            "--resume",
            SID
        )
        try:
            pid = tm("display-message", "-pt", pane, "#{pane_pid}")
            target = dict(id=pane, pane_pid=pid)
            if bot:
                target["bot_chat"] = ident + "/" + chat
                tm("set-option", "-p", "-t", pane, "@tmuxweb_bot_chat", target["bot_chat"])

            def invoke(action, *args, advance=False):
                clock = "import sys,runpy,time;t=time.time();time.time=lambda:t+172800;sys.argv=sys.argv[1:];runpy.run_path(sys.argv[0],run_name='__main__')"
                prefix = [sys.executable, "-I"] + (["-c", clock] if advance else [])
                return json.loads(
                    subprocess.check_output(
                        [*prefix, archive[2], action, pane, pid, *args], cwd=root, text=True, timeout=8
                    )
                )

            wait(lambda: (root / "runs").exists() and "☤" in tm("capture-pane", "-pt", pane))
            if adopt:
                from tmuxweb import sleep_adoption
                backend = TmuxBackend()
                backend._run = lambda *args, **kwargs: tm(*args)
                backend.needs_input_many = lambda panes: {}
                original = backend.validate_pane(pane)
                with patch("tmuxweb.sleep_adoption.agent_catalog.probe_local",
                           return_value=[dict(name="hermes",path=str(fake))]):
                    reasons, plan = sleep_adoption.probe(backend, original, "hermes", now=time.time()+172800,
                        last_visit=None, foreground=False, queued=False, delegated=False, waiting=False)
                self.assertEqual(reasons, [])
                self.assertFalse((root/"runs").read_text().count("--yolo") > 1)
                now = int(time.time())
                revision = sleep_adoption.revision(b"secret", plan, now)
                self.assertFalse(sleep_adoption.matches(b"secret", plan, revision, now+301))
                self.assertFalse(sleep_adoption.matches(b"secret", dict(plan, sid="changed"), revision, now))
                tm("set-option", "-p", "-t", pane, "@tmuxweb_sleep", "hermes/")
                from tmuxweb import pane_restart
                with self.assertRaisesRegex(pane_restart.RestartResumeError, "已变化"):
                    sleep_adoption.execute(backend, plan, timeout=1)
                tm("set-option", "-pu", "-t", pane, "@tmuxweb_sleep")
                current = sleep_adoption.execute(backend, plan, timeout=8)
                self.assertNotEqual(current["pane_pid"], pid)
                self.assertEqual(json.loads((root/"runs").read_text().splitlines()[1]), ["--yolo","--resume",SID])
                return
            owner = sleep_owner.exchange(target, "status")
            self.assertEqual(hs.inspect(target, owner, tm).get("session"), SID, hs.inspect(target, owner, tm))
            if bot:
                mismatch = dict(owner, profile_id=[1,2])
                self.assertEqual(hs.inspect(target, mismatch, tm)["reason"], "profile_mismatch")
            if remote:
                self.assertEqual(invoke("park", "test-controller")["reason"], "idle_window")
            else:
                backend = TmuxBackend()
                target.update(sleep_session=SID, sleep_owner="hermes", path=str(cwd))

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
