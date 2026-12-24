import json
import os
from pathlib import Path
import tempfile
import unittest

import providers
from tmuxweb import hibernation as h
from tmuxweb.agent_calls import AgentCallStore


class HibernationTests(unittest.TestCase):
    def facts(self):
        return dict(now=200000, completed=100, last_activity=100, last_visit=0, waiting=False,
                    queued=False, delegated=False, session="session-0123", attached=False,
                    foreground=False, children=False, draft=False)

    def test_registered_harnesses_all_use_the_gate(self):
        for name in providers.names():
            with self.subTest(name=name):
                self.assertTrue(h.assess(name, **self.facts())["eligible"])
        self.assertFalse(h.assess("opencode", **self.facts())["eligible"])

    def test_every_veto_and_unknown_hold(self):
        for field in ("waiting", "queued", "delegated", "attached", "foreground", "children", "draft"):
            for value in (True, None):
                with self.subTest(field=field, value=value):
                    result = h.assess("kimi", **dict(self.facts(), **{field: value}))
                    self.assertFalse(result["eligible"])
                    self.assertEqual(result["candidate"], value is None)
        for field in ("completed", "last_activity", "last_visit"):
            self.assertFalse(h.assess("codex", **dict(self.facts(), **{field: 199999}))["candidate"])

    def test_native_completion_does_not_trust_text_old_mtime_or_aborts(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "wire.jsonl"
            done = {"type":"event_msg","payload":{"type":"task_complete"}}
            for row, expected in [(done, True), ({"type":"user","text":done}, False),
                    ({"type":"event_msg","payload":{"type":"turn_aborted"}}, False),
                    ({"type":"event_msg","payload":{"type":"task_started"}}, False)]:
                p.write_text(json.dumps(done)+"\n"+json.dumps(row)+"\n")
                os.utime(p, (10,10))
                self.assertEqual(bool(h.last_clean_completion("codex", p)), expected)
            with p.open("a") as f:
                f.write("{")
            self.assertIsNone(h.last_clean_completion("codex", p))
        self.assertTrue(h.completed_record("claude", {"type":"system","subtype":"turn_duration"}))
        self.assertFalse(h.completed_record("claude", {"type":"system","subtype":"turn_duration","isSidechain":True}))
        self.assertTrue(h.completed_record("kimi", {"type":"prompt.completed"}))
        self.assertFalse(h.completed_record("kimi", {"type":"turn.ended","reason":"cancelled"}))
        self.assertFalse(h.completed_record("hermes", {"type":"prompt.completed"}))

    def test_replaced_pane_or_session_never_inherits_identity(self):
        pane = {"pane_pid":"12"}
        data = {"provider":"kimi","session_id":"session-abcd"}
        info = dict(data, argv=["kimi"], pane_pid="12")
        self.assertEqual(h.live_session("kimi", info, data, pane, ""), "session-abcd")
        for changed in ({"pane_pid":"33"}, {"session_id":"session-wxyz"}, {"argv":["kimi","--acp"]}):
            self.assertIsNone(h.live_session("kimi", dict(info, **changed), data, pane, ""))

    def test_kimi_draft_and_unknown_screen(self):
        self.assertFalse(h.visible_draft("kimi", "╭────╮\n│ ›  │\n╰────╯"))
        self.assertTrue(h.visible_draft("kimi", "╭────╮\n│ ›  │\n│ b  │\n╰────╯"))
        self.assertIsNone(h.visible_draft("kimi", "› 1. Compact\n2. Continue"))

    def test_native_roster_tied_to_exact_session(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)/"session-1234"
            root.mkdir()
            data = {"path":str(root/"agents"/"main"/"wire.jsonl")}
            state = root/"state.json"
            Path(data["path"]).parent.mkdir(parents=True)
            Path(data["path"]).write_text('{"type":"prompt.completed"}\n')
            table = {"10":("1","kimi")}
            for agents, expected in [({"main":{}}, False), ({"main":{},"worker":{}},True)]:
                state.write_text(json.dumps({"id":root.name,"agents":agents}))
                self.assertIs(h.child_evidence("kimi",data,root.name,"10",table),expected)
            self.assertIsNone(h.child_evidence("kimi",data,"session-other","10",table))
            self.assertTrue(h.child_evidence("codex",{},"session-xyz","10",dict(table, **{"11":("10","codex")})))

    def test_kimi_maintenance_does_not_replace_last_completed_prompt(self):
        with tempfile.TemporaryDirectory() as tmp:
            w = Path(tmp)/"wire.jsonl"
            done = dict(type="prompt.completed", agentId="main", time=1700000000000, reason="completed")
            tools = dict(type="mcp.tools_discovered", names=["x"*180000])
            refresh = dict(type="context.append_message",
                           message=dict(role="user",origin=dict(kind="injection",variant="skills_change")))
            def last(*rows):
                w.write_text("".join(json.dumps(row)+"\n" for row in rows))
                return h.last_clean_completion("kimi", w)
            self.assertEqual(last(done, tools, refresh, tools), 1700000000)
            for event in (dict(type="prompt.aborted"), dict(type="unknown"), dict(type="prompt.started"),
                          dict(type="context.append_message", message=dict(role="user")),
                          dict(done,reason="cancelled"), dict(type="task.started")):
                self.assertIsNone(last(done, event, tools))
            self.assertIsNone(last(tools, refresh))

    def test_kimi_compaction_and_resume_bookkeeping(self):
        done = dict(type="full_compaction.complete", time=1700000000000, agentId="main")
        binding = dict(done, type="environment.set_binding", environmentId="env")
        config = dict(done, type="config.update", modelAlias="kimi")
        legacy = dict(type="agent.turn.ended", outcome="done", turnId="turn", time=done["time"])
        with tempfile.TemporaryDirectory() as tmp:
            wire = Path(tmp)/"wire.jsonl"
            def last(*rows):
                wire.write_text("".join(json.dumps(row)+"\n" for row in rows))
                return h.last_clean_completion("kimi", wire)
            for record in (done, legacy, dict(done, type="prompt.completed")):
                self.assertEqual(last(record, binding, config), 1700000000)
            for record in (dict(done, agentId="worker"), dict(done, error="failed"),
                           dict(done, type="full_compaction.started"), dict(legacy, outcome="aborted"),
                           dict(config, task="pending"), dict(done, type="prompt.started")):
                self.assertIsNone(last(done, record, binding))
            self.assertIsNone(last(binding, config))

    def test_kimi_cache_only_on_verified_resume_and_wake(self):
        from unittest.mock import patch
        from tests.test_kimi_cache_hint import cache_rows, viewport
        from tmux_web import TmuxBackend
        sid = "session-123456"
        pane = dict(id="%4", pane_pid="123", activity=102, sleep_owner="kimi", sleep_session=sid)
        owner = dict(session=sid, phase="restoring", provider="kimi", started=100, child=23)
        def frame(selected=0):
            return viewport(cache_rows(selected), cursor=0)
        with patch("terminal_selection.runtime_identity.foreground_stamp", return_value="fixture/1"):
            for phase in ("restoring", "awake"):
                self.assertTrue(h.kimi_startup_cache(pane, dict(owner, phase=phase), (sid,), frame))
            for altered in (dict(owner, started=60), dict(owner, phase="parking"), dict(owner, session="different")):
                self.assertFalse(h.kimi_startup_cache(pane, altered, (sid,), frame))
            self.assertFalse(h.kimi_startup_cache(pane, owner, None, frame))
            self.assertFalse(h.kimi_startup_cache(pane, owner, (sid,), lambda: frame(1)))
            self.assertFalse(h.kimi_startup_cache(pane, owner, (sid,), lambda: "Compact and continue"))
            pending = viewport([" ❯ unsaved message", "", *cache_rows()], cursor=0)
            self.assertFalse(h.kimi_startup_cache(pane, owner, (sid,), lambda: pending))
            with patch("providers.kimi_screen.native_queue", return_value=["draft"]):
                self.assertFalse(h.kimi_startup_cache(pane, owner, (sid,), frame))
            backend = TmuxBackend()
            backend.validate_pane = lambda ref: pane
            backend.restart_info = lambda *a, **k: dict(pane, provider="kimi", argv=["kimi"])
            backend._run = lambda *a, **k: "cache menu"
            backend.cursor_frame = lambda ref: frame()
            backend.transcript = lambda *a, **k: dict(session_id=sid)
            with patch("tmux_web.sleep_owner.exchange", side_effect=[owner, owner, dict(owner, phase="awake")]) as move, \
                 patch("tmux_web.kimi_presence.locate", side_effect=[("different",), (sid,)]):
                self.assertEqual(backend.wake_sleeping(pane)["phase"], "restoring")
                self.assertEqual(backend.wake_sleeping(pane)["phase"], "awake")
                self.assertEqual([c.args[1] for c in move.call_args_list], ["wake", "wake", "ready"])

    def test_cache_notice_exception_does_not_silence_other_requests(self):
        from tmuxweb.needs_you_inbox import NeedsYouInbox
        inbox = NeedsYouInbox(":memory:")
        self.addCleanup(inbox.close)
        summary = "终端可能正在等你选择 — Kimi 缓存已过期，如何继续？"
        inbox.record(pane_id="%4", kind="notice", summary=summary)
        self.assertTrue(inbox.has_open_request("%4"))
        self.assertFalse(inbox.has_open_request("%4", allow_kimi_cache=True))
        inbox.record(pane_id="%4", kind="notice", summary="approval")
        self.assertTrue(inbox.has_open_request("%4", allow_kimi_cache=True))

    def test_old_relay_receipts_only_release_verified_idle_holds(self):
        import time
        store = AgentCallStore(":memory:")
        self.addCleanup(store.close)
        old = time.time() - 8*86400
        for stage, state, result, received, blocked in [
                ("assigned", "", "", old, False), ("delivered", "submitted", "done", old, False),
                ("assigned", "", "", 0, True), ("assigned", "waiting", "", old, True),
                ("working", "", "", old, True), ("review", "", "ready", old, True),
                ("delivered", "uncertain", "done", old, True), ("delivered", "submitted", "", old, True),
                ("delivered", "submitted", "done", time.time(), True)]:
            call = store.start("sender", "child", "task", source="message", delegate=True,
                               return_session="session-A" if state else "")
            store.progress(call.id, "submitted")
            store.finish(call.id)
            with store._connection as db:
                db.execute("UPDATE calls SET task_stage=?, return_state=?, task_result=?, received_at=? WHERE id=?",
                           (stage, state, result, received, call.id))
                db.execute("UPDATE calls SET created=?, finished=? WHERE id=?", (old, old, call.id))
                self.assertTrue(store.unsettled_for("sender"))
                db.execute("UPDATE calls SET receipt_changed=? WHERE id=?", (old, call.id))
                self.assertTrue(store.unsettled_for("child"))  # No transcript identity yet.
                db.execute("UPDATE calls SET receipt_session='S', receipt_message='M' WHERE id=?", (call.id,))
                self.assertTrue(store.unsettled_for("child"))  # Fresh receipt for an old message.
                db.execute("UPDATE calls SET receipt_changed=? WHERE id=?", (old, call.id))
                for pane in ("sender", "child"):
                    self.assertEqual(store.unsettled_for(pane), blocked, (stage, state, pane))
                self.assertEqual(store.get(call.id).return_state, state)
                db.execute("DELETE FROM calls WHERE id=?", (call.id,))

    def test_expired_plain_receipts_never_expire_tasks(self):
        store = AgentCallStore(":memory:")
        self.addCleanup(store.close)
        for kind, task in (("message",False),("task",True)):
            call = store.start(kind, "%2", "test", source="message", delegate=task,
                               return_session="session-A" if task else "")
            store.progress(call.id, "submitted")
            store.finish(call.id)
            self.assertTrue(store.unsettled_for(kind))
            with store._connection:
                store._connection.execute("UPDATE calls SET created=created-90000 WHERE id=?", (call.id,))
            self.assertEqual(store.unsettled_for(kind),task)
            self.assertEqual(store.get(call.id).received_at,0)

    def test_late_async_return_keeps_both_sides_awake(self):
        store = AgentCallStore(":memory:")
        try:
            call = store.start("%1", "%2", "test", source="message", delegate=True, return_session="session-A")
            store.progress(call.id, "submitted")
            store.finish(call.id)
            self.assertTrue(all(store.unsettled_for(pane) for pane in ("%1", "%2")))
            self.assertFalse(store.unsettled_for("%3"))
        finally:
            store.close()

    def test_viewer_after_restart_and_under_capacity_pressure(self):
        t = [0]
        attention = h.Attention(clock=lambda:t[0], capacity=1)
        self.assertIsNone(attention.active("%1"))
        t[0] = h.IDLE_SECONDS
        self.assertIs(attention.active("%1"), False)
        attention.visit("%1")
        self.assertTrue(attention.active("%1"))
        attention.visit("%2")
        self.assertIsNone(attention.active("%1"))


class NativeSleepOwnerTests(unittest.TestCase):
    """Exercise the CLI owner on a private tmux server and an inert CLI."""
    def test_park_race_exact_resume_and_native_env(self):
        import shutil
        import subprocess
        import sys
        import time
        from tmuxweb import sleep_owner
        if not shutil.which("tmux"):
            self.skipTest("tmux unavailable")
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            env = dict(os.environ, TMUX_TMPDIR=tmp, HOME=tmp, SLEEP_TEST_MARKER="bot-profile")
            env.pop("TMUX", None)
            env.pop("TMUX_PANE", None)
            cmd = ["tmux", "-S", str(root / "socket"), "-f", "/dev/null"]
            def tmux(*args):
                return subprocess.check_output(cmd + list(args), text=True, env=env).strip()
            mock = root / "cli.py"
            mock.write_text("import os,sys,time,json\nfrom pathlib import Path\n"
                            "with Path('runs').open('a') as f: print(json.dumps([os.getpid(),sys.argv[1:],os.getenv('SLEEP_TEST_MARKER'),os.getcwd()]),file=f)\n"
                            "time.sleep(45)\n")
            pane_id = tmux("new-session", "-d", "-P", "-F", "#{pane_id}", "-c", tmp,
                           sys.executable, "-I", str(Path(sleep_owner.__file__).resolve()), "kimi",
                           '["--session","{session_id}"]', sys.executable, str(mock), "--auto")
            # Stop this server while its private directory still exists, even on failure.
            try:
                def until(fn):
                    end = time.monotonic() + 8
                    while time.monotonic() < end:
                        try:
                            result = fn()
                            if result:
                                return result
                        except (FileNotFoundError, ConnectionRefusedError):
                            pass
                        time.sleep(.03)
                    self.fail("fixture timed out")
                def runs():
                    return [json.loads(line) for line in (root / "runs").read_text().splitlines()]
                first = until(runs)[0]
                pane = dict(id=pane_id, pane_pid=tmux("display-message","-p","-t",pane_id,"#{pane_pid}"))
                sid = "session-sleep-123"
                def rpc(op, **kw):
                    return sleep_owner.exchange(pane, op, session=sid, **kw)
                att = int(tmux("display-message","-p","-t",pane_id,"#{window_activity}"))
                self.assertEqual(rpc("park", child=first[0]+1, activity=att)["phase"], "awake")
                self.assertEqual(rpc("park", child=first[0], activity=att-1)["phase"], "awake")
                self.assertEqual(rpc("park", child=first[0], activity=att)["phase"], "parking")
                until(lambda: rpc("status")["phase"] == "asleep")
                with self.assertRaises(ProcessLookupError):
                    os.kill(first[0], 0)
                self.assertEqual(tmux("display-message","-p","-t",pane_id,"#{@tmuxweb_sleep}"), "kimi/"+sid)
                self.assertEqual(sleep_owner.exchange(pane, "wake", session="other-session")["phase"], "asleep")
                self.assertEqual(rpc("wake")["phase"], "restoring")
                self.assertEqual(rpc("wake")["phase"], "restoring")
                second = until(lambda: runs()[1:] or None)[0]
                self.assertEqual(second[1:], [["--auto", "--session", sid], "bot-profile", tmp])
                self.assertEqual(rpc("ready", child=first[0])["phase"], "restoring")
                self.assertEqual(rpc("ready", child=second[0])["phase"], "awake")
                self.assertEqual(len(runs()), 2)
                self.assertEqual(tmux("display-message","-p","-t",pane_id,"#{@tmuxweb_sleep}"), "kimi/")
            finally:
                subprocess.run(cmd + ["kill-server"], env=env, capture_output=True)

    def test_launch_admission_and_pending_input(self):
        from unittest import mock
        import tmux_web
        for command in (["hermes"], ["hermes","--yolo"], ["hermes","--resume","local-12345678"], ["kimi"], ["/bin/kimi", "--auto"], ["kimi", "--session", "session-abc123"]):
            self.assertTrue(h.supports_launch(command))
        for command in (["kimi", "acp"], ["kimi", "--print"], ["kimi", "--session", "-x"], ["hermes","gateway"], ["hermes","--profile","bot"], ["hermes","--resume","--bad"]):
            self.assertFalse(h.supports_launch(command))
        # Claude Code and Codex are supervised when waking can simply add the resume arguments.
        for command in (["claude"], ["/bin/claude", "--dangerously-skip-permissions", "--model", "opus"],
                        ["claude", "--resume", "b5cee865-0b1c-4c75-bd27-bc977c1df4ee", "--permission-mode", "auto"],
                        ["claude", "--model=opus"], ["codex"], ["codex", "--yolo", "-m", "gpt-5"],
                        ["codex", "resume", "01a246de-3fa2-75a0-b6fe-7d7490781344"]):
            self.assertTrue(h.supports_launch(command), command)
        for command in (["claude", "-p", "hello"], ["claude", "fix the bug"], ["claude", "--continue"],
                        ["claude", "--resume"], ["claude", "--resume", "a", "--resume", "b"],
                        ["claude", "--session-id", "b5cee865-0b1c-4c75-bd27-bc977c1df4ee"],
                        ["claude", "--model"], ["claude", "--add-dir", "/a", "/b"],
                        ["codex", "exec", "ls"], ["codex", "app-server"], ["codex", "resume", "--last"],
                        ["codex", "resume", "01a246de-3fa2-75a0-b6fe-7d7490781344", "--include-non-interactive"],
                        ["codex", "write a test"]):
            self.assertFalse(h.supports_launch(command), command)
        # The remote probe only supports Kimi and Hermes.
        self.assertFalse(h.supports_launch(["claude"], ("kimi","hermes")))
        self.assertTrue(h.supports_launch(["kimi"], ("kimi","hermes")))
        with mock.patch.dict(os.environ, {"TMUX_WEB_AUTO_HIBERNATE":"0"}):
            self.assertFalse(h.supports_launch(["kimi"]))
        backend = tmux_web.TmuxBackend()
        pane = dict(id="%9", pane_pid="123", sleep_owner="kimi", sleep_session="session-1234")
        with (mock.patch("tmuxweb.sleep_owner.exchange", return_value=dict(phase="parking",session="session-1234")),
              mock.patch.object(backend, "_run", side_effect=AssertionError("input sent before recovery"))):
            with self.assertRaises(tmux_web.TmuxError):
                backend.send("%9", "hello", pane=pane)
            with self.assertRaises(tmux_web.TmuxError):
                backend.send_key("%9", "Enter", pane=pane)

    def test_ssh_archive_idle_gate_read_and_wake(self):
        import runpy
        import shutil
        from tmuxweb import sleep_bundle
        if not shutil.which("tmux"):
            self.skipTest("tmux unavailable")
        fixture = Path(__file__).parent / "fixtures/sleep_ssh_roundtrip.py"
        with tempfile.TemporaryDirectory() as tmp:
            sha, data = sleep_bundle.archive()
            archive = Path(tmp)/(sha+".pyz")
            archive.write_bytes(data)
            runpy.run_path(str(fixture))["run"](archive, shutil.which("tmux"))


class ClaudeAndCodexEvidenceTests(unittest.TestCase):
    """Claude Code and Codex sleep only on what the live process itself reports."""

    def registry(self, home, proc, number="77", **changes):
        record = dict(pid=int(number), sessionId="ae2951ff-0a7e-42c9-92b3-d9b16205d900", procStart="555",
                      kind="interactive", status="idle")
        record.update(changes)
        sessions = Path(home) / ".claude" / "sessions"
        sessions.mkdir(parents=True, exist_ok=True)
        (sessions / f"{number}.json").write_text(json.dumps(record))
        (Path(proc) / number).mkdir(parents=True, exist_ok=True)
        (Path(proc) / number / "stat").write_text(f"{number} (claude) S 1 77 77 0 -1 0 0 0 0 0 0 0 0 0 20 0 1 0 555 0 0\n")

    def test_claude_registry_binds_the_conversation_to_the_running_process(self):
        with tempfile.TemporaryDirectory() as d:
            home, proc = Path(d) / "home", Path(d) / "proc"
            self.registry(home, proc)
            self.assertEqual(h.claude_registry(home, "77", proc),
                             {"session": "ae2951ff-0a7e-42c9-92b3-d9b16205d900", "status": "idle"})
            # A record left by an earlier process with the same number, or by a non-interactive run.
            for changes in ({"procStart": "111"}, {"pid": 78}, {"kind": "print"}, {"sessionId": "../x"}, {"status": None}):
                self.registry(home, proc, **changes)
                self.assertIsNone(h.claude_registry(home, "77", proc), changes)
            self.assertIsNone(h.claude_registry(home, "78", proc))
            self.assertIsNone(h.claude_registry(home, "../77", proc))

    def test_only_an_idle_claude_has_no_running_work(self):
        table = {"10": ("1", "sh -c run"), "11": ("10", "python3 -I /srv/tmuxweb/sleep_owner.py claude [] /bin/claude"),
                 "12": ("11", "/bin/claude --model opus")}
        self.assertEqual(h.agent_process("10", "claude", table), "12")
        self.assertEqual(h.agent_process("10", "codex", table), "")
        for status, expected in (("idle", False), ("busy", True), ("shell", True), (None, None)):
            self.assertIs(h.child_evidence("claude", {}, "s", "10", table, live=status), expected)
        nested = dict(table, **{"13": ("12", "codex exec task")})
        self.assertIs(h.child_evidence("claude", {}, "s", "10", nested, live="idle"), True)

    def test_claude_turn_may_end_with_bookkeeping_rows_only(self):
        done = {"type": "system", "subtype": "turn_duration"}
        tail = [{"type": "last-prompt"}, {"type": "ai-title"}, {"type": "mode"}, {"type": "permission-mode"},
                {"type": "session-owner"}, {"type": "atis-latch"}, {"type": "api-request-route"},
                {"type": "cost-state"}, {"type": "derived-from"}]
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "session.jsonl"
            for rows, expected in (([done, *tail], True), ([done], True),
                                   ([done, *tail, {"type": "user", "message": {}}], False),
                                   ([done, {"type": "not-seen-before"}], False),
                                   ([{"type": "assistant"}, *tail], False)):
                p.write_text("".join(json.dumps(row) + "\n" for row in rows))
                self.assertEqual(bool(h.last_clean_completion("claude", p)), expected, rows)

    def test_claude_prompt_box(self):
        rule = "─" * 40
        idle = ["● reply", "", rule, "❯\xa0", rule, "  ⏵⏵ auto mode on (shift+tab to cycle)"]
        self.assertIs(h.visible_draft("claude", "\n".join(idle)), False)
        self.assertIs(h.visible_draft("claude", "\n".join([*idle[:3], "❯\xa0half a thought", *idle[4:]])), True)
        self.assertIs(h.visible_draft("claude", "\n".join([*idle[:3], "❯\xa0", "  second line", *idle[4:]])), True)
        # A dialog replaces the box; a rule far above the bottom is not one.
        self.assertIsNone(h.visible_draft("claude", "\n".join([rule, "  Ask · Size", "  Which size?", "  ❯ 1. Small",
                                                               "    2. Large", "    3. Type something else", "  footer"])))
        self.assertIsNone(h.visible_draft("claude", "● reply\n❯ \n"))

    def test_codex_composer_hint_is_not_a_draft(self):
        status = ["\x1b[0m" + " " * 30, "  \x1b[38;5;223mGPT medium\x1b[39m · /work", "\x1b[39m  \x1b[1m←\x1b[0m for agents"]
        hint = "\x1b[1m›\x1b[0m \x1b[2mAsk Codex to do anything"
        self.assertIs(h.visible_draft("codex", "", "\n".join(["• reply", "", hint, *status])), False)
        self.assertIs(h.visible_draft("codex", "", "\n".join(["• reply", "", "\x1b[1m›\x1b[0m", *status])), False)
        self.assertIs(h.visible_draft("codex", "", "\n".join(["• reply", "", "\x1b[1m›\x1b[0m unsent words", *status])), True)
        self.assertIsNone(h.visible_draft("codex", "", "\n".join(["› 1. Update now", "  2. Skip", "", "  enter continue"])))
        self.assertIsNone(h.visible_draft("codex", "", "• reply\n"))

    def test_codex_running_work(self):
        with tempfile.TemporaryDirectory() as d:
            home = Path(d)
            (home / ".codex").mkdir()
            (home / ".codex" / "config.toml").write_text('[mcp_servers.mail]\ncommand = "/opt/venv/bin/python3"\nargs = ["server.py"]\n')
            helpers = {"20": ("1", "codex"), "21": ("20", "/home/u/.codex/packages/standalone/releases/1/bin/codex-code-mode-host"),
                       "22": ("20", "/opt/venv/bin/python3 server.py"),
                       "23": ("20", "/home/u/.codex/packages/app-server-daemon/releases/1/bin/codex app-server daemon")}
            self.assertIs(h.codex_children("20", helpers, home, "› hint\n"), False)
            self.assertIs(h.codex_children("20", dict(helpers, **{"24": ("20", "npm run dev")}), home, ""), True)
            self.assertIs(h.codex_children("20", helpers, home, "  1 background terminal running · /ps to view\n"), True)
            self.assertIsNone(h.codex_children("20", helpers, home / "missing", ""))
            # The app server and code host are Codex's own; any other agent below it still vetoes.
            self.assertIs(h.child_evidence("codex", {}, "s", "20", helpers, live=False), False)
            self.assertIsNone(h.child_evidence("codex", {}, "s", "20", helpers, live=None))
            self.assertIs(h.child_evidence("codex", {}, "s", "20", dict(helpers, **{"25": ("20", "claude -p x")}), live=False), True)

    def test_start_arguments_alone_never_name_the_live_conversation(self):
        pane = {"pane_pid": "12"}
        data = {"provider": "claude", "session_id": "session-abcd"}
        info = {"provider": "claude", "argv": ["claude", "--resume", "session-abcd"], "pane_pid": "12", "session_id": "session-abcd"}
        self.assertIsNone(h.live_session("claude", info, data, pane, ""))
        self.assertEqual(h.live_session("claude", dict(info, live_session="session-abcd"), data, pane, ""), "session-abcd")
        self.assertIsNone(h.live_session("claude", dict(info, live_session="session-wxyz"), data, pane, ""))

    def test_reply_on_screen_needs_the_end_of_the_last_reply(self):
        reply = "The quick brown fox jumps over the lazy dog near the river bank today."
        messages = [{"role": "user", "text": "say it"}, {"role": "assistant", "text": reply}]
        self.assertTrue(h.reply_on_screen(messages, "• The quick brown fox jumps over the lazy dog near the\n  river bank today.\n"))
        self.assertFalse(h.reply_on_screen(messages, "› a new conversation\n"))
        self.assertFalse(h.reply_on_screen(messages[:1], reply))
        self.assertFalse(h.reply_on_screen([{"role": "assistant", "text": "ok"}], "ok"))

    def test_wake_command_replaces_the_conversation_it_was_started_with(self):
        from tmuxweb import sleep_owner
        sid = "b5cee865-0b1c-4c75-bd27-bc977c1df4ee"
        self.assertEqual(sleep_owner.without_resume("claude", ["/bin/claude", "--resume", sid, "--model", "opus"]),
                         ["/bin/claude", "--model", "opus"])
        self.assertEqual(sleep_owner.without_resume("codex", ["python3", "trust.py", "codex", "/work/resume", "/bin/codex", "--yolo", "resume", sid]),
                         ["python3", "trust.py", "codex", "/work/resume", "/bin/codex", "--yolo"])
        self.assertEqual(sleep_owner.without_resume("kimi", ["kimi", "--auto", "--session", "session-abc123"]), ["kimi", "--auto"])
        self.assertEqual(sleep_owner.without_resume("claude", ["claude", "--model", "opus"]), ["claude", "--model", "opus"])

    def test_viewing_record_survives_a_restart(self):
        with tempfile.TemporaryDirectory() as d:
            path, now = Path(d) / "sleep-attention.json", [1_000_000.0]
            first = h.Attention(clock=lambda: now[0], path=path)
            first.visit("%1")
            now[0] += h.IDLE_SECONDS - 10
            first.visit("%2")
            first.save(force=True)
            now[0] += 60
            second = h.Attention(clock=lambda: now[0], path=path)
            self.assertEqual(second.start, 1_000_000.0)
            # %1 was last read more than a day ago, %2 a minute ago, %3 never.
            self.assertIs(second.active("%1"), False)
            self.assertIs(second.active("%2"), True)
            self.assertIs(second.active("%3"), False)
            path.write_text("{broken")
            third = h.Attention(clock=lambda: now[0], path=path)
            self.assertIsNone(third.active("%2"))
            third.save(force=True)
            self.assertEqual(path.stat().st_mode & 0o077, 0)

class SleepDiagnosticsTests(unittest.TestCase):
    def test_default_codex_and_config_bounds(self):
        from tmuxweb import agent_catalog
        command = agent_catalog.command_for("codex", full_access=True)
        self.assertIn("--no-daemon", command)
        self.assertTrue(h.supports_launch(command))
        self.assertFalse(h.supports_launch([*command, "do something"]))
        for value, hours in [("2",2), ("6",6), ("12",12), ("24",24), ("0",24), ("-1",24), ("",24), (None,24)]:
            self.assertEqual(h.idle_window(value), hours * 3600)

    def test_short_path_and_new_blank_welcome_override_saved_argument(self):
        from tmuxweb import pane_restart
        sid = "session_11a246de-3fa2-75a0-b6fe-7d7490781344"
        screen = ("│  ▐█▛█▛█▌  Welcome to Kimi Code! │\n│ Directory: /workspace/re…│\n"
                  f"│ Session: {sid} │\n│ Model: mock │\n│ Version: mock │")
        pane = dict(path="/workspace/repo", pane_pid="12")
        self.assertFalse(pane_restart.kimi_welcome(screen, pane["path"])[0])
        self.assertEqual(h.kimi_identity({}, pane, screen), sid)
        info = dict(provider="kimi", pane_pid="12", argv=["kimi"], session_id=sid)
        data = dict(provider="kimi", session_id=sid)
        self.assertEqual(h.live_session("kimi", info, data, pane, screen), sid)
        for other in (screen.replace(sid,""), screen.replace(sid,sid[:-1]+"0"),
                      screen.replace("/workspace/re","/other"), screen+"\n"+screen.replace(sid,"")):
            self.assertIsNone(h.live_session("kimi", info, data, pane, other))

    def test_bounded_private_durable_history_with_generation_check(self):
        from tmuxweb import sleep_history as sh
        pane = dict(id="%4", pane_pid="100", sleep_owner="kimi", sleep_session="private-secret",
                    title="private-title", path="/private-dir", activity=20)
        with tempfile.TemporaryDirectory() as d:
            path = Path(d)/"history.json"
            log = sh.SleepHistory(path)
            for _ in range(3):
                log.record(pane, "blocked", ["draft"])
                log.save()
            self.assertEqual(len(sh.SleepHistory(path).snapshot()["events"]), 1)
            for _ in range(130):
                for phase in ("parking","asleep","restoring","awake"):
                    log.record(pane,phase)
            log.record(pane, "parking", rss=65536)
            log.save()
            self.assertEqual(path.stat().st_mode & 0o777, 0o600)
            self.assertNotIn("private", path.read_text())
            log = sh.SleepHistory(path)
            snap = log.snapshot()
            self.assertEqual(len(snap["events"]), sh.LIMIT)
            self.assertEqual(snap["events"][0]["rss_kib"],65536)
            snap["events"][0].pop("pid")
            def state(p):
                return sh.describe(p,log.snapshot()["latest"]["%4"],now=200000,enabled=True,
                                   active=False,idle_seconds=86400)["state"]
            self.assertEqual(state(pane),"parking")
            log.record(pane,"asleep")
            self.assertEqual(state(pane),"asleep")
            self.assertEqual(state(dict(pane,pane_pid="101")),"checkpoint")
            path.write_text("bad")
            self.assertTrue(sh.SleepHistory(path).snapshot()["storage_error"])

    def test_only_exact_owner_confirmation_counts_as_sleep(self):
        from unittest import mock
        from tmuxweb import sleep_owner
        pane = {"id":"%4", "pane_pid":"200"}
        with mock.patch.object(sleep_owner, "exchange") as rpc, mock.patch.object(sleep_owner.time, "sleep"):
            rpc.side_effect = [dict(session="first", phase="parking"),dict(session="first", phase="asleep")]
            self.assertTrue(sleep_owner.confirm_asleep(pane,"first"))
            for response in (dict(session="new", phase="asleep"), dict(session="first", phase="restoring"),
                             dict(session="first", phase="parking"), OSError()):
                rpc.side_effect = [response]*3
                self.assertFalse(sleep_owner.confirm_asleep(pane,"first"))
