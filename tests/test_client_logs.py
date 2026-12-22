"""One-tap iOS diagnostic log upload: stored sanitized, id returned."""
import os
import tempfile
import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient

from tests.test_federation import federation_app, memory_stores
from tests.test_tmux_web import FakeTmux


class ClientLogTests(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        env = patch.dict(os.environ,
                         {"TMUX_WEB_CLIENT_LOG_DIR": self.dir})
        env.start()
        self.addCleanup(env.stop)
        self.owner = TestClient(
            federation_app(FakeTmux(), *memory_stores()))
        self.addCleanup(self.owner.close)
        self.owner.post("/login",
                        data={"password": "unit-test-admin-password"})

    def test_upload_stores_sanitized_and_returns_id(self):
        resp = self.owner.post("/api/client-logs", json={
            "app_version": "0.108.10", "platform": "ios",
            "log": "scroll dist=10 Bearer abcdef0123456789 "
                   "token=supersecret msgs=42"})
        self.assertEqual(resp.status_code, 200, resp.text)
        log_id = resp.json()["id"]
        path = os.path.join(self.dir, log_id + ".log")
        with open(path, encoding="utf-8") as fh:
            text = fh.read()
        self.assertIn("msgs=42", text)
        self.assertNotIn("supersecret", text)
        self.assertNotIn("abcdef0123456789", text)

    def test_upload_requires_auth(self):
        anon = TestClient(self.owner.app)
        self.addCleanup(anon.close)
        resp = anon.post("/api/client-logs",
                         json={"log": "x"})
        self.assertIn(resp.status_code, (401, 403))
