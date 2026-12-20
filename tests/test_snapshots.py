import json
import os
from pathlib import Path
import shlex
import shutil
import subprocess
import time
import tempfile
import unittest
from unittest.mock import patch

from tmuxweb import snapshots as snap, snapshot_identity as native, snapshot_transport


class Snapshots(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.home = Path(directory.name)
        env = patch.dict(os.environ)
        env.start()
        self.addCleanup(env.stop)
        for p in (patch.object(native, "HOME", self.home), patch.object(snap, "ROOT", self.home)):
            p.start()
            self.addCleanup(p.stop)

    def test_manual_retained_history_and_one_restore_per_boot(self):
        shell = dict(agent="shell", sid="", evidence="shell")
        with (
            patch.object(snap, "inspect", return_value=[dict(name="foo", panes=[shell])]),
            patch.object(snap, "boot", return_value="boot1") as boot,
            patch.object(snap, "scheduler") as job,
            patch.object(snap, "restore", return_value=[{"name": "foo", "status": "created"}]) as restore,
        ):
            manual = snap.save("keep")
            snap.action(dict(action="configure", confirm=True, recover=True, interval=15))
            cfg = snap.policy()
            job.assert_called_once_with(15)
            boot.return_value = "boot2"
            snap.tick()
            for _ in range(15):
                snap.tick()
            restore.assert_called_once_with(snap.load(cfg["latest"]), [], auto=True)
            self.assertEqual(len(snap.documents()), 14)
            self.assertEqual(snap.policy()["before_boot"], cfg["latest"])
            self.assertEqual(snap.load(manual["id"])["label"], "keep")
            snap.action(dict(action="configure", confirm=True, interval=0))
            self.assertTrue(snap.tick()["disabled"])
            with self.assertRaises(ValueError):
                snap.action(dict(action="delete", id=manual["id"]))
            with self.assertRaises(ValueError):
                snap.action(dict(action="delete", id="../", confirm=True))

    def test_verified_kimi_backup_requires_same_cwd_and_live_record(self):
        sid = "session_123456789"
        session = self.home / ".kimi-code/sessions/wd_abc" / sid
        path = session / "agents/main/wire.jsonl"
        path.parent.mkdir(parents=True)
        path.write_text('{"example":true}\n')
        (session / "state.json").write_text(json.dumps(dict(id=sid, cwd=str(self.home))))
        row = dict(agent="kimi", sid=sid, cwd=str(self.home), label="", title="first", evidence="screen")
        groups = [dict(name="one", panes=[row])]
        with (
            patch.object(snap, "inspect", return_value=groups),
            patch.object(snap, "boot", return_value="boot"),
            patch.object(snap, "inventory", return_value=[]),
            patch.object(native.Native, "processes"),
            patch.object(shutil, "which", return_value="/bin/kimi"),
        ):
            info = snap.save("backup", backup=True)
            doc = snap.load(info["id"])
            self.assertEqual(
                (snap.directory(info["id"]) / "records" / path.relative_to(self.home)).read_bytes(),
                path.read_bytes(),
            )
            self.assertFalse(snap.plan(doc)[0]["problem"])
            self.assertTrue(snap.plan(doc, auto=True)[0]["problem"])
            self.assertEqual(snap.launch(row), ["/bin/kimi", "--session", sid])
            self.assertIsNone(native.Native().path("kimi", sid, "/wrong"))
            path.unlink()
            self.assertTrue(snap.plan(doc)[0]["problem"])

    def test_scheduler_writes_user_jobs_only_and_uninstalls(self):
        import plistlib
        import zipfile

        with (
            patch.object(Path, "home", return_value=self.home),
            patch.object(snap.subprocess, "run") as run,
            patch.object(shutil, "which", return_value="systemctl"),
            patch.object(snap.sys, "platform", "darwin"),
        ):
            run.return_value.returncode = 0
            snap.scheduler(15)
            plist = self.home / "Library/LaunchAgents/io.tmuxweb.snapshots.plist"
            job = plistlib.loads(plist.read_bytes())
            self.assertEqual(job["StartInterval"], 900)
            self.assertEqual(job["ProgramArguments"][-1], "tick")
            self.assertTrue(zipfile.is_zipfile(job["ProgramArguments"][-2]))
            snap.scheduler(0)
            self.assertFalse(plist.exists())
            with patch.object(snap.sys, "platform", "linux"):
                snap.scheduler(5)
                folder = self.home / ".config/systemd/user"
                timer = folder / "tmuxweb-snapshots.timer"
                self.assertIn("OnUnitActiveSec=5min", timer.read_text())
                self.assertIn("snapshot.pyz", (folder / "tmuxweb-snapshots.service").read_text())
                snap.scheduler(0)
                self.assertFalse(timer.exists())

    def test_remote_bundle_parameters_are_data(self):
        from unittest.mock import Mock

        runner = Mock()
        runner.run.return_value = subprocess.CompletedProcess([], 0, b'{"items":[]}')
        payload = dict(action="save", label="'; hello $(id)")
        self.assertEqual(snapshot_transport.run(runner, payload), dict(items=[]))
        self.assertEqual(json.loads(shlex.split(runner.run.call_args.args[0])[-1]), payload)
        self.assertTrue(runner.run.call_args.kwargs["input_bytes"].startswith(b"PK"))

    @unittest.skipUnless(shutil.which("tmux"), "requires tmux")
    def test_isolated_socket_restore_layout_and_conflicts(self):
        sock = str(self.home / "fixture.sock")
        binary = shutil.which("tmux")
        script = self.home / "private-tmux"
        script.write_text(
            "#!/bin/sh\nexec " + shlex.join([binary, "-S", sock, "-f", "/dev/null"]) + ' "$@"\n'
        )
        script.chmod(0o700)

        def tm(*args):
            return subprocess.check_output([str(script), *args], text=True).strip()

        def run(action, **kw):
            return snapshot_transport.run(None, dict(action=action, **kw))

        with patch.dict(
            os.environ, HOME=str(self.home), TMUX_BIN=str(script), SHELL="/bin/sh", TMUX_TMPDIR=str(self.home)
        ):
            sid = "session_12345678-0000-4000-8000-123456789abc"
            session = self.home / ".kimi-code/sessions/wd_abc" / sid
            path = session / "agents/main/wire.jsonl"
            path.parent.mkdir(parents=True)
            path.write_text('{"example":true}\n')
            (session / "state.json").write_text(json.dumps(dict(id=sid, cwd=str(self.home))))
            fake = self.home / "kimi"
            fake.write_text('#!/bin/sh\nprintf "%s\\n" "$@" > "$HOME/args"\nexec sleep 60\n')
            fake.chmod(0o700)
            os.environ["PATH"] = str(self.home) + os.pathsep + os.environ["PATH"]
            tm("new-session", "-d", "-s", "sandbox", "-n", "first", "-c", str(self.home))
            try:
                tm("split-window", "-dh", "-t", "sandbox", "-c", str(self.home))
                tm("new-window", "-d", "-t", "sandbox:4", "-n", "two", "-c", str(self.home))
                tm("set-option", "-p", "-t", "sandbox:4", "@tmuxweb_name", "name")
                tm("set-option", "-p", "-t", "sandbox:4", "@tmuxweb_sleep", "kimi/" + sid)
                fmt = "#{window_index} #{window_name} #{pane_index} #{pane_current_path} #{@tmuxweb_name}"
                before = tm("list-panes", "-a", "-F", fmt)
                self.assertEqual(len(run("inspect")["groups"]), 1)
                saved = run("save", label="one")
                self.assertEqual(saved["panes"], 3)
                self.assertEqual(saved["bound"], 1)
                key = saved["id"]
                self.assertTrue(run("plan", id=key)["groups"][0]["problem"])
                tm("new-session", "-d", "-s", "keep")
                tm("kill-session", "-t", "sandbox")
                result = run("restore", id=key, sessions=["sandbox"], confirm=True)["results"][0]
                self.assertEqual(result["status"], "created", result)
                self.assertEqual(tm("list-panes", "-s", "-t", "sandbox", "-F", fmt), before)
                args = self.home / "args"
                for _ in range(50):
                    if args.is_file() and args.stat().st_size:
                        break
                    time.sleep(.02)
                self.assertEqual(args.read_text().splitlines(), ["--session",sid])
                again = run("restore", id=key, sessions=["sandbox"], confirm=True)
                self.assertEqual(again["results"][0]["status"], "skipped")
                self.assertEqual(run("delete", id=key, confirm=True)["deleted"], key)
            finally:
                subprocess.run([str(script), "kill-server"], check=False)
