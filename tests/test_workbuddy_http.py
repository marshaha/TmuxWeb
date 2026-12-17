"""WorkBuddy headless HTTP 客户端（wb_http）的纯函数/事件拼接单测，不联网。"""

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "plugins" / "workbuddy"))

import wb_http  # noqa: E402


class CreditsTextTests(unittest.TestCase):
    def test_formats(self):
        self.assertEqual(wb_http.credits_text("x0.15"), "0.15x")
        self.assertEqual(wb_http.credits_text("x0.00"), "0.00x")
        self.assertEqual(wb_http.credits_text("x1.33 credits"), "1.33x")
        self.assertEqual(wb_http.credits_text(""), "")


class FakeConv(wb_http.Conv):
    """不连 SSE：直接把事件喂给 _handle。"""

    def __init__(self):
        self.messages = []
        self._by_id = {}
        self.running = False
        self.loaded = False
        self.error = ""
        self.closed = False
        import threading
        self._lock = threading.Lock()
        self._id = 10
        self._load_id = None
        self._last_event = 0.0
        self._event_count = 0


def chunk(kind, text, mid=None, **meta):
    upd = {"sessionUpdate": kind, "content": {"type": "text", "text": text}}
    if mid:
        upd["messageId"] = mid
    return {"method": "session/update",
            "params": {"update": upd, "_meta": {"codebuddy.ai": meta}}}


class ConvEventTests(unittest.TestCase):
    def test_chunks_join_by_message_id(self):
        conv = FakeConv()
        conv._handle(wb_http.json.dumps(chunk("user_message_chunk", "问", None)))
        conv._handle(wb_http.json.dumps(chunk("agent_message_chunk", "1", "m1")))
        conv._handle(wb_http.json.dumps(chunk("agent_message_chunk", "2", "m1")))
        msgs, running = conv.state()
        self.assertEqual([(m["role"], m["text"]) for m in msgs],
                         [("user", "问"), ("assistant", "12")])

    def test_stream_user_chunk_dedupes_with_history_echo(self):
        conv = FakeConv()
        conv._handle(wb_http.json.dumps(chunk("user_message_chunk", "好", None)))
        conv._handle(wb_http.json.dumps(chunk("user_message_chunk", "好", "u1")))
        msgs, _ = conv.state()
        self.assertEqual(len(msgs), 1)
        self.assertEqual(msgs[0]["id"], "u1")

    def test_status_and_final_stop_drive_running(self):
        conv = FakeConv()
        # 历史快照不算在跑
        snap = {"sessionUpdate": "session_info_update",
                "_meta": {"codebuddy.ai": {"isSnapshot": True, "status": "completed"}}}
        conv._handle(wb_http.json.dumps({"method": "session/update",
                                          "params": {"update": snap}}))
        self.assertFalse(conv.state()[1])
        conv._handle(wb_http.json.dumps({"method": "session/update",
                                         "params": {"update": {
                                             "sessionUpdate": "session_info_update",
                                             "_meta": {"codebuddy.ai": {"status": "working"}}}}}))
        self.assertTrue(conv.state()[1])
        conv._handle(wb_http.json.dumps({"method": "session/update",
                                         "params": {"update": {
                                             "sessionUpdate": "session_info_update",
                                             "_meta": {"codebuddy.ai": {"isFinalStop": True}}}}}))
        self.assertFalse(conv.state()[1])


if __name__ == "__main__":
    unittest.main()
