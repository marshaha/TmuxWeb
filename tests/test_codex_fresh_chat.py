"""old#53 must never inherit the conversation of old#32 in the same cwd."""
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch
from urllib.error import HTTPError

import federation
import remote_hosts
import tmux_web
import transcript_reader as tr


FRESH = "0199aaaa-1111-2222-3333-444455556666"
SIBLING = "0199bbbb-1111-2222-3333-444455556666"
EMPTY = "this session has no messages yet"


class FreshCodexTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name)
        self.locks = self.home / ".codex/thread-writer-locks"
        self.locks.mkdir(parents=True)
        self.sessions = self.home / ".codex/sessions/2026"
        self.sessions.mkdir(parents=True)
        self.write(SIBLING)
        (self.home / ".codex/session_index.jsonl").write_text(
            json.dumps(dict(id=SIBLING, thread_name="Review")) + "\n")

    def write(self, sid):
        row = dict(type="response_item", payload=dict(type="message", role="user",
                   content=[dict(type="input_text", text=sid)]))
        metadata = dict(type="session_meta", payload=dict(cwd="/work", id=sid))
        (self.sessions / ("rollout-" + sid + ".jsonl")).write_text(
            json.dumps(metadata) + "\n" + json.dumps(row) + "\n")

    def test_writer_below_shell_startup_and_ambiguity(self):
        root = self.home / "proc"
        (root/"1/task/1").mkdir(parents=True)
        (root/"1/task/1/children").write_text("2")
        (root/"1/comm").write_text("zsh")
        (root/"2/fd").mkdir(parents=True)
        (root/"2/comm").write_text("codex")
        (root/"2/cmdline").write_bytes(b"codex\0--no-daemon\0")
        (self.locks/(SIBLING+".lock")).touch()
        def lookup():
            return tr.codex_live_thread(self.home, "1", root)
        self.assertEqual(lookup(), "")
        (root/"2/fd/3").symlink_to(self.locks/(FRESH+".lock"))
        self.assertEqual(lookup(), FRESH)
        (root/"2/fd/4").symlink_to(self.locks/(SIBLING+".lock"))
        self.assertEqual(lookup(), "")
        with self.assertRaisesRegex(tr.TranscriptError, EMPTY):
            tr.read_transcript("codex", "/work", "Review", home=self.home, hint=lookup())

    def test_missing_resume_never_falls_through_to_title_or_cwd(self):
        with self.assertRaisesRegex(tr.TranscriptError, EMPTY):
            tr.read_transcript("codex", "/work", "Review", home=self.home, hint=FRESH)
        self.assertEqual(tr.read_transcript("codex", "/work", "", home=self.home, hint=SIBLING)["session_id"], SIBLING)

    @unittest.skipUnless(Path("/proc/self/fd").exists(), "Linux writer lock")
    def test_native_owner_and_ssh_before_and_after_first_message(self):
        # A copied `sleep` named codex dies instantly where sleep is a
        # multi-call coreutils binary ("unknown program 'codex'" on the
        # GitHub runner). Rename via prctl instead: comm becomes codex
        # on any Linux, and the inherited lock fd stays open.
        program = [sys.executable, "-c",
                   "import ctypes, time;"
                   "ctypes.CDLL(None).prctl(15, b'codex', 0, 0, 0);"
                   "time.sleep(40)"]
        tmux = self.home/"tmux"
        tmux.write_text("""#!/bin/sh
case "$*" in
 *pane_pid*) echo "$FAKE_PID";;
 *) echo '/work<::>Review<::>codex';;
esac
""")
        tmux.chmod(0o700)
        def remote():
            result = subprocess.run(["sh","-c",remote_hosts.REMOTE_TRANSCRIPT_SCRIPT,"sh","%53"],
                                    capture_output=True, timeout=10)
            return remote_hosts.parse_transcript_response(result.stdout)
        with (self.locks/(FRESH+".lock")).open("w") as lock:
            child = subprocess.Popen(program, pass_fds=(lock.fileno(),))
        self.addCleanup(child.wait)
        self.addCleanup(child.terminate)
        pid = str(child.pid)
        # Under a single-core runner /proc/comm can briefly still name the
        # Python parent after Popen returns. Wait for the fake writer itself.
        deadline = time.monotonic() + 2
        while (Path("/proc")/pid/"comm").read_text().strip() != "codex":
            if time.monotonic() >= deadline:
                self.fail("mock Codex process never became visible")
            time.sleep(.01)
        pane = dict(id="%53", pane_pid=pid, provider="codex", command="codex", path="/work", title="Review")
        backend = tmux_web.TmuxBackend()
        with patch.dict(os.environ, HOME=str(self.home), TMUX_BIN=str(tmux), FAKE_PID=pid):
            with self.assertRaisesRegex(tmux_web.TmuxError, EMPTY):
                backend.transcript("%53", pane=pane)
            with self.assertRaisesRegex(RuntimeError, EMPTY):
                remote()
            self.write(FRESH)
            self.write(SIBLING)
            self.assertEqual(backend.transcript("%53", pane=pane)["messages"][0]["text"], FRESH)
            header, body = remote()
            self.assertEqual(header["TMUXWEB_SESSION"], FRESH)
            self.assertIn(FRESH, body)
            self.assertNotIn(SIBLING, body)

    def test_federation_does_not_retry_or_hide_empty_session(self):
        client = federation.FedClient("https://test.invalid", "https://backup.invalid", "fake")
        for code in (409, 503):
            error = HTTPError("url", code, "error", {}, io.BytesIO(json.dumps(dict(detail=EMPTY)).encode()))
            with patch("urllib.request.urlopen", side_effect=error) as call:
                with self.assertRaisesRegex(RuntimeError, EMPTY):
                    client.transcript("%53")
                call.assert_called_once()
        error = HTTPError("url", 503, "error", {}, io.BytesIO(b'{"detail":"offline"}'))
        with patch("urllib.request.urlopen", side_effect=error):
            with self.assertRaises(federation.FederationError):
                client.transcript("%53")

    def test_poll_replaces_history_with_identical_message_ids(self):
        from tests.test_federation import make_client, FakeTmux
        client, _, _ = make_client()
        self.addCleanup(client.close)
        client.post("/login", data={"password": "unit-test-admin-password"})
        url = "/api/panes/%254/transcript"
        def history(sid):
            return dict(provider="codex", session_id=sid, mtime=5, pane="%4",
                        messages=[dict(id="m1", role="user", text=sid, timestamp=5)])
        with patch.object(FakeTmux, "transcript", create=True, return_value=history(SIBLING)):
            first = client.get(url).json()
        with patch.object(FakeTmux, "transcript", create=True, return_value=history(FRESH)):
            new = client.get(url, params={"sig":first["signature"], "since":"m1"}).json()
        self.assertFalse(new.get("incremental"))
        self.assertEqual(new["messages"][0]["text"], FRESH)
        token = client.post("/api/fed/tokens", json={"label":"peer","scopes":["view"],"panes":["%4"]}).json()["token"]
        with patch.object(FakeTmux, "transcript", create=True, side_effect=tmux_web.TmuxError(EMPTY)):
            result = client.get("/api/fed/panes/%254/transcript",headers={"Authorization":"Bearer "+token})
        self.assertEqual(result.status_code,409)
        self.assertEqual(result.json()["detail"],EMPTY)
