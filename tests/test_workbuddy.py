"""WorkBuddy 插件：路由、鉴权、上传暂存、worker 崩溃恢复（假 worker，不开浏览器）。"""

import json
import os
import shutil
import stat
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from test_plugins import PASSWORD, make_app  # noqa: E402

FAKE = Path(__file__).resolve().parent / "fixtures" / "workbuddy_fake_worker.py"
PAGE = {"X-Tmuxweb-Workbuddy": "page"}


class WorkBuddyPluginTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        fake = Path(self.tmp.name) / "fake_worker.py"
        shutil.copy(FAKE, fake)
        fake.chmod(fake.stat().st_mode | stat.S_IEXEC)
        # plugin.py 用 [config.python, worker.py] 起 worker；假 worker 忽略第二个参数。
        # shebang 指向 env python3，测试环境里就是跑测试的解释器。
        config = json.dumps({"python": str(fake)})
        patcher = patch.dict(os.environ, {"TMUX_WEB_PLUGIN_WORKBUDDY_CONFIG": config})
        patcher.start()
        self.addCleanup(patcher.stop)
        self.client = make_app(plugins="workbuddy")
        self.client.post("/login", data={"password": PASSWORD}, follow_redirects=False)

    def test_status_and_tasks_come_from_the_worker(self):
        status = self.client.get("/api/workbuddy/status").json()
        self.assertTrue(status["logged_in"])
        self.assertTrue(status["worker_running"])
        tasks = self.client.get("/api/workbuddy/tasks").json()["tasks"]
        self.assertEqual(tasks[0]["id"], "task-1")
        detail = self.client.get("/api/workbuddy/tasks/task-1").json()
        self.assertEqual(detail["messages"][0]["text"], "pineapple-42")

    def test_create_with_upload_passes_file_content_to_worker(self):
        res = self.client.post(
            "/api/workbuddy/tasks", headers=PAGE,
            data={"prompt": "读附件"},
            files=[("files", ("probe.txt", b"magic pineapple-42", "text/plain"))])
        self.assertEqual(res.status_code, 201, res.text)
        self.assertEqual(res.json()["files"],
                         [{"name": "probe.txt", "content": "magic pineapple-42"}])

    def test_writes_need_the_page_header(self):
        res = self.client.post("/api/workbuddy/tasks", data={"prompt": "hi"})
        self.assertEqual(res.status_code, 403)
        res = self.client.post("/api/workbuddy/input", json={"kind": "goto"})
        self.assertEqual(res.status_code, 403)

    def test_empty_message_is_rejected(self):
        res = self.client.post("/api/workbuddy/tasks", headers=PAGE, data={"prompt": "  "})
        self.assertEqual(res.status_code, 422)

    def test_worker_error_maps_to_http_status(self):
        res = self.client.post("/api/workbuddy/tasks", headers=PAGE, data={"prompt": "FAIL"})
        self.assertEqual(res.status_code, 409)
        self.assertIn("未登录", res.json()["detail"])

    def test_worker_death_is_reported_and_next_call_restarts_it(self):
        res = self.client.post("/api/workbuddy/tasks", headers=PAGE, data={"prompt": "DIE"})
        self.assertIn(res.status_code, (502, 504), res.text)
        status = self.client.get("/api/workbuddy/status")
        self.assertEqual(status.status_code, 200, status.text)
        self.assertTrue(status.json()["logged_in"])

    def test_screen_is_an_image_with_login_header(self):
        res = self.client.get("/api/workbuddy/screen")
        self.assertEqual(res.status_code, 200)
        self.assertEqual(res.headers["content-type"], "image/jpeg")
        self.assertEqual(res.headers["x-workbuddy-logged-in"], "1")

    def test_input_rejects_unknown_keys(self):
        res = self.client.post("/api/workbuddy/input", headers=PAGE,
                               json={"kind": "key", "key": "F13"})
        self.assertEqual(res.status_code, 422)

    def test_upload_filename_cannot_escape_the_staging_dir(self):
        res = self.client.post(
            "/api/workbuddy/tasks", headers=PAGE, data={"prompt": "x"},
            files=[("files", ("../../evil.txt", b"x", "text/plain"))])
        self.assertEqual(res.status_code, 201, res.text)
        self.assertEqual(res.json()["files"][0]["name"], "evil.txt")

    def test_task_id_traversal_is_rejected(self):
        res = self.client.get("/api/workbuddy/tasks/..%2F..%2Fetc")
        self.assertIn(res.status_code, (404, 422))

    def test_cookie_import_round_trip(self):
        res = self.client.post("/api/workbuddy/login/cookies", headers=PAGE, json={
            "cookies": [{"name": "session", "value": "x", "domain": ".workbuddy.ai"}]})
        self.assertEqual(res.status_code, 200, res.text)
        self.assertEqual(res.json()["imported"], 1)
        res = self.client.post("/api/workbuddy/login/cookies", headers=PAGE,
                               json={"cookies": []})
        self.assertEqual(res.status_code, 422)

    def test_json_message_is_acknowledged_before_the_worker_round_trip(self):
        token = "upfast0001"
        res = self.client.put(
            f"/api/workbuddy/tasks/task-1/uploads/{token}?name=probe.txt&total=18&offset=0",
            headers={**PAGE, "X-Tmuxweb-Dsh": "chat", "Content-Type": "application/octet-stream"},
            content=b"magic pineapple-42")
        self.assertEqual(res.status_code, 200, res.text)
        self.assertEqual(res.json()["receipt"], token)
        res = self.client.post(
            "/api/workbuddy/tasks/task-1/messages",
            headers={**PAGE, "X-Tmuxweb-Dsh": "chat", "Content-Type": "application/json"},
            json={"id": "m-1", "text": "读附件", "receipts": [token]})
        self.assertEqual(res.status_code, 200, res.text)
        self.assertEqual(res.json(), {"accepted": True, "id": "m-1"})

    def test_plugin_page_is_served(self):
        res = self.client.get("/plugin-assets/workbuddy/index.html")
        self.assertEqual(res.status_code, 200)
        self.assertIn("WorkBuddy", res.text)


class WorkBuddyDisabledTests(unittest.TestCase):
    def test_endpoints_absent_when_plugin_off(self):
        client = make_app(plugins="none")
        client.post("/login", data={"password": PASSWORD}, follow_redirects=False)
        self.assertEqual(client.get("/api/workbuddy/status").status_code, 404)


if __name__ == "__main__":
    unittest.main()
