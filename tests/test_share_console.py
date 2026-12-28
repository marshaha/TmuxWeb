"""A share visitor uses the ordinary console, confined to what was shared. Fake panes only."""
import json
import time
import unittest

from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from tests.test_bot_share import BotShareTests
from tmuxweb import bot_home, share_console


class ShareConsoleTests(BotShareTests):
    # Reuse the Bot fixture, not its cases: those run in their own module.
    test_scoped_grants_and_documents = test_collaborator_manages_own_chats_and_cannot_remove_bot = None
    test_recreated_and_foreign_bots = None

    def setUp(self):
        super().setUp()
        opened = self.backend.create_session

        def single_digit(*args, **kwargs):
            # The test client decodes a path twice, so "%20" would arrive as a space.
            made = opened(*args, **kwargs)
            self.backend.panes[-1]["id"] = made["pane_id"] = "%" + str(4 + len(self.backend.created))
            return made
        self.backend.create_session = single_digit

    @staticmethod
    def leave(socket):
        # The test client cancels the handler on exit; close first and let it finish.
        socket.close()
        time.sleep(0.3)

    def share(self, slug, pane="%4", **grant):
        made = self.owner.post("/api/shares", json=dict(pane_id=pane, slug=slug, expires_in=3600, **grant))
        self.assertEqual(made.status_code, 201, made.text)
        return "/share/" + slug

    def test_tool_preview_only_in_owner_chat(self):
        page = self.share("step-privacy")
        payload = self.backend.transcript("%4")
        payload["tool_steps"] = {"items":[{"name":"read_file", "preview":"internal-notes.md"}]}
        self.backend.transcript = lambda *a, **kw: payload
        path = "/api/panes/%254/transcript"
        for url in (page + "/api/transcript", page + "/c" + path):
            response = self.guest.get(url)
            self.assertEqual(response.status_code, 200)
            self.assertNotIn("internal-notes", response.text)
            self.assertEqual(response.json()["tool_steps"]["items"], [{"name":"read_file"}])
        self.assertEqual(self.owner.get(path).json()["tool_steps"]["items"][0]["preview"], "internal-notes.md")

    def test_visitor_reaches_only_the_shared_pane(self):
        self.backend.panes.append(dict(self.backend.panes[0], id="%9", session="private", path="/secret"))
        page = self.share("open-chat")
        html = self.guest.get(page).text
        self.assertIn("window.TmuxShare=", html)
        self.assertIn("/assets/console-app.js", html)
        self.assertEqual(self.guest.get("/api/hosts").status_code, 401)
        host, = self.guest.get(page + "/c/api/hosts").json()["hosts"]
        pane, = host["panes"]
        self.assertEqual(pane["id"], "%4")
        self.assertNotIn("path", pane)
        self.assertEqual(pane["capabilities"], {"transcript": True, "terminal": False, "relay": False, "share": False})
        self.assertEqual([p["id"] for p in self.guest.get(page + "/c/api/panes/status").json()["panes"]], ["%4"])
        self.assertEqual(self.guest.get(page + "/c/api/panes/%254/transcript").json()["messages"][0]["text"], "欢迎")
        sent = self.guest.post(page + "/c/api/panes/%254/input", json={"text": "hi", "submit": True})
        self.assertEqual(sent.status_code, 200, sent.text)
        self.assertEqual(self.backend.sent, [("%4", "hi", True)])
        self.assertEqual(self.guest.get(page + "/c/api/panes/%259/transcript").status_code, 404)
        self.assertEqual(self.guest.post(page + "/c/api/panes/%259/input", json={"text": "x"}).status_code, 404)
        for method, path in [("GET", "api/panes/%254/files"), ("GET", "api/panes/%254/files/raw?path=/etc/passwd"),
                             ("GET", "api/panes/%254/git"), ("POST", "api/sessions"), ("DELETE", "api/panes/%254"),
                             ("POST", "api/panes/%254/name"), ("GET", "api/shares"), ("GET", "api/settings"),
                             ("POST", "api/relay/message"), ("GET", "api/panes/%254/capture"),
                             ("GET", "api/panes"), ("POST", "api/panes/%254/windows")]:
            refused = self.guest.request(method, page + "/c/" + path, json={})
            self.assertEqual(refused.status_code, 403, path)
        with self.assertRaises(WebSocketDisconnect):
            with self.guest.websocket_connect(page + "/c/ws/terminal/%254"):
                pass

    def test_read_only_and_locked_shares(self):
        page = self.share("frozen-chat", allow_input=False)
        self.assertEqual(self.guest.get(page + "/c/api/panes/%254/transcript").status_code, 200)
        for path in ("input", "interrupt", "key", "prompt/choose"):
            self.assertEqual(self.guest.post(page + "/c/api/panes/%254/" + path, json={"text": "x", "key": "Enter"}).status_code, 403)
        self.assertEqual(self.guest.get(page + "/c/api/panes/%254/queue").json()["items"], [])
        self.assertFalse(self.backend.sent or self.backend.keys)
        locked = self.share("locked-chat", password="guest")
        self.assertNotIn("console-app.js", self.guest.get(locked).text)
        self.assertEqual(self.guest.get(locked + "/c/api/hosts").status_code, 401)
        with self.assertRaises(WebSocketDisconnect):
            with self.guest.websocket_connect(locked + "/c/ws/panes/%254"):
                pass
        self.guest.post(locked + "/login", data={"password": "guest"})
        self.assertEqual(len(self.guest.get(locked + "/c/api/hosts").json()["hosts"]), 1)
        cross = self.guest.post(locked + "/c/api/panes/%254/input", json={"text": "x"}, headers={"sec-fetch-site": "cross-site"})
        self.assertEqual(cross.status_code, 403)

    def test_page_follows_the_grant_and_the_unlock(self):
        page = self.share("live-chat", allow_input=False, allow_model_switch=True)
        # Every scoped answer names the current grant, so an open page notices when the owner changes it.
        self.assertEqual(self.guest.get(page + "/c/api/prefs").headers["x-share-grants"], "chat,model,models")
        self.assertEqual(self.guest.get(page + "/c/api/hosts").headers["x-share-grants"], "chat,model,models")
        self.assertEqual(self.guest.get(page).headers["x-share-unlocked"], "1")
        locked = self.share("gate-chat", password="guest")
        # The password page asks for itself again and shows the console only when this header comes back.
        gate = self.guest.get(locked)
        self.assertNotIn("x-share-unlocked", gate.headers)
        self.assertIn("X-Share-Unlocked", gate.text)
        self.guest.post(locked + "/login", data={"password": "guest"})
        self.assertEqual(self.guest.get(locked).headers["x-share-unlocked"], "1")

    def test_page_carries_what_the_first_paint_needs(self):
        page = self.guest.get(self.share("quick-chat"))
        boot = json.loads(page.text.split("window.TmuxShare=", 1)[1].split("</script>", 1)[0])
        # The pane list rides in the page, and the owner-only reads are answered without a request.
        self.assertEqual([pane["id"] for host in boot["hosts"]["hosts"] for pane in host["panes"]], ["%4"])
        self.assertEqual(boot["quiet"]["GET /api/prefs"], {"prefs": {}})
        self.assertNotIn("GET /api/hosts", boot["quiet"])
        self.assertEqual(page.headers["x-console-page"], "1")
        self.assertEqual(page.headers["cache-control"], "no-store")
        script = self.guest.get("/assets/console-app.js?v=test", headers={"accept-encoding": "gzip"})
        self.assertEqual(script.headers["content-encoding"], "gzip")
        self.assertIn("Accept-Encoding", script.headers["vary"])
        self.assertIn("function sendResultState", script.text)
        self.assertLess(int(script.headers["content-length"]), len(script.content) // 2)
        plain = self.guest.get("/assets/console-app.js?v=test", headers={"accept-encoding": "identity"})
        self.assertNotIn("content-encoding", plain.headers)
        self.assertEqual(plain.content, script.content)

    def test_ended_and_unknown_shares_say_so(self):
        gone = self.guest.get("/share/never-made")
        self.assertEqual(gone.status_code, 404)
        self.assertIn('data-state="missing"', gone.text)
        self.assertIn("找不到这个分享", gone.text)
        page = self.share("brief-chat")
        share_id = next(item["id"] for item in self.owner.get("/api/shares").json()["shares"] if item["slug"] == "brief-chat")
        self.owner.post(f"/api/shares/{share_id}/stop").raise_for_status()
        ended = self.guest.get(page)
        self.assertEqual(ended.status_code, 410)
        self.assertIn('data-state="expired"', ended.text)
        self.assertNotIn("console-app.js", ended.text)
        self.assertEqual(self.guest.get(page + "/c/api/hosts").status_code, 410)

    def test_model_only_visitor_picks_a_listed_preset(self):
        self.backend.panes[0].update(command="claude", provider="claude")
        page = self.share("model-chat", allow_input=False, allow_model_switch=True)
        pane, = self.guest.get(page + "/c/api/hosts").json()["hosts"][0]["panes"]
        self.assertTrue(pane["capabilities"]["model_label"])
        self.assertTrue(pane["capabilities"]["model_switch"])
        restricted = share_console.present(dict(pane, capabilities={"model_switch": False}),
                                           frozenset({"chat", "model", "models"}))
        self.assertFalse(restricted["capabilities"]["model_switch"])
        listed = self.guest.get(page + "/c/api/panes/%254/models").json()
        choice = listed["presets"][0]
        # The console sends its own group label as the provider; a preset has none.
        ok = self.guest.post(page + "/c/api/panes/%254/model", json={"model": choice, "provider": "模型"})
        self.assertEqual(ok.status_code, 200, ok.text)
        self.assertTrue(self.backend.sent[-1][1].startswith("/model"))
        sent = len(self.backend.sent)
        self.assertEqual(self.guest.post(page + "/c/api/panes/%254/model",
                                         json={"model": "not-listed", "provider": ""}).status_code, 422)
        self.assertEqual(self.guest.post(page + "/c/api/panes/%254/input", json={"text": "x"}).status_code, 403)
        self.assertEqual(len(self.backend.sent), sent)

    def test_terminal_is_confined_to_the_pane(self):
        page = self.share("term-share", allow_terminal=True)
        with self.guest.websocket_connect(page + "/c/ws/terminal/%254?cols=80&rows=24") as socket:
            frame = socket.receive_bytes().decode()
            self.assertIn("hello", frame)
            self.assertIn("\x1b[?7l", frame)
            socket.send_json({"type": "input", "data": "ls -la\r\x1b[A\x02:kill-server\r"})
            socket.send_json({"type": "resize", "cols": 80, "rows": 10})
            socket.receive_bytes()
            self.leave(socket)
        self.assertEqual(self.backend.sent, [("%4", "ls -la", False), ("%4", ":kill-server", False)])
        self.assertEqual([key for _pane, key in self.backend.keys], ["Enter", "Up", "Enter"])
        viewer = self.share("term-view", allow_terminal=True, allow_input=False)
        self.backend.sent.clear()
        with self.guest.websocket_connect(viewer + "/c/ws/terminal/%254") as socket:
            socket.receive_bytes()
            socket.send_json({"type": "input", "data": "rm -rf /\r"})
            socket.send_json({"type": "resize", "cols": 80, "rows": 12})
            socket.receive_bytes()
            self.leave(socket)
        self.assertEqual(self.backend.sent, [])

    def test_screen_share_shows_the_screen_without_a_conversation(self):
        # A pane without an agent session is shared as a screen: the share carries no session id.
        def no_session(*_args, **_kwargs):
            raise RuntimeError("not an agent")
        self.backend.transcript = no_session
        page = self.share("shell-view")
        pane, = self.guest.get(page + "/c/api/hosts").json()["hosts"][0]["panes"]
        self.assertIsNone(pane["provider"])
        self.assertFalse(pane["capabilities"]["transcript"])
        self.assertEqual(self.guest.get(page + "/c/api/panes/%254/transcript").status_code, 409)
        with self.guest.websocket_connect(page + "/c/ws/panes/%254") as socket:
            self.assertEqual(socket.receive_json()["type"], "capture")
            self.leave(socket)

    def test_bot_share_runs_in_the_console(self):
        page = self.owner.post(self.invite, json={}).json()["url"]
        base = page + "/c/api/"
        self.assertEqual(self.guest.get(base + "hosts").json()["hosts"][0]["panes"], [])
        listed = self.guest.get(base + "hosts/localhost/agents").json()
        self.assertEqual(listed["bots"], [{"id": self.bot["id"], "name": "Demo", "agent": "codex"}])
        chat = "1" * 24
        body = {"name": "chat", "host": "localhost", "bot_id": self.bot["id"], "chat_id": chat}
        made = self.guest.post(base + "sessions", json=body)
        self.assertEqual((made.status_code, made.json()), (201, {"panes": [{"id": "%5"}]}))
        self.assertEqual(self.guest.post(base + "sessions", json=dict(body, bot_id="f" * 24)).status_code, 403)
        self.assertEqual(self.guest.post(base + "sessions", json=dict(body, bot_name="Mine")).status_code, 403)
        self.assertEqual(self.guest.get(base + "panes/%255/transcript").status_code, 200)
        self.assertEqual(self.guest.get(base + "panes/%254/transcript").status_code, 404)
        self.assertEqual(self.guest.post(base + "panes/%255/input", json={"text": "hello"}).status_code, 200)
        self.assertEqual(self.guest.post(base + "panes/%255/name", json={"name": "周报"}).json()["custom_name"], "周报")
        draft = self.guest.get(base + "hosts/localhost/bots/%s/soul" % self.bot["id"]).json()
        saved = self.guest.post(base + "hosts/localhost/bots/%s/soul" % self.bot["id"],
                                json={"content": "shared", "revision": draft["revision"]})
        self.assertEqual(saved.status_code, 200, saved.text)
        self.assertEqual(bot_home.document(self.bot["id"], "soul")["content"], "shared")
        other = bot_home.create("Other", "codex")
        self.assertEqual(self.guest.get(base + "hosts/localhost/bots/%s/soul" % other["id"]).status_code, 403)
        self.assertEqual(self.guest.delete(base + "hosts/localhost/bots/" + self.bot["id"]).status_code, 403)
        with self.guest.websocket_connect(page + "/c/ws/terminal/%255") as socket:
            self.assertTrue(socket.receive_bytes())
            self.leave(socket)
        self.assertEqual(self.guest.delete(base + "panes/%255").status_code, 200)
        self.assertEqual(self.guest.get(base + "panes/%255/transcript").status_code, 404)

    def test_read_only_bot_share_and_recreated_bot(self):
        chat = "1" * 24
        writer = self.owner.post(self.invite, json={}).json()["url"]
        self.guest.post(writer + "/c/api/sessions", json={"name": "chat", "host": "localhost", "bot_id": self.bot["id"], "chat_id": chat})
        page = self.owner.post(self.invite, json={"writable": False}).json()["url"]
        base = page + "/c/api/"
        self.assertEqual(self.guest.get(base + "panes/%255/transcript").status_code, 200)
        draft = self.guest.get(base + "hosts/localhost/bots/%s/user" % self.bot["id"]).json()
        for method, path, body in [("POST", "panes/%255/input", {"text": "x"}), ("POST", "panes/%255/name", {"name": "x"}),
                                   ("DELETE", "panes/%255", None), ("POST", "panes/%255/model", {"model": "x"}),
                                   ("POST", "sessions", {"name": "chat", "bot_id": self.bot["id"], "chat_id": "2" * 24}),
                                   ("POST", "hosts/localhost/bots/%s/user" % self.bot["id"],
                                    {"content": "x", "revision": draft["revision"]})]:
            self.assertEqual(self.guest.request(method, base + path, json=body).status_code, 403, path)
        del self.backend.panes[1:]
        bot_home.archive(self.backend, self.bot["id"])
        bot_home.create("Demo", "codex")
        time.sleep(2.1)                 # past the short membership cache
        self.assertEqual(self.guest.get(base + "hosts").status_code, 410)


class TerminalInputTests(unittest.TestCase):
    def test_only_typing_and_listed_keys_pass(self):
        steps = share_console.keystrokes("ab\x7f\x1b[B\x1b[200~x\x00\x02y\x1bOP\x03中文")
        self.assertEqual(steps, [("text", "ab"), ("key", "BSpace"), ("key", "Down"), ("text", "xy"),
                                 ("key", "C-c"), ("text", "中文")])

    def test_repaint_keeps_the_bottom_rows(self):
        frame = share_console.repaint("a\nb\nc\n\n", 2).decode()
        self.assertNotIn("a", frame.replace("\x1b[", ""))
        self.assertIn("\x1b[1;1H\x1b[0mb", frame)
        self.assertIn("\x1b[2J", frame)

    def test_repaint_sends_only_changed_rows(self):
        before = share_console.screen_rows("one\ntwo\nthree", 5)
        frame = share_console.repaint("one\nTWO\nthree", 5, before).decode()
        self.assertEqual(frame, "\x1b[2;1H\x1b[0mTWO\x1b[0m\x1b[K")
        self.assertEqual(share_console.repaint("one\ntwo\nthree", 5, before), b"")
        # A screen that got shorter clears what is left below it.
        shorter = share_console.repaint("one", 5, before).decode()
        self.assertEqual(shorter, "\x1b[2;1H\x1b[J")
        longer = share_console.repaint("one\ntwo\nthree\nfour", 5, before).decode()
        self.assertEqual(longer, "\x1b[4;1H\x1b[0mfour\x1b[0m\x1b[K")


if __name__ == "__main__":
    unittest.main()
