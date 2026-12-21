import json
from pathlib import Path
import socket
import subprocess
import tempfile
import time
import unittest
from unittest.mock import patch

import remote_hosts as hosts
from tmuxweb import hibernation, kimi_presence, snapshot_identity


class KimiPresenceTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name).resolve()
        self.cwd = "/work"
        self.sid = "session_12345678"
        self.row = dict(pid="10", cwd=self.cwd, dead=False, bot=False, sleep="kimi/")
        self.table = {"10": ("1", "zsh"), "11": ("10", "/usr/bin/kimi-code --session session_old"),
                      "12": ("11", "kimi-code")}
        ps = ("10 1 01:01 zsh\n11 10 01:01 /bin/kimi-code\n12 11 00:59 kimi-code\n"
              "13 1 2-04:03:01 kimi-code\n")
        mock = patch.object(kimi_presence.subprocess, "check_output", return_value=ps)
        mock.start()
        self.addCleanup(mock.stop)
        self.marker = self.register(self.sid, "12")
        self.register("session_other", "13")

    def register(self, sid, pid):
        folder = self.home/".kimi-code/sessions/wd_work"/sid
        (folder/"agents/main").mkdir(parents=True)
        (folder/"agents/main/wire.jsonl").write_text('{"type":"prompt.completed"}\n')
        (folder/"state.json").write_text(json.dumps(dict(id=sid, cwd=self.cwd, agents={"main": {}})))
        marker = folder/"presence"/(pid+"-example.json")
        marker.parent.mkdir()
        marker.write_text(json.dumps(dict(pid=int(pid), version=1, hostname=socket.gethostname(),
                                          startedAt=time.time_ns()//1000000)))
        return marker

    def locate(self):
        return kimi_presence.locate(self.home, self.cwd, "10")

    def test_native_worker_wins_over_resume_argument_without_welcome(self):
        self.assertEqual(self.locate(), (self.sid, self.marker, "12"))
        with patch.object(snapshot_identity, "HOME", self.home):
            resolver = snapshot_identity.Native()
            resolver.table = self.table
            self.assertEqual(resolver.identify(self.row, self.fail, False), ("kimi", self.sid, "registry"))
        info = dict(provider="kimi", pane_pid="10", argv=["kimi"], session_id="session_old", live_session=self.sid)
        data = dict(provider="kimi", session_id=self.sid)
        self.assertEqual(hibernation.live_session("kimi", info, data, dict(pane_pid="10"), ""), self.sid)
        data.update(session_id="session_old")
        self.assertIsNone(hibernation.live_session("kimi", info, data, dict(pane_pid="10"), ""))

    @unittest.skipUnless(Path("/proc/self/stat").exists(), "Linux takeover")
    def test_bot_takeover_requires_live_registration_and_no_draft(self):
        from unittest.mock import Mock
        from tmuxweb import sleep_adoption as adoption
        cli = Mock()
        pane = dict(id="%10", pane_pid="10", command="kimi", path=str(self.home), bot_chat="bot/chat", activity=1)
        cli.restart_info.return_value = dict(provider="kimi",pane_pid="10",argv=["kimi","--auto"])
        cli.sleep_supervisor.return_value = ["fake-owner"]
        cli.needs_input_many.return_value = {}
        def probe(text):
            cli._run.side_effect = ["10 0 1 2 1 1", "╭────╮\n│ › "+text+" │\n╰────╯"]
            return adoption.probe(cli, pane, "kimi", now=time.time()+172800, queued=False, delegated=False,
                                  waiting=False, foreground=False, last_visit=None)
        with (patch.object(adoption.bot_home, "sleep_profile", return_value=self.home/".kimi-code"),
              patch.object(adoption, "process_chain", return_value=[("10","9"),("12","99")]),
              patch.object(adoption.agent_catalog, "probe_local", return_value=[dict(name="kimi",path="/bin/kimi")]),
              patch.object(kimi_presence, "locate", return_value=(self.sid,self.marker,"12")) as live):
            reasons, plan = probe("")
            self.assertEqual(reasons, [])
            live.assert_called_once_with(self.home, str(self.home), "10")
            self.assertIn("--auto --session " + self.sid, plan["respawn"][-2])
            self.assertIn("draft", probe("text")[0])
            live.side_effect = kimi_presence.NotReady
            cli.restart_info.return_value["session_id"] = self.sid
            self.assertEqual(probe(""), (["kimi_connecting"], None))
            cli.restart_resume.assert_not_called()

    def test_pre_registry_session_requires_exact_active_worker_and_recent_turns(self):
        from tmuxweb import sleep_adoption as adoption
        from unittest.mock import Mock
        from uuid import uuid4
        sid = "session_"+str(uuid4())
        marker = self.register(sid,"12")
        pane = dict(id="%7",pane_pid="10",path=self.cwd)
        screen = ("│ ▐█▛█▛█▌ Welcome to Kimi Code! │\n│ Directory: /work │\n"
                  f"│ Session: {sid} │\n│ Model: test │\n│ Version: 2.8.1 │")
        def read():
            return adoption.older_kimi(Mock(), pane, self.home/".kimi-code", screen)
        self.assertEqual(read()[0],"kimi_connecting")
        marker.unlink()
        marker.parent.rmdir()
        with (patch.object(kimi_presence,"processes",return_value={"12":1}) as workers,
              patch.object(snapshot_identity,"matches_turns",return_value=True) as match):
            self.assertEqual(read()[1][0],sid)
            match.return_value=False
            self.assertEqual(read()[0],"session_unverified")
            match.return_value=True
            workers.return_value={"12":1,"13":1}
            self.assertEqual(read()[0],"kimi_connecting")

    def test_unrelated_stale_or_conflicting_worker_never_selects_neighbor(self):
        original = json.loads(self.marker.read_text())
        for change in (dict(hostname="other-host"), dict(startedAt=1), dict(pid=13), dict(version=2)):
            self.marker.write_text(json.dumps(dict(original, **change)))
            with self.assertRaises(kimi_presence.NotReady):
                self.locate()
        self.marker.write_text(json.dumps(original))
        with self.assertRaises(ValueError):
            kimi_presence.locate(self.home, "/other", "10")
        self.register("session_conflict", "11")
        with self.assertRaises(ValueError):
            self.locate()

    def test_background_task_and_nested_harness_veto_park(self):
        wire = self.marker.parents[1]/"agents/main/wire.jsonl"
        def busy(live="12"):
            return hibernation.child_evidence("kimi", dict(path=str(wire)), self.sid, "10", self.table, live=live)
        self.assertTrue(busy(None))
        self.assertFalse(busy())
        start = dict(type="task.started", info=dict(taskId="job", status="running"))
        finish = dict(type="task.terminated", info=dict(taskId="job", status="completed"))
        def write(*events):
            wire.write_text("".join(json.dumps(r)+"\n" for r in (*events,dict(type="prompt.completed"))))
        write(start, dict(type="message", text=json.dumps(finish)))
        self.assertTrue(busy())
        write(start, finish)
        self.assertFalse(busy())
        write(start, dict(type="task.terminated", info={}))
        self.assertIsNone(busy())
        write(start, finish)
        self.table["15"] = ("12", "kimi-code")
        self.assertTrue(busy())


class KimiCacheTests(unittest.TestCase):
    def test_marker_disappearance_rebinds_all_limits_with_same_title_and_static_wire(self):
        host, pane = "isolated-kimi-cache", "%54"
        runner = hosts.SSHRunner(dict(id=host))
        session = "session_old"
        calls = []
        def run(command, **kwargs):
            calls.append(command)
            if command.startswith("test -f ") and "/session_old/" in command:
                return subprocess.CompletedProcess([], 1, b"", b"")
            if command.startswith("test -f "):
                return subprocess.CompletedProcess([], 0, b"TMUXWEB_MODE<::>append\nTMUXWEB_STAMP<::>10 100\nTMUXWEB_PAYLOAD\n", b"")
            assert "TMUXWEB_PRESENCE" in command
            record = dict(type="agent.message.appended", message=dict(
                meta=dict(source="llm"), message=dict(role="assistant", content=session)))
            header = (f"TMUXWEB_PROVIDER<::>kimi\nTMUXWEB_SESSION<::>{session}\n"
                      f"TMUXWEB_PRESENCE<::>/{session}/presence/11-test.json\n"
                      f"TMUXWEB_PRIMARY<::>/{session}/wire.jsonl\nTMUXWEB_STAMP<::>10 100\n"
                      "TMUXWEB_FORMAT<::>jsonl\nTMUXWEB_PAYLOAD\n")
            return subprocess.CompletedProcess([], 0, (header+json.dumps(record)+"\n").encode(), b"")
        runner.run = run
        self.addCleanup(hosts.drop_transcript_state, host, pane)
        descriptor = dict(pane_pid="11", title="same", path="/work")
        def read(limit):
            return runner.transcript(pane, limit, pane=descriptor)["session_id"]
        for limit in (300, 500):
            self.addCleanup(hosts.TRANSCRIPT_CACHE.pop, (host, pane, limit), None)
            self.assertEqual(read(limit), session)
        count = len(calls)
        self.assertEqual(read(300), session)
        self.assertEqual(count, len(calls))
        hosts.cache_entry((host, pane, 300))["at"] = 0
        session = "session_new"
        self.assertEqual(read(300), session)
        self.assertEqual(read(500), session)
        descriptor["pane_pid"] = "22"
        session = "session_reused"
        self.assertEqual(read(300), session)
        self.assertEqual(read(500), session)
