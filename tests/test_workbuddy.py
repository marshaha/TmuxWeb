"""WorkBuddy 插件（纯 headless）：路由、鉴权、cookie 导入/保鲜、上传暂存、
chat 会话行与 relay peers。假 wb_http（monkeypatch 包模块），不开浏览器、
不起子进程、不联网。"""

import json
import os
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from plugins.workbuddy import auth as wb_auth  # noqa: E402
from plugins.workbuddy import wb_http  # noqa: E402
from test_plugins import PASSWORD, make_app  # noqa: E402

PAGE = {"X-Tmuxweb-Workbuddy": "page"}
CHAT = {"X-Tmuxweb-Workbuddy": "chat"}
ROOT = Path(__file__).resolve().parent.parent

MODELS = [{"name": "Deepseek-V4.1-Flash", "credits": "0.00x", "badge": "Free",
           "id": "deepseek-v4.1-flash"},
          {"name": "Other-Model", "credits": "1.00x", "badge": "", "id": "other"}]


class FakeConv:
    """进程内假 Conv：prompt 立刻回一条 assistant，状态走 state()。"""

    registry = {}
    lock = threading.Lock()

    def __init__(self, cid, link, token):
        self.cid = cid
        self.messages = [{"id": "u0", "role": "user", "text": "hi"},
                         {"id": "a0", "role": "assistant", "text": "pineapple-42"}]
        self.running = False
        self.send_error = ""
        self.closed = False
        self.prompts = []
        with FakeConv.lock:
            FakeConv.registry[cid] = self

    def load(self):
        return self

    def wait_loaded(self, timeout=20, quiet=1.2):
        return True

    def warmup(self, model_id):
        pass

    def prompt(self, text, model_id, blocks=None, wait=True):
        self.prompts.append((text, model_id, list(blocks or [])))
        self.messages.append({"id": "", "role": "user", "text": text})
        self.messages.append({"id": "", "role": "assistant",
                              "text": "reply:" + text})
        self.running = False
        return True

    def cancel(self):
        self.running = False
        return True

    def state(self):
        return [dict(m) for m in self.messages], self.running

    def alive(self):
        return not self.closed


class WorkBuddyPluginTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.data = Path(self.tmp.name)
        (self.data / "tasks.json").write_text(json.dumps([
            {"id": "task-1", "url": "https://www.workbuddy.ai/app/conversation/task-1",
             "title": "种子任务", "created_at": 1, "updated_at": 2}]))
        FakeConv.registry = {}
        self.uploads = []
        self.created = []

        def fake_list_models(cookie, **cb):
            # 模拟服务端轮换 session：保鲜回调应把新值合并落盘
            if cb.get("on_set_cookie"):
                cb["on_set_cookie"](
                    ["session=rotated; Domain=.workbuddy.ai; Path=/; Max-Age=86400"])
            if cb.get("on_response"):
                cb["on_response"]("GET", "/console/enterprises/personal/models", 200)
            return [dict(m) for m in MODELS]

        def fake_create(cookie, prompt, model_id, **cb):
            if prompt == "FAIL":
                raise wb_http.HttpError(401, "WorkBuddy 登录态已失效，请重新登录")
            cid = f"task-new-{len(self.created) + 1}"
            self.created.append((prompt, model_id))
            return cid, "https://acp.example/acp", "tok"

        def fake_session(cookie, cid, **cb):
            return "https://acp.example/acp", "tok"

        def fake_upload(cookie, name, data, mime="application/octet-stream", **cb):
            self.uploads.append((name, data, mime))
            return {"type": "resource_link", "uri": "https://cos.example/" + name,
                    "name": name, "mimeType": mime}

        patchers = [
            patch.object(wb_http, "list_models", fake_list_models),
            patch.object(wb_http, "create_conversation", fake_create),
            patch.object(wb_http, "session_for", fake_session),
            patch.object(wb_http, "upload_file", fake_upload),
            patch.object(wb_http, "Conv", FakeConv),
            patch.dict(os.environ, {"TMUX_WEB_PLUGIN_WORKBUDDY_CONFIG": json.dumps(
                {"data_dir": str(self.data)})}),
        ]
        for patcher in patchers:
            patcher.start()
            self.addCleanup(patcher.stop)
        self.client = make_app(plugins="relay,workbuddy")
        self.client.post("/login", data={"password": PASSWORD},
                         follow_redirects=False)

    def import_cookie(self):
        res = self.client.post("/api/workbuddy/login/cookies", headers=PAGE, json={
            "cookies": [{"name": "session", "value": "good",
                         "domain": ".workbuddy.ai", "session": True},
                        {"name": "evil", "value": "x", "domain": ".example.com"}]})
        self.assertEqual(res.status_code, 200, res.text)
        return res

    # ---------------------------------------------------------- 登录态
    def test_status_without_cookie_is_logged_out_not_an_error(self):
        res = self.client.get("/api/workbuddy/status")
        self.assertEqual(res.status_code, 200, res.text)
        status = res.json()
        self.assertFalse(status["logged_in"])
        self.assertTrue(status["headless"])
        self.assertFalse(status["has_session"])
        # 任务列表照常可读；打开任务才报未登录
        tasks = self.client.get("/api/workbuddy/tasks").json()["tasks"]
        self.assertEqual(tasks[0]["id"], "task-1")
        self.assertEqual(self.client.get("/api/workbuddy/tasks/task-1").status_code, 409)

    def test_cookie_import_filters_and_set_cookie_refresh_persists(self):
        res = self.import_cookie()
        self.assertEqual(res.json()["imported"], 1)      # example.com 被过滤
        self.assertTrue(res.json()["logged_in"])
        # status 触发 list_models → Set-Cookie 轮换合并落盘；值不回显
        status = self.client.get("/api/workbuddy/status")
        self.assertTrue(status.json()["logged_in"])
        self.assertNotIn("rotated", status.text)
        self.assertNotIn("good", status.text)
        saved = json.loads((self.data / "cookies.json").read_text())
        values = {c["name"]: c["value"] for c in saved["cookies"]}
        self.assertEqual(values, {"session": "rotated"})
        self.assertEqual(oct((self.data / "cookies.json").stat().st_mode & 0o777),
                         "0o600")

    def test_cookie_import_rejects_empty_and_foreign(self):
        res = self.client.post("/api/workbuddy/login/cookies", headers=PAGE,
                               json={"cookies": []})
        self.assertEqual(res.status_code, 422)
        res = self.client.post("/api/workbuddy/login/cookies", headers=PAGE, json={
            "cookies": [{"name": "session", "value": "x", "domain": ".example.com"}]})
        self.assertEqual(res.status_code, 422)

    def test_headless_login_routes_save_token_and_status(self):
        polls = {"n": 0}

        def fake_poll(self, state):
            polls["n"] += 1
            if polls["n"] < 2:
                return None
            return {"access_token": "AT-route", "refresh_token": "RT-route",
                    "expires_at": time.time() + 3600, "domain": "", "user_id": "u1",
                    "obtained_at": time.time()}

        with patch.object(wb_auth.AuthClient, "create_state",
                          lambda self: ("st-1", "https://www.workbuddy.ai/login?state=st-1")), \
                patch.object(wb_auth.AuthClient, "poll_token", fake_poll), \
                patch.object(wb_auth.AuthClient, "probe", lambda self, at: True):
            res = self.client.post("/api/workbuddy/login/headless/start", headers=PAGE)
            self.assertEqual(res.status_code, 200, res.text)
            session = res.json()
            self.assertEqual(session["state"], "waiting")
            self.assertIn("workbuddy.ai/login", session["auth_url"])
            self.assertNotIn("st-1", json.dumps(
                {k: v for k, v in session.items() if k != "auth_url"}))
            deadline = time.time() + 10
            while time.time() < deadline:
                st = self.client.get(
                    f"/api/workbuddy/login/headless/status?id={session['id']}").json()
                if st["state"] == "done":
                    break
                time.sleep(0.1)
            self.assertEqual(st["state"], "done", st)
        saved = json.loads((self.data / "token.json").read_text())
        self.assertEqual(saved["access_token"], "AT-route")
        self.assertEqual(oct((self.data / "token.json").stat().st_mode & 0o777),
                         "0o600")
        status = self.client.get("/api/workbuddy/status")
        self.assertTrue(status.json()["logged_in"], status.text)
        self.assertEqual(status.json()["auth_mode"], "token")
        self.assertNotIn("AT-route", status.text)
        # 写接口无页面头被拒
        self.assertEqual(self.client.post(
            "/api/workbuddy/login/headless/start").status_code, 403)

    # ---------------------------------------------------------- 任务/对话
    def test_task_detail_and_create_with_upload(self):
        self.import_cookie()
        detail = self.client.get("/api/workbuddy/tasks/task-1").json()
        self.assertEqual(detail["messages"][1]["text"], "pineapple-42")
        res = self.client.post(
            "/api/workbuddy/tasks", headers=PAGE, data={"prompt": "读附件"},
            files=[("files", ("probe.txt", b"magic pineapple-42", "text/plain"))])
        self.assertEqual(res.status_code, 201, res.text)
        self.assertEqual(self.uploads, [("probe.txt", b"magic pineapple-42",
                                         "text/plain")])
        body = res.json()
        self.assertEqual(body["title"], "读附件")
        conv = FakeConv.registry[body["id"]]
        self.assertEqual(conv.prompts[0][2][0]["name"], "probe.txt")
        # 注册表落盘（原子写后的文件可读）
        rows = json.loads((self.data / "tasks.json").read_text())
        self.assertIn(body["id"], [r["id"] for r in rows])

    def test_upload_filename_cannot_escape_the_staging_dir(self):
        self.import_cookie()
        res = self.client.post(
            "/api/workbuddy/tasks", headers=PAGE, data={"prompt": "x"},
            files=[("files", ("../../evil.txt", b"x", "text/plain"))])
        self.assertEqual(res.status_code, 201, res.text)
        self.assertEqual(self.uploads[0][0], "evil.txt")

    def test_writes_need_the_page_or_chat_header(self):
        self.assertEqual(self.client.post(
            "/api/workbuddy/tasks", data={"prompt": "hi"}).status_code, 403)

    def test_empty_message_is_rejected(self):
        res = self.client.post("/api/workbuddy/tasks", headers=PAGE,
                               data={"prompt": "  "})
        self.assertEqual(res.status_code, 422)

    def test_upstream_401_maps_to_not_logged_in(self):
        self.import_cookie()
        res = self.client.post("/api/workbuddy/tasks", headers=PAGE,
                               data={"prompt": "FAIL"})
        self.assertEqual(res.status_code, 409)
        self.assertIn("失效", res.json()["detail"])

    def test_legacy_browser_surface_is_gone(self):
        # 旧浏览器方案整面删除：截图/输入/worker 重启路由、侧边栏
        # 插件页按钮与静态页都不再存在（登录只走设置齿轮）。
        self.assertEqual(self.client.get("/api/workbuddy/screen").status_code, 404)
        self.assertEqual(self.client.post(
            "/api/workbuddy/input", headers=PAGE,
            json={"kind": "click", "x": 1, "y": 2}).status_code, 404)
        self.assertEqual(self.client.post(
            "/api/workbuddy/worker/restart", headers=PAGE).status_code, 404)
        buttons = self.client.get("/api/plugins").json()["buttons"]
        self.assertNotIn("workbuddy", [b.get("plugin") for b in buttons])
        self.assertEqual(self.client.get(
            "/plugin-assets/workbuddy/index.html").status_code, 404)

    def test_task_id_traversal_is_rejected(self):
        res = self.client.get("/api/workbuddy/tasks/..%2F..%2Fetc")
        self.assertIn(res.status_code, (404, 422))

    def test_json_message_with_chunked_upload(self):
        self.import_cookie()
        self.client.get("/api/workbuddy/tasks/task-1")   # 建 Conv
        token = "tok-12345678"
        res = self.client.put(
            f"/api/workbuddy/tasks/task-1/uploads/{token}"
            "?name=probe.txt&total=18&offset=0",
            headers={**CHAT, "Content-Type": "application/octet-stream"},
            content=b"magic pineapple-42")
        self.assertEqual(res.status_code, 200, res.text)
        self.assertEqual(res.json()["receipt"], token)
        res = self.client.post(
            "/api/workbuddy/tasks/task-1/messages",
            headers={**CHAT, "Content-Type": "application/json"},
            json={"id": "m-1", "text": "读附件", "receipts": [token]})
        self.assertEqual(res.status_code, 200, res.text)
        self.assertEqual(res.json(), {"accepted": True, "id": "m-1"})
        deadline = time.time() + 5
        conv = FakeConv.registry["task-1"]
        while time.time() < deadline and not conv.prompts:
            time.sleep(0.05)
        self.assertTrue(conv.prompts, "deliver 没有把消息送到 Conv")
        self.assertEqual(conv.prompts[-1][0], "读附件")
        self.assertEqual(conv.prompts[-1][2][0]["name"], "probe.txt")

    def test_models_model_commands_stop_rename_archive_netlog(self):
        self.import_cookie()
        models = self.client.get("/api/workbuddy/tasks/task-1/models").json()
        self.assertEqual(models["provider"], "workbuddy")
        self.assertIn("Deepseek-V4.1-Flash · Free · 0.00x",
                      models["groups"][0]["models"])
        res = self.client.post("/api/workbuddy/tasks/task-1/model", headers=CHAT,
                               json={"model": "Other-Model · 1.00x"})
        self.assertEqual(res.json()["current"], "Other-Model")
        self.assertEqual((self.data / "model.txt").read_text(), "Other-Model")
        commands = self.client.get("/api/workbuddy/tasks/task-1/commands").json()
        self.assertEqual(commands, {"provider": "workbuddy", "commands": [],
                                    "skills": []})
        stop = self.client.post("/api/workbuddy/tasks/task-1/stop", headers=CHAT)
        self.assertEqual(stop.json(), {"stopped": True})
        renamed = self.client.patch("/api/workbuddy/tasks/task-1", headers=CHAT,
                                    json={"title": "新名字"})
        self.assertEqual(renamed.json()["title"], "新名字")
        netlog = self.client.get("/api/workbuddy/netlog").json()["entries"]
        self.assertTrue(any(e["path"].endswith("/models") for e in netlog))
        self.assertNotIn("rotated", json.dumps(netlog))
        archived = self.client.delete("/api/workbuddy/tasks/task-1", headers=CHAT)
        self.assertTrue(archived.json()["archived"])
        self.assertEqual(self.client.get("/api/workbuddy/tasks").json()["tasks"], [])

    def test_events_stream_snapshot_and_state(self):
        self.import_cookie()
        with self.client.stream("GET", "/api/workbuddy/tasks/task-1/events") as res:
            self.assertEqual(res.status_code, 200)
            frames = []
            for line in res.iter_lines():
                if line.startswith("data:"):
                    frames.append(json.loads(line[5:]))
                if len(frames) >= 2:
                    break
        self.assertEqual(frames[0]["type"], "snapshot")
        self.assertEqual(frames[0]["messages"][1]["text"], "pineapple-42")
        self.assertEqual(frames[1]["type"], "state")
        self.assertFalse(frames[1]["running"])

    # ---------------------------------------------------------- 主机行/中继
    def test_hosts_chat_sessions_caps_and_relay_peers(self):
        self.import_cookie()
        hosts = self.client.get("/api/hosts").json()
        chat_hosts = hosts.get("chat_hosts") or []
        wb = [h for h in chat_hosts if h["id"] == "workbuddy-account:default"]
        self.assertEqual(len(wb), 1, chat_hosts)
        self.assertEqual(wb[0]["name"], "WorkBuddy")
        self.assertEqual(wb[0]["account_id"], "default")
        session = wb[0]["chat_sessions"][0]
        self.assertEqual(session["id"], "workbuddy:task-1")
        self.assertEqual(session["provider"], "workbuddy")
        self.assertEqual(len(session["capabilities"]), 15)
        self.assertFalse(session["capabilities"]["terminal"])
        self.assertTrue(session["capabilities"]["interrupt"])
        self.assertTrue(session.get("number"))
        peers = self.client.get("/api/relay/peers").json()["peers"]
        wb_peers = [p for p in peers if p.get("provider") == "workbuddy"]
        self.assertEqual(len(wb_peers), 1, peers)
        self.assertEqual(wb_peers[0]["id"], "workbuddy:task-1")

    def test_logged_in_account_shows_host_row_with_zero_tasks(self):
        # 回归：旧实现只在有任务时发行，刚登录主机列表里没有 WorkBuddy。
        self.client.delete("/api/workbuddy/tasks/task-1", headers=PAGE)
        self.import_cookie()
        hosts = self.client.get("/api/hosts").json()
        wb = [h for h in hosts.get("chat_hosts") or []
              if h["id"] == "workbuddy-account:default"]
        self.assertEqual(len(wb), 1, hosts.get("chat_hosts"))
        self.assertEqual(wb[0]["chat_sessions"], [])
        self.assertEqual(wb[0]["status"], "online")

    def test_multi_account_add_rename_login_isolation_and_delete(self):
        # 添加 + 重命名
        res = self.client.post("/api/workbuddy/accounts", headers=PAGE,
                               json={"name": "工作号"})
        self.assertEqual(res.status_code, 201, res.text)
        second = res.json()
        self.assertEqual(second["name"], "工作号")
        self.assertFalse(second["logged_in"])
        sid = second["id"]
        res = self.client.patch(f"/api/workbuddy/accounts/{sid}",
                                headers=PAGE, json={"name": "小号"})
        self.assertEqual(res.json()["name"], "小号")
        res = self.client.patch("/api/workbuddy/accounts/default",
                                headers=PAGE, json={"name": "主号"})
        self.assertEqual(res.json()["name"], "主号")
        # 只给小号导入 cookie：主号仍未登录，凭据不串
        res = self.client.post(
            f"/api/workbuddy/accounts/{sid}/login/cookies", headers=PAGE,
            json={"cookies": [{"name": "session", "value": "second-good",
                               "domain": ".workbuddy.ai", "session": True}]})
        self.assertEqual(res.status_code, 200, res.text)
        accounts = self.client.get("/api/workbuddy/accounts").json()
        by_id = {a["id"]: a for a in accounts["accounts"]}
        self.assertTrue(by_id[sid]["logged_in"])
        self.assertFalse(by_id["default"]["logged_in"])
        self.assertEqual(accounts["default_account_id"], "default")
        self.assertTrue((self.data / "accounts" / sid / "cookies.json").exists())
        self.assertFalse((self.data / "cookies.json").exists())
        # 在小号下建任务：归属/过滤/主机行都带账户
        res = self.client.post("/api/workbuddy/tasks", headers=PAGE,
                               data={"prompt": "小号任务", "account_id": sid})
        self.assertEqual(res.status_code, 201, res.text)
        self.assertEqual(res.json()["account_id"], sid)
        self.assertEqual(res.json()["account_name"], "小号")
        rows = self.client.get(
            f"/api/workbuddy/tasks?account_id={sid}").json()["tasks"]
        self.assertEqual([r["title"] for r in rows], ["小号任务"])
        hosts = self.client.get("/api/hosts").json()
        wb = {h["id"]: h for h in hosts.get("chat_hosts") or []
              if h["id"].startswith("workbuddy-account:")}
        self.assertEqual(wb[f"workbuddy-account:{sid}"]["name"], "小号")
        self.assertEqual(
            len(wb[f"workbuddy-account:{sid}"]["chat_sessions"]), 1)
        self.assertEqual(wb["workbuddy-account:default"]["name"], "主号")
        # 未知账户不静默串号
        self.assertEqual(self.client.get(
            "/api/workbuddy/tasks?account_id=nope").status_code, 404)
        self.assertEqual(self.client.patch(
            "/api/workbuddy/accounts/nope", headers=PAGE,
            json={"name": "x"}).status_code, 404)
        # 删除小号：行、任务、凭据目录一起走，主号不受影响
        res = self.client.delete(f"/api/workbuddy/accounts/{sid}",
                                 headers=PAGE)
        self.assertEqual(res.status_code, 200, res.text)
        self.assertFalse((self.data / "accounts" / sid).exists())
        hosts = self.client.get("/api/hosts").json()
        ids = [h["id"] for h in hosts.get("chat_hosts") or []]
        self.assertNotIn(f"workbuddy-account:{sid}", ids)
        self.assertIn("workbuddy-account:default", ids)
        titles = [t["title"] for t in
                  self.client.get("/api/workbuddy/tasks").json()["tasks"]]
        self.assertNotIn("小号任务", titles)

    # ---------------------------------------------------------- 启停/探活
    def test_account_enabled_toggle_hides_host_row_and_blocks_create(self):
        self.import_cookie()
        accounts = self.client.get("/api/workbuddy/accounts").json()
        self.assertTrue(accounts["accounts"][0]["enabled"])
        hosts = self.client.get("/api/hosts").json()
        self.assertIn("workbuddy-account:default",
                      [h["id"] for h in hosts.get("chat_hosts") or []])
        # 停用：摘要/落盘 enabled=false，主机行消失，新建任务 409 明说
        res = self.client.patch("/api/workbuddy/accounts/default",
                                headers=PAGE, json={"enabled": False})
        self.assertEqual(res.status_code, 200, res.text)
        self.assertFalse(res.json()["enabled"])
        saved = json.loads((self.data / "accounts.json").read_text())
        self.assertFalse(saved["accounts"][0]["enabled"])
        hosts = self.client.get("/api/hosts").json()
        self.assertNotIn("workbuddy-account:default",
                         [h["id"] for h in hosts.get("chat_hosts") or []])
        res = self.client.post("/api/workbuddy/tasks", headers=PAGE,
                               data={"prompt": "停用时建任务"})
        self.assertEqual(res.status_code, 409, res.text)
        self.assertIn("已停用", res.json()["detail"])
        # 账号本身还在列表里（可重新启用），凭据/任务记录保留
        accounts = self.client.get("/api/workbuddy/accounts").json()
        self.assertFalse(accounts["accounts"][0]["enabled"])
        self.assertTrue(accounts["accounts"][0]["logged_in"])
        # 重新启用：主机行回来，新建任务恢复
        res = self.client.patch("/api/workbuddy/accounts/default",
                                headers=PAGE, json={"enabled": True})
        self.assertTrue(res.json()["enabled"])
        hosts = self.client.get("/api/hosts").json()
        self.assertIn("workbuddy-account:default",
                      [h["id"] for h in hosts.get("chat_hosts") or []])
        res = self.client.post("/api/workbuddy/tasks", headers=PAGE,
                               data={"prompt": "启用后建任务"})
        self.assertEqual(res.status_code, 201, res.text)
        # PATCH 校验：空体/非布尔 enabled/未知账号
        self.assertEqual(self.client.patch(
            "/api/workbuddy/accounts/default", headers=PAGE,
            json={}).status_code, 422)
        self.assertEqual(self.client.patch(
            "/api/workbuddy/accounts/default", headers=PAGE,
            json={"enabled": "yes"}).status_code, 422)
        self.assertEqual(self.client.patch(
            "/api/workbuddy/accounts/nope", headers=PAGE,
            json={"enabled": False}).status_code, 404)
        # 改名与启停可同请求
        res = self.client.patch("/api/workbuddy/accounts/default",
                                headers=PAGE,
                                json={"name": "主号", "enabled": False})
        self.assertEqual((res.json()["name"], res.json()["enabled"]),
                         ("主号", False))

    def test_old_registry_without_enabled_defaults_on(self):
        # 旧 accounts.json 没有 enabled 字段：兼容为启用。
        (self.data / "accounts.json").write_text(json.dumps({
            "default_account_id": "default",
            "accounts": [{"id": "default", "name": "旧号",
                          "created_at": 1, "explicit": True}]}))
        client = make_app(plugins="relay,workbuddy")
        client.post("/login", data={"password": PASSWORD},
                    follow_redirects=False)
        accounts = client.get("/api/workbuddy/accounts").json()
        self.assertTrue(accounts["accounts"][0]["enabled"])

    def test_probe_shape_logged_in_out_and_failure(self):
        # 未登录：ok=false/未登录，不联网也报得清
        res = self.client.post("/api/workbuddy/accounts/default/probe",
                               headers=PAGE)
        self.assertEqual(res.status_code, 200, res.text)
        body = res.json()
        self.assertFalse(body["ok"])
        self.assertEqual(body["state"], "未登录")
        self.assertEqual(body["probe"]["state"], "未登录")
        self.assertEqual(body["account_id"], "default")
        # 已登录：真拉模型列表，ok/已连接，last_probe 落摘要
        self.import_cookie()
        res = self.client.post("/api/workbuddy/accounts/default/probe",
                               headers=PAGE)
        body = res.json()
        self.assertTrue(body["ok"], body)
        self.assertEqual(body["state"], "已连接")
        self.assertIn("模型 2 个", body["detail"])
        self.assertNotIn("good", res.text)      # 凭据不回显
        self.assertNotIn("rotated", res.text)
        accounts = self.client.get("/api/workbuddy/accounts").json()
        self.assertEqual(accounts["accounts"][0]["last_probe"]["state"],
                         "已连接")
        # 上游 401：登录失效，如实报 detail
        def dead(cookie, **cb):
            raise wb_http.HttpError(401, "WorkBuddy 登录态已失效，请重新登录")
        with patch.object(wb_http, "list_models", dead):
            body = self.client.post(
                "/api/workbuddy/accounts/default/probe",
                headers=PAGE).json()
        self.assertFalse(body["ok"])
        self.assertEqual(body["state"], "登录失效")
        self.assertIn("失效", body["detail"])
        # 未知账号 404；无页面头 403
        self.assertEqual(self.client.post(
            "/api/workbuddy/accounts/nope/probe",
            headers=PAGE).status_code, 404)
        self.assertEqual(self.client.post(
            "/api/workbuddy/accounts/default/probe").status_code, 403)

    def test_term_redirects_workbuddy_to_chat(self):
        res = self.client.get("/term?pane=workbuddy%3Atask-1",
                              follow_redirects=False)
        self.assertIn(res.status_code, (302, 307))
        self.assertIn("pane=workbuddy%3Atask-1", res.headers["location"])
        self.assertIn("mode=chat", res.headers["location"])



class WorkBuddyDisabledTests(unittest.TestCase):
    def test_endpoints_absent_when_plugin_off(self):
        client = make_app(plugins="none")
        client.post("/login", data={"password": PASSWORD}, follow_redirects=False)
        self.assertEqual(client.get("/api/workbuddy/status").status_code, 404)


class WorkBuddyStaticContractTests(unittest.TestCase):
    def test_no_browser_or_subprocess_anywhere_in_plugin(self):
        plugin_dir = ROOT / "plugins" / "workbuddy"
        for gone in ("worker.py", "wb_headless.py", "config.json",
                     "docker/compose.yaml", "static/index.html"):
            self.assertFalse((plugin_dir / gone).exists(), gone)
        for path in sorted(plugin_dir.rglob("*.py")):
            src = path.read_text()
            for banned in ("playwright", "subprocess", "create_subprocess",
                           "worker.py", "sys.path"):
                self.assertNotIn(banned, src, f"{path.name}: {banned}")


if __name__ == "__main__":
    unittest.main()
