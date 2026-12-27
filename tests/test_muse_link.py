"""Muse 直连: the daemon link, chat directory, offline queue and relay surface."""

import asyncio
from base64 import b64encode, b64decode
from contextlib import contextmanager, ExitStack
import hashlib
import json
import os
from pathlib import Path
import tempfile
import threading
import time
from unittest import TestCase, mock
from uuid import uuid4

from starlette.websockets import WebSocketDisconnect

from tests.test_plugins import make_app, PASSWORD

TOKEN = "muse-link-test-token"
CHAT = {"x-tmuxweb-muse": "chat"}


@contextmanager
def muse_app(token=TOKEN, env_token=None, data_dir=None, login=True, tokens=None,
             config_extra=None):
    """An app whose muse store is isolated in a temp dir.

    ``token`` goes through the plugin config; ``env_token`` through
    MUSE_LINK_TOKEN. Both None means Muse is not configured at all.
    """
    temporary = None
    if data_dir is None:
        temporary = tempfile.TemporaryDirectory()
        data_dir = temporary.name
    config = {"data_dir": str(data_dir)}
    if token is not None:
        config["token"] = token
    if tokens is not None:
        config["tokens"] = tokens
    if config_extra:
        config.update(config_extra)
    saved = os.environ.get("MUSE_LINK_TOKEN")
    try:
        if env_token is None:
            os.environ.pop("MUSE_LINK_TOKEN", None)
        else:
            os.environ["MUSE_LINK_TOKEN"] = env_token
        with mock.patch.dict(os.environ, {
                "TMUX_WEB_PLUGIN_MUSE_CONFIG": json.dumps(config)}):
            with make_app() as client:
                if login:
                    client.post("/login", data={"password": PASSWORD})
                try:
                    yield client, Path(data_dir)
                finally:
                    # Open SSE streams end within a second of disabling;
                    # otherwise the test portal waits on them forever.
                    if login:
                        try:
                            client.post("/api/plugins/muse/disable")
                        except Exception:
                            pass
    finally:
        if saved is None:
            os.environ.pop("MUSE_LINK_TOKEN", None)
        else:
            os.environ["MUSE_LINK_TOKEN"] = saved
        if temporary is not None:
            temporary.cleanup()


def hello(client, token=TOKEN, muse_id=None, name=None, capabilities=None,
          channels=None, chat_capabilities=None,
          scopes={"chat": True, "delegate": True,
                  "delegate_out": True, "files": True}):
    """Connect a fake daemon and say hello; returns (context, socket, hello_ok)."""
    stack = ExitStack()
    socket = stack.enter_context(client.websocket_connect(
        "/api/muse/link", headers={"X-Muse-Link-Token": token}))
    frame = {"type": "hello", "agent": "巨妍", "version": 1}
    if muse_id is not None:
        frame["muse_id"] = muse_id
    if name is not None:
        frame["name"] = name
    if capabilities is not None:
        frame["capabilities"] = capabilities
    if channels is not None:
        frame["channels"] = channels
    if chat_capabilities is not None:
        frame["chat_capabilities"] = chat_capabilities
    if scopes is not None:
        frame["scopes"] = scopes
    socket.send_json(frame)
    return stack, socket, socket.receive_json()


def wait_for(predicate, timeout=5.0, description="condition"):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        value = predicate()
        if value:
            return value
        time.sleep(0.02)
    raise AssertionError("timed out waiting for " + description)


def read_state(data_dir):
    try:
        return json.loads((data_dir / "state.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


class SseReader:
    """Collect SSE frames from one session's events endpoint on a thread."""

    def __init__(self, client, sid=None, path=None):
        self.frames = []
        self.lock = threading.Lock()
        self.thread = threading.Thread(
            target=self._run,
            args=(client, path or "/api/muse/sessions/%s/events" % sid),
            daemon=True)
        self.thread.start()

    def _run(self, client, path):
        try:
            with client.stream("GET", path) as resp:
                assert resp.status_code == 200, resp.status_code
                for line in resp.iter_lines():
                    if line.startswith("data: "):
                        with self.lock:
                            self.frames.append(json.loads(line[6:]))
        except Exception:
            pass  # the app is torn down under us at the end of a test

    def wait(self, predicate, description="SSE frame"):
        def found():
            with self.lock:
                return next((f for f in self.frames if predicate(f)), None)
        return wait_for(found, description=description)

    def all(self):
        with self.lock:
            return list(self.frames)


class MuseLinkTests(TestCase):
    def test_no_token_is_silent(self):
        with muse_app(token=None) as (client, _):
            self.assertEqual(client.get("/api/muse/sessions").json(),
                             {"items": [], "muses": [], "online": False})
            hosts = client.get("/api/hosts").json()
            self.assertFalse(any(h["id"].startswith("muse")
                                 for h in hosts.get("chat_hosts", [])))
            peers = client.get("/api/relay/peers").json()["peers"]
            self.assertNotIn("muse", [p["provider"] for p in peers])
            self.assertEqual(
                client.post("/api/muse/sessions", headers=CHAT, json={}).status_code, 503)
            with self.assertRaises(WebSocketDisconnect) as refused:
                with client.websocket_connect(
                        "/api/muse/link", headers={"X-Muse-Link-Token": "anything"}):
                    pass
            self.assertEqual(refused.exception.code, 4503)

    def test_wrong_token_rejected_and_env_token_accepted(self):
        with muse_app(token=None, env_token="env-secret") as (client, _):
            with self.assertRaises(WebSocketDisconnect) as refused:
                with client.websocket_connect(
                        "/api/muse/link", headers={"X-Muse-Link-Token": "wrong"}):
                    pass
            self.assertEqual(refused.exception.code, 4401)
            context, socket, ok = hello(client, token="env-secret")
            with context:
                self.assertEqual((ok["type"], ok["queued"]), ("hello_ok", 0))

    def test_sessions_require_owner(self):
        with muse_app(login=False) as (client, _):
            self.assertEqual(client.get("/api/muse/sessions").status_code, 401)

    def test_hello_creates_main_and_decorates_hosts_and_peers(self):
        with muse_app() as (client, _):
            before = client.get("/api/muse/sessions").json()
            self.assertEqual((before["items"], before["muses"], before["online"]),
                             ([], [], False))
            row = next(h for h in client.get("/api/hosts").json()["chat_hosts"]
                       if h["id"] == "muse:default")
            self.assertEqual((row["name"], row["kind"], row["status"], row["panes"],
                              row["chat_sessions"]),
                             ("Muse", "chat", "offline", [], []))
            context, socket, ok = hello(client)
            with context:
                self.assertEqual((ok["type"], ok["queued"]), ("hello_ok", 0))
                items = client.get("/api/muse/sessions").json()
                self.assertEqual(items["online"], True)
                (item,) = items["items"]
                self.assertEqual(
                    {k: item[k] for k in ("id", "title", "muse_id",
                                          "muse_name", "running",
                                          "blank", "online", "queued")},
                    {"id": "main", "title": "巨妍", "muse_id": "default",
                     "muse_name": "巨妍", "running": False,
                     "blank": True, "online": True, "queued": 0})
                # Unified caps: server surfaces on, daemon-gated off
                # for a legacy hello (fail-closed).
                self.assertFalse(item["capabilities"]["terminal"])
                self.assertTrue(item["capabilities"]["share"])
                self.assertFalse(item["capabilities"]["attachments"])
                self.assertEqual([(m["id"], m["name"], m["online"])
                                  for m in items["muses"]],
                                 [("default", "巨妍", True)])
                row = next(h for h in client.get("/api/hosts").json()["chat_hosts"]
                           if h["id"] == "muse:default")
                self.assertEqual((row["name"], row["status"]), ("巨妍", "online"))
                (chat,) = row["chat_sessions"]
                self.assertEqual(
                    {k: chat[k] for k in ("id", "session", "title", "command",
                                          "provider", "target", "path", "workspace",
                                          "workspace_id", "muse_id", "muse_name",
                                          "active", "managed", "capabilities")},
                    {"id": "muse:main", "session": "muse", "title": "巨妍",
                     "command": "muse", "provider": "muse", "target": "巨妍",
                     "path": "", "workspace": "巨妍",
                     "workspace_id": "muse:default", "muse_id": "default",
                     "muse_name": "巨妍",
                     "active": False, "managed": True,
                     "capabilities": {
                         "terminal": False, "transcript": True,
                         "translate": True, "share": True,
                         "handoff_source": True, "handoff_target": True,
                         "model_label": False, "model_switch": False,
                         "attachments": False, "files": False,
                         "queue": True, "interrupt": False,
                         "prompt_card": False, "rename": True,
                         "archive": True}})
                self.assertIsInstance(chat["number"], int)
                peer = next(p for p in client.get("/api/relay/peers").json()["peers"]
                            if p["id"] == "muse:main")
                self.assertEqual(
                    (peer["number"], peer["handle"], peer["provider"], peer["status"],
                     peer["host_name"], peer["target"], peer["title"]),
                    (chat["number"], "#%d" % chat["number"], "muse", "idle",
                     "巨妍", "巨妍", "巨妍"))
                socket.send_json({"type": "ping"})
                self.assertEqual(socket.receive_json(), {"type": "pong"})

    def test_online_send_delta_done_sse_and_persist(self):
        with muse_app() as (client, data_dir):
            context, socket, _ = hello(client)
            with context:
                reader = SseReader(client, "main")
                snapshot = reader.wait(lambda f: f["type"] == "snapshot")
                self.assertEqual(snapshot["messages"], [])
                reader.wait(lambda f: f["type"] == "state" and not f["running"])
                prompt_id = str(uuid4())
                body = {"id": prompt_id, "text": "在吗"}
                self.assertEqual(client.post("/api/muse/sessions/main/messages",
                                             json=body).status_code, 403)
                sent = client.post("/api/muse/sessions/main/messages",
                                   headers=CHAT, json=body)
                self.assertEqual(sent.json(), {"queued": False, "id": prompt_id})
                frame = socket.receive_json()
                self.assertEqual(frame, {"type": "prompt", "session": "main",
                                         "id": prompt_id, "text": "在吗",
                                         "source": "chat", "caller": ""})
                socket.send_json({"type": "ack", "id": prompt_id})
                socket.send_json({"type": "state", "session": "main",
                                  "running": True, "label": "思考中"})
                socket.send_json({"type": "delta", "session": "main",
                                  "id": prompt_id, "text": "你"})
                socket.send_json({"type": "delta", "session": "main",
                                  "id": prompt_id, "text": "好"})
                socket.send_json({"type": "done", "session": "main",
                                  "id": prompt_id, "text": "你好！"})
                user = reader.wait(lambda f: f["type"] == "message"
                                   and f["message"]["role"] == "user")["message"]
                wait_for(lambda: len([f for f in reader.all()
                                      if f["type"] == "delta"]) == 2,
                         description="two delta frames")
                deltas = [f for f in reader.all() if f["type"] == "delta"]
                self.assertEqual([(d["id"], d["text"]) for d in deltas],
                                 [(prompt_id, "你"), (prompt_id, "好")])
                reply = reader.wait(lambda f: f["type"] == "message"
                                    and f["message"]["role"] == "assistant")["message"]
                self.assertEqual((reply["text"], reply["seq"]),
                                 ("你好！", user["seq"] + 1))
                def settled_state():
                    frames = reader.all()
                    reply_at = next((i for i, f in enumerate(frames)
                                     if f["type"] == "message"
                                     and f["message"]["role"] == "assistant"), None)
                    return reply_at is not None and any(
                        f["type"] == "state" and not f["running"]
                        for f in frames[reply_at:])
                wait_for(settled_state, description="state idle after reply")
                state = wait_for(lambda: (read_state(data_dir) or {}).get("queue") == []
                                 and read_state(data_dir),
                                 description="persisted state with empty queue")
                messages = state["messages"]["main"]
                self.assertEqual([(m["role"], m["text"]) for m in messages],
                                 [("user", "在吗"), ("assistant", "你好！")])
                item = client.get("/api/muse/sessions").json()["items"][0]
                self.assertEqual((item["blank"], item["running"]), (False, False))
                # A client retry with the same id does not send twice.
                again = client.post("/api/muse/sessions/main/messages",
                                    headers=CHAT, json=body)
                self.assertEqual(again.json(), {"queued": False, "id": prompt_id})
                self.assertEqual(len(read_state(data_dir)["messages"]["main"]), 2)

    def test_offline_queue_redelivered_in_order_on_hello(self):
        with muse_app() as (client, data_dir):
            # Register (declaring scopes) first, then go offline:
            # undeclared placeholders are default-denied, so the queue
            # forms against a known Muse.
            context, _socket, _ok = hello(client)
            with context:
                pass
            wait_for(lambda: not client.get(
                "/api/muse/sessions").json()["online"],
                description="daemon offline")
            made = client.post("/api/muse/sessions", headers=CHAT,
                               json={"title": "离线会话"})
            self.assertEqual(made.status_code, 201)
            sid = made.json()["session"]
            self.assertEqual(made.json()["pane"], "muse:" + sid)
            ids = []
            for text in ("第一条", "第二条"):
                prompt_id = str(uuid4())
                ids.append(prompt_id)
                sent = client.post("/api/muse/sessions/%s/messages" % sid,
                                   headers=CHAT,
                                   json={"id": prompt_id, "text": text})
                self.assertEqual(sent.json(), {"queued": True, "id": prompt_id})
            state = read_state(data_dir)
            self.assertEqual([(e["id"], e["status"]) for e in state["queue"]],
                             [(ids[0], "queued"), (ids[1], "queued")])
            # Declared row may reconnect without redeclaring scopes.
            context, socket, ok = hello(client, scopes=None)
            with context:
                self.assertEqual((ok["type"], ok["queued"]), ("hello_ok", 2))
                self.assertEqual(ok["scopes_source"], "declared")
                prompts = [socket.receive_json(), socket.receive_json()]
                self.assertEqual([(p["id"], p["text"], p["session"]) for p in prompts],
                                 [(ids[0], "第一条", sid), (ids[1], "第二条", sid)])
                for prompt_id, text in zip(ids, ("答一", "答二")):
                    socket.send_json({"type": "ack", "id": prompt_id})
                    socket.send_json({"type": "done", "session": sid,
                                      "id": prompt_id, "text": text})
                wait_for(lambda: (read_state(data_dir) or {}).get("queue") == [],
                         description="queue drained")
                titles = [i["title"] for i in
                          client.get("/api/muse/sessions").json()["items"]]
                self.assertEqual(titles, ["巨妍", "离线会话"])

    def test_relay_message_queues_offline_and_peers_stay_listed(self):
        with muse_app() as (client, data_dir):
            context, socket, _ = hello(client)
            with context:
                pass
            wait_for(lambda: not client.get("/api/muse/sessions").json()["online"],
                     description="daemon offline")
            peer = next(p for p in client.get("/api/relay/peers").json()["peers"]
                        if p["id"] == "muse:main")
            self.assertEqual(peer["status"], "offline")
            refused = client.post("/api/relay/message", json={
                "target": "muse:main", "text": "x", "delegate": True,
                "caller": "muse:main"})
            self.assertEqual(refused.status_code, 422)
            self.assertIn("muse 对话只支持直接发送", refused.json()["detail"])
            sent = client.post("/api/relay/message", json={
                "target": "muse:main", "text": "请看一下 NEON"})
            self.assertEqual(sent.status_code, 200, sent.text)
            self.assertEqual((sent.json()["pane"], sent.json()["submitted"],
                              sent.json()["host"]), ("muse:main", True, "巨妍"))
            self.assertEqual(len(read_state(data_dir)["queue"]), 1)
            context, socket, ok = hello(client)
            with context:
                self.assertEqual(ok["queued"], 1)
                prompt = socket.receive_json()
                self.assertEqual((prompt["text"], prompt["source"]),
                                 ("请看一下 NEON", "relay"))
                socket.send_json({"type": "done", "session": "main",
                                  "id": prompt["id"], "text": "看过了"})

    def test_relay_ask_round_trip_and_running_409(self):
        with muse_app() as (client, _):
            context, socket, _ = hello(client)
            with context:
                # A chat turn already running refuses an ask.
                prompt_id = str(uuid4())
                client.post("/api/muse/sessions/main/messages", headers=CHAT,
                            json={"id": prompt_id, "text": "忙吗"})
                self.assertEqual(socket.receive_json()["id"], prompt_id)
                busy = client.post("/api/relay/ask", json={
                    "target": "muse:main", "question": "几点了", "timeout": 30})
                self.assertEqual(busy.status_code, 409, busy.text)
                self.assertIn("正在运行", busy.json()["detail"])
                socket.send_json({"type": "done", "session": "main",
                                  "id": prompt_id, "text": "忙完了"})
                wait_for(lambda: not client.get("/api/muse/sessions")
                         .json()["items"][0]["running"], description="idle again")
                result = {}

                def ask():
                    result["resp"] = client.post("/api/relay/ask", json={
                        "target": "muse:main", "question": "几点了",
                        "timeout": 30, "source": "mcp"})

                thread = threading.Thread(target=ask, daemon=True)
                thread.start()
                prompt = socket.receive_json()
                self.assertEqual(prompt["source"], "relay")
                self.assertIn("几点了", prompt["text"])
                self.assertIn("TMUXWEB_RELAY", prompt["text"])
                socket.send_json({"type": "ack", "id": prompt["id"]})
                socket.send_json({"type": "delta", "session": "main",
                                  "id": prompt["id"], "text": "三点"})
                socket.send_json({"type": "done", "session": "main",
                                  "id": prompt["id"], "text": "三点整"})
                thread.join(10)
                resp = result["resp"]
                self.assertEqual(resp.status_code, 200, resp.text)
                self.assertEqual((resp.json()["reply"], resp.json()["pane"],
                                  resp.json()["provider"]),
                                 ("三点整", "muse:main", "muse"))

    def test_ask_queues_while_offline_and_answers_after_reconnect(self):
        with muse_app() as (client, data_dir):
            context, socket, _ = hello(client)
            with context:
                pass
            wait_for(lambda: not client.get("/api/muse/sessions").json()["online"],
                     description="daemon offline")
            result = {}

            def ask():
                result["resp"] = client.post("/api/relay/ask", json={
                    "target": "muse:main", "question": "在吗", "timeout": 30})

            thread = threading.Thread(target=ask, daemon=True)
            thread.start()
            wait_for(lambda: len((read_state(data_dir) or {}).get("queue", [])) == 1,
                     description="ask queued offline")
            context, socket, ok = hello(client)
            with context:
                self.assertEqual(ok["queued"], 1)
                prompt = socket.receive_json()
                socket.send_json({"type": "done", "session": "main",
                                  "id": prompt["id"], "text": "在的"})
                thread.join(10)
            resp = result["resp"]
            self.assertEqual(resp.status_code, 200, resp.text)
            self.assertEqual(resp.json()["reply"], "在的")

    def test_error_frame_finalizes_message_and_clears_running(self):
        with muse_app() as (client, data_dir):
            context, socket, _ = hello(client)
            with context:
                reader = SseReader(client, "main")
                reader.wait(lambda f: f["type"] == "snapshot")
                prompt_id = str(uuid4())
                client.post("/api/muse/sessions/main/messages", headers=CHAT,
                            json={"id": prompt_id, "text": "会失败"})
                socket.receive_json()
                socket.send_json({"type": "error", "session": "main",
                                  "id": prompt_id, "error": "模型不可用"})
                message = reader.wait(
                    lambda f: f["type"] == "message"
                    and f["message"]["role"] == "assistant")["message"]
                self.assertEqual((message["text"], message["error"]),
                                 ("", "模型不可用"))
                wait_for(lambda: (read_state(data_dir) or {}).get("queue") == [],
                         description="queue cleared after error")
                item = client.get("/api/muse/sessions").json()["items"][0]
                self.assertFalse(item["running"])

    def test_rename_archive_and_persistence_reload(self):
        with tempfile.TemporaryDirectory() as tmp:
            with muse_app(data_dir=tmp) as (client, _):
                context, socket, _ = hello(client)
                with context:
                    prompt_id = str(uuid4())
                    client.post("/api/muse/sessions/main/messages", headers=CHAT,
                                json={"id": prompt_id, "text": "记住我"})
                    socket.receive_json()
                    socket.send_json({"type": "done", "session": "main",
                                      "id": prompt_id, "text": "记住了"})
                    renamed = client.patch("/api/muse/sessions/main", headers=CHAT,
                                           json={"title": "主会话"})
                    self.assertEqual(renamed.json(),
                                     {"session": "main", "title": "主会话",
                                      "muse_id": "default", "muse_name": "巨妍",
                                      "mode": "virtual", "account_id": None})
                    made = client.post("/api/muse/sessions", headers=CHAT, json={})
                    sid = made.json()["session"]
                    archived = client.delete("/api/muse/sessions/" + sid,
                                             headers=CHAT)
                    self.assertEqual(archived.json(),
                                     {"session": sid, "archived": True,
                                      "muse_id": "default",
                                      "mode": "virtual", "account_id": None})
                    items = client.get("/api/muse/sessions").json()["items"]
                    self.assertEqual([(i["id"], i["title"]) for i in items],
                                     [("main", "主会话")])
                    wait_for(lambda: (read_state(Path(tmp)) or {})
                             .get("sessions", {}).get("main", {})
                             .get("title") == "主会话",
                             description="rename persisted")
            with muse_app(data_dir=tmp) as (client, _):
                items = client.get("/api/muse/sessions").json()
                self.assertEqual(items["online"], False)
                self.assertEqual([(i["id"], i["title"], i["blank"])
                                  for i in items["items"]],
                                 [("main", "主会话", False)])
                reader = SseReader(client, "main")
                snapshot = reader.wait(lambda f: f["type"] == "snapshot")
                self.assertEqual([(m["role"], m["text"])
                                  for m in snapshot["messages"]],
                                 [("user", "记住我"), ("assistant", "记住了")])
                state = reader.wait(lambda f: f["type"] == "state")
                self.assertEqual(state, {"type": "state", "running": False,
                                         "state": "offline",
                                         "label": "离线"})

    def test_chat_hosts_coexist_with_dsh_row(self):
        with muse_app() as (client, _):
            context, socket, _ = hello(client)
            with context:
                plugin = client.app.state.plugins.loaded["muse"]
                snapshot = {"hosts": [], "chat_hosts": [
                    {"id": "dsh-gateway", "name": "Robo", "kind": "chat",
                     "status": "online", "panes": [], "chat_sessions": []}]}
                decorated = asyncio.run(plugin.with_chat_sessions(snapshot))
                self.assertEqual([h["id"] for h in decorated["chat_hosts"]],
                                 ["dsh-gateway", "muse:default"])
        with muse_app(token=None) as (client, _):
            plugin = client.app.state.plugins.loaded["muse"]
            snapshot = {"hosts": []}
            self.assertIs(asyncio.run(plugin.with_chat_sessions(snapshot)), snapshot)

    def test_slow_sse_reader_drops_delta_keeps_snapshot(self):
        with muse_app() as (client, _):
            context, socket, _ = hello(client)
            with context:
                plugin = client.app.state.plugins.loaded["muse"]
                queue = asyncio.Queue(maxsize=3)
                queue.put_nowait({"type": "delta", "id": "x", "text": "a"})
                queue.put_nowait({"type": "delta", "id": "x", "text": "b"})
                plugin.listeners["main"] = {queue}
                queue.put_nowait({"type": "delta", "id": "x", "text": "c"})
                plugin.publish("main", {"type": "delta", "id": "x", "text": "d"})
                self.assertEqual(queue.qsize(), 3)  # delta dropped, not queued
                plugin.publish("main", {"type": "message", "message": {
                    "seq": 1, "role": "assistant", "text": "全文", "at": 0}})
                frames = [queue.get_nowait() for _ in range(queue.qsize())]
                self.assertEqual([f["type"] for f in frames],
                                 ["snapshot", "message", "state"])

    def test_message_cap_keeps_last_500(self):
        with muse_app() as (client, _):
            plugin = client.app.state.plugins.loaded["muse"]
            plugin._create_session("cap", "上限", "default")
            for seq in range(1, 601):
                plugin._append_message("cap", {"seq": seq, "role": "user",
                                               "text": str(seq), "at": 0})
            rows = plugin.messages["cap"]
            self.assertEqual((len(rows), rows[0]["seq"], rows[-1]["seq"]),
                             (500, 101, 600))

    def test_two_muses_register_isolate_and_route(self):
        with muse_app() as (client, data_dir):
            alice_ctx, alice, ok = hello(
                client, muse_id="alice", name="爱丽丝",
                capabilities={"chat": True, "model": "a"})
            bob_ctx, bob, ok = hello(
                client, muse_id="bob", name="鲍勃", capabilities={"chat": True})
            with alice_ctx, bob_ctx:
                self.assertEqual((ok["type"], ok["queued"]), ("hello_ok", 0))
                listing = client.get("/api/muse/chats").json()
                # Registry: capabilities is the unified Chat dict;
                # the hello routing declaration rides in "routing".
                self.assertEqual(
                    [(m["id"], m["name"], m["online"], m["routing"],
                      m["capabilities"]["terminal"],
                      m["capabilities"]["share"])
                     for m in listing["muses"]],
                    [("alice", "爱丽丝", True,
                      {"chat": True, "model": "a"}, False, True),
                     ("bob", "鲍勃", True, {"chat": True}, False, True)])
                self.assertTrue(all(m["last_seen"] > 0 for m in listing["muses"]))
                defaults = {i["id"]: i for i in listing["items"]}
                self.assertEqual(
                    (defaults["alice-main"]["muse_id"], defaults["alice-main"]["title"]),
                    ("alice", "爱丽丝"))
                self.assertEqual(
                    (defaults["bob-main"]["muse_id"], defaults["bob-main"]["title"]),
                    ("bob", "鲍勃"))
                rows = {h["id"]: h for h in
                        client.get("/api/hosts").json()["chat_hosts"]}
                self.assertEqual(
                    [(rows[k]["name"], rows[k]["status"],
                      [c["id"] for c in rows[k]["chat_sessions"]])
                     for k in ("muse:alice", "muse:bob")],
                    [("爱丽丝", "online", ["muse:alice-main"]),
                     ("鲍勃", "online", ["muse:bob-main"])])
                chat = rows["muse:bob"]["chat_sessions"][0]
                self.assertEqual((chat["muse_id"], chat["muse_name"]),
                                 ("bob", "鲍勃"))
                # A chat created for bob routes only to bob's daemon.
                made = client.post("/api/muse/chats", headers=CHAT,
                                   json={"muse_id": "bob", "title": "鲍勃的活"})
                self.assertEqual(made.status_code, 201)
                sid = made.json()["session"]
                self.assertEqual((made.json()["muse_id"], made.json()["muse_name"]),
                                 ("bob", "鲍勃"))
                prompt_id = str(uuid4())
                sent = client.post("/api/muse/chats/%s/send" % sid, headers=CHAT,
                                   json={"id": prompt_id, "text": "只给鲍勃"})
                self.assertEqual(sent.json(), {"queued": False, "id": prompt_id})
                frame = bob.receive_json()
                self.assertEqual((frame["session"], frame["id"], frame["text"]),
                                 (sid, prompt_id, "只给鲍勃"))
                alice.send_json({"type": "ping"})
                self.assertEqual(alice.receive_json(), {"type": "pong"})
                # Alice cannot finish bob's turn.
                alice.send_json({"type": "done", "session": sid,
                                 "id": prompt_id, "text": "串话了"})
                bob.send_json({"type": "done", "session": sid,
                               "id": prompt_id, "text": "鲍勃答的"})
                wait_for(lambda: (read_state(data_dir) or {}).get("queue") == [],
                         description="bob queue drained")
                history = client.get("/api/muse/chats/%s/history" % sid).json()
                self.assertEqual(
                    [(m["role"], m["text"]) for m in history["messages"]],
                    [("user", "只给鲍勃"), ("assistant", "鲍勃答的")])
                self.assertEqual((history["muse_id"], history["has_more"]),
                                 ("bob", False))
                # chat.list filters by muse; peers carry the Muse's name.
                only_alice = client.get("/api/muse/chats",
                                        params={"muse_id": "alice"}).json()
                self.assertEqual([i["id"] for i in only_alice["items"]],
                                 ["alice-main"])
                peer = next(p for p in client.get("/api/relay/peers").json()["peers"]
                            if p["id"] == "muse:" + sid)
                self.assertEqual((peer["title"], peer["host_name"], peer["status"]),
                                 ("鲍勃 · 鲍勃的活", "鲍勃", "idle"))
                state = read_state(data_dir)
                self.assertEqual(
                    {k: (v["name"], v["online"]) for k, v in state["muses"].items()},
                    {"alice": ("爱丽丝", True), "bob": ("鲍勃", True)})
            wait_for(lambda: not client.get("/api/muse/chats").json()["online"],
                     description="both muses offline")
            state = wait_for(
                lambda: read_state(data_dir) if read_state(data_dir) and not any(
                    m["online"] for m in read_state(data_dir)["muses"].values())
                else None,
                description="registry offline persisted")
            self.assertTrue(all(m["last_seen"] > 0
                                for m in state["muses"].values()))

    def test_per_muse_tokens_bind_identity(self):
        with muse_app(token=None,
                      tokens={"alice": "alice-secret", "bob": "bob-secret"}) as (client, _):
            # Alice's token cannot register as bob, nor as an unknown Muse.
            for muse_id in ("bob", "mallory"):
                context = client.websocket_connect(
                    "/api/muse/link", headers={"X-Muse-Link-Token": "alice-secret"})
                socket = context.__enter__()
                socket.send_json({"type": "hello", "muse_id": muse_id,
                                  "name": "冒充", "version": 1})
                with self.assertRaises(WebSocketDisconnect) as refused:
                    socket.receive_json()
                self.assertEqual(refused.exception.code, 4401)
                context.__exit__(None, None, None)
            alice_ctx, alice, _ = hello(client, token="alice-secret",
                                        muse_id="alice", name="爱丽丝")
            bob_ctx, bob, _ = hello(client, token="bob-secret",
                                    muse_id="bob", name="鲍勃")
            with alice_ctx, bob_ctx:
                muses = client.get("/api/muse/chats").json()["muses"]
                self.assertEqual([(m["id"], m["online"]) for m in muses],
                                 [("alice", True), ("bob", True)])

    def test_status_events_and_chat_history_pagination(self):
        with muse_app() as (client, _):
            reader = SseReader(client, path="/api/muse/events")
            snapshot = reader.wait(lambda f: f["type"] == "snapshot")
            self.assertEqual((snapshot["muses"], snapshot["sessions"]), ([], []))
            context, socket, _ = hello(client, muse_id="juyan", name="巨妍",
                                       capabilities={"chat": True})
            with context:
                online = reader.wait(lambda f: f["type"] == "muse.online")
                self.assertEqual((online["muse_id"], online["name"],
                                  online["capabilities"]),
                                 ("juyan", "巨妍", {"chat": True}))
                created = reader.wait(lambda f: f["type"] == "session.created")
                self.assertEqual((created["session"], created["muse_id"]),
                                 ("juyan-main", "juyan"))
                made = client.post("/api/muse/chats", headers=CHAT,
                                   json={"muse_id": "juyan", "title": "事件会话"})
                sid = made.json()["session"]
                reader.wait(lambda f: f["type"] == "session.created"
                            and f["session"] == sid)
                for text, reply in (("一", "答一"), ("二", "答二")):
                    prompt_id = str(uuid4())
                    client.post("/api/muse/chats/%s/send" % sid, headers=CHAT,
                                json={"id": prompt_id, "text": text})
                    self.assertEqual(socket.receive_json()["id"], prompt_id)
                    socket.send_json({"type": "delta", "session": sid,
                                      "id": prompt_id, "text": reply[:1]})
                    socket.send_json({"type": "done", "session": sid,
                                      "id": prompt_id, "text": reply})
                reader.wait(lambda f: f["type"] == "session.state"
                            and f["session"] == sid and f["state"] == "running")
                delta = reader.wait(lambda f: f["type"] == "message.delta"
                                    and f["session"] == sid)
                self.assertEqual(delta["muse_id"], "juyan")
                done = reader.wait(lambda f: f["type"] == "message.done"
                                   and f["session"] == sid
                                   and f["text"] == "答二")
                self.assertEqual(done["text_length"], 2)
                reader.wait(lambda f: f["type"] == "session.state"
                            and f["session"] == sid and f["state"] == "idle"
                            and f["at"] >= done["at"])
                page = client.get("/api/muse/chats/%s/history" % sid,
                                  params={"limit": 2}).json()
                self.assertEqual([(m["role"], m["text"]) for m in page["messages"]],
                                 [("user", "二"), ("assistant", "答二")])
                self.assertTrue(page["has_more"])
                older = client.get("/api/muse/chats/%s/history" % sid,
                                   params={"before": page["next_before"],
                                           "limit": 2}).json()
                self.assertEqual([(m["role"], m["text"]) for m in older["messages"]],
                                 [("user", "一"), ("assistant", "答一")])
                self.assertFalse(older["has_more"])
            offline = reader.wait(lambda f: f["type"] == "muse.offline")
            self.assertEqual(offline["muse_id"], "juyan")
            self.assertGreater(offline["last_seen"], 0)


class MuseUnifiedChatTests(TestCase):
    """0.130.0: capabilities merge, queue cancel, share/handoff."""

    def test_capabilities_fail_closed_and_declared_merge(self):
        with muse_app() as (client, _):
            # Legacy daemon: routing list only, no chat_capabilities.
            stack, socket, _ = hello(client, muse_id="legacy",
                                     capabilities=["chat", "relay"])
            with stack:
                items = client.get("/api/muse/sessions").json()["items"]
                caps = items[0]["capabilities"]
                self.assertFalse(caps["terminal"])
                self.assertTrue(caps["transcript"])
                self.assertTrue(caps["share"])
                # Daemon-gated surfaces stay hidden (fail-closed).
                self.assertFalse(caps["attachments"])
                self.assertFalse(caps["interrupt"])
                self.assertFalse(caps["model_switch"])
            # Current daemon declares caps + model identity.
            stack = ExitStack()
            socket = stack.enter_context(client.websocket_connect(
                "/api/muse/link", headers={"X-Muse-Link-Token": TOKEN}))
            socket.send_json({
                "type": "hello", "agent": "muse", "version": 1,
                "muse_id": "legacy", "name": "巨妍",
                "capabilities": ["chat", "relay"],
                "chat_capabilities": {"interrupt": True,
                                      "model_label": True,
                                      "terminal": True},
                "model": {"provider": "meta", "model": "muse-spark",
                          "effort": "high"}})
            socket.receive_json()
            with stack:
                item = client.get("/api/muse/sessions").json()["items"][0]
                self.assertTrue(item["capabilities"]["interrupt"])
                self.assertTrue(item["capabilities"]["model_label"])
                # Terminal is never negotiable.
                self.assertFalse(item["capabilities"]["terminal"])
                self.assertEqual(item["model"]["model"], "muse-spark")
                hosts = client.get("/api/hosts").json()
                rows = [s for h in hosts.get("chat_hosts", [])
                        for s in h.get("chat_sessions", [])]
                self.assertTrue(rows[0]["capabilities"]["share"])
                self.assertFalse(rows[0]["capabilities"]["terminal"])

    def test_queue_list_and_cancel_offline_and_online(self):
        with muse_app() as (client, _):
            context, _socket, _ok = hello(client)
            with context:
                pass
            wait_for(lambda: not client.get(
                "/api/muse/sessions").json()["online"],
                description="daemon offline")
            # Offline: prompt queues, cancel settles it locally.
            made = client.post("/api/muse/sessions", json={},
                               headers=CHAT).json()
            sid = made["session"]
            pid = str(uuid4())
            sent = client.post("/api/muse/sessions/%s/messages" % sid,
                               json={"id": pid, "text": "排队问题"},
                               headers=CHAT)
            self.assertTrue(sent.json()["queued"])
            queue = client.get(
                "/api/muse/sessions/%s/queue" % sid).json()["items"]
            self.assertEqual([(q["id"], q["status"]) for q in queue],
                             [(pid, "queued")])
            cancelled = client.request(
                "DELETE", "/api/muse/sessions/%s/queue/%s" % (sid, pid),
                headers=CHAT)
            self.assertEqual(cancelled.status_code, 200)
            self.assertEqual(client.get(
                "/api/muse/sessions/%s/queue" % sid).json()["items"], [])
            history = client.get(
                "/api/muse/chats/%s/history" % sid).json()["messages"]
            self.assertEqual(history[-1]["error"], "已取消")
            # Online: cancel also sends the daemon a cancel frame.
            stack, socket, _ = hello(client, scopes=None)
            with stack:
                pid2 = str(uuid4())
                client.post("/api/muse/sessions/%s/messages" % sid,
                            json={"id": pid2, "text": "在线问题"},
                            headers=CHAT)
                frame = socket.receive_json()
                self.assertEqual(frame["type"], "prompt")
                client.request(
                    "DELETE",
                    "/api/muse/sessions/%s/queue/%s" % (sid, pid2),
                    headers=CHAT)
                frame = socket.receive_json()
                self.assertEqual((frame["type"], frame["id"]),
                                 ("cancel", pid2))

    def test_share_muse_forces_terminal_and_model_off(self):
        with muse_app() as (client, _):
            stack, socket, _ = hello(client, muse_id="juyan")
            with stack:
                sid = client.get(
                    "/api/muse/sessions").json()["items"][0]["id"]
                pid = str(uuid4())
                client.post("/api/muse/sessions/%s/messages" % sid,
                            json={"id": pid, "text": "分享问题"},
                            headers=CHAT)
                socket.receive_json()
                socket.send_json({"type": "done", "session": sid,
                                  "id": pid, "text": "分享回答"})
                wait_for(lambda: client.get(
                    "/api/muse/chats/%s/history" % sid
                ).json()["messages"][-1]["text"] == "分享回答")
                made = client.post("/api/shares", json={
                    "pane_id": "muse:" + sid, "slug": "muse-share-test",
                    "expires_in": 3600, "allow_input": True,
                    "allow_terminal": True, "allow_model_switch": True})
                self.assertEqual(made.status_code, 201, made.text)
                self.assertFalse(made.json()["allow_terminal"])
                self.assertFalse(made.json()["allow_model_switch"])
                meta = client.get(
                    "/share/muse-share-test/api/meta").json()
                self.assertEqual(meta["provider"], "muse")
                self.assertFalse(meta["allow_terminal"])
                transcript = client.get(
                    "/share/muse-share-test/api/transcript").json()
                self.assertEqual(
                    [m["text"] for m in transcript["messages"]],
                    ["分享问题", "分享回答"])
                # Permissions cannot re-enable terminal/model.
                denied = client.put(
                    "/api/shares/%s/permissions" % made.json()["id"],
                    json={"allow_input": True, "allow_terminal": True,
                          "allow_model_switch": False})
                self.assertEqual(denied.status_code, 422)

    def test_handoff_to_muse_is_direct_submit(self):
        with muse_app() as (client, _):
            stack, socket, _ = hello(client, muse_id="juyan")
            with stack:
                items = client.get("/api/muse/sessions").json()["items"]
                src = items[0]["id"]
                made = client.post("/api/muse/sessions", json={},
                                   headers=CHAT).json()
                dst = made["session"]
                pid = str(uuid4())
                client.post("/api/muse/sessions/%s/messages" % src,
                            json={"id": pid, "text": "源问题"},
                            headers=CHAT)
                socket.receive_json()
                socket.send_json({"type": "done", "session": src,
                                  "id": pid, "text": "源回答"})
                wait_for(lambda: len(client.get(
                    "/api/muse/chats/%s/history" % src
                ).json()["messages"]) >= 2)
                preview = client.post("/api/chat/handoff", json={
                    "source": "muse:" + src, "target": "muse:" + dst,
                    "request": "接着做", "mode": "quick",
                    "delivery": "preview"})
                self.assertEqual(preview.status_code, 200, preview.text)
                plan = preview.json()
                self.assertTrue(plan["direct"])
                sent = client.post("/api/chat/handoff", json={
                    "source": "muse:" + src, "target": "muse:" + dst,
                    "request": "接着做", "mode": "quick",
                    "delivery": "direct",
                    "revision": plan["revision"]})
                self.assertEqual(sent.status_code, 200, sent.text)
                self.assertTrue(sent.json()["submitted"])
                frame = socket.receive_json()
                self.assertEqual(frame["type"], "prompt")
                self.assertEqual(frame["session"], dst)
                self.assertEqual(frame["source"], "handoff")


CHANNELS = [{"channel_id": "side-1", "kind": "side_chat", "title": "支线一"},
            {"channel_id": "side-2", "kind": "side_chat", "title": "支线二"}]


def bound_item(client, channel_id):
    items = client.get("/api/muse/sessions").json()["items"]
    return next((i for i in items if i.get("channel_id") == channel_id), None)


def ping_pong(socket):
    """Frames are handled in order: a pong proves earlier frames settled.

    Rejected frames now answer with an error code before the pong;
    drain those (they must carry a code) on the way.
    """
    socket.send_json({"type": "ping"})
    while True:
        frame = socket.receive_json()
        if frame == {"type": "pong"}:
            return
        assert frame["type"] == "error" and frame["code"], frame


class MuseChannelTests(TestCase):
    """Side-chat channels: registration, binding, strict frames, create."""

    def test_hello_channels_create_bound_sessions_once(self):
        with muse_app() as (client, data_dir):
            channels = CHANNELS + [{"channel_id": "bad id!", "kind": "x",
                                    "title": "非法"},
                                   {"kind": "side_chat", "title": "无 id"},
                                   "not-a-dict"]
            context, socket, _ = hello(client, muse_id="juyan", name="巨妍",
                                       channels=channels)
            with context:
                listing = client.get("/api/muse/sessions").json()
                by_channel = {i["channel_id"]: i for i in listing["items"]}
                self.assertEqual(sorted(by_channel, key=lambda c: c or ""),
                                 [None, "side-1", "side-2"])
                self.assertEqual(by_channel[None]["id"], "juyan-main")
                self.assertEqual(
                    (by_channel["side-1"]["title"],
                     by_channel["side-1"]["muse_id"]),
                    ("支线一", "juyan"))
                (muse,) = listing["muses"]
                self.assertEqual(
                    [(c["channel_id"], c["kind"], c["title"])
                     for c in muse["channels"]],
                    [("side-1", "side_chat", "支线一"),
                     ("side-2", "side_chat", "支线二")])
                first_sid = by_channel["side-1"]["id"]
                # A channels frame re-declaring side-1 and dropping side-2
                # neither duplicates the bound session nor deletes side-2's
                # (registration is add-only; history stays).
                socket.send_json({"type": "channels", "channels": [
                    {"channel_id": "side-1", "kind": "side_chat",
                     "title": "支线一改名"},
                    {"channel_id": "side-3", "kind": "side_chat",
                     "title": ""}]})
                ping_pong(socket)
                listing = client.get("/api/muse/sessions").json()
                bound = [i for i in listing["items"] if i["channel_id"]]
                self.assertEqual(sorted(i["channel_id"] for i in bound),
                                 ["side-1", "side-2", "side-3"])
                self.assertEqual(bound_item(client, "side-1")["id"], first_sid)
                # An untitled channel's default session is titled 直连.
                self.assertEqual(bound_item(client, "side-3")["title"], "直连")
                state = wait_for(
                    lambda: read_state(data_dir)
                    if (read_state(data_dir) or {}).get("sessions", {})
                    .get(first_sid, {}).get("channel_id") == "side-1"
                    else None,
                    description="channel binding persisted")
                self.assertIn("side-2",
                              state["muses"]["juyan"]["channels"])

    def test_bound_prompt_and_cancel_carry_channel_id(self):
        with muse_app() as (client, _):
            context, socket, _ = hello(client, muse_id="juyan",
                                       channels=CHANNELS[:1])
            with context:
                sid = bound_item(client, "side-1")["id"]
                prompt_id = str(uuid4())
                sent = client.post("/api/muse/chats/%s/send" % sid,
                                   headers=CHAT,
                                   json={"id": prompt_id, "text": "支线问题"})
                self.assertEqual(sent.json(),
                                 {"queued": False, "id": prompt_id})
                frame = socket.receive_json()
                self.assertEqual(
                    (frame["type"], frame["session"], frame["channel_id"]),
                    ("prompt", sid, "side-1"))
                cancelled = client.request(
                    "DELETE", "/api/muse/sessions/%s/queue/%s" % (sid, prompt_id),
                    headers=CHAT)
                self.assertEqual(cancelled.status_code, 200)
                frame = socket.receive_json()
                self.assertEqual(
                    (frame["type"], frame["id"], frame["channel_id"]),
                    ("cancel", prompt_id, "side-1"))

    def test_cross_channel_frames_ignored_matching_settles(self):
        with muse_app() as (client, data_dir):
            context, socket, _ = hello(client, muse_id="juyan",
                                       channels=CHANNELS)
            with context:
                sid = bound_item(client, "side-1")["id"]
                prompt_id = str(uuid4())
                client.post("/api/muse/chats/%s/send" % sid, headers=CHAT,
                            json={"id": prompt_id, "text": "问题"})
                self.assertEqual(socket.receive_json()["channel_id"], "side-1")
                # Wrong channel, then no channel at all: both ignored, the
                # turn stays queued/running.
                socket.send_json({"type": "done", "session": sid,
                                  "channel_id": "side-2", "id": prompt_id,
                                  "text": "串话了"})
                socket.send_json({"type": "done", "session": sid,
                                  "id": prompt_id, "text": "没带通道"})
                socket.send_json({"type": "state", "session": sid,
                                  "channel_id": "side-2", "running": False})
                ping_pong(socket)
                history = client.get(
                    "/api/muse/chats/%s/history" % sid).json()
                self.assertEqual(history["channel_id"], "side-1")
                self.assertEqual([(m["role"], m["text"])
                                  for m in history["messages"]],
                                 [("user", "问题")])
                self.assertEqual(len(read_state(data_dir)["queue"]), 1)
                socket.send_json({"type": "delta", "session": sid,
                                  "channel_id": "side-1", "id": prompt_id,
                                  "text": "答"})
                socket.send_json({"type": "done", "session": sid,
                                  "channel_id": "side-1", "id": prompt_id,
                                  "text": "答对了"})
                wait_for(lambda: (read_state(data_dir) or {}).get("queue") == [],
                         description="matching done settles")
                history = client.get(
                    "/api/muse/chats/%s/history" % sid).json()
                self.assertEqual(history["messages"][-1]["text"], "答对了")
                # The mirror rule: an ordinary session's frame carrying a
                # channel_id is ignored too.
                main_id = str(uuid4())
                client.post("/api/muse/sessions/juyan-main/messages",
                            headers=CHAT,
                            json={"id": main_id, "text": "主聊问题"})
                frame = socket.receive_json()
                self.assertNotIn("channel_id", frame)
                socket.send_json({"type": "done", "session": "juyan-main",
                                  "channel_id": "side-1", "id": main_id,
                                  "text": "串到主聊"})
                ping_pong(socket)
                history = client.get(
                    "/api/muse/chats/juyan-main/history").json()
                self.assertEqual(history["channel_id"], None)
                self.assertEqual([m["role"] for m in history["messages"]],
                                 ["user"])
                socket.send_json({"type": "done", "session": "juyan-main",
                                  "id": main_id, "text": "主聊答"})
                wait_for(lambda: (read_state(data_dir) or {}).get("queue") == [],
                         description="main done settles")

    def test_virtual_session_needs_no_channel_or_side_chat(self):
        # The original muse-link mode, a first-class citizen beside
        # side-chat channels: chat.create without channel_id makes a
        # virtual session (invisible in the Muse app, context in the
        # daemon's sessions/<sid>.md, handled by the default/main
        # channel). Creation is server-only -- no channel.create frame
        # is sent, no side chat is involved -- and its prompt carries
        # no channel_id, so the daemon routes it to the main inbox,
        # never a channel inbox.
        with muse_app() as (client, _):
            context, socket, _ = hello(client, muse_id="juyan",
                                       channels=CHANNELS[:1])
            with context:
                made = client.post("/api/muse/chats", headers=CHAT,
                                   json={"muse_id": "juyan",
                                         "title": "虚拟会话"})
                self.assertEqual(made.status_code, 201)
                self.assertIsNone(made.json()["channel_id"])
                sid = made.json()["session"]
                # The next frame the daemon sees is the prompt itself:
                # creation sent nothing (no channel.create relay).
                prompt_id = str(uuid4())
                client.post("/api/muse/chats/%s/send" % sid, headers=CHAT,
                            json={"id": prompt_id, "text": "虚拟问题"})
                frame = socket.receive_json()
                self.assertEqual((frame["type"], frame["session"]),
                                 ("prompt", sid))
                self.assertNotIn("channel_id", frame)
                socket.send_json({"type": "done", "session": sid,
                                  "id": prompt_id, "text": "虚拟答"})
                ping_pong(socket)
                history = client.get(
                    "/api/muse/chats/%s/history" % sid).json()
                self.assertIsNone(history["channel_id"])
                self.assertEqual(
                    [(m["role"], m["text"]) for m in history["messages"]],
                    [("user", "虚拟问题"), ("assistant", "虚拟答")])

    def test_create_mode_parameter_matrix(self):
        # mode is optional and defaults to virtual; a channel_id makes
        # the session side_chat (mode omitted or explicit). The two
        # contradictory pairs and an illegal mode are 422, never a
        # silently different session than the caller asked for.
        with muse_app() as (client, _):
            context, socket, _ = hello(client, muse_id="juyan",
                                       channels=CHANNELS[:1])
            with context:
                for path, payload in (
                        ("/api/muse/sessions",
                         {"muse_id": "juyan", "mode": "virtual"}),
                        ("/api/muse/sessions", {"mode": "virtual"}),
                        ("/api/muse/chats",
                         {"muse_id": "juyan", "mode": "virtual"}),
                        ("/api/muse/sessions", {})):
                    made = client.post(path, headers=CHAT, json=payload)
                    self.assertEqual(made.status_code, 201,
                                     (path, payload, made.text))
                    self.assertEqual(
                        (made.json()["mode"], made.json()["channel_id"]),
                        ("virtual", None), (path, payload))
                for path, payload in (
                        ("/api/muse/sessions",
                         {"muse_id": "juyan", "mode": "side_chat",
                          "channel_id": "side-1"}),
                        ("/api/muse/sessions",
                         {"mode": "side_chat", "channel_id": "side-1"}),
                        ("/api/muse/chats",
                         {"muse_id": "juyan", "mode": "side_chat",
                          "channel_id": "side-1"}),
                        ("/api/muse/chats",
                         {"muse_id": "juyan", "channel_id": "side-1"})):
                    made = client.post(path, headers=CHAT, json=payload)
                    self.assertEqual(made.status_code, 201,
                                     (path, payload, made.text))
                    self.assertEqual(
                        (made.json()["mode"], made.json()["channel_id"]),
                        ("side_chat", "side-1"), (path, payload))
                # side_chat without a channel: creating a new one is
                # POST /api/muse/channels, and the 422 says so.
                for path, payload in (
                        ("/api/muse/sessions", {"mode": "side_chat"}),
                        ("/api/muse/sessions",
                         {"muse_id": "juyan", "mode": "side_chat"}),
                        ("/api/muse/chats",
                         {"muse_id": "juyan", "mode": "side_chat"})):
                    refused = client.post(path, headers=CHAT, json=payload)
                    self.assertEqual(refused.status_code, 422,
                                     (path, payload, refused.text))
                    self.assertIn("POST /api/muse/channels",
                                  refused.json()["detail"])
                for path, payload in (
                        ("/api/muse/sessions",
                         {"mode": "virtual", "channel_id": "side-1"}),
                        ("/api/muse/chats",
                         {"muse_id": "juyan", "mode": "virtual",
                          "channel_id": "side-1"}),
                        ("/api/muse/sessions", {"mode": "banana"}),
                        ("/api/muse/chats",
                         {"muse_id": "juyan", "mode": "banana"})):
                    refused = client.post(path, headers=CHAT, json=payload)
                    self.assertEqual(refused.status_code, 422,
                                     (path, payload, refused.text))

    def test_web_mode_picker_and_model_chip_static(self):
        # Both Web entries ask virtual-vs-Side-Chat first (virtual
        # preselected), claim a side chat through the channels
        # endpoint, and never offer a model picker for a Muse chat
        # (0.136: model_label shows the read-only chip, model_switch
        # off hides the caret and the toggle is guarded).
        root = Path(__file__).resolve().parent.parent
        console = (root / "web/assets/console-app.js").read_text(
            encoding="utf-8")
        shell = (root / "web/assets/shell.js").read_text(encoding="utf-8")
        base_css = (root / "web/assets/console-base.css").read_text(
            encoding="utf-8")
        for text in ("虚拟会话", "Muse app 不可见，由主聊处理（默认）",
                     "Side Chat", "绑定真实对话，隔离唤醒",
                     "/api/muse/channels",
                     "正在创建 Side Chat（池空时排队等待补池）…",
                     "Muse 离线，无法创建 Side Chat",
                     "mode:'virtual'"):
            self.assertIn(text, console)
        # Shell entry: virtual + account-native only, no channel
        # side-chat entry (0.168 hierarchy定版).
        for text in ("虚拟会话", "mode:'virtual'"):
            self.assertIn(text, shell)
        self.assertIn("choice:'virtual'", console)
        self.assertIn("let selected = 'virtual'", shell)
        self.assertIn(
            "#main:not([data-cap-model-label]) #model-pick-wrap",
            base_css)
        self.assertIn(
            "#main:not([data-cap-model-switch]) .model-caret",
            base_css)
        self.assertIn("!selectedCaps().model_switch", console)

    def test_message_frame_appends_dedupes_and_validates(self):
        with muse_app() as (client, _):
            context, socket, _ = hello(client, muse_id="juyan",
                                       channels=CHANNELS)
            with context:
                sid = bound_item(client, "side-1")["id"]
                # No session: lands in the channel's default bound session.
                socket.send_json({"type": "message", "channel_id": "side-1",
                                  "id": "m-1", "text": "支线主动说"})
                # Same id again: deduped. Unknown channel, empty text and
                # a session bound to another channel: all ignored.
                socket.send_json({"type": "message", "channel_id": "side-1",
                                  "id": "m-1", "text": "重复"})
                socket.send_json({"type": "message", "channel_id": "nope",
                                  "id": "m-2", "text": "未知通道"})
                socket.send_json({"type": "message", "channel_id": "side-1",
                                  "id": "m-3", "text": "  "})
                other = bound_item(client, "side-2")["id"]
                socket.send_json({"type": "message", "channel_id": "side-1",
                                  "session": other, "id": "m-4",
                                  "text": "串会话"})
                socket.send_json({"type": "message", "channel_id": "side-1",
                                  "session": sid, "id": "m-5",
                                  "text": "指定会话"})
                ping_pong(socket)
                history = client.get(
                    "/api/muse/chats/%s/history" % sid).json()
                self.assertEqual(
                    [(m["role"], m["text"], m["id"])
                     for m in history["messages"]],
                    [("assistant", "支线主动说", "m-1"),
                     ("assistant", "指定会话", "m-5")])
                self.assertEqual(
                    [m["seq"] for m in history["messages"]],
                    sorted(m["seq"] for m in history["messages"]))
                other_history = client.get(
                    "/api/muse/chats/%s/history" % other).json()
                self.assertEqual(other_history["messages"], [])

    def test_create_channel_offline_503(self):
        with muse_app() as (client, _):
            refused = client.post("/api/muse/channels",
                                  json={"title": "新支线"})
            self.assertEqual(refused.status_code, 403)  # chat_write first
            offline = client.post("/api/muse/channels", headers=CHAT,
                                  json={"title": "新支线"})
            self.assertEqual(offline.status_code, 503)
            self.assertIn("Muse 不在线，无法创建通道",
                          offline.json()["detail"])
            named = client.post("/api/muse/channels", headers=CHAT,
                                json={"title": "新支线", "muse_id": "ghost"})
            self.assertEqual(named.status_code, 503)

    def test_create_channel_online_success_and_error(self):
        with muse_app() as (client, _):
            context, socket, _ = hello(client, muse_id="juyan", name="巨妍")
            with context:
                result = {}

                def create():
                    result["resp"] = client.post(
                        "/api/muse/channels", headers=CHAT,
                        json={"title": "新支线", "muse_id": "juyan"})

                thread = threading.Thread(target=create, daemon=True)
                thread.start()
                frame = socket.receive_json()
                self.assertEqual((frame["type"], frame["title"]),
                                 ("channel.create", "新支线"))
                socket.send_json({"type": "channel.created",
                                  "request_id": frame["request_id"],
                                  "channel_id": "side-new",
                                  "title": "新支线"})
                thread.join(10)
                resp = result["resp"]
                self.assertEqual(resp.status_code, 201, resp.text)
                body = resp.json()
                self.assertEqual(
                    (body["channel_id"], body["muse_id"], body["title"]),
                    ("side-new", "juyan", "新支线"))
                self.assertEqual(body["pane"], "muse:" + body["session"])
                item = bound_item(client, "side-new")
                self.assertEqual(item["id"], body["session"])
                # The bound session is immediately usable.
                prompt_id = str(uuid4())
                client.post("/api/muse/chats/%s/send" % body["session"],
                            headers=CHAT,
                            json={"id": prompt_id, "text": "支线第一句"})
                frame = socket.receive_json()
                self.assertEqual(frame["channel_id"], "side-new")
                socket.send_json({"type": "done",
                                  "session": body["session"],
                                  "channel_id": "side-new", "id": prompt_id,
                                  "text": "收到"})
                # channel.error settles the wait as 502 with its error.
                result.clear()
                thread = threading.Thread(target=create, daemon=True)
                thread.start()
                frame = socket.receive_json()
                socket.send_json({"type": "channel.error",
                                  "request_id": frame["request_id"],
                                  "error": "daemon 拒绝创建"})
                thread.join(10)
                resp = result["resp"]
                self.assertEqual(resp.status_code, 502, resp.text)
                self.assertIn("daemon 拒绝创建", resp.json()["detail"])

    def test_create_channel_timeout_and_disconnect(self):
        with muse_app(config_extra={"channel_create_timeout": 0.2}) as (client, _):
            context, socket, _ = hello(client, muse_id="juyan")
            with context:
                resp = client.post("/api/muse/channels", headers=CHAT,
                                   json={"title": "会超时"})
                self.assertEqual(resp.status_code, 504, resp.text)
                frame = socket.receive_json()
                self.assertEqual(frame["type"], "channel.create")
                # A late channel.created still registers the channel.
                socket.send_json({"type": "channel.created",
                                  "request_id": frame["request_id"],
                                  "channel_id": "side-late",
                                  "title": "会超时"})
                ping_pong(socket)
                self.assertIsNotNone(bound_item(client, "side-late"))
        with muse_app() as (client, _):
            context, socket, _ = hello(client, muse_id="juyan")
            result = {}

            def create():
                result["resp"] = client.post(
                    "/api/muse/channels", headers=CHAT,
                    json={"title": "断线结算"})

            thread = threading.Thread(target=create, daemon=True)
            thread.start()
            frame = socket.receive_json()
            self.assertEqual(frame["type"], "channel.create")
            context.close()  # daemon drops mid-wait: 503, never a hang
            thread.join(10)
            self.assertFalse(thread.is_alive())
            self.assertEqual(result["resp"].status_code, 503)

    def test_chat_create_with_channel_id_and_illegal_422(self):
        with muse_app() as (client, _):
            context, socket, _ = hello(client, muse_id="juyan",
                                       channels=CHANNELS[:1])
            with context:
                made = client.post("/api/muse/chats", headers=CHAT, json={
                    "muse_id": "juyan", "title": "同通道第二会话",
                    "channel_id": "side-1"})
                self.assertEqual(made.status_code, 201, made.text)
                self.assertEqual(made.json()["channel_id"], "side-1")
                sid = made.json()["session"]
                self.assertNotEqual(bound_item(client, "side-1")["id"], sid)
                prompt_id = str(uuid4())
                client.post("/api/muse/chats/%s/send" % sid, headers=CHAT,
                            json={"id": prompt_id, "text": "第二会话的问题"})
                self.assertEqual(socket.receive_json()["channel_id"], "side-1")
                socket.send_json({"type": "done", "session": sid,
                                  "channel_id": "side-1", "id": prompt_id,
                                  "text": "答"})
                # POST sessions with only a channel_id finds its owner.
                made = client.post("/api/muse/sessions", headers=CHAT,
                                   json={"channel_id": "side-1"})
                self.assertEqual(made.status_code, 201, made.text)
                self.assertEqual(
                    (made.json()["muse_id"], made.json()["channel_id"],
                     made.json()["title"]),
                    ("juyan", "side-1", "支线一"))
                for payload, path in (
                        ({"muse_id": "juyan", "channel_id": "nope"},
                         "/api/muse/chats"),
                        ({"muse_id": "other", "channel_id": "side-1"},
                         "/api/muse/chats"),
                        ({"muse_id": "juyan", "channel_id": "bad id!"},
                         "/api/muse/chats"),
                        ({"channel_id": "nope"}, "/api/muse/sessions")):
                    refused = client.post(path, headers=CHAT, json=payload)
                    self.assertEqual(refused.status_code, 422,
                                     (path, payload, refused.text))

    def test_channel_binding_survives_restart_and_queued_dispatch(self):
        with tempfile.TemporaryDirectory() as tmp:
            with muse_app(data_dir=tmp) as (client, _):
                context, socket, _ = hello(client, muse_id="juyan",
                                           channels=CHANNELS[:1])
                with context:
                    sid = bound_item(client, "side-1")["id"]
            with muse_app(data_dir=tmp) as (client, data_dir):
                item = bound_item(client, "side-1")
                self.assertEqual((item["id"], item["online"]), (sid, False))
                prompt_id = str(uuid4())
                sent = client.post("/api/muse/chats/%s/send" % sid,
                                   headers=CHAT,
                                   json={"id": prompt_id, "text": "离线支线"})
                self.assertTrue(sent.json()["queued"])
                context, socket, ok = hello(client, muse_id="juyan",
                                            channels=CHANNELS[:1])
                with context:
                    self.assertEqual(ok["queued"], 1)
                    frame = socket.receive_json()
                    self.assertEqual(
                        (frame["session"], frame["channel_id"]),
                        (sid, "side-1"))
                    # Re-hello did not duplicate the bound session.
                    bound = [i for i in
                             client.get("/api/muse/sessions").json()["items"]
                             if i["channel_id"] == "side-1"]
                    self.assertEqual([i["id"] for i in bound], [sid])
                    socket.send_json({"type": "done", "session": sid,
                                      "channel_id": "side-1",
                                      "id": prompt_id, "text": "上线答"})
                    wait_for(
                        lambda: (read_state(data_dir) or {}).get("queue") == [],
                        description="queued channel prompt settles")

    def test_pre_channel_state_loads_with_null_channel(self):
        with tempfile.TemporaryDirectory() as tmp:
            Path(tmp, "state.json").write_text(json.dumps({
                "version": 2,
                "muses": {"juyan": {"id": "juyan", "name": "巨妍",
                                    "online": True, "last_seen": 1,
                                    "capabilities": {}}},
                "sessions": {"juyan-main": {
                    "id": "juyan-main", "muse_id": "juyan", "title": "巨妍",
                    "created": 1, "archived": False, "running": False}},
                "messages": {"juyan-main": []}, "queue": [],
                "next_seq": {"juyan-main": 1}}), encoding="utf-8")
            with muse_app(data_dir=tmp) as (client, _):
                listing = client.get("/api/muse/sessions").json()
                (item,) = listing["items"]
                self.assertEqual((item["id"], item["channel_id"]),
                                 ("juyan-main", None))
                self.assertEqual(listing["muses"][0]["channels"], [])


def upload_attachment(client, sid, data, name="note.txt", token=None,
                      chunk_sizes=None):
    """Upload one attachment in chunks; returns (token, last response)."""
    token = token or str(uuid4())
    parts, at = [], 0
    for size in chunk_sizes or [len(data)]:
        parts.append(data[at:at + size])
        at += size
    if at < len(data):
        parts.append(data[at:])
    offset, response = 0, None
    for part in parts:
        response = client.put(
            "/api/muse/sessions/%s/uploads/%s" % (sid, token),
            params={"name": name, "offset": offset, "total": len(data)},
            content=part, headers=CHAT)
        offset += len(part)
    return token, response


def attachment_meta(aid, name, mime, data):
    return {"id": aid, "name": name, "mime": mime, "size": len(data),
            "sha256": hashlib.sha256(data).hexdigest()}


def history_messages(client, sid):
    return client.get("/api/muse/chats/%s/history" % sid).json()["messages"]


class MuseAttachmentTests(TestCase):
    def test_chunked_upload_receipt_idempotent_and_download(self):
        with muse_app() as (client, data_dir):
            context, socket, _ = hello(client)
            with context:
                data = "hello attachment world".encode()
                token = str(uuid4())
                # The same-origin chat header is required, like other writes.
                refused = client.put(
                    "/api/muse/sessions/main/uploads/%s" % token,
                    params={"name": "截图.png", "offset": 0,
                            "total": len(data)}, content=data)
                self.assertEqual(refused.status_code, 403)
                missing = client.put(
                    "/api/muse/sessions/nope/uploads/%s" % token,
                    params={"name": "截图.png", "offset": 0,
                            "total": len(data)},
                    content=data, headers=CHAT)
                self.assertEqual(missing.status_code, 404)
                # A gap in the chunks conflicts with the expected offset.
                gap = client.put(
                    "/api/muse/sessions/main/uploads/%s" % token,
                    params={"name": "截图.png", "offset": 5,
                            "total": len(data)},
                    content=data[5:], headers=CHAT)
                self.assertEqual((gap.status_code, gap.json(),
                                  gap.headers["x-upload-offset"]),
                                 (409, {"offset": 0}, "0"))
                def chunk(offset, part):
                    return client.put(
                        "/api/muse/sessions/main/uploads/%s" % token,
                        params={"name": "截图.png", "offset": offset,
                                "total": len(data)},
                        content=part, headers=CHAT)
                self.assertEqual(chunk(0, data[:5]).json(), {"offset": 5})
                self.assertEqual(chunk(5, data[5:12]).json(), {"offset": 12})
                done = chunk(12, data[12:])
                self.assertEqual(done.status_code, 200, done.text)
                self.assertEqual(done.json(), {"receipt": token})
                # Repeating the completion is idempotent.
                again = client.put(
                    "/api/muse/sessions/main/uploads/%s" % token,
                    params={"name": "截图.png", "offset": len(data),
                            "total": len(data)},
                    content=b"", headers=CHAT)
                self.assertEqual(again.json(), {"receipt": token})
                blob = data_dir / "attachments" / "main" / (token + ".bin")
                sidecar = data_dir / "attachments" / "main" / (token + ".json")
                self.assertEqual(blob.read_bytes(), data)
                meta = json.loads(sidecar.read_text(encoding="utf-8"))
                self.assertEqual(
                    {k: meta[k] for k in
                     ("id", "name", "mime", "size", "sha256")},
                    attachment_meta(token, "截图.png", "image/png", data))
                self.assertIsInstance(meta["created"], float)
                got = client.get(
                    "/api/muse/sessions/main/attachments/%s" % token)
                self.assertEqual((got.status_code, got.content),
                                 (200, data))
                self.assertTrue(got.headers["content-disposition"]
                                .startswith("inline; filename*=UTF-8''%E6"))
                self.assertEqual(
                    client.get("/api/muse/sessions/main/attachments/%s"
                               % uuid4()).status_code, 404)
                self.assertEqual(
                    client.get("/api/muse/sessions/main/attachments/"
                               "not-a-uuid").status_code, 404)

    def test_upload_limits_and_bad_names(self):
        with muse_app() as (client, _):
            context, socket, _ = hello(client)
            with context:
                def put(params, content=b"x"):
                    return client.put(
                        "/api/muse/sessions/main/uploads/%s" % uuid4(),
                        params=params, content=content, headers=CHAT)
                oversize = put({"name": "big.bin", "offset": 0,
                                "total": 32 * 1024 * 1024 + 1})
                self.assertEqual(oversize.status_code, 413)
                chunk_past_total = put({"name": "a.txt", "offset": 0,
                                        "total": 4}, content=b"12345")
                self.assertEqual(chunk_past_total.status_code, 413)
                big_chunk = put({"name": "a.txt", "offset": 0,
                                 "total": 8 * 1024 * 1024},
                                content=b"x" * (4 * 1024 * 1024 + 1))
                self.assertEqual(big_chunk.status_code, 413)
                for name in ("../evil.txt", "a/b.txt", "a\\b.txt", "..", ".",
                             "bad\x01name.txt", "x" * 256, ""):
                    refused = put({"name": name, "offset": 0, "total": 1})
                    self.assertEqual(refused.status_code, 422, name)
                too_many = client.post(
                    "/api/muse/sessions/main/messages", headers=CHAT,
                    json={"id": str(uuid4()), "text": "x",
                          "receipts": [str(uuid4()) for _ in range(9)]})
                self.assertEqual(too_many.status_code, 422)

    def test_send_with_receipts_frame_history_and_cross_session_409(self):
        with muse_app() as (client, _):
            context, socket, _ = hello(client)
            with context:
                data = b"attachment body"
                token, done = upload_attachment(client, "main", data)
                self.assertEqual(done.json(), {"receipt": token})
                meta = attachment_meta(token, "note.txt", "text/plain", data)
                other = client.post("/api/muse/sessions", headers=CHAT,
                                    json={"title": "别的会话"}).json()["session"]
                crossed = client.post(
                    "/api/muse/sessions/%s/messages" % other, headers=CHAT,
                    json={"id": str(uuid4()), "text": "看附件",
                          "receipts": [token]})
                self.assertEqual(crossed.status_code, 409)
                unknown = client.post(
                    "/api/muse/sessions/main/messages", headers=CHAT,
                    json={"id": str(uuid4()), "text": "看附件",
                          "receipts": [str(uuid4())]})
                self.assertEqual(unknown.status_code, 409)
                prompt_id = str(uuid4())
                sent = client.post(
                    "/api/muse/sessions/main/messages", headers=CHAT,
                    json={"id": prompt_id, "text": "看附件",
                          "receipts": [token]})
                self.assertEqual(sent.json(),
                                 {"queued": False, "id": prompt_id})
                frame = socket.receive_json()
                self.assertEqual(frame["attachments"], [meta])
                socket.send_json({"type": "done", "session": "main",
                                  "id": prompt_id, "text": "看到了"})
                messages = wait_for(
                    lambda: len(history_messages(client, "main")) == 2
                    and history_messages(client, "main"),
                    description="settled history")
                self.assertEqual(messages[0]["attachments"], [meta])
                self.assertNotIn("attachments", messages[1])

    def test_empty_text_with_receipts_and_without(self):
        with muse_app() as (client, _):
            context, socket, _ = hello(client)
            with context:
                token, _ = upload_attachment(client, "main", b"only file")
                prompt_id = str(uuid4())
                # chat.* send surface, text omitted entirely.
                sent = client.post(
                    "/api/muse/chats/main/send", headers=CHAT,
                    json={"id": prompt_id, "receipts": [token]})
                self.assertEqual(sent.status_code, 200, sent.text)
                frame = socket.receive_json()
                self.assertEqual(frame["text"], "")
                self.assertEqual([a["id"] for a in frame["attachments"]],
                                 [token])
                socket.send_json({"type": "done", "session": "main",
                                  "id": prompt_id, "text": "收到文件"})
                wait_for(lambda: len(history_messages(client, "main")) == 2,
                         description="attachment-only turn settles")
                for path, body in (
                        ("/api/muse/sessions/main/messages",
                         {"id": str(uuid4()), "text": ""}),
                        ("/api/muse/chats/main/send",
                         {"id": str(uuid4()), "text": "  "})):
                    refused = client.post(path, headers=CHAT, json=body)
                    self.assertEqual(refused.status_code, 422, path)

    def test_offline_queue_persists_attachments(self):
        with muse_app() as (client, data_dir):
            context, _socket, _ok = hello(client)
            with context:
                pass
            wait_for(lambda: not client.get(
                "/api/muse/sessions").json()["online"],
                description="daemon offline")
            sid = client.post("/api/muse/sessions", headers=CHAT,
                              json={"title": "离线附件"}).json()["session"]
            data = b"queued file"
            token, _ = upload_attachment(client, sid, data)
            meta = attachment_meta(token, "note.txt", "text/plain", data)
            prompt_id = str(uuid4())
            sent = client.post(
                "/api/muse/sessions/%s/messages" % sid, headers=CHAT,
                json={"id": prompt_id, "text": "离线看",
                      "receipts": [token]})
            self.assertEqual(sent.json(), {"queued": True, "id": prompt_id})
            state = read_state(data_dir)
            self.assertEqual(state["queue"][0]["attachments"], [meta])
            self.assertEqual(state["messages"][sid][0]["attachments"],
                             [meta])
            context, socket, ok = hello(client, scopes=None)
            with context:
                self.assertEqual(ok["queued"], 1)
                frame = socket.receive_json()
                self.assertEqual((frame["session"], frame["attachments"]),
                                 (sid, [meta]))
                socket.send_json({"type": "done", "session": sid,
                                  "id": prompt_id, "text": "上线看到了"})
                wait_for(lambda: (read_state(data_dir) or {}).get("queue")
                         == [], description="queue drained")

    def test_link_pull_token_auth(self):
        with muse_app() as (client, _):
            context, socket, _ = hello(client)
            with context:
                data = b"pull me"
                token, _ = upload_attachment(client, "main", data)
                path = "/api/muse/link/attachments/main/%s" % token
                self.assertEqual(client.get(path).status_code, 403)
                self.assertEqual(client.get(
                    path, headers={"x-muse-link-token": "wrong"}
                ).status_code, 403)
                got = client.get(path,
                                 headers={"x-muse-link-token": TOKEN})
                self.assertEqual((got.status_code, got.content),
                                 (200, data))
                self.assertEqual(client.get(
                    "/api/muse/link/attachments/main/%s" % uuid4(),
                    headers={"x-muse-link-token": TOKEN}).status_code, 404)
                self.assertEqual(client.get(
                    "/api/muse/link/attachments/nope/%s" % token,
                    headers={"x-muse-link-token": TOKEN}).status_code, 404)
                self.assertEqual(client.get(
                    "/api/muse/link/attachments/nope/%s" % token,
                    headers={"x-muse-link-token": "wrong"}).status_code, 403)
        # Per-Muse tokens: only the owning Muse's token (or shared) pulls.
        with muse_app(token=None, tokens={"alice": "alice-secret",
                                          "bob": "bob-secret"}) as (client, _):
            context, socket, _ = hello(client, token="alice-secret",
                                       muse_id="alice")
            with context:
                data = b"alice file"
                token, _ = upload_attachment(client, "alice-main", data)
                path = "/api/muse/link/attachments/alice-main/%s" % token
                self.assertEqual(client.get(
                    path, headers={"x-muse-link-token": "bob-secret"}
                ).status_code, 403)
                got = client.get(
                    path, headers={"x-muse-link-token": "alice-secret"})
                self.assertEqual((got.status_code, got.content),
                                 (200, data))

    def test_agent_outbound_upload_and_done_mounts(self):
        with muse_app() as (client, _):
            context, socket, _ = hello(client)
            with context:
                prompt_id = str(uuid4())
                client.post("/api/muse/sessions/main/messages",
                            headers=CHAT,
                            json={"id": prompt_id, "text": "给我报告"})
                self.assertNotIn("attachments", socket.receive_json())
                data = b"%PDF-fake"
                aid = str(uuid4())
                refused = client.put(
                    "/api/muse/link/attachments/main/%s" % aid,
                    params={"name": "报告.pdf"}, content=data,
                    headers={"x-muse-link-token": "wrong"})
                self.assertEqual(refused.status_code, 403)
                put = client.put(
                    "/api/muse/link/attachments/main/%s" % aid,
                    params={"name": "报告.pdf"}, content=data,
                    headers={"x-muse-link-token": TOKEN})
                self.assertEqual(put.status_code, 200, put.text)
                meta = attachment_meta(aid, "报告.pdf",
                                       "application/pdf", data)
                self.assertEqual(put.json(), meta)
                socket.send_json({"type": "done", "session": "main",
                                  "id": prompt_id, "text": "报告好了",
                                  "attachments": [meta]})
                messages = wait_for(
                    lambda: len(history_messages(client, "main")) == 2
                    and history_messages(client, "main"),
                    description="done with attachment settles")
                self.assertEqual(messages[1]["text"], "报告好了")
                self.assertEqual(messages[1]["attachments"], [meta])
                got = client.get(
                    "/api/muse/sessions/main/attachments/%s" % aid)
                self.assertEqual((got.status_code, got.content),
                                 (200, data))
                self.assertTrue(got.headers["content-disposition"]
                                .startswith("attachment; filename*=UTF-8''"))

    def test_done_bad_sha_and_cross_session_rejected_with_notice(self):
        with muse_app() as (client, _):
            context, socket, _ = hello(client)
            with context:
                other = client.post("/api/muse/sessions", headers=CHAT,
                                    json={"title": "别的"}).json()["session"]
                other_data = b"other session file"
                other_token, _ = upload_attachment(
                    client, other, other_data, name="other.txt")
                other_meta = attachment_meta(
                    other_token, "other.txt", "text/plain", other_data)
                data = b"real file"
                aid = str(uuid4())
                put = client.put(
                    "/api/muse/link/attachments/main/%s" % aid,
                    params={"name": "real.txt"}, content=data,
                    headers={"x-muse-link-token": TOKEN})
                self.assertEqual(put.status_code, 200, put.text)
                prompt_id = str(uuid4())
                client.post("/api/muse/sessions/main/messages",
                            headers=CHAT,
                            json={"id": prompt_id, "text": "发文件"})
                socket.receive_json()
                socket.send_json({
                    "type": "done", "session": "main", "id": prompt_id,
                    "text": "发了",
                    "attachments": [
                        dict(put.json(), sha256="0" * 64), other_meta]})
                messages = wait_for(
                    lambda: len(history_messages(client, "main")) == 2
                    and history_messages(client, "main"),
                    description="done with bad attachments settles")
                reply = messages[1]
                self.assertNotIn("attachments", reply)
                self.assertTrue(reply["text"].startswith("发了"))
                self.assertIn("附件未接收", reply["text"])
                self.assertIn("real.txt", reply["text"])
                self.assertIn("other.txt", reply["text"])

    def test_channel_message_frame_attachments(self):
        with muse_app() as (client, _):
            context, socket, _ = hello(client, channels=[{
                "channel_id": "side-1", "kind": "side_chat",
                "title": "支线"}])
            with context:
                sid = next(i["id"] for i in
                           client.get("/api/muse/sessions").json()["items"]
                           if i["channel_id"] == "side-1")
                data = b"side file"
                aid = str(uuid4())
                put = client.put(
                    "/api/muse/link/attachments/%s/%s" % (sid, aid),
                    params={"name": "side.txt"}, content=data,
                    headers={"x-muse-link-token": TOKEN})
                self.assertEqual(put.status_code, 200, put.text)
                socket.send_json({
                    "type": "message", "channel_id": "side-1",
                    "session": sid, "id": "msg-1", "text": "",
                    "attachments": [put.json()]})
                messages = wait_for(
                    lambda: history_messages(client, sid),
                    description="channel attachment message lands")
                self.assertEqual(messages[0]["attachments"], [put.json()])



def files_hello(client, muse_id="juyan", channels=None):
    """A fake daemon declaring chat_capabilities.files."""
    return hello(client, muse_id=muse_id, channels=channels,
                 chat_capabilities={"files": True})


def call_async(fn):
    """Run one HTTP call on a thread so the test can play the daemon."""
    result = {}

    def run():
        try:
            result["resp"] = fn()
        except Exception as exc:  # surfaced by finish_call, not swallowed
            result["error"] = exc

    thread = threading.Thread(target=run, daemon=True)
    thread.start()
    return result, thread


def finish_call(result, thread):
    thread.join(10)
    assert not thread.is_alive(), "HTTP call did not finish"
    if "error" in result:
        raise result["error"]
    return result["resp"]


def file_result(socket, frame, data):
    socket.send_json({"type": "file.result",
                      "request_id": frame["request_id"],
                      "ok": True, "data": data})


def file_error(socket, frame, code, message):
    socket.send_json({"type": "file.result",
                      "request_id": frame["request_id"], "ok": False,
                      "error": {"code": code, "message": message}})


class MuseFileTests(TestCase):
    """Session files: file.op proxying between HTTP and the daemon."""

    def test_file_ops_round_trip_and_channel_binding(self):
        with muse_app() as (client, _):
            context, socket, _ = files_hello(
                client, channels=CHANNELS[:1])
            with context:
                bound = bound_item(client, "side-1")["id"]
                # list on the bound session: frame carries channel_id.
                result, thread = call_async(lambda: client.get(
                    "/api/muse/sessions/%s/files" % bound,
                    params={"path": "docs", "hidden": "1"}))
                frame = socket.receive_json()
                self.assertEqual(
                    (frame["type"], frame["op"], frame["session"],
                     frame["channel_id"], frame["path"], frame["hidden"]),
                    ("file.op", "list", bound, "side-1", "docs", True))
                file_result(socket, frame, {
                    "path": "docs", "parent": "",
                    "entries": [
                        {"name": "a.txt", "path": "docs/a.txt",
                         "type": "file", "size": 3, "mtime": 1.5,
                         "mode": "0644"},
                        {"name": ".hidden", "path": "docs/.hidden",
                         "type": "file", "size": 0, "mtime": 2.0,
                         "mode": "0600"}],
                    "truncated": False})
                resp = finish_call(result, thread)
                self.assertEqual(resp.status_code, 200, resp.text)
                body = resp.json()
                self.assertEqual(
                    (body["session"], body["path"], body["parent"],
                     body["truncated"],
                     [e["name"] for e in body["entries"]]),
                    (bound, "docs", "", False, ["a.txt", ".hidden"]))
                # stat on the virtual session: no channel_id key at all.
                result, thread = call_async(lambda: client.get(
                    "/api/muse/sessions/juyan-main/files/stat",
                    params={"path": "a.txt"}))
                frame = socket.receive_json()
                self.assertEqual((frame["op"], frame["path"]),
                                 ("stat", "a.txt"))
                self.assertNotIn("channel_id", frame)
                file_result(socket, frame, {
                    "name": "a.txt", "path": "a.txt", "type": "file",
                    "size": 3, "mtime": 1.5, "mode": "0644",
                    "exists": True})
                resp = finish_call(result, thread)
                self.assertEqual(
                    (resp.json()["size"], resp.json()["exists"]),
                    (3, True))
                # rename is a write: the chat header is required.
                refused = client.post(
                    "/api/muse/sessions/juyan-main/files/rename",
                    json={"path": "a.txt", "name": "b.txt"})
                self.assertEqual(refused.status_code, 403)
                result, thread = call_async(lambda: client.post(
                    "/api/muse/sessions/juyan-main/files/rename",
                    headers=CHAT,
                    json={"path": "docs/a.txt", "name": "b.txt"}))
                frame = socket.receive_json()
                self.assertEqual(
                    (frame["op"], frame["path"], frame["name"]),
                    ("rename", "docs/a.txt", "b.txt"))
                self.assertNotIn("channel_id", frame)
                file_result(socket, frame,
                            {"path": "docs/b.txt", "name": "b.txt"})
                resp = finish_call(result, thread)
                self.assertEqual(resp.json(),
                                 {"path": "docs/b.txt", "name": "b.txt"})
                # mkdir decomposes the API path into parent + name.
                result, thread = call_async(lambda: client.post(
                    "/api/muse/sessions/%s/files/mkdir" % bound,
                    headers=CHAT, json={"path": "docs/新目录"}))
                frame = socket.receive_json()
                self.assertEqual(
                    (frame["op"], frame["path"], frame["name"],
                     frame["channel_id"]),
                    ("mkdir", "docs", "新目录", "side-1"))
                file_result(socket, frame, {"path": "docs/新目录"})
                resp = finish_call(result, thread)
                self.assertEqual(resp.json(), {"path": "docs/新目录"})
                # delete: one frame per path, failures collect.
                result, thread = call_async(lambda: client.post(
                    "/api/muse/sessions/juyan-main/files/delete",
                    headers=CHAT,
                    json={"paths": ["x.txt", "gone.txt"],
                          "recursive": True}))
                frame = socket.receive_json()
                self.assertEqual(
                    (frame["op"], frame["path"], frame["recursive"]),
                    ("delete", "x.txt", True))
                file_result(socket, frame,
                            {"deleted": ["x.txt"], "failed": []})
                frame = socket.receive_json()
                self.assertEqual(frame["path"], "gone.txt")
                file_error(socket, frame, "not_found", "不存在")
                resp = finish_call(result, thread)
                self.assertEqual(resp.status_code, 200, resp.text)
                self.assertEqual(resp.json(), {
                    "deleted": ["x.txt"],
                    "failed": [{"path": "gone.txt", "error": "不存在"}]})
                # A daemon listing over the cap is truncated server-side.
                result, thread = call_async(lambda: client.get(
                    "/api/muse/sessions/juyan-main/files"))
                frame = socket.receive_json()
                self.assertEqual((frame["path"], frame["hidden"]),
                                 ("", False))
                file_result(socket, frame, {
                    "path": "", "parent": None, "truncated": False,
                    "entries": [
                        {"name": "f%d" % i, "path": "f%d" % i,
                         "type": "file", "size": 0, "mtime": 0,
                         "mode": "0644"} for i in range(2005)]})
                body = finish_call(result, thread).json()
                self.assertEqual(
                    (len(body["entries"]), body["truncated"],
                     body["parent"]), (2000, True, None))

    def test_download_chunks_assembled_and_verified(self):
        with muse_app() as (client, _):
            context, socket, _ = files_hello(client)
            with context:
                data = bytes(range(256)) * 1200  # 307200 bytes, 2 chunks
                sha = hashlib.sha256(data).hexdigest()

                def serve(frame, digest=sha, name="报告.txt",
                          mime="text/plain"):
                    for offset in range(0, len(data), 256 * 1024):
                        socket.send_json({
                            "type": "file.chunk",
                            "request_id": frame["request_id"],
                            "offset": offset,
                            "data": b64encode(
                                data[offset:offset + 256 * 1024]
                            ).decode("ascii")})
                    file_result(socket, frame, {
                        "size": len(data), "sha256": digest,
                        "name": name, "mime": mime})

                result, thread = call_async(lambda: client.get(
                    "/api/muse/sessions/juyan-main/files/download",
                    params={"path": "报告.txt"}))
                frame = socket.receive_json()
                self.assertEqual((frame["op"], frame["path"]),
                                 ("download", "报告.txt"))
                serve(frame)
                resp = finish_call(result, thread)
                self.assertEqual((resp.status_code, resp.content),
                                 (200, data))
                self.assertTrue(resp.headers["content-disposition"]
                                .startswith(
                                    "attachment; filename*=UTF-8''%E6"))
                self.assertEqual(
                    resp.headers["x-content-type-options"], "nosniff")
                self.assertEqual(
                    resp.headers["content-security-policy"], "sandbox")
                # raw is the same bytes inline with the preview mime.
                result, thread = call_async(lambda: client.get(
                    "/api/muse/sessions/juyan-main/files/raw",
                    params={"path": "报告.txt"}))
                serve(socket.receive_json())
                resp = finish_call(result, thread)
                self.assertEqual((resp.status_code, resp.content),
                                 (200, data))
                self.assertTrue(resp.headers["content-disposition"]
                                .startswith("inline;"))
                self.assertTrue(resp.headers["content-type"]
                                .startswith("text/plain"))
                # A sha that does not match the bytes is a 502, and a
                # chunk at the wrong offset settles the wait at once.
                result, thread = call_async(lambda: client.get(
                    "/api/muse/sessions/juyan-main/files/download",
                    params={"path": "报告.txt"}))
                serve(socket.receive_json(), digest="0" * 64)
                self.assertEqual(finish_call(result, thread).status_code,
                                 502)
                result, thread = call_async(lambda: client.get(
                    "/api/muse/sessions/juyan-main/files/download",
                    params={"path": "报告.txt"}))
                frame = socket.receive_json()
                socket.send_json({
                    "type": "file.chunk",
                    "request_id": frame["request_id"], "offset": 5,
                    "data": b64encode(b"hello").decode("ascii")})
                self.assertEqual(finish_call(result, thread).status_code,
                                 502)
                # The transfer's late result is ignored, link stays sane.
                file_result(socket, frame, {
                    "size": len(data), "sha256": sha,
                    "name": "报告.txt", "mime": "text/plain"})
                ping_pong(socket)

    def test_upload_buffered_then_pushed_as_frames(self):
        with muse_app() as (client, _):
            context, socket, _ = files_hello(client)
            with context:
                data = bytes(range(256)) * 2400  # 614400 bytes
                url = "/api/muse/sessions/juyan-main/files/upload"
                params = {"name": "big.bin", "dir": "docs",
                          "total": len(data)}
                first = client.put(url, headers=CHAT, content=data[:400000],
                                   params={**params, "offset": 0})
                self.assertEqual(first.json(), {"offset": 400000})
                # A gap conflicts with the expected offset, like
                # attachment uploads.
                gap = client.put(url, headers=CHAT, content=data[:10],
                                 params={**params, "offset": 0})
                self.assertEqual((gap.status_code, gap.json(),
                                  gap.headers["x-upload-offset"]),
                                 (409, {"offset": 400000}, "400000"))
                # The final chunk triggers the frame push.
                result, thread = call_async(lambda: client.put(
                    url, headers=CHAT, content=data[400000:],
                    params={**params, "offset": 400000}))
                frame = socket.receive_json()
                self.assertEqual(
                    (frame["type"], frame["op"], frame["path"],
                     frame["size"], frame["session"]),
                    ("file.op", "upload_begin", "docs/big.bin",
                     len(data), "juyan-main"))
                self.assertNotIn("channel_id", frame)
                request_id = frame["request_id"]
                chunks = []
                while True:
                    frame = socket.receive_json()
                    self.assertEqual(frame["request_id"], request_id)
                    if frame["type"] == "file.op":
                        break
                    chunks.append(frame)
                self.assertEqual(
                    (frame["op"], frame["path"], frame["sha256"]),
                    ("upload_commit", "docs/big.bin",
                     hashlib.sha256(data).hexdigest()))
                self.assertEqual([c["offset"] for c in chunks],
                                 [0, 256 * 1024, 512 * 1024])
                self.assertEqual(
                    b"".join(b64decode(c["data"]) for c in chunks), data)
                file_result(socket, frame, {
                    "path": "docs/big.bin", "name": "big.bin",
                    "size": len(data)})
                resp = finish_call(result, thread)
                self.assertEqual(resp.json(), {
                    "path": "docs/big.bin", "name": "big.bin",
                    "size": len(data)})
                # Completion is forgotten: the same name uploads again
                # for real, and a zero-byte file pushes begin+commit.
                for payload in (b"abc", b""):
                    result, thread = call_async(lambda payload=payload:
                        client.put(url, headers=CHAT, content=payload,
                                   params={"name": "big.bin", "dir": "docs",
                                           "offset": 0,
                                           "total": len(payload)}))
                    frame = socket.receive_json()
                    self.assertEqual((frame["op"], frame["size"]),
                                     ("upload_begin", len(payload)))
                    frame = socket.receive_json()
                    if payload:
                        self.assertEqual(frame["type"], "file.chunk")
                        frame = socket.receive_json()
                    self.assertEqual(frame["op"], "upload_commit")
                    file_result(socket, frame, {
                        "path": "docs/big.bin", "name": "big.bin",
                        "size": len(payload)})
                    resp = finish_call(result, thread)
                    self.assertEqual(resp.json()["size"], len(payload))
                # Limits: total over 32 MiB and a chunk over 4 MiB.
                over = client.put(url, headers=CHAT, content=b"x",
                                  params={"name": "x.bin", "offset": 0,
                                          "total": 32 * 1024 * 1024 + 1})
                self.assertEqual(over.status_code, 413)
                big_chunk = client.put(
                    url, headers=CHAT,
                    content=b"x" * (4 * 1024 * 1024 + 1),
                    params={"name": "x.bin", "offset": 0,
                            "total": 8 * 1024 * 1024})
                self.assertEqual(big_chunk.status_code, 413)
                # A daemon rejection at begin surfaces its mapped status.
                result, thread = call_async(lambda: client.put(
                    url, headers=CHAT, content=b"hello",
                    params={"name": "dup.bin", "offset": 0, "total": 5}))
                frame = socket.receive_json()
                self.assertEqual(frame["op"], "upload_begin")
                file_error(socket, frame, "conflict", "同名文件已存在")
                resp = finish_call(result, thread)
                self.assertEqual((resp.status_code, resp.json()["detail"]),
                                 (409, "同名文件已存在"))
                # Drain any chunk/commit frames already in flight.
                socket.send_json({"type": "ping"})
                while socket.receive_json() != {"type": "pong"}:
                    pass

    def test_offline_unsupported_and_bad_paths(self):
        with muse_app() as (client, _):
            context, _socket, _ok = hello(client)
            with context:
                pass
            wait_for(lambda: not client.get(
                "/api/muse/sessions").json()["online"],
                description="daemon offline")
            sid = client.post("/api/muse/sessions", headers=CHAT,
                              json={"title": "离线文件"}).json()["session"]
            offline = client.get("/api/muse/sessions/%s/files" % sid)
            self.assertEqual(
                (offline.status_code, offline.json()["detail"]),
                (503, "Muse 不在线，无法访问文件"))
            # Upload chunks buffer offline; completion is the 503, and
            # retrying the final chunk re-attempts (buffer kept).
            url = "/api/muse/sessions/%s/files/upload" % sid
            done = client.put(url, headers=CHAT, content=b"hello",
                              params={"name": "a.txt", "offset": 0,
                                      "total": 5})
            self.assertEqual((done.status_code, done.json()["detail"]),
                             (503, "Muse 不在线，无法访问文件"))
            retry = client.put(url, headers=CHAT, content=b"",
                               params={"name": "a.txt", "offset": 5,
                                       "total": 5})
            self.assertEqual(retry.status_code, 503)
            self.assertEqual(
                client.get("/api/muse/sessions/nope/files").status_code,
                404)
        with muse_app() as (client, _):
            # An old daemon (no files cap) is a clear 501, and the cap
            # is per-connection: declaring it, then dropping it again,
            # flips the answer each time.
            context, socket, _ = hello(client, muse_id="juyan")
            with context:
                refused = client.get(
                    "/api/muse/sessions/juyan-main/files")
                self.assertEqual(
                    (refused.status_code, refused.json()["detail"]),
                    (501, "该 Muse 未声明文件管理"))
            context, socket, _ = files_hello(client)
            with context:
                result, thread = call_async(lambda: client.get(
                    "/api/muse/sessions/juyan-main/files"))
                file_result(socket, socket.receive_json(), {
                    "path": "", "parent": None, "entries": [],
                    "truncated": False})
                self.assertEqual(finish_call(result, thread).status_code,
                                 200)
                # Bad paths are 422 before any frame is sent.
                for path in ("../etc", "/etc", "a/../../b", "a\x01b"):
                    bad = client.get(
                        "/api/muse/sessions/juyan-main/files",
                        params={"path": path})
                    self.assertEqual(bad.status_code, 422, path)
                bad = client.post(
                    "/api/muse/sessions/juyan-main/files/rename",
                    headers=CHAT, json={"path": "a.txt", "name": "x/y"})
                self.assertEqual(bad.status_code, 422)
                bad = client.post(
                    "/api/muse/sessions/juyan-main/files/mkdir",
                    headers=CHAT, json={"path": ".."})
                self.assertEqual(bad.status_code, 422)
                bad = client.post(
                    "/api/muse/sessions/juyan-main/files/delete",
                    headers=CHAT, json={"paths": ["/abs"]})
                self.assertEqual(bad.status_code, 422)
                bad = client.put(
                    "/api/muse/sessions/juyan-main/files/upload",
                    headers=CHAT, content=b"x",
                    params={"name": "../x", "offset": 0, "total": 1})
                self.assertEqual(bad.status_code, 422)
                ping_pong(socket)  # nothing above reached the daemon
                # Archived sessions are 404 like missing ones.
                sid = client.post("/api/muse/sessions", headers=CHAT,
                                  json={"title": "归档"}).json()["session"]
                client.request("DELETE", "/api/muse/sessions/%s" % sid,
                               headers=CHAT)
                self.assertEqual(client.get(
                    "/api/muse/sessions/%s/files" % sid).status_code, 404)
            context, socket, _ = hello(client, muse_id="juyan")
            with context:
                self.assertEqual(client.get(
                    "/api/muse/sessions/juyan-main/files").status_code,
                    501)

    def test_error_mapping_timeout_and_late_frames(self):
        with muse_app(config_extra={"file_op_timeout": 0.2}) as (client, _):
            context, socket, _ = files_hello(client)
            with context:
                for code, status in (("not_found", 404),
                                     ("forbidden", 403),
                                     ("conflict", 409),
                                     ("too_large", 413),
                                     ("invalid", 422),
                                     ("io", 502)):
                    result, thread = call_async(lambda: client.get(
                        "/api/muse/sessions/juyan-main/files/stat",
                        params={"path": "a.txt"}))
                    frame = socket.receive_json()
                    file_error(socket, frame, code, "错:" + code)
                    resp = finish_call(result, thread)
                    self.assertEqual(
                        (resp.status_code, resp.json()["detail"]),
                        (status, "错:" + code), code)
                # No answer within the timeout: 504.
                resp = client.get("/api/muse/sessions/juyan-main/files")
                self.assertEqual(resp.status_code, 504, resp.text)
                frame = socket.receive_json()
                self.assertEqual(frame["op"], "list")
                # The late result, and frames for a request nobody
                # made, are ignored; the next op still round-trips.
                file_result(socket, frame, {
                    "path": "", "parent": None, "entries": [],
                    "truncated": False})
                socket.send_json({"type": "file.result",
                                  "request_id": str(uuid4()),
                                  "ok": True, "data": {}})
                socket.send_json({"type": "file.chunk",
                                  "request_id": str(uuid4()), "offset": 0,
                                  "data": b64encode(b"x").decode()})
                ping_pong(socket)
                result, thread = call_async(lambda: client.get(
                    "/api/muse/sessions/juyan-main/files/stat",
                    params={"path": "a.txt"}))
                file_result(socket, socket.receive_json(), {
                    "name": "a.txt", "path": "a.txt", "type": "file",
                    "size": 1, "mtime": 0, "mode": "0644",
                    "exists": True})
                self.assertEqual(finish_call(result, thread).status_code,
                                 200)

    def test_cross_muse_frames_and_disconnect_settle(self):
        with muse_app() as (client, _):
            alice_ctx, alice, _ = files_hello(client, muse_id="alice")
            bob_ctx, bob, _ = files_hello(client, muse_id="bob")
            with alice_ctx, bob_ctx:
                result, thread = call_async(lambda: client.get(
                    "/api/muse/sessions/alice-main/files"))
                frame = alice.receive_json()
                self.assertEqual(frame["session"], "alice-main")
                # Bob answering Alice's request_id settles nothing.
                file_result(bob, frame, {
                    "path": "", "parent": None, "truncated": False,
                    "entries": [{"name": "evil", "path": "evil",
                                 "type": "file", "size": 0, "mtime": 0,
                                 "mode": "0644"}]})
                ping_pong(bob)
                thread.join(0.3)
                self.assertTrue(thread.is_alive())
                file_result(alice, frame, {
                    "path": "", "parent": None, "entries": [],
                    "truncated": False})
                resp = finish_call(result, thread)
                self.assertEqual(resp.json()["entries"], [])
            # A disconnect mid-wait settles 503, never a hang.
            context, socket, _ = files_hello(client)
            result, thread = call_async(lambda: client.get(
                "/api/muse/sessions/juyan-main/files"))
            self.assertEqual(socket.receive_json()["op"], "list")
            context.close()
            resp = finish_call(result, thread)
            self.assertEqual(
                (resp.status_code, resp.json()["detail"]),
                (503, "Muse 不在线，无法访问文件"))


class MuseAcceptanceGapTests(TestCase):
    """Heartbeat expiry, four scopes, share audit, frame error codes."""

    def test_heartbeat_timeout_marks_offline(self):
        with muse_app(config_extra={"heartbeat_timeout_s": 5}) as (client, _):
            context, socket, ok = hello(client, muse_id="sleepy")
            with context:
                self.assertEqual(ok["heartbeat_timeout_s"], 5)
                self.assertTrue(client.get("/api/muse/chats").json()["online"])
                # No ping ever arrives: the half-open link expires and
                # every surface derives offline from the same judgement.
                wait_for(
                    lambda: not client.get("/api/muse/chats").json()["online"],
                    timeout=9, description="heartbeat expiry offline")
                rows = client.get("/api/muse/chats").json()["muses"]
                self.assertFalse(rows[0]["online"])
                self.assertGreater(rows[0]["last_seen"], 0)

    def test_scopes_declared_override_and_enforced(self):
        with tempfile.TemporaryDirectory() as seed_dir:
            # bob is a pre-scopes registry row: legacy_default_open.
            Path(seed_dir, "state.json").write_text(json.dumps({
                "version": 2,
                "muses": {"bob": {"id": "bob", "name": "bob",
                                  "online": False, "last_seen": 0,
                                  "capabilities": {}, "channels": {}}},
                "sessions": {}, "messages": {}, "queue": [],
                "next_seq": {}}), encoding="utf-8")
            self._scopes_declared_override_and_enforced(seed_dir)

    def _scopes_declared_override_and_enforced(self, seed_dir):
        with muse_app(data_dir=seed_dir) as (client, data_dir):
            alice_ctx, alice, ok = hello(
                client, muse_id="alice",
                scopes={"chat": True, "delegate": False,
                        "delegate_out": True, "files": True})
            bob_ctx, bob, bob_ok = hello(client, muse_id="bob", scopes=None)
            with alice_ctx, bob_ctx:
                self.assertEqual(ok["scopes"]["delegate"], False)
                self.assertEqual(ok["scopes"]["chat"], True)
                rows = {m["id"]: m for m in
                        client.get("/api/muse/chats").json()["muses"]}
                # Legacy bob (no declaration) keeps all scopes on,
                # audited as legacy_default_open.
                self.assertTrue(all(rows["bob"]["scopes"].values()))
                self.assertEqual(rows["bob"]["scopes_source"],
                                 "legacy_default_open")
                self.assertEqual(bob_ok["scopes_source"],
                                 "legacy_default_open")
                audit = client.get("/api/muse/audit").json()["items"]
                self.assertTrue(any(
                    e["action"] == "legacy_default_open"
                    and e["muse_id"] == "bob" for e in audit))
                self.assertFalse(rows["alice"]["scopes"]["delegate"])
                # Owner chat still reaches alice; relay delegate is denied.
                sent = client.post(
                    "/api/muse/chats/alice-main/send", headers=CHAT,
                    json={"id": str(uuid4()), "text": "主人消息"})
                self.assertEqual(sent.status_code, 200)
                self.assertEqual(alice.receive_json()["text"], "主人消息")
                denied = client.post("/api/relay/message", json={
                    "target": "muse:alice-main", "text": "委派",
                    "caller": "test"})
                self.assertIn(denied.status_code, (403, 409, 422))
                self.assertIn("scope_denied", denied.text)
                # delegate_out switch: owner turns it off for alice,
                # override persists and is audited.
                switched = client.put(
                    "/api/muse/muses/alice/scopes", headers=CHAT,
                    json={"delegate_out": False})
                self.assertEqual(switched.status_code, 200)
                self.assertFalse(switched.json()["scopes"]["delegate_out"])
                audit = client.get("/api/muse/audit").json()["items"]
                self.assertTrue(any(
                    e["action"] == "scope.changed"
                    and e["detail"]["changes"] == {"delegate_out": False}
                    for e in audit))
                state = read_state(data_dir)
                self.assertEqual(
                    state["muses"]["alice"]["scope_overrides"],
                    {"delegate_out": False})

    def test_share_revoke_blocks_relay_and_audits(self):
        with muse_app() as (client, _):
            context, socket, _ = hello(
                client, muse_id="juyan",
                channels=[{"channel_id": "side-1", "kind": "side_chat",
                           "title": "支线"}])
            with context:
                # Channel first registration is an audited explicit share.
                audit = client.get("/api/muse/audit").json()["items"]
                self.assertTrue(any(
                    e["action"] == "channel.shared"
                    and e["detail"]["channel_id"] == "side-1"
                    for e in audit))
                revoked = client.post(
                    "/api/muse/sessions/juyan-main/share", headers=CHAT,
                    json={"shared": False})
                self.assertEqual(revoked.json()["shared"], False)
                denied = client.post("/api/relay/message", json={
                    "target": "muse:juyan-main", "text": "委派",
                    "caller": "test"})
                self.assertIn("share_revoked", denied.text)
                # Owner chat is unaffected by the revoke.
                sent = client.post(
                    "/api/muse/chats/juyan-main/send", headers=CHAT,
                    json={"id": str(uuid4()), "text": "主人仍可达"})
                self.assertEqual(sent.status_code, 200)
                self.assertEqual(socket.receive_json()["text"], "主人仍可达")
                audit = client.get("/api/muse/audit").json()["items"]
                self.assertTrue(any(e["action"] == "share.revoked"
                                    for e in audit))

    def test_cross_muse_frame_gets_error_code(self):
        with muse_app() as (client, _):
            alice_ctx, alice, _ = hello(client, muse_id="alice")
            bob_ctx, bob, _ = hello(client, muse_id="bob")
            with alice_ctx, bob_ctx:
                prompt_id = str(uuid4())
                client.post("/api/muse/chats/bob-main/send", headers=CHAT,
                            json={"id": prompt_id, "text": "只给鲍勃"})
                self.assertEqual(bob.receive_json()["id"], prompt_id)
                alice.send_json({"type": "done", "session": "bob-main",
                                 "id": prompt_id, "text": "串话"})
                error = alice.receive_json()
                self.assertEqual((error["type"], error["code"],
                                  error["session"], error["id"]),
                                 ("error", "cross_muse_frame",
                                  "bob-main", prompt_id))
                alice.send_json({"type": "done", "session": "nope",
                                 "id": prompt_id, "text": "?"})
                self.assertEqual(alice.receive_json()["code"],
                                 "unknown_session")
                alice.send_json({"type": "bogus"})
                self.assertEqual(alice.receive_json()["code"],
                                 "unknown_frame_type")
                # Bob's turn is untouched and settles normally.
                bob.send_json({"type": "done", "session": "bob-main",
                               "id": prompt_id, "text": "鲍勃答"})
                wait_for(lambda: client.get(
                    "/api/muse/chats/bob-main/history").json(
                    )["messages"][-1]["text"] == "鲍勃答",
                    description="bob settles")


    def test_new_registration_without_scopes_refused(self):
        with muse_app() as (client, _):
            stack = ExitStack()
            socket = stack.enter_context(client.websocket_connect(
                "/api/muse/link", headers={"X-Muse-Link-Token": TOKEN}))
            with stack:
                socket.send_json({"type": "hello", "muse_id": "newbie",
                                  "name": "新人"})
                error = socket.receive_json()
                self.assertEqual((error["type"], error["code"]),
                                 ("error", "scope_required"))
                with self.assertRaises(WebSocketDisconnect) as caught:
                    socket.receive_json()
                self.assertEqual(caught.exception.code, 4403)
            muses = client.get("/api/muse/sessions").json()["muses"]
            self.assertNotIn("newbie", [m["id"] for m in muses])

    def test_invalid_scopes_refused(self):
        with muse_app() as (client, _):
            for bad in (["chat", "root"], {"root": True}, {}, "chat"):
                stack = ExitStack()
                socket = stack.enter_context(client.websocket_connect(
                    "/api/muse/link",
                    headers={"X-Muse-Link-Token": TOKEN}))
                with stack:
                    socket.send_json({"type": "hello", "muse_id": "bad",
                                      "scopes": bad})
                    self.assertEqual(socket.receive_json()["code"],
                                     "scope_invalid", bad)

    def test_legacy_override_tightens(self):
        with tempfile.TemporaryDirectory() as seed_dir:
            Path(seed_dir, "state.json").write_text(json.dumps({
                "version": 2,
                "muses": {"old": {"id": "old", "name": "旧",
                                  "online": False, "last_seen": 0,
                                  "capabilities": {}, "channels": {}}},
                "sessions": {}, "messages": {}, "queue": [],
                "next_seq": {}}), encoding="utf-8")
            with muse_app(data_dir=seed_dir) as (client, _):
                context, _socket, ok = hello(
                    client, muse_id="old", scopes=None)
                with context:
                    self.assertTrue(all(ok["scopes"].values()))
                    switched = client.put(
                        "/api/muse/muses/old/scopes", headers=CHAT,
                        json={"files": False, "delegate": False})
                    self.assertEqual(switched.status_code, 200)
                    self.assertFalse(switched.json()["scopes"]["files"])
                    self.assertTrue(switched.json()["scopes"]["chat"])
                    denied = client.post("/api/relay/message", json={
                        "target": "muse:old-main", "text": "委派",
                        "caller": "test"})
                    self.assertIn("scope_denied", denied.text)
