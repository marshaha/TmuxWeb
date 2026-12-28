import io
import unittest
from contextlib import redirect_stderr, redirect_stdout
from unittest.mock import patch

from scripts import relay_client


class RelayClientErrorTests(unittest.TestCase):
    def test_cli_error_prints_tail_call_and_reason(self):
        error = relay_client.RelayError(
            "finished without printing marker", status=504,
            tail="BUILD FAILED: error: cannot find 'x'", call="abc123", reason="idle")
        with patch.object(relay_client, "call", side_effect=error):
            with self.assertRaises(SystemExit) as caught:
                relay_client.main(["ask", "#614", "编译"])
        text = str(caught.exception)
        self.assertIn("BUILD FAILED", text)
        self.assertIn("call: abc123", text)
        self.assertIn("reason: idle", text)

    def test_result_polls_until_late_reply(self):
        records = [{"id": "abc123", "status": "timeout", "reply": ""},
                   {"id": "abc123", "status": "ok", "reply": "BUILD SUCCEEDED"}]
        out = io.StringIO()
        with patch.object(relay_client, "call", side_effect=records), \
                patch.object(relay_client.time, "sleep", lambda _s: None), \
                redirect_stdout(out):
            self.assertEqual(relay_client.main(["result", "abc123", "--wait", "60"]), 0)
        self.assertIn("BUILD SUCCEEDED", out.getvalue())

    def test_ask_wait_late_polls_call_record(self):
        error = relay_client.RelayError("timed out", status=504, tail="still building",
                                        call="abc123", reason="timeout")
        out, err = io.StringIO(), io.StringIO()
        with patch.object(relay_client, "call",
                          side_effect=[error, {"id": "abc123", "status": "ok", "reply": "done"}]), \
                redirect_stdout(out), redirect_stderr(err):
            code = relay_client.main(["ask", "#614", "编译", "--wait-late", "60"])
        self.assertEqual(code, 0)
        self.assertIn("done", out.getvalue())
        self.assertIn("still building", err.getvalue())


if __name__ == "__main__":
    unittest.main()
