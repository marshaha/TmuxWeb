"""Per-pane restart-and-resume: rebuild the agent argv with a resume flag,
refuse while the agent is busy, and verify the new process really resumed
the same session."""

import time
import unittest

from tmuxweb import pane_restart
from tmuxweb.pane_restart import RestartResumeError



class VerifyTests(unittest.TestCase):
    def test_verified_when_pid_hint_and_session_all_match(self):
        calls = {"n": 0}

        def info():
            calls["n"] += 1
            return {"pane_pid": "200", "session_id": "abc12345"}

        def session():
            return "abc12345"

        ok, detail = pane_restart.verify_resumed(
            info, session, "abc12345", "100", timeout=5, poll=0)
        self.assertTrue(ok)
        self.assertIn("pid", detail)

    def test_pid_must_change(self):
        def info():
            return {"pane_pid": "100", "session_id": "abc12345"}

        ok, _ = pane_restart.verify_resumed(
            info, lambda: "abc12345", "abc12345", "100", timeout=1, poll=0)
        self.assertFalse(ok)

    def test_hint_must_match_the_old_session(self):
        def info():
            return {"pane_pid": "200", "session_id": "different1"}

        ok, _ = pane_restart.verify_resumed(
            info, lambda: "abc12345", "abc12345", "100", timeout=1, poll=0)
        self.assertFalse(ok)

    def test_transcript_mismatch_fails_verification(self):
        def info():
            return {"pane_pid": "200", "session_id": "abc12345"}

        ok, detail = pane_restart.verify_resumed(
            info, lambda: "other123", "abc12345", "100", timeout=1, poll=0)
        self.assertFalse(ok)
        self.assertIn("transcript", detail)

    def test_unreadable_transcript_cannot_verify(self):
        ok, _ = pane_restart.verify_resumed(lambda: {"pane_pid": "200", "session_id": "abc12345"},
                                             lambda: None, "abc12345", "100", timeout=0)
        self.assertFalse(ok)


class FakeTransport:
    """Scripted stand-in for TmuxBackend / SSHRunner."""

    def __init__(self, transcript_data, status="idle", info=None):
        self.transcript_data = transcript_data
        self.status = status
        self.info = info or {"provider": "claude", "session_id": "abc12345",
                             "argv": ["claude"], "pane_pid": "100"}
        self.respawned = []
        self.transcript_calls = 0

    def transcript(self, pane_id, limit=200, refresh=False, pane=None):
        self.transcript_calls += 1
        if isinstance(self.transcript_data, Exception):
            raise self.transcript_data
        return dict(self.transcript_data)

    def status_many(self, pane_ids):
        return {pane: self.status for pane in pane_ids}

    def restart_info(self, pane_id, pane=None):
        return dict(self.info)

    def restart_resume(self, pane_id, argv, pane=None, term_wait=None):
        self.respawned.append(list(argv))
        # the new process replaces the old one, with the resume flag
        self.info = dict(self.info, pane_pid="200")
        return {"pane": pane_id, "command": " ".join(argv)}


class OrchestrationTests(unittest.TestCase):
    def setUp(self):
        self.pane = {"id": "%0", "host_id": "localhost", "path": "/tmp",
                     "title": "t", "command": "claude"}

    def run_flow(self, transport, **kwargs):
        kwargs.setdefault("idle_check", lambda *args: "idle")
        kwargs.setdefault("verify_timeout", 5)
        kwargs.setdefault("verify_poll", 0)
        return pane_restart.restart_and_resume(
            transport, "%0", self.pane, "claude", **kwargs)

    def test_happy_path_resumes_and_verifies(self):
        transport = FakeTransport(
            {"provider": "claude", "session_id": "abc12345",
             "messages": [{"role": "assistant", "text": "hi"}], "mtime": 0})
        result = self.run_flow(transport)
        self.assertEqual(result["status"], "resumed")
        self.assertEqual(result["session_id"], "abc12345")
        self.assertTrue(result["verified"])
        self.assertEqual(transport.respawned,
                         [["claude", "--resume", "abc12345"]])

    def test_busy_pane_is_refused_and_never_respawned(self):
        transport = FakeTransport(
            {"provider": "claude", "session_id": "abc12345",
             "messages": [{"role": "assistant", "text": "hi"}]})
        with self.assertRaises(RestartResumeError):
            self.run_flow(transport, idle_check=lambda *args: "busy")
        self.assertEqual(transport.respawned, [])

    def test_unknown_status_is_refused(self):
        transport = FakeTransport(
            {"provider": "claude", "session_id": "abc12345",
             "messages": [{"role": "assistant", "text": "hi"}]})
        with self.assertRaises(RestartResumeError):
            self.run_flow(transport, idle_check=lambda *args: "unknown")
        self.assertEqual(transport.respawned, [])

    def test_no_session_is_refused_and_never_respawned(self):
        transport = FakeTransport(
            RuntimeError("no Claude transcript for /tmp"),
            info={"provider": "claude", "session_id": "", "argv": ["claude"],
                  "pane_pid": "100"})
        with self.assertRaises(RestartResumeError):
            self.run_flow(transport)
        self.assertEqual(transport.respawned, [])

    def test_no_agent_argv_is_refused(self):
        transport = FakeTransport(
            {"provider": "claude", "session_id": "abc12345",
             "messages": [{"role": "assistant", "text": "hi"}]},
            info={"provider": "claude", "session_id": "", "argv": [],
                  "pane_pid": "100"})
        with self.assertRaises(RestartResumeError):
            self.run_flow(transport)
        self.assertEqual(transport.respawned, [])

    def test_verification_failure_is_reported(self):
        transport = FakeTransport(
            {"provider": "claude", "session_id": "abc12345",
             "messages": [{"role": "assistant", "text": "hi"}]})
        # the respawned process never shows the resume hint: verification fails
        original = transport.restart_resume
        def wrong_session(*args, **kwargs):
            original(*args, **kwargs)
            transport.info["session_id"] = "another-session"
        transport.restart_resume = wrong_session
        with self.assertRaises(RestartResumeError):
            self.run_flow(transport, verify_timeout=1)
        self.assertEqual(len(transport.respawned), 1)


if __name__ == "__main__":
    unittest.main()
