"""Muse 直连: the daemon link, chat directory, offline queue and relay surface."""

import asyncio
from contextlib import contextmanager, ExitStack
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
def muse_app(token=TOKEN, env_token=None, data_dir=None, login=True, tokens=None):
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


def hello(client, token=TOKEN, muse_id=None, name=None, capabilities=None):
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
                self.assertEqual(ok, {"type": "hello_ok", "queued": 0})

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
                self.assertEqual(ok, {"type": "hello_ok", "queued": 0})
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
            context, socket, ok = hello(client)
            with context:
                self.assertEqual(ok, {"type": "hello_ok", "queued": 2})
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
                                      "muse_id": "default", "muse_name": "巨妍"})
                    made = client.post("/api/muse/sessions", headers=CHAT, json={})
                    sid = made.json()["session"]
                    archived = client.delete("/api/muse/sessions/" + sid,
                                             headers=CHAT)
                    self.assertEqual(archived.json(),
                                     {"session": sid, "archived": True,
                                      "muse_id": "default"})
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
                self.assertEqual(ok, {"type": "hello_ok", "queued": 0})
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
            stack, socket, _ = hello(client, muse_id="juyan")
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
