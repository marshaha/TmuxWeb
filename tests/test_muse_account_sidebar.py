"""Account sidebar: side-chat sync, grouping, server-worker send.

A fake headless worker (injected via the ``headless_worker`` plugin
config, the same seam the probe tests use) stands in for
worker.mjs: it reads a JSON state file per spawn (sessions list +
per-chat history), logs every request shape it received (never the
credential value), and appends its send turns to the state history
the way the real remote would, so history-sync dedupe is exercised
against the same texts the local store settled.
"""

import json
import sys
import tempfile
import time
from pathlib import Path
from unittest import TestCase
from uuid import UUID, uuid4

from tests.test_muse_accounts import CREDENTIAL
from tests.test_muse_link import (CHAT, SseReader, hello, muse_app,
                                  upload_attachment, wait_for)

FAKE_WORKER = r'''
import json, sys, time
state_path, log_path = sys.argv[1], sys.argv[2]
req = json.loads(sys.stdin.readline())
attachments = []
for item in req.get("attachments") or []:
    try:
        with open(item["path"], "rb") as blob:
            content = blob.read()
    except Exception:
        content = None
    attachments.append({
        "filename": item.get("filename"), "mime": item.get("mime"),
        "size": None if content is None else len(content),
        "content": None if content is None
        else content.decode("utf-8", "replace")})
with open(log_path, "a", encoding="utf-8") as fh:
    fh.write(json.dumps({
        "type": req.get("type"), "chat_id": req.get("chat_id"),
        "text": req.get("text"), "create": bool(req.get("create")),
        "ingress_host": req.get("ingress_host"),
        "proxy": req.get("proxy"),
        "credential_present": bool(req.get("credential")),
        "attachments": attachments,
    }, ensure_ascii=False) + "\n")
def load():
    try:
        return json.loads(open(state_path, encoding="utf-8").read())
    except Exception:
        return {}
def save(state):
    with open(state_path, "w", encoding="utf-8") as fh:
        json.dump(state, fh, ensure_ascii=False)
def emit(obj):
    print(json.dumps(obj, ensure_ascii=False), flush=True)
state = load()
kind = req.get("type")
if kind == "probe":
    emit({"type": "probe_result", "state": "connected",
          "detail": "fake"})
elif kind == "list":
    emit({"type": "list_result",
          "sessions": state.get("sessions") or []})
elif kind == "history":
    emit({"type": "history_result", "chat_id": req.get("chat_id"),
          "messages": (state.get("histories") or {}).get(
              req.get("chat_id")) or []})
elif kind == "send":
    emit({"type": "sent"})
    delay = float(state.get("send_delay") or 0)
    if delay:
        time.sleep(delay)
    text = req.get("text") or ""
    if "报错" in text:
        emit({"type": "error", "phase": "post_send",
              "code": "fake_error", "error": "远端炸了"})
        raise SystemExit(2)
    reply = state.get("send_reply") or ("回复:" + text)
    emit({"type": "delta", "text": reply[:2]})
    emit({"type": "delta", "text": reply[2:]})
    emit({"type": "done", "text": reply})
    histories = state.setdefault("histories", {})
    rows = histories.setdefault(req.get("chat_id"), [])
    rows.append({"id": "ru-" + str(req.get("id")), "role": "user",
                 "text": text})
    rows.append({"id": "ra-" + str(req.get("id")),
                 "role": "assistant", "text": reply})
    save(state)
else:
    emit({"type": "error", "phase": "pre_send",
          "code": "bad_request", "error": "unknown type"})
'''


class AccountSidebarTest(TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        root = Path(self.tmp.name)
        self.worker = root / "fake_worker.py"
        self.worker.write_text(FAKE_WORKER)
        self.state_path = root / "state.json"
        self.log_path = root / "worker.log"
        self.write_state({"sessions": [], "histories": {}})

    def write_state(self, state):
        self.state_path.write_text(
            json.dumps(state, ensure_ascii=False), encoding="utf-8")

    def read_state(self):
        return json.loads(self.state_path.read_text(encoding="utf-8"))

    def worker_log(self, kind=None):
        if not self.log_path.exists():
            return []
        rows = [json.loads(line) for line in
                self.log_path.read_text(encoding="utf-8").splitlines()
                if line.strip()]
        return [r for r in rows if kind is None or r["type"] == kind]

    def app(self, data_dir=None, **config):
        config.setdefault("headless_worker",
                          [sys.executable, str(self.worker),
                           str(self.state_path), str(self.log_path)])
        config.setdefault("headless_proxy", "http://127.0.0.1:7890")
        # Background sync is exercised in its own test; elsewhere the
        # first (empty-state) sync is awaited in enable() and the
        # throttle then keeps manual syncs deterministic.
        config.setdefault("account_sync_interval_s", 3600)
        config.setdefault("account_history_sync_interval_s", 0)
        return muse_app(data_dir=data_dir, config_extra=config)

    def create_account(self, client, account_id="personal",
                       name="个人", **overrides):
        body = {"credential": CREDENTIAL, "name": name,
                "id": account_id, "headless_enabled": True,
                "source": "test"}
        body.update(overrides)
        response = client.post("/api/muse/accounts", json=body,
                               headers=CHAT)
        self.assertEqual(response.status_code, 201, response.text)
        self.assertNotIn("SECRET", response.text)
        return response.json()

    def enable(self, client, *account_ids):
        """Turn the global switch on and await the first bg sync."""
        response = client.patch("/api/muse/headless/settings",
                                json={"headless_enabled": True},
                                headers=CHAT)
        self.assertEqual(response.status_code, 200, response.text)
        plugin = client.app.state.plugins.loaded["muse"]
        for account_id in account_ids:
            wait_for(lambda: (plugin.account_sync.get(account_id)
                              or {}).get("last_ok"),
                     description="first background sync " + account_id)
        return plugin

    def sync(self, client, account_id="personal"):
        response = client.post(
            "/api/muse/accounts/%s/sync" % account_id,
            json={}, headers=CHAT)
        self.assertEqual(response.status_code, 200, response.text)
        self.assertNotIn("SECRET", response.text)
        return response.json()

    def hosts(self, client):
        response = client.get("/api/hosts")
        self.assertEqual(response.status_code, 200, response.text)
        self.assertNotIn("SECRET", response.text)
        return {h["id"]: h
                for h in response.json().get("chat_hosts", [])}

    def history_texts(self, client, sid):
        response = client.get("/api/muse/chats/%s/history" % sid)
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()

    def send(self, client, sid, text):
        prompt_id = str(uuid4())
        response = client.post(
            "/api/muse/sessions/%s/messages" % sid,
            json={"id": prompt_id, "text": text}, headers=CHAT)
        self.assertEqual(response.status_code, 200, response.text)
        return prompt_id, response.json()

    def wait_reply(self, client, sid, text):
        return wait_for(
            lambda: [m for m in self.history_texts(client, sid)
                     ["messages"]
                     if m["role"] == "assistant"
                     and m.get("text") == text] or None,
            description="assistant reply %r" % text)

    # -- sync / upsert / grouping / history import ---------------------
    def test_sync_upserts_groups_and_imports_history(self):
        with self.app() as (client, data_dir):
            self.create_account(client)
            plugin = self.enable(client, "personal")
            self.write_state({
                "sessions": [
                    {"session_id": "remote-a", "title": "旧标题",
                     "updated_at": 1000},
                    {"session_id": "remote-b", "title": "乙对话",
                     "updated_at": 1000},
                    {"session_id": "remote-a", "title": "重复行",
                     "updated_at": 1000},
                    {"title": "无 id 行"},
                ],
                "histories": {"remote-a": [
                    {"id": "u1", "role": "user", "text": "你好",
                     "at": 900},
                    {"id": "a1", "role": "assistant", "text": "您好",
                     "at": 901},
                ]},
            })
            result = self.sync(client)
            self.assertEqual(
                (result["created"], result["updated"],
                 result["history_imported"], result["history_errors"]),
                (2, 0, 2, 0))
            items = {i["remote_chat_id"]: i for i in result["items"]}
            self.assertEqual(set(items), {"remote-a", "remote-b"})
            for item in items.values():
                self.assertEqual(
                    (item["mode"], item["account_id"], item["online"],
                     item["muse_name"]),
                    ("account", "personal", True, "个人"))
                self.assertTrue(item["capabilities"]["interrupt"])
                self.assertTrue(item["capabilities"]["attachments"])
                self.assertTrue(item["capabilities"]["files"])
                self.assertFalse(item["capabilities"]["terminal"])

            hosts = self.hosts(client)
            self.assertNotIn("muse:default", hosts)
            host = hosts["muse-account:personal"]
            self.assertEqual(
                (host["name"], host["icon"], host["account_id"],
                 host["status"], host["kind"]),
                ("个人", "muse", "personal", "online", "chat"))
            sessions = {s["remote_chat_id"]: s
                        for s in host["chat_sessions"]}
            self.assertEqual(
                (sessions["remote-a"]["title"],
                 sessions["remote-a"]["mode"],
                 sessions["remote-a"]["account_id"],
                 sessions["remote-a"]["workspace_id"]),
                ("旧标题", "account", "personal",
                 "muse-account:personal"))

            sid_a = items["remote-a"]["id"]
            history = self.history_texts(client, sid_a)
            self.assertEqual(
                [(m["role"], m["text"]) for m in history["messages"]],
                [("user", "你好"), ("assistant", "您好")])
            self.assertEqual(
                (history["mode"], history["account_id"],
                 history["remote_chat_id"]),
                ("account", "personal", "remote-a"))

            # Idempotent: same stamps -> no upsert churn, no re-import.
            again = self.sync(client)
            self.assertEqual(
                (again["created"], again["updated"],
                 again["history_imported"]), (0, 0, 0))
            self.assertEqual(
                len(self.history_texts(client, sid_a)["messages"]), 2)

            # Remote rename + new message: title wins, history grows
            # by exactly the new message.
            state = self.read_state()
            state["sessions"][0] = {"session_id": "remote-a",
                                    "title": "新标题",
                                    "updated_at": 2000}
            state["histories"]["remote-a"].append(
                {"id": "a2", "role": "assistant", "text": "补充一句",
                 "at": 1500})
            self.write_state(state)
            result = self.sync(client)
            self.assertEqual(
                (result["created"], result["updated"],
                 result["history_imported"]), (0, 1, 1))
            titles = {s["remote_chat_id"]: s["title"] for s in
                      self.hosts(client)["muse-account:personal"]
                      ["chat_sessions"]}
            self.assertEqual(titles["remote-a"], "新标题")
            self.assertEqual(
                [m["text"] for m in
                 self.history_texts(client, sid_a)["messages"]],
                ["你好", "您好", "补充一句"])

            # Credential rode stdin only: present in the worker
            # request, absent from every surface and the state file.
            for row in self.worker_log():
                self.assertTrue(row["credential_present"])
                self.assertEqual(row["ingress_host"],
                                 "hatch.metaaivm.com")
                self.assertEqual(row["proxy"], "http://127.0.0.1:7890")
            self.assertNotIn(
                "SECRET",
                (data_dir / "state.json").read_text(encoding="utf-8"))
            audit = client.get("/api/muse/audit").json()["items"]
            self.assertIn("account.synced",
                          [e["action"] for e in audit])
            self.assertNotIn("SECRET", json.dumps(audit))
            self.assertEqual(
                plugin.sessions[sid_a]["remote_updated_at"], 2000)


    def test_side_chats_sorted_by_last_used(self):
        # Official client order = last used first.  Stamps win;
        # equal/missing stamps fall back to upstream list order.
        with self.app() as (client, _):
            self.create_account(client)
            self.enable(client, "personal")
            self.write_state({
                "sessions": [
                    {"session_id": "main-1", "title": "主聊",
                     "kind": "main", "updated_at": 100, "order": 0},
                    {"session_id": "old", "title": "旧",
                     "updated_at": 1000, "order": 2},
                    {"session_id": "new", "title": "新",
                     "updated_at": 3000, "order": 1},
                    {"session_id": "nostamp-a", "title": "无戳甲",
                     "order": 3},
                    {"session_id": "nostamp-b", "title": "无戳乙",
                     "order": 4}],
                "histories": {}})
            self.sync(client)
            sessions = self.hosts(client)["muse-account:personal"][
                "chat_sessions"]
            self.assertEqual(
                [s["remote_chat_id"] for s in sessions],
                ["main-1", "new", "old", "nostamp-a", "nostamp-b"])
            # Reorder upstream with no stamps: order follows.
            state = self.read_state()
            for row in state["sessions"]:
                row.pop("updated_at", None)
            state["sessions"][3]["order"] = 4
            state["sessions"][4]["order"] = 3
            self.write_state(state)
            self.sync(client)
            sessions = self.hosts(client)["muse-account:personal"][
                "chat_sessions"]
            self.assertEqual(
                [s["remote_chat_id"] for s in sessions][-2:],
                ["nostamp-b", "nostamp-a"])

    def test_manual_refresh_list_only_sync(self):
        # Sidebar refresh (0.187.0): history=0 lists new side chats
        # fast without importing history; a later full sync imports.
        with self.app() as (client, _):
            self.create_account(client)
            self.enable(client, "personal")
            self.write_state({
                "sessions": [{"session_id": "new-1", "title": "新侧聊",
                              "updated_at": 5000}],
                "histories": {"new-1": [
                    {"id": "u1", "role": "user", "text": "在吗",
                     "at": 4900}]}})
            response = client.post(
                "/api/muse/accounts/personal/sync?history=0",
                json={}, headers=CHAT)
            self.assertEqual(response.status_code, 200, response.text)
            result = response.json()
            self.assertEqual(
                (result["created"], result["history_imported"],
                 result["history_deferred"]), (1, 0, 1))
            sessions = self.hosts(client)["muse-account:personal"]["chat_sessions"]
            self.assertEqual([s["remote_chat_id"] for s in sessions],
                             ["new-1"])
            sid = result["items"][0]["id"]
            # No history worker call during the list-only refresh;
            # opening the chat imports on demand.
            self.assertEqual(self.worker_log("history"), [])
            self.assertEqual(
                [m["text"] for m in
                 self.history_texts(client, sid)["messages"]], ["在吗"])
            full = self.sync(client)
            self.assertEqual(full["created"], 0)
            # Static contract: both Web sidebars + iOS wire the
            # refresh button to the forced sync (no漏面).
            root = Path(__file__).resolve().parent.parent
            for rel in ("web/assets/shell.js",
                        "web/assets/console-app.js"):
                text = (root / rel).read_text(encoding="utf-8")
                self.assertIn("data-muse-refresh-account", text, rel)
                self.assertIn("/sync?history=0", text, rel)
            ios = (root / "clients/ios/TmuxWeb/APIClient+MuseAccounts.swift"
                   ).read_text(encoding="utf-8")
            self.assertIn("func syncMuseAccount", ios)
            self.assertIn("/sync?history=0", ios)
            root_view = (root / "clients/ios/TmuxWeb/Views/RootView.swift"
                         ).read_text(encoding="utf-8")
            self.assertIn("syncMuseAccount(id: accountId)", root_view)

    def test_side_chats_sorted_by_last_used_after_list_refresh(self):
        # 0.193: official-client order = last-used first.  A
        # list-only refresh (history=0) must move a just-used chat
        # to the top immediately (the sort stamp used to roll back
        # with the deferred history import, so order never moved),
        # and the deferred history still imports on the next sync.
        with self.app() as (client, _):
            self.create_account(client)
            self.enable(client, "personal")
            self.write_state({
                "sessions": [
                    {"session_id": "side-a", "title": "甲",
                     "updated_at": 1000},
                    {"session_id": "side-b", "title": "乙",
                     "updated_at": 2000},
                ],
                "histories": {"side-a": [], "side-b": []}})
            self.sync(client)
            sessions = self.hosts(client)["muse-account:personal"]["chat_sessions"]
            self.assertEqual([s["remote_chat_id"] for s in sessions],
                             ["side-b", "side-a"])
            self.assertEqual(
                [s["remote_updated_at"] for s in sessions], [2000, 1000])
            # 甲 just used in the official client; list-only refresh.
            state = self.read_state()
            state["sessions"][0]["updated_at"] = 3000
            state["histories"]["side-a"] = [
                {"id": "a9", "role": "user", "text": "新消息", "at": 2900}]
            self.write_state(state)
            response = client.post(
                "/api/muse/accounts/personal/sync?history=0",
                json={}, headers=CHAT)
            self.assertEqual(response.status_code, 200, response.text)
            self.assertEqual(response.json()["history_deferred"], 1)
            sessions = self.hosts(client)["muse-account:personal"]["chat_sessions"]
            self.assertEqual([s["remote_chat_id"] for s in sessions],
                             ["side-a", "side-b"])
            # Deferred history imports on the next full sync.
            full = self.sync(client)
            self.assertEqual(full["history_imported"], 1)
            sid_a = next(s["id"][len("muse:"):] for s in sessions
                         if s["remote_chat_id"] == "side-a")
            self.assertEqual(
                [m["text"] for m in
                 self.history_texts(client, sid_a)["messages"]],
                ["新消息"])
            # Static contract: Web two faces + iOS sort by the stamp.
            root = Path(__file__).resolve().parent.parent
            for rel in ("web/assets/shell.js",
                        "web/assets/console-app.js"):
                self.assertIn("remote_updated_at",
                              (root / rel).read_text(encoding="utf-8"), rel)
            ios = (root / "clients/ios/TmuxWeb/APIClient+DSH.swift"
                   ).read_text(encoding="utf-8")
            self.assertIn("remoteUpdatedAt", ios)
            root_view = (root / "clients/ios/TmuxWeb/Views/RootView.swift"
                         ).read_text(encoding="utf-8")
            self.assertIn("remoteUpdatedAt", root_view)

    def test_main_chat_listed_first_with_group_labels(self):
        with self.app() as (client, _):
            self.create_account(client)
            self.enable(client, "personal")
            self.write_state({
                "sessions": [
                    {"session_id": "side-1", "title": "侧聊",
                     "updated_at": 3000, "kind": "side"},
                    {"session_id": "main-1", "title": "主聊标题",
                     "updated_at": 1000, "kind": "main"},
                ], "histories": {}})
            self.sync(client)
            sessions = self.hosts(client)["muse-account:personal"]["chat_sessions"]
            self.assertEqual(
                [(s["remote_chat_id"], s["group_kind"], s["group_label"])
                 for s in sessions],
                [("main-1", "main", "主聊"),
                 ("side-1", "side", "Side Chat")])

    def test_official_order_beats_stamp_and_main_survives(self):
        # Upstream list position is the display truth (web
        # client order); a stale local stamp must not reorder
        # side chats, and the main chat stays pinned first.
        with self.app() as (client, _):
            self.create_account(client)
            self.enable(client, "personal")
            self.write_state({
                "sessions": [
                    {"session_id": "side-b", "title": "乙",
                     "updated_at": 9000, "kind": "side", "order": 2},
                    {"session_id": "main-1", "title": "主聊",
                     "kind": "main", "order": 5},
                    {"session_id": "side-a", "title": "甲",
                     "updated_at": 1000, "kind": "side", "order": 1},
                ], "histories": {}})
            self.sync(client)
            sessions = self.hosts(client)[
                "muse-account:personal"]["chat_sessions"]
            self.assertEqual(
                [(s["remote_chat_id"], s["group_kind"],
                  s["remote_order"]) for s in sessions],
                [("main-1", "main", 5), ("side-a", "side", 1),
                 ("side-b", "side", 2)])
            # Static contract: both Web faces + iOS sort by the
            # official position, not only the stamp.
            root = Path(__file__).resolve().parent.parent
            for rel in ("web/assets/shell.js",
                        "web/assets/console-app.js"):
                self.assertIn("remote_order",
                              (root / rel).read_text(
                                  encoding="utf-8"), rel)
            ios = (root / "clients/ios/TmuxWeb/APIClient+DSH.swift"
                   ).read_text(encoding="utf-8")
            self.assertIn("remoteOrder", ios)
            root_view = (root / "clients/ios/TmuxWeb/Views/RootView.swift"
                         ).read_text(encoding="utf-8")
            self.assertIn("remoteOrder", root_view)

    def test_node_binary_falls_back_to_local_bin(self):
        # Service PATH often lacks ~/.local/bin where node
        # lives; without the fallback account sync silently
        # stops and main/order never land.
        import os
        from unittest import mock
        from plugins.muse.plugin import MuseLink
        with tempfile.TemporaryDirectory() as home:
            node = Path(home) / ".local" / "bin" / "node"
            node.parent.mkdir(parents=True)
            node.write_text("#!/bin/sh\n")
            node.chmod(0o755)
            with mock.patch.dict(os.environ, {"HOME": home,
                                              "PATH": "/nonexistent"}):
                self.assertEqual(MuseLink._node_binary(), str(node))

    def test_two_accounts_group_separately_same_remote_id(self):
        with self.app() as (client, _):
            self.create_account(client, "personal", "个人")
            self.create_account(client, "work", "工作")
            self.write_state({
                "sessions": [{"session_id": "shared-remote",
                              "title": "同名远端", "updated_at": 1000}],
                "histories": {}})
            self.enable(client, "personal", "work")
            hosts = self.hosts(client)
            personal = hosts["muse-account:personal"]["chat_sessions"]
            work = hosts["muse-account:work"]["chat_sessions"]
            self.assertEqual(len(personal), 1)
            self.assertEqual(len(work), 1)
            self.assertNotEqual(personal[0]["id"], work[0]["id"])
            self.assertEqual(
                (personal[0]["account_id"], work[0]["account_id"]),
                ("personal", "work"))

    # -- create mode=account + first-send creation + settle ------------
    def test_create_account_session_and_send_settles(self):
        with self.app() as (client, _):
            self.create_account(client)
            self.enable(client, "personal")

            for body, status in (
                    ({"mode": "account"}, 422),
                    ({"mode": "virtual", "account_id": "personal"}, 422),
                    ({"mode": "account", "account_id": "personal",
                      "channel_id": "chan"}, 422),
                    ({"mode": "account", "account_id": "ghost"}, 404),
                    ({"mode": "account", "account_id": "personal",
                      "muse_id": "juyan"}, 422)):
                response = client.post("/api/muse/sessions", json=body,
                                       headers=CHAT)
                self.assertEqual(response.status_code, status,
                                 response.text)

            made = client.post(
                "/api/muse/sessions",
                json={"mode": "account", "account_id": "personal",
                      "title": "新活"}, headers=CHAT)
            self.assertEqual(made.status_code, 201, made.text)
            made = made.json()
            self.assertEqual(
                (made["mode"], made["account_id"], made["title"],
                 made["muse_name"]),
                ("account", "personal", "新活", "个人"))
            UUID(made["remote_chat_id"])  # pre-allocated remote uuid
            sid = made["session"]
            host = self.hosts(client)["muse-account:personal"]
            self.assertEqual(
                [s["id"] for s in host["chat_sessions"]],
                ["muse:" + sid])

            _, sent = self.send(client, sid, "你好世界")
            self.assertFalse(sent["queued"])
            self.wait_reply(client, sid, "回复:你好世界")
            queue = client.get(
                "/api/muse/sessions/%s/queue" % sid).json()
            self.assertEqual(queue["items"], [])
            sends = self.worker_log("send")
            self.assertEqual(len(sends), 1)
            self.assertTrue(sends[0]["create"])
            self.assertEqual(sends[0]["chat_id"],
                             made["remote_chat_id"])

            # History sync after our own send links, never duplicates.
            history = self.history_texts(client, sid)
            self.assertEqual(
                [(m["role"], m["text"]) for m in history["messages"]],
                [("user", "你好世界"),
                 ("assistant", "回复:你好世界")])
            plugin = client.app.state.plugins.loaded["muse"]
            self.assertTrue(all(
                m.get("remote_id") for m in plugin.messages[sid]))
            self.assertTrue(plugin.sessions[sid]["remote_created"])

            # Second send is a plain send into the created chat.
            self.send(client, sid, "第二句")
            self.wait_reply(client, sid, "回复:第二句")
            sends = self.worker_log("send")
            self.assertEqual(len(sends), 2)
            self.assertFalse(sends[1]["create"])

    def test_send_error_and_cancel_kills_worker(self):
        with self.app() as (client, _):
            self.create_account(client)
            self.enable(client, "personal")
            made = client.post(
                "/api/muse/sessions",
                json={"mode": "account", "account_id": "personal"},
                headers=CHAT).json()
            sid = made["session"]

            self.send(client, sid, "会报错的")
            wait_for(lambda: [m for m in
                              self.history_texts(client, sid)
                              ["messages"] if m.get("error")]
                     or None, description="error settle")
            messages = self.history_texts(client, sid)["messages"]
            self.assertIn("fake_error", messages[-1]["error"])
            self.assertEqual(client.get(
                "/api/muse/sessions/%s/queue" % sid).json()["items"],
                [])

            state = self.read_state()
            state["send_delay"] = 30
            self.write_state(state)
            prompt_id, _ = self.send(client, sid, "慢一点")
            wait_for(lambda: len(self.worker_log("send")) >= 2,
                     description="slow worker started")
            started = time.monotonic()
            cancelled = client.delete(
                "/api/muse/sessions/%s/queue/%s" % (sid, prompt_id),
                headers=CHAT)
            self.assertEqual(cancelled.status_code, 200,
                             cancelled.text)
            self.assertTrue(cancelled.json()["cancelled"])
            messages = self.history_texts(client, sid)["messages"]
            self.assertEqual(messages[-1]["error"], "已取消")
            self.assertEqual(client.get(
                "/api/muse/sessions/%s/queue" % sid).json()["items"],
                [])

            # The session lock is free again right away (the worker
            # was killed, not awaited for its 30s sleep).
            state = self.read_state()
            state["send_delay"] = 0
            self.write_state(state)
            self.send(client, sid, "取消后还能发")
            self.wait_reply(client, sid, "回复:取消后还能发")
            self.assertLess(time.monotonic() - started, 20)

    def test_sync_health_alert_thresholds(self):
        with self.app() as (client, _):
            self.create_account(client)
            plugin = self.enable(client, "personal")
            now = time.time()
            self.assertFalse(plugin._sync_alert({}, now))
            self.assertFalse(plugin._sync_alert(
                {"last_attempt": now, "last_ok": now, "fail_count": 1}, now))
            self.assertTrue(plugin._sync_alert(
                {"last_attempt": now, "last_ok": now, "fail_count": 3}, now))
            self.assertTrue(plugin._sync_alert(
                {"last_attempt": now, "last_ok": now - 601,
                 "fail_count": 1}, now))
            # Accounts list exposes the health fields.
            plugin.account_sync["personal"] = {
                "last_attempt": now, "last_ok": now - 601,
                "fail_count": 2, "error": "boom"}
            items = client.get("/api/muse/accounts").json()["items"]
            row = next(r for r in items if r["id"] == "personal")
            self.assertEqual(row["sync_fail_count"], 2)
            self.assertTrue(row["sync_alert"])
            self.assertEqual(row["last_success_at"], now - 601)

    # -- gates -----------------------------------------------------------
    def test_headless_gates_block_sync_and_send(self):
        with self.app() as (client, _):
            self.create_account(client)
            # Global switch still off.
            response = client.post("/api/muse/accounts/personal/sync",
                                   json={}, headers=CHAT)
            self.assertEqual(response.status_code, 403, response.text)
            self.assertIn("Noise 直连未开启", response.json()["detail"])
            self.assertEqual(client.post(
                "/api/muse/accounts/personal/sync",
                json={}).status_code, 403)  # no chat header
            self.assertEqual(client.post(
                "/api/muse/accounts/ghost/sync", json={},
                headers=CHAT).status_code, 404)

            made = client.post(
                "/api/muse/sessions",
                json={"mode": "account", "account_id": "personal"},
                headers=CHAT)
            self.assertEqual(made.status_code, 201, made.text)
            sid = made.json()["session"]
            host = self.hosts(client)["muse-account:personal"]
            self.assertEqual(host["status"], "offline")
            self.send(client, sid, "开关关着")
            wait_for(lambda: [m for m in
                              self.history_texts(client, sid)
                              ["messages"] if m.get("error")]
                     or None, description="gate error settle")
            messages = self.history_texts(client, sid)["messages"]
            self.assertIn("Noise 直连未开启", messages[-1]["error"])
            self.assertEqual(self.worker_log("send"), [])

            # Per-account switch off blocks even with the global on.
            client.patch("/api/muse/accounts/personal",
                         json={"headless_enabled": False},
                         headers=CHAT)
            self.enable(client)  # global on; account stays off
            response = client.post("/api/muse/accounts/personal/sync",
                                   json={}, headers=CHAT)
            self.assertEqual(response.status_code, 403, response.text)
            self.assertIn("该账号未开启", response.json()["detail"])

    # -- background throttle + open history ------------------------------
    def test_background_sync_throttled_by_sidebar_reads(self):
        with self.app() as (client, _):
            self.create_account(client)
            plugin = self.enable(client, "personal")
            self.write_state({
                "sessions": [{"session_id": "remote-bg",
                              "title": "后台同步", "updated_at": 1000}],
                "histories": {}})
            # Throttle window still closed: reads spawn nothing.
            before = len(self.worker_log("list"))
            self.hosts(client)
            time.sleep(0.3)
            self.assertEqual(len(self.worker_log("list")), before)
            self.assertNotIn(
                "remote-bg",
                [s["remote_chat_id"] for s in
                 self.hosts(client)["muse-account:personal"]
                 ["chat_sessions"]])
            # Window elapsed: the next sidebar read syncs in the
            # background and the chat appears without a manual sync.
            plugin.account_sync["personal"]["last_attempt"] = (
                time.time() - 7200)
            self.hosts(client)
            wait_for(lambda: [s for s in
                              self.hosts(client)
                              ["muse-account:personal"]["chat_sessions"]
                              if s["remote_chat_id"] == "remote-bg"]
                     or None, description="background-synced chat")

    def test_open_imports_history_via_history_and_events(self):
        with self.app() as (client, _):
            self.create_account(client)
            self.enable(client, "personal")
            self.write_state({
                "sessions": [{"session_id": "remote-open",
                              "title": "打开导入", "updated_at": 1000}],
                "histories": {"remote-open": []}})
            sid = self.sync(client)["items"][0]["id"]
            self.assertEqual(
                self.history_texts(client, sid)["messages"], [])

            state = self.read_state()
            state["histories"]["remote-open"] = [
                {"id": "u1", "role": "user", "text": "远端问的"},
                {"id": "a1", "role": "assistant", "text": "远端答的"}]
            self.write_state(state)
            history = self.history_texts(client, sid)
            self.assertEqual(
                [m["text"] for m in history["messages"]],
                ["远端问的", "远端答的"])
            self.assertIsNone(history["history_sync_error"])

            state["histories"]["remote-open"].append(
                {"id": "a2", "role": "assistant", "text": "又一句"})
            self.write_state(state)
            reader = SseReader(client, sid)
            frame = reader.wait(
                lambda f: f["type"] == "message"
                and f["message"]["text"] == "又一句",
                description="history import over SSE")

    # -- daemon isolation + persistence ----------------------------------
    def test_daemon_never_sees_account_prompts(self):
        with self.app() as (client, _):
            self.create_account(client)
            self.enable(client, "personal")
            context, socket, _ = hello(client, muse_id="juyan",
                                       name="巨妍")
            with context:
                made = client.post(
                    "/api/muse/sessions",
                    json={"mode": "account", "account_id": "personal"},
                    headers=CHAT).json()
                sid = made["session"]
                self.send(client, sid, "不走 daemon")
                self.wait_reply(client, sid, "回复:不走 daemon")
                socket.send_json({"type": "ping"})
                self.assertEqual(socket.receive_json(),
                                 {"type": "pong"})
                # A daemon frame for the account row is crossed.
                socket.send_json({
                    "type": "delta", "session": sid,
                    "id": str(uuid4()), "text": "冒充"})
                error = socket.receive_json()
                self.assertEqual(error["code"], "cross_muse_frame")
                hosts = self.hosts(client)
                # 0.184: no legacy daemon group at all
                # (capability retained below).
                self.assertNotIn("muse:juyan", hosts)
                self.assertIn("muse-account:personal", hosts)
                hosts = self.hosts(client)
                # Direct sessions live under their bound
                # account; no separate daemon group.
                self.assertNotIn("muse:juyan", hosts)
                self.assertIn(
                    "muse:" + sid,
                    [s["id"] for s in
                     hosts["muse-account:personal"]["chat_sessions"]])

    def test_no_daemon_group_entry_capability_retained(self):
        with self.app() as (client, _):
            context, socket, _ = hello(client, muse_id="juyan",
                                       name="巨妍")
            with context:
                # 0.184: daemon group entry removed entirely,
                # even with no account group.
                self.assertNotIn("muse:juyan", self.hosts(client))
                self.create_account(client)
                self.enable(client, "personal")
                hosts = self.hosts(client)
                self.assertIn("muse-account:personal", hosts)
                self.assertNotIn("muse:juyan", hosts)
                # Capability retained while hidden: sessions API
                # still lists the daemon Muse and its sessions.
                listed = client.get("/api/muse/sessions").json()
                self.assertIn("juyan",
                              [m["id"] for m in listed["muses"]])
                # The old toggle pref is gone: unknown pref.
                response = client.put(
                    "/api/prefs",
                    json={"muse_daemon_hosts": "on"})
                self.assertEqual(response.status_code, 400)
                self.assertNotIn("muse:juyan", self.hosts(client))

    def test_account_rows_survive_restart_without_duplicates(self):
        data_dir = Path(self.tmp.name) / "data"
        self.write_state({
            "sessions": [{"session_id": "remote-keep",
                          "title": "重启保留", "updated_at": 1000}],
            "histories": {"remote-keep": [
                {"id": "a1", "role": "assistant", "text": "留着"}]}})
        with self.app(data_dir=data_dir) as (client, _):
            self.create_account(client)
            self.enable(client, "personal")
            sid = self.sync(client)["items"][0]["id"]
        with self.app(data_dir=data_dir) as (client, _):
            items = client.get("/api/muse/sessions").json()["items"]
            account_items = [i for i in items
                             if i["mode"] == "account"]
            self.assertEqual(len(account_items), 1)
            self.assertEqual(account_items[0]["id"], sid)
            self.assertEqual(account_items[0]["remote_chat_id"],
                             "remote-keep")
            host = self.hosts(client)["muse-account:personal"]
            self.assertEqual(len(host["chat_sessions"]), 1)
            self.assertEqual(
                [m["text"] for m in
                 self.history_texts(client, sid)["messages"]],
                ["留着"])


    def test_account_send_with_attachment_reaches_worker(self):
        with self.app() as (client, _):
            self.create_account(client)
            self.enable(client, "personal")
            made = client.post(
                "/api/muse/sessions",
                json={"mode": "account", "account_id": "personal"},
                headers=CHAT).json()
            sid = made["session"]
            data = "附件内容 hello".encode()
            token, uploaded = upload_attachment(
                client, sid, data, name="note.txt")
            self.assertEqual(uploaded.status_code, 200, uploaded.text)
            self.assertEqual(uploaded.json()["receipt"], token)
            # Attachment-only send (empty text) into a fresh account
            # chat: create + attachments ride the same worker request.
            response = client.post(
                "/api/muse/sessions/%s/messages" % sid,
                json={"id": str(uuid4()), "text": "",
                      "receipts": [token]}, headers=CHAT)
            self.assertEqual(response.status_code, 200, response.text)
            self.wait_reply(client, sid, "回复:")
            sends = self.worker_log("send")
            self.assertEqual(len(sends), 1)
            self.assertTrue(sends[0]["create"])
            self.assertEqual(sends[0]["attachments"], [{
                "filename": "note.txt", "mime": "text/plain",
                "size": len(data), "content": data.decode()}])
            messages = self.history_texts(client, sid)["messages"]
            self.assertEqual(messages[0]["role"], "user")
            self.assertEqual(
                [(a["id"], a["name"], a["size"])
                 for a in messages[0]["attachments"]],
                [(token, "note.txt", len(data))])

    def test_account_send_missing_blob_refused(self):
        with self.app() as (client, data_dir):
            self.create_account(client)
            self.enable(client, "personal")
            made = client.post(
                "/api/muse/sessions",
                json={"mode": "account", "account_id": "personal"},
                headers=CHAT).json()
            sid = made["session"]
            token, uploaded = upload_attachment(
                client, sid, b"gone soon", name="gone.txt")
            self.assertEqual(uploaded.status_code, 200, uploaded.text)
            blob = (data_dir / "attachments" / sid
                    / (token + ".bin"))
            self.assertTrue(blob.is_file())
            blob.unlink()
            # Receipt resolution refuses the send outright (409):
            # text-only must never silently go out in its place.
            # (A blob pruned under an already-queued prompt settles
            # visibly in _account_send_once instead.)
            response = client.post(
                "/api/muse/sessions/%s/messages" % sid,
                json={"id": str(uuid4()), "text": "看附件",
                      "receipts": [token]}, headers=CHAT)
            self.assertEqual(response.status_code, 409, response.text)
            self.assertEqual(self.worker_log("send"), [])
