import os
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
os.environ["MUSE_HARNESS_HOME"] = tempfile.mkdtemp(prefix="harness-test-")
import harness  # noqa: E402


class TestPure(unittest.TestCase):
    def test_validate_send(self):
        self.assertEqual(harness.validate_send(
            {"chat_title": "t", "text": "hi"}), "")
        self.assertTrue(harness.validate_send({"text": "hi"}))
        self.assertTrue(harness.validate_send(
            {"chat_title": "t", "text": "  "}))
        self.assertTrue(harness.validate_send("nope"))
        self.assertEqual(harness.validate_send(
            {"session_id": "s1", "text": "hi"}), "")

    def test_resolve_title(self):
        sessions = [{"session_id": "a", "title": "试验"},
                    {"session_id": "b", "title": "试验"},
                    {"id": "c", "name": "唯一"}]
        self.assertEqual(harness.resolve_title(sessions, "唯一"), ("c", ""))
        self.assertIsNone(harness.resolve_title(sessions, "试验")[0])
        self.assertIsNone(harness.resolve_title(sessions, "不存在")[0])

    def test_new_text(self):
        self.assertEqual(harness.new_text("abc", "abcXYZ"), "XYZ")
        self.assertEqual(harness.new_text("", "hi"), "hi")

    def test_token_and_kill_switch(self):
        harness.ensure_home()
        token = harness.TOKEN_FILE.read_text().strip()
        self.assertTrue(harness.check_token(token))
        self.assertFalse(harness.check_token("wrong"))
        self.assertEqual(oct(harness.HOME.stat().st_mode)[-3:], "700")
        self.assertEqual(oct(harness.TOKEN_FILE.stat().st_mode)[-3:], "600")
        self.assertFalse(harness.disabled())
        harness.DISABLED.write_text("")
        self.assertTrue(harness.disabled())
        result = harness.do_send("t", "hi")
        self.assertFalse(result["ok"])
        self.assertFalse(harness.do_gateway("create", "hi")["ok"])
        harness.DISABLED.unlink()



class TestKeepalive(unittest.TestCase):
    def test_classify_probe(self):
        self.assertEqual(harness.classify_probe(True, True, False), "ok")
        self.assertEqual(harness.classify_probe(False, False, False),
                         "needs_login")
        self.assertEqual(harness.classify_probe(True, False, False),
                         "gateway_down")
        self.assertEqual(harness.classify_probe(True, True, True),
                         "disabled")

    def test_health_state_shape(self):
        h = harness.health_state()
        for k in ("ok", "disabled", "state", "last_probe_at",
                  "probe_interval_s"):
            self.assertIn(k, h)


if __name__ == "__main__":
    unittest.main()
