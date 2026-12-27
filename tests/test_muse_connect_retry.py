"""0.179: pre-send connect/history failure friendly mapping."""

from unittest import TestCase

from plugins.muse.plugin import MuseLink

TLS = ("VM request failed: Client network socket disconnected "
       "before secure TLS connection was established")


class FriendlyWorkerErrorTest(TestCase):
    def test_connect_failed_maps_friendly_keeps_code_and_raw(self):
        bubble, code, raw = MuseLink._friendly_worker_error({
            "type": "error", "phase": "pre_send",
            "code": "connect_failed", "error": TLS, "attempts": 3})
        self.assertEqual(code, "connect_failed")
        self.assertEqual(raw, TLS)
        self.assertIn("连接 Muse 失败", bubble)
        self.assertIn("已重试 3 次", bubble)
        self.assertIn("消息未发送", bubble)
        self.assertNotIn("socket disconnected", bubble)

    def test_history_failed_and_worker_friendly_passthrough(self):
        bubble, code, raw = MuseLink._friendly_worker_error({
            "phase": "pre_send", "code": "history_failed",
            "error": "连接 Muse 失败（代理/TLS 抖动，已重试 3 次），"
                     "消息未发送，请再发一次",
            "detail": TLS, "attempts": 3})
        self.assertEqual(code, "history_failed")
        self.assertEqual(raw, TLS)
        self.assertNotIn("VM request", bubble)

    def test_post_send_and_other_codes_not_mapped(self):
        bubble, code, _ = MuseLink._friendly_worker_error({
            "phase": "post_send", "code": "connect_failed",
            "error": TLS})
        self.assertEqual(bubble, TLS)
        bubble, code, _ = MuseLink._friendly_worker_error({
            "phase": "pre_send", "code": "reauth_required",
            "error": "session expired"})
        self.assertEqual((bubble, code),
                         ("session expired", "reauth_required"))
