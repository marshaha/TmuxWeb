"""WorkBuddy headless 客户端（wb_http）+ cookie store 单测，不联网。

包路径 import（from plugins.workbuddy import ...），绝不往 sys.path 头部
插 plugins/workbuddy——那会影子 agent 插件的 plugin.py（旧 CI 红因）。
"""

import io
import json
import os
import stat
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from plugins.workbuddy import cookies as cookie_store  # noqa: E402
from plugins.workbuddy import wb_http  # noqa: E402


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
        conv._handle(json.dumps(chunk("user_message_chunk", "问", None)))
        conv._handle(json.dumps(chunk("agent_message_chunk", "1", "m1")))
        conv._handle(json.dumps(chunk("agent_message_chunk", "2", "m1")))
        msgs, running = conv.state()
        self.assertEqual([(m["role"], m["text"]) for m in msgs],
                         [("user", "问"), ("assistant", "12")])
        self.assertFalse(running)

    def test_stream_user_chunk_dedupes_with_history_echo(self):
        conv = FakeConv()
        conv._handle(json.dumps(chunk("user_message_chunk", "好", None)))
        conv._handle(json.dumps(chunk("user_message_chunk", "好", "u1")))
        msgs, _ = conv.state()
        self.assertEqual(len(msgs), 1)
        self.assertEqual(msgs[0]["id"], "u1")

    def test_status_and_final_stop_drive_running(self):
        conv = FakeConv()
        snap = {"sessionUpdate": "session_info_update",
                "_meta": {"codebuddy.ai": {"isSnapshot": True, "status": "completed"}}}
        conv._handle(json.dumps({"method": "session/update",
                                 "params": {"update": snap}}))
        self.assertFalse(conv.state()[1])
        conv._handle(json.dumps({"method": "session/update",
                                 "params": {"update": {
                                     "sessionUpdate": "session_info_update",
                                     "_meta": {"codebuddy.ai": {"status": "working"}}}}}))
        self.assertTrue(conv.state()[1])
        conv._handle(json.dumps({"method": "session/update",
                                 "params": {"update": {
                                     "sessionUpdate": "session_info_update",
                                     "_meta": {"codebuddy.ai": {"isFinalStop": True}}}}}))
        self.assertFalse(conv.state()[1])


class UploadFileTests(unittest.TestCase):
    def test_upload_returns_resource_link_block(self):
        calls = {}
        presigned = {"code": 0, "data": {"items": [{
            "object_key": "agentserver/u/uploads/x-a.txt",
            "upload_url": "https://cos.example/up?sig=1",
            "download_url": "https://cos.example/dl?sig=2"}]}}

        def fake_request(cookie, path, payload=None, headers=None, timeout=120, **cb):
            calls["path"] = path
            calls["payload"] = payload
            calls["callbacks"] = cb
            return 200, json.dumps(presigned)

        class FakeResp(io.BytesIO):
            status = 200

            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

        def fake_urlopen(req, timeout=None):
            calls["put"] = (req.full_url, req.data, req.headers.get("Content-type"))
            return FakeResp(b"")

        with patch.object(wb_http, "request", fake_request), \
                patch.object(wb_http.urllib.request, "urlopen", fake_urlopen):
            block = wb_http.upload_file("c=1", "a.txt", b"hello", "text/plain",
                                        on_set_cookie=lambda raw: None)

        self.assertEqual(calls["path"], "/console/as/support/presigned_url")
        self.assertEqual(calls["payload"]["object_keys"][0].split("/")[0], "uploads")
        self.assertTrue(calls["payload"]["object_keys"][0].endswith("-a.txt"))
        self.assertIn("on_set_cookie", calls["callbacks"])
        self.assertEqual(calls["put"], ("https://cos.example/up?sig=1", b"hello", "text/plain"))
        self.assertEqual(block["type"], "resource_link")
        self.assertEqual(block["uri"], "https://cos.example/dl?sig=2")
        self.assertEqual(block["name"], "a.txt")
        self.assertEqual(block["_meta"]["attachmentTransport"], "cloud")
        self.assertEqual(block["mimeType"], "text/plain")
        self.assertEqual(block["_meta"]["size"], 5)
        self.assertEqual(block["_meta"]["codebuddy.ai"]["originalUri"],
                         "https://cos.example/dl?sig=2")


class RequestCallbackTests(unittest.TestCase):
    def test_set_cookie_and_response_callbacks_fire(self):
        seen = {}

        class Headers:
            def get_all(self, name):
                return ["session=rotated; Domain=.workbuddy.ai; Path=/; Max-Age=3600"]

        class FakeResp(io.BytesIO):
            status = 200
            headers = Headers()

            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

        def fake_urlopen(req, timeout=None):
            seen["cookie_header"] = req.headers.get("Cookie")
            return FakeResp(b'{"code":0,"data":{}}')

        with patch.object(wb_http.urllib.request, "urlopen", fake_urlopen):
            status, _ = wb_http.request(
                "session=old", "/console/enterprises/personal/models",
                on_set_cookie=lambda raw: seen.setdefault("set_cookie", raw),
                on_response=lambda m, p, s: seen.setdefault("response", (m, p, s)))
        self.assertEqual(status, 200)
        self.assertEqual(seen["cookie_header"], "session=old")
        self.assertEqual(len(seen["set_cookie"]), 1)
        self.assertIn("session=rotated", seen["set_cookie"][0])
        self.assertEqual(seen["response"],
                         ("GET", "/console/enterprises/personal/models", 200))


class CookieStoreTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = Path(self.tmp.name) / "cookies.json"
        self.store = cookie_store.CookieStore(self.path)

    def test_import_filters_domains_and_pads_session_expiry(self):
        before = time.time()
        accepted = self.store.import_cookies([
            {"name": "session", "value": "s1", "domain": ".workbuddy.ai",
             "session": True},
            {"name": "other", "value": "x", "domain": ".example.com"},
            {"name": "cn", "value": "y", "domain": "www.workbuddy.cn",
             "expirationDate": before + 7200},
            {"name": "bad;name", "value": "z", "domain": ".workbuddy.ai"},
            {"name": "gone", "value": "z", "domain": ".workbuddy.ai",
             "expirationDate": before - 10},
        ])
        self.assertEqual(accepted, 2)
        header = self.store.header()
        self.assertIn("session=s1", header)
        self.assertIn("cn=y", header)
        self.assertNotIn("example", header)
        status = self.store.status()
        self.assertTrue(status["has_session"])
        self.assertEqual(status["cookie_count"], 2)
        # session cookie 补 30 天
        self.assertGreater(status["session_expires_at"], before + 29 * 86400)
        # 值不进 status
        self.assertNotIn("s1", json.dumps(status))

    def test_file_is_0600_and_reloads(self):
        self.store.import_cookies(
            [{"name": "session", "value": "s1", "domain": ".workbuddy.ai"}])
        self.assertEqual(stat.S_IMODE(os.stat(self.path).st_mode), 0o600)
        fresh = cookie_store.CookieStore(self.path)
        self.assertIn("session=s1", fresh.header())

    def test_header_requires_session(self):
        with self.assertRaises(cookie_store.NotLoggedIn):
            self.store.header()
        self.store.import_cookies(
            [{"name": "other", "value": "x", "domain": ".workbuddy.ai"}])
        with self.assertRaises(cookie_store.NotLoggedIn):
            self.store.header()
        self.assertFalse(self.store.status()["has_session"])

    def test_set_cookie_merge_refreshes_and_persists(self):
        self.store.import_cookies(
            [{"name": "session", "value": "old", "domain": ".workbuddy.ai",
              "expirationDate": time.time() + 3600}])
        changed = self.store.merge_set_cookie([
            "session=new; Domain=.workbuddy.ai; Path=/; Max-Age=86400; HttpOnly; Secure",
            "tracker=t1; Domain=.example.com; Path=/",
        ])
        self.assertEqual(changed, 1)
        self.assertIn("session=new", self.store.header())
        self.assertNotIn("tracker", self.store.header())
        # 落盘了：新 store 读到新值，期限被续到 ~1 天后
        fresh = cookie_store.CookieStore(self.path)
        self.assertIn("session=new", fresh.header())
        self.assertGreater(fresh.status()["session_expires_at"],
                           time.time() + 80000)

    def test_set_cookie_delete_and_expired_prune(self):
        self.store.import_cookies([
            {"name": "session", "value": "s1", "domain": ".workbuddy.ai"},
            {"name": "temp", "value": "t", "domain": ".workbuddy.ai",
             "expirationDate": time.time() + 3600},
        ])
        self.store.merge_set_cookie(
            ["temp=; Domain=.workbuddy.ai; Path=/; Max-Age=0"])
        self.assertNotIn("temp=", self.store.header())
        # 服务端删 session → 未登录
        self.store.merge_set_cookie(
            ["session=; Domain=.workbuddy.ai; Path=/; "
             "Expires=Thu, 01 Jan 1970 00:00:00 GMT"])
        with self.assertRaises(cookie_store.NotLoggedIn):
            self.store.header()

    def test_expired_on_disk_pruned_on_load(self):
        self.path.write_text(json.dumps({"cookies": [
            {"name": "session", "value": "old", "domain": "workbuddy.ai",
             "path": "/", "expires": time.time() - 5},
        ]}))
        with self.assertRaises(cookie_store.NotLoggedIn):
            self.store.header()
        self.assertEqual(self.store.status()["cookie_count"], 0)


if __name__ == "__main__":
    unittest.main()
