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


class NativeKimiTests(unittest.TestCase):
    session = "session_27535699-1374-4692-9518-4580761a0118"
    other = "session_17535699-1374-4692-9518-4580761a0118"
    pane = {"id":"%0", "host_id":"localhost", "path":"/workspace/project", "command":"kimi-code"}
    replies = ["First isolated answer with enough identifiable text for a screen comparison.",
               "Second answer confirming the result of this independent test of restart and resume."]

    def welcome(self, session, cwd="/workspace/project"):
        return (" │  ▐█▛█▛█▌  Welcome to Kimi Code!  │\n │  ▐█████▌  Send /help for help information.  │\n"
                f" │  Directory: {cwd}  │\n │  Session:  {session}  │\n │  Model: local  │\n"
                " │  Version: 2.8.1  │\n ╰────────╯\n")

    def transport(self, before=None, after=None):
        # The final failed prompt has no assistant answer. Kimi also rewrites
        # the process title on resume, so neither argv contains a session ID.
        messages = [{"role":"assistant","text":text} for text in self.replies] + [{"role":"user","text":"go"}]
        tx = FakeTransport({"session_id":self.session, "messages":messages},
                           info={"pane_pid":"100","provider":"kimi","argv":["kimi-code"],"session_id":""})
        tx.list_panes = lambda: [self.pane]
        history = self.welcome(self.session) + "tool output\n"*180 + "\n".join(self.replies)
        tx.capture = lambda *args, **kw: (after if after is not None else self.welcome(self.session)) if tx.respawned else (
            before if before is not None else history)
        return tx

    def run_flow(self, tx):
        return pane_restart.restart_and_resume(tx,"%0",self.pane,"kimi",idle_check=lambda *args: tx.status,
                                              verify_timeout=0)

    def test_failed_last_user_turn_and_rewritten_argv_resume_the_original_session(self):
        tx = self.transport()
        self.assertTrue(self.run_flow(tx)["verified"])
        self.assertEqual(tx.respawned, [["kimi","--session",self.session]])

    def test_busy_stale_quoted_and_ambiguous_screen_evidence_do_not_restart(self):
        tx = self.transport()
        tx.status = "busy"
        with self.assertRaises(RestartResumeError):
            self.run_flow(tx)
        self.assertFalse(tx.respawned)
        for before in (self.welcome(self.other), self.welcome(self.session, "/elsewhere"),
                       self.welcome(self.session) + self.welcome(""), "quoted session: "+self.session):
            with self.subTest(before=before):
                tx = self.transport(before+"\n".join(self.replies))
                with self.assertRaises(RestartResumeError):
                    self.run_flow(tx)
                self.assertFalse(tx.respawned)
        for replies in ([self.replies[0]]*2, list(reversed(self.replies))):
            tx = self.transport(self.welcome(self.session)+"\n".join(replies))
            with self.assertRaises(RestartResumeError):
                self.run_flow(tx)
            self.assertFalse(tx.respawned)

    def test_missing_or_wrong_new_welcome_cannot_verify(self):
        for frame in ("", self.welcome(self.other)):
            tx = self.transport(after=frame)
            with self.assertRaises(pane_restart.ResumeUnverified):
                self.run_flow(tx)
            self.assertEqual(len(tx.respawned), 1)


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

    def test_explicit_access_changes_only_launch_flags_and_keeps_native_session(self):
        for name, flags, resume in [
                ("codex", ["--no-daemon", "--dangerously-bypass-approvals-and-sandbox"], "resume"),
                ("claude", ["--dangerously-skip-permissions"], "--resume"),
                ("kimi", ["--auto"], "--session"),
                ("hermes", ["--yolo"], "--resume")]:
            for full in (False, True):
                with self.subTest(name=name, full=full):
                    sid = "abc12345"
                    fake = FakeTransport({"session_id":sid}, info={
                        "provider":name, "session_id":sid, "pane_pid":"100", "argv":[name]})
                    result = pane_restart.restart_and_resume(
                        fake, "%0", dict(self.pane, command=name), name,
                        idle_check=lambda *args: "idle", full_access=full, verify_timeout=1, verify_poll=0)
                    self.assertEqual(fake.respawned, [[name, *(flags if full else []), resume, sid]])
                    self.assertEqual(result["full_access"], full)
                    self.assertEqual((result["previous_pid"], result["pane_pid"]), ("100", "200"))
                    self.assertTrue(result["verified"])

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
