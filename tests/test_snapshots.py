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

    def test_manual_limits_rotate_independently_after_successful_publication(self):
        row = dict(agent="hermes", sid="sid", evidence="screen")
        with (
            patch.object(snap, "inspect", return_value=[dict(name="work", panes=[row])]),
            patch.object(snap, "boot", return_value="boot"),
            patch.object(snap, "backup_files") as copy,
            patch.object(snap, "scheduler"),
        ):
            def ids():
                return {s["id"] for s in snap.documents()}

            self.assertEqual(snap.action({"action": "list"})["retention"], {"layout": 10, "history": 5})
            auto = snap.save(auto=True)["id"]
            layouts = [snap.save()["id"] for _ in range(12)]
            histories = [snap.save(backup=True)["id"] for _ in range(7)]
            self.assertEqual(ids(), {auto, *layouts[-10:], *histories[-5:]})
            snap.action(dict(action="retention", backup=True, keep=2))
            snap.action(dict(action="configure", confirm=True, interval=0))
            self.assertEqual(snap.retention(), {"layout": 10, "history": 2})
            self.assertEqual(len(ids()), 16)
            copy.side_effect = OSError("disk full")
            with self.assertRaises(OSError):
                snap.save(backup=True, keep=1)
            self.assertEqual(snap.retention()["history"], 2)
            self.assertEqual(ids(), {auto, *layouts[-10:], *histories[-5:]})
            copy.side_effect = None
            history = snap.save(backup=True)["id"]
            self.assertEqual(ids(), {auto, *layouts[-10:], histories[-1], history})
            with patch.object(snap.time, "time", return_value=1700000000):
                layout = snap.action(dict(action="save", keep=1))["id"]
            self.assertEqual(ids(), {auto, layout, histories[-1], history})
            self.assertEqual(snap.retention(), {"layout": 1, "history": 2})

    def test_snapshot_limits_reject_invalid_counts_before_any_save(self):
        from tmux_web import SnapshotRequest

        for value in (True, False, 1.5, 0, -1, 1001, "5"):
            with self.assertRaises(ValueError):
                SnapshotRequest(action="save", keep=value)
            with self.assertRaises(ValueError):
                snap.action(dict(action="retention", keep=value))
        with self.assertRaises(ValueError):
            SnapshotRequest(action="retention")
        self.assertEqual(snap.retention(), {"layout": 10, "history": 5})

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
            restore.assert_called_once_with(snap.load(cfg["latest"]), [], auto=True, controller="")
            self.assertEqual(len(snap.documents()), 3)  # manual + boot1 auto + boot2 auto, unchanged ticks dedupe
            self.assertEqual(snap.policy()["before_boot"], cfg["latest"])
            self.assertEqual(snap.load(manual["id"])["label"], "keep")
            snap.action(dict(action="configure", confirm=True, interval=0))
            self.assertTrue(snap.tick()["disabled"])
            with self.assertRaises(ValueError):
                snap.action(dict(action="delete", id=manual["id"]))
            with self.assertRaises(ValueError):
                snap.action(dict(action="delete", id="../", confirm=True))

    def test_auto_snapshot_dedupes_unchanged_same_boot(self):
        row = dict(pane="%1", window=0, title="t", active=True, index=0,
                   focus=True, cwd="/tmp", layout="abcd,80x24,0,0,1",
                   width=80, height=24, label="", agent="shell", sid="",
                   evidence="shell")
        groups = [dict(name="work", panes=[row])]
        with patch.object(snap, "inspect", return_value=groups), \
                patch.object(snap, "boot", return_value="boot1") as boot:
            first = snap.save(auto=True)
            again = snap.save(auto=True)
            self.assertEqual(again["id"], first["id"])
            self.assertTrue(again["deduped"])
            self.assertGreaterEqual(again["at"], first["at"])
            self.assertEqual(len(snap.documents()), 1)
            # Manual (even unlabeled) and backup stay separate.
            manual = snap.save()
            self.assertNotEqual(manual["id"], first["id"])
            # Meaningful change publishes a new package.
            row2 = dict(row, cwd="/var")
            with patch.object(snap, "inspect",
                              return_value=[dict(name="work", panes=[row2])]):
                changed = snap.save(auto=True)
            self.assertNotEqual(changed["id"], first["id"])
            # Never dedupe across boots.
            boot.return_value = "boot2"
            with patch.object(snap, "inspect",
                              return_value=[dict(name="work", panes=[row2])]):
                rebooted = snap.save(auto=True)
            self.assertNotEqual(rebooted["id"], changed["id"])
            # Corrupt head fails open with a fresh package.
            (snap.directory(rebooted["id"]) / "snapshot.json").write_text("{bad")
            fresh = snap.save(auto=True)
            self.assertNotIn("deduped", fresh)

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
            with patch.dict(os.environ, TMUX_WEB_AUTO_HIBERNATE="1"):
                command = snap.launch(row, "1234567890abcdef")
                self.assertEqual(command[-3:], ["/bin/kimi", "--session", sid])
                self.assertEqual(command[-7:-4], ["own", "1234567890abcdef", "kimi"])
            with patch.dict(os.environ, TMUX_WEB_AUTO_HIBERNATE="0"):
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

    def test_two_recent_questions_match_short_answers_and_reject_duplicate_siblings(self):
        questions = [
            "确认目录下有几个完整的对话文件以及各自对应的名称",
            "现在将其中第二个工作目录的测试结果进行单独汇总",
        ]
        messages = [
            dict(role=role, text=text)
            for question in questions
            for role, text in (("user", question), ("assistant", "好"))
        ]
        lines = [
            json.dumps(
                dict(
                    type="context.append_message", message=dict(id=str(i), role=m["role"], content=m["text"])
                )
            )
            for i, m in enumerate(messages)
        ]

        def make(sid):
            d = self.home / ".kimi-code/sessions/wd_one" / sid
            (d / "agents/main").mkdir(parents=True)
            (d / "agents/main/wire.jsonl").write_text("\n".join(lines))
            (d / "state.json").write_text(json.dumps(dict(id=sid, cwd=str(self.home))))

        make("session_first")
        screen = "\n好\n".join(questions)
        resolver = native.Native()
        self.assertEqual(resolver.screen_id("kimi", str(self.home), screen), "session_first")
        self.assertFalse(resolver.screen_id("kimi", str(self.home), "".join(reversed(questions))))
        self.assertFalse(resolver.screen_id("kimi", str(self.home), questions[0]))
        self.assertEqual(resolver.screen_budget, 31)
        make("session_second")
        self.assertIsNone(native.Native().screen_id("kimi", str(self.home), screen))

    def test_scrolled_prompt_only_allows_two_distinct_recent_replies(self):
        replies = ["a" * 40, "b" * 40]
        msgs = [dict(role="assistant", text=t) for t in replies]
        self.assertTrue(native.matches_turns(native.recent_turns(msgs), "".join(replies)))
        self.assertFalse(native.matches_turns(native.recent_turns(msgs), "".join(reversed(replies))))
        self.assertFalse(native.matches_turns(native.recent_turns(msgs + [msgs[-1]]), "".join(replies)))
        msgs.append(dict(role="user", text="请继续"))
        self.assertFalse(native.matches_turns(native.recent_turns(msgs), "".join(replies)))

    def test_exit_hint_is_only_a_manual_candidate_with_a_real_session(self):
        sid = "12345678-0000-4000-8000-123456789abc"
        for cmd in ("codex resume", "kimi --session", "claude --resume", "hermes -r"):
            self.assertEqual(native.exit_hint(cmd + " " + sid), (cmd.split()[0], sid))
        self.assertIsNone(native.exit_hint("codex resume " + sid + "; touch x"))
        self.assertIsNone(native.exit_hint("codex resume " + sid + "\nclaude --resume " + sid))
        footer = "To continue this session, run codex resume " + sid + "\n$ "
        row = dict(command="zsh", dead=False, bot=False, sleep="", pid="10", cwd=str(self.home))
        resolver = native.Native()
        with patch.object(resolver, "path", return_value=None):
            self.assertEqual(resolver.identify(row, lambda: footer, True)[0], "shell")
        with patch.object(resolver, "path", return_value=Path("record")):
            self.assertEqual(resolver.identify(row, lambda: footer, True), ("codex", sid, "exit"))
            self.assertEqual(resolver.identify(row, lambda: footer, False)[0], "shell")
        self.assertIn("exit", native.MANUAL)

    def test_hermes_sqlite_fallback_without_tty_record(self):
        import sqlite3

        path = self.home / ".hermes/state.db"
        path.parent.mkdir()
        db = sqlite3.connect(path)
        self.addCleanup(db.close)
        db.executescript(
            "CREATE TABLE sessions(id,cwd); CREATE TABLE messages(id,session_id,role,content,active);"
        )
        db.execute("INSERT INTO sessions VALUES('local-123456',?)", (str(self.home),))
        db.execute(
            "INSERT INTO messages VALUES(1,'local-123456','user','verify the deployment on the other server',1)"
        )
        db.execute(
            "INSERT INTO messages VALUES(2,'local-123456','assistant','release already deployed successfully',1)"
        )
        db.commit()
        resolver = native.Native()
        resolver.table = {"10": ("1", "hermes")}
        row = dict(
            command="hermes", dead=False, bot=False, sleep="", pid="10", cwd=str(self.home), tty="/dev/test"
        )
        screen = "verify the deployment on the other server\nrelease already deployed successfully"
        self.assertEqual(resolver.identify(row, lambda: screen, True), ("hermes", "local-123456", "screen"))

    def test_codex_and_claude_search_in_original_message_order(self):
        sid = "12345678-0000-4000-8000-123456789abc"
        cwd = str(self.home)
        messages = [
            ("user", "please check the latest status of the operator"),
            ("assistant", "the scheduled job succeeded at the expected time"),
        ]
        screen = "\n".join(text for _, text in messages)
        codex = self.home / ".codex/sessions/2026/01/01" / ("rollout-date-" + sid + ".jsonl")
        claude = self.home / ".claude/projects/test" / (sid + ".jsonl")
        codex.parent.mkdir(parents=True)
        claude.parent.mkdir(parents=True)
        rows = [dict(type="session_meta", payload=dict(cwd=cwd, id=sid))]
        rows.extend(
            dict(type="response_item", payload=dict(type="message", role=r, content=t)) for r, t in messages
        )
        codex.write_text("".join(json.dumps(row) + "\n" for row in rows))
        claude.write_text(
            "".join(
                json.dumps(dict(type=r, uuid=r, sessionId=sid, cwd=cwd, message=dict(content=t))) + "\n"
                for r, t in messages
            )
        )
        for agent in ("codex", "claude"):
            resolver = native.Native()
            self.assertEqual(resolver.screen_id(agent, cwd, screen), sid)
            self.assertFalse(resolver.screen_id(agent, "/other", screen))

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
                    time.sleep(0.02)
                self.assertEqual(args.read_text().splitlines(), ["--session", sid])
                again = run("restore", id=key, sessions=["sandbox"], confirm=True)
                self.assertEqual(again["results"][0]["status"], "skipped")
                self.assertEqual(run("delete", id=key, confirm=True)["deleted"], key)
            finally:
                subprocess.run([str(script), "kill-server"], check=False)
