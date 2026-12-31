"""Agents here ask a bot that lives elsewhere; it collects the request over HTTP and answers by id."""
import hashlib
import hmac
import json
import smtplib
import sqlite3
import threading
import time
import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient

from tests.test_federation import federation_app, memory_stores
from tests.test_tmux_web import FakeTmux
from tmuxweb import bot_mailbox


class BotMailboxTests(unittest.TestCase):
    def setUp(self):
        self.tmux = FakeTmux()
        self.tmux.panes[0]["command"] = "claude"
        self.owner = TestClient(federation_app(self.tmux, *memory_stores()))
        # One event loop for the whole test, as in the running server: a notice is sent by a task that
        # outlives the request that queued it. Without this each request gets a loop that ends with it.
        self.owner.__enter__()
        self.addCleanup(self.owner.__exit__, None, None, None)
        self.owner.post("/login", data={"password": "unit-test-admin-password"})
        self.bot = TestClient(self.owner.app)
        self.addCleanup(self.owner.close)
        self.addCleanup(self.bot.close)

    def register(self, name="dot", **extra):
        made = self.owner.post("/api/ext-bots", json={"name": name, **extra})
        self.assertEqual(made.status_code, 201, made.text)
        return made.json()

    def test_registration_is_the_owners_and_the_token_is_shown_once(self):
        self.assertEqual(self.bot.post("/api/ext-bots", json={"name": "dot"}).status_code, 401)
        made = self.register()
        self.assertRegex(made["token"], r"^twbot_[a-f0-9]{48}$")
        self.assertEqual(made["base"], "http://testserver/bot/dot/api")
        self.assertEqual(self.owner.post("/api/ext-bots", json={"name": "dot"}).status_code, 409)
        for bad in ("Dot", "a", "has space", "9lives"):
            self.assertEqual(self.owner.post("/api/ext-bots", json={"name": bad}).status_code, 422, bad)
        self.assertEqual(self.owner.post("/api/ext-bots", json={"name": "hook", "webhook_url": "http://x.example/a"}).status_code, 422)
        listed = self.owner.get("/api/ext-bots").json()["bots"]
        self.assertEqual([(b["name"], b["waiting"]) for b in listed], [("dot", 0)])
        self.assertNotIn(made["token"], json.dumps(listed))
        self.assertNotIn("token_hash", json.dumps(listed))
        # It is a peer with a number, like any agent.
        peer = next(p for p in self.owner.get("/api/relay/peers").json()["peers"] if p["id"] == "ext:dot")
        self.assertEqual((peer["provider"], peer["handle"]), ("bot", "#%d" % listed[0]["number"]))
        # The description needs no token and holds none.
        spec = self.bot.get("/bot/dot/api/openapi.json").json()
        self.assertEqual({op["operationId"] for path in spec["paths"].values() for op in path.values()},
                         {"listRequests", "readRequest", "claimRequest", "replyToRequest", "readInbox",
                          "list_agents", "send_agent", "ask_agent", "receive", "claim_request", "reply",
                          "task_create", "task_status", "send_file", "get_file", "download_artifact",
                          })  # rooms deferred for external bots (phase 1)
        self.assertEqual(self.owner.delete("/api/ext-bots/dot").json(), {"removed": True})
        self.assertEqual(self.bot.get("/bot/dot/api/inbox", headers={"Authorization": "Bearer " + made["token"]}).status_code, 401)

    def test_an_ask_waits_for_the_bot_and_returns_its_reply(self):
        made = self.register()
        auth = {"Authorization": "Bearer " + made["token"]}
        self.assertEqual(self.bot.get("/bot/dot/api/inbox").status_code, 401)
        self.assertEqual(self.bot.get("/bot/dot/api/inbox", headers={"Authorization": "Bearer twbot_" + "0" * 48}).status_code, 401)
        self.assertEqual(self.bot.get("/bot/dot/api/inbox", headers=auth).json(), {"requests": []})
        number = self.owner.get("/api/ext-bots").json()["bots"][0]["number"]
        result = {}

        def ask():
            result["answer"] = self.owner.post("/api/relay/ask", json={
                "target": "#%d" % number, "question": "明天下雨吗", "timeout": 20, "caller": "%4"})
        thread = threading.Thread(target=ask)
        thread.start()
        # The bot holds the line until the request arrives.
        waiting = self.bot.get("/bot/dot/api/inbox?wait=10", headers=auth).json()["requests"]
        self.assertEqual(len(waiting), 1)
        self.assertEqual((waiting[0]["text"], waiting[0]["needs_reply"]), ("明天下雨吗", True))
        self.assertRegex(waiting[0]["from"], r"^#\d+$")
        ident = waiting[0]["id"]
        # Unanswered, it is still there on the next read.
        self.assertEqual([r["id"] for r in self.bot.get("/bot/dot/api/inbox", headers=auth).json()["requests"]], [ident])
        self.assertEqual(self.bot.post(f"/bot/dot/api/inbox/{ident}/reply", json={"text": "会"}).status_code, 401)
        self.assertEqual(self.bot.post("/bot/dot/api/inbox/nope/reply", headers=auth, json={"text": "会"}).status_code, 404)
        done = self.bot.post(f"/bot/dot/api/inbox/{ident}/reply", headers=auth, json={"text": "会，带伞"})
        # Stored, and returned to the ask that was still holding the line.
        self.assertEqual(done.json(), {"status": "recorded", "handoff": "returned", "duplicate": False})
        thread.join(15)
        self.assertEqual(result["answer"].status_code, 200, result["answer"].text)
        self.assertEqual(result["answer"].json()["reply"], "会，带伞")
        # Answered once: a second answer is refused and the inbox is empty. Nothing was typed into a pane.
        self.assertEqual(self.bot.post(f"/bot/dot/api/inbox/{ident}/reply", headers=auth, json={"text": "x"}).status_code, 409)
        # A retry of the same reply is accepted and delivers nothing twice.
        again = self.bot.post(f"/bot/dot/api/requests/{ident}/reply", headers=auth, json={"text": "会，带伞"})
        self.assertEqual(again.json(), {"status": "recorded", "handoff": "returned", "duplicate": True})
        self.assertEqual(self.bot.get("/bot/dot/api/inbox", headers=auth).json(), {"requests": []})
        self.assertEqual(self.tmux.sent, [])

    def test_a_late_or_asynchronous_reply_is_handed_to_the_asker(self):
        made = self.register()
        auth = {"Authorization": "Bearer " + made["token"]}
        # A notice needs no reply and is listed once.
        self.owner.post("/api/relay/message", json={"target": "ext:dot", "text": "仅通知"}).raise_for_status()
        first = self.bot.get("/bot/dot/api/inbox", headers=auth).json()["requests"]
        self.assertEqual([(r["text"], r["needs_reply"]) for r in first], [("仅通知", False)])
        self.assertEqual(self.bot.get("/bot/dot/api/inbox", headers=auth).json(), {"requests": []})
        # An ask that runs out of time says the request is still waiting...
        late = self.owner.post("/api/relay/ask", json={"target": "ext:dot", "question": "慢问题", "timeout": 5, "caller": "%4"})
        self.assertEqual(late.status_code, 504)
        self.assertIn("仍在它的信箱里", late.json()["detail"])
        ident = self.bot.get("/bot/dot/api/inbox", headers=auth).json()["requests"][0]["id"]
        # ...and the answer, when it comes, is typed to the agent that asked.
        late = self.bot.post(f"/bot/dot/api/inbox/{ident}/reply", headers=auth, json={"text": "迟到的答复"})
        # Nobody was waiting any more: the reply went to the asker's session as a message.
        self.assertEqual(late.json(), {"status": "recorded", "handoff": "sent", "duplicate": False})
        self.assertEqual(len(self.tmux.sent), 1)
        pane, text, submitted = self.tmux.sent[0]
        self.assertEqual((pane, submitted), ("%4", True))
        self.assertIn("外部机器人 dot", text)
        self.assertIn("迟到的答复", text)
        # A paste without sending makes no sense for a bot.
        refused = self.owner.post("/api/relay/message", json={"target": "ext:dot", "text": "x", "submit": False})
        self.assertEqual(refused.status_code, 422)
        self.assertEqual(self.owner.post("/api/relay/message", json={"target": "ext:gone", "text": "x"}).status_code, 404)

    def test_a_webhook_is_signed_and_may_answer_in_its_response(self):
        made = self.register("hook", webhook_url="https://bot.example/in")
        self.assertEqual(len(made["webhook_secret"]), 48)
        seen = {}

        def post(url, secret, payload, **_):
            body = json.dumps(payload, ensure_ascii=False).encode()
            seen.update(url=url, payload=payload, signature=bot_mailbox.sign(secret, body), body=body, secret=secret)
            return "webhook 直接答复"
        with patch.object(bot_mailbox, "post_webhook", side_effect=post):
            answer = self.owner.post("/api/relay/ask", json={"target": "ext:hook", "question": "在吗", "timeout": 10})
        self.assertEqual(answer.json()["reply"], "webhook 直接答复")
        self.assertEqual(seen["url"], "https://bot.example/in")
        self.assertEqual((seen["payload"]["text"], seen["payload"]["bot"], seen["payload"]["needs_reply"]), ("在吗", "hook", True))
        self.assertEqual(seen["signature"], "sha256=" + hmac.new(made["webhook_secret"].encode(), seen["body"], hashlib.sha256).hexdigest())

    def test_pause_email_keeps_webhook_and_credentials(self):
        self.mail()
        made = self.register(webhook_url="https://bot.example/in", notify_email="owner@gmail.com")
        path = "/api/ext-bots/dot"
        pause = {"notify_email":"", "pause":True}
        self.assertEqual(self.bot.patch(path, json=pause).status_code,401)
        for _ in range(2):
            self.owner.patch(path, json=pause).raise_for_status()
        bot = self.owner.get("/api/ext-bots").json()["bots"][0]
        self.assertEqual((bot["notify_email"],bot["paused_email"]), ("","owner@gmail.com"))
        with patch.object(bot_mailbox, "post_webhook", return_value="ok") as hook, \
                patch.object(bot_mailbox, "send_mail") as mail:
            answer = self.owner.post("/api/relay/ask", json={"target":"ext:dot","question":"test","timeout":10})
            self.assertEqual(answer.json()["reply"], "ok")
            self.assertEqual(hook.call_args.args[1], made["webhook_secret"])
            self.assertEqual(self.owner.post(path+"/notify-test").status_code,409)
            self.assertEqual(self.owner.post(path+"/renotify").status_code,409)
            mail.assert_not_called()
        auth = {"Authorization":"Bearer "+made["token"]}
        self.bot.get("/bot/dot/api/requests", headers=auth).raise_for_status()
        self.owner.patch(path, json={"notify_email":"owner@gmail.com"}).raise_for_status()
        bot = self.owner.get("/api/ext-bots").json()["bots"][0]
        self.assertEqual((bot["notify_email"],bot["paused_email"]), ("owner@gmail.com",""))

    def test_pause_drops_old_retries_but_keeps_inbox(self):
        db = sqlite3.connect(":memory:", check_same_thread=False)
        self.addCleanup(db.close)
        db.row_factory = sqlite3.Row
        box = bot_mailbox.Mailbox(db, threading.Lock())
        box.create("dot", notify_email="owner@gmail.com")
        old = box.add("dot","a")
        row = box.due()[0]
        box.set_notify("dot","owner@gmail.com")
        self.assertTrue(box.still_due(row))
        box.set_notify("dot","",pause=True)
        self.assertFalse(box.still_due(row))
        box.noticed(old,"late SMTP failure")
        second = box.add("dot","b")
        box.set_notify("dot","new@example.com")
        new = box.add("dot","c")
        with patch.object(bot_mailbox.time, "time", return_value=time.time()+86400):
            self.assertEqual([r["id"] for r in box.due()],[new])
        self.assertEqual([r["id"] for r in box.pending("dot")[0]], [old,second,new])

    def test_webhooks_only_go_to_public_https_addresses(self):
        for bad in ("http://bot.example/in", "https://user:pw@bot.example/in", "ftp://bot.example", "https:///x"):
            with self.assertRaises(ValueError, msg=bad):
                bot_mailbox.checked_webhook(bad)
        self.assertEqual(bot_mailbox.checked_webhook(""), "")
        with patch.object(bot_mailbox.socket, "getaddrinfo", return_value=[(0, 0, 0, "", ("10.0.0.5", 443))]):
            with self.assertRaises(ValueError):
                bot_mailbox.post_webhook("https://inside.example/in", "s", {"id": "1"})

    # ---- waking a bot that is not always running

    def mail(self, **extra):
        body = {"host": "smtp.163.com", "port": 465, "user": "server@163.com", "password": "auth-code-1", **extra}
        return self.owner.put("/api/ext-bots/mail", json=body)

    def wait_for(self, check, seconds=5):
        deadline = time.time() + seconds
        while time.time() < deadline:
            if check():
                return True
            time.sleep(0.05)
        return False

    def test_the_sending_account_is_the_owners_and_its_password_is_never_returned(self):
        self.assertEqual(self.bot.put("/api/ext-bots/mail", json={"host": "smtp.163.com", "user": "a@163.com"}).status_code, 401)
        self.assertEqual(self.owner.get("/api/ext-bots").json()["mail"]["ready"], False)
        for bad in ({"host": "smtp 163"}, {"port": 25}, {"user": "not-an-address"}):
            self.assertEqual(self.mail(**bad).status_code, 422, bad)
        saved = self.mail()
        self.assertEqual(saved.json(), {"host": "smtp.163.com", "port": 465, "user": "server@163.com",
                                        "password_set": True, "ready": True})
        # Saving again without a password keeps the one already there.
        self.assertEqual(self.mail(password="", port=587).json()["ready"], True)
        listed = self.owner.get("/api/ext-bots")
        self.assertNotIn("auth-code-1", listed.text)
        self.assertEqual(listed.json()["mail"]["port"], 587)

    def test_a_request_sends_one_mail_that_names_it_and_the_bot_claims_it_by_id(self):
        self.mail()
        made = self.register(notify_email="owner@gmail.com")
        auth = {"Authorization": "Bearer " + made["token"]}
        sent = []
        with patch.object(bot_mailbox, "send_mail", side_effect=lambda *a, **k: sent.append((a, k))):
            self.owner.post("/api/relay/message", json={
                "target": "ext:dot", "text": "机密任务正文", "caller": "%4", "return_result": True}).raise_for_status()
            self.assertTrue(self.wait_for(lambda: sent))
            self.assertTrue(self.wait_for(lambda: self.owner.get("/api/ext-bots").json()["bots"][0]["notified"]))
        (config, to, subject, body), extra = sent[0]
        ident = extra["request"]
        self.assertEqual((config["host"], config["user"], config["password"], to),
                         ("smtp.163.com", "server@163.com", "auth-code-1", "owner@gmail.com"))
        self.assertEqual(subject, "[TmuxWeb-Bot] dot request " + ident)
        self.assertRegex(body, r"^bot: dot\nrequest: %s\ncreated: \d{4}-\d\d-\d\dT[\d:]{8}Z\nnotification_id: [a-f0-9]{16}\nserver: [A-Za-z0-9._-]+\n\n" % ident)
        self.assertIn("server: " + self.owner.get("/api/ext-bots").json()["server"] + "\n", body)
        self.assertEqual(extra["notification_id"], body.split("notification_id: ")[1][:16])
        # The mail is a signal: nothing of the task, no credential, no address to follow.
        self.assertNotIn("机密", subject + body)
        self.assertNotIn(made["token"], body)
        self.assertNotIn("http", body)
        self.assertEqual(len(sent), 1)
        # The same notice can be sent once more, unchanged, to check a bot does not work twice.
        self.assertEqual(self.bot.post("/api/ext-bots/dot/renotify").status_code, 401)
        self.assertEqual(self.owner.post("/api/ext-bots/dot/renotify?id=nope").status_code, 404)
        with patch.object(bot_mailbox, "send_mail", side_effect=lambda *a, **k: sent.append((a, k))):
            again = self.owner.post("/api/ext-bots/dot/renotify").json()
        self.assertEqual((again["id"], again["notification_id"], len(sent)), (ident, extra["notification_id"], 2))
        self.assertEqual((sent[1][0][2], sent[1][0][3], sent[1][1]), (subject, body, extra))
        # The owner sees when the mail server took it; no task text is shown there.
        self.assertEqual(self.bot.get("/api/ext-bots/dot/requests").status_code, 401)
        line = self.owner.get("/api/ext-bots/dot/requests")
        self.assertNotIn("机密", line.text)
        line = line.json()["requests"][0]
        self.assertEqual((line["id"], line["status"], line["mail_error"], line["claimed"]), (ident, "pending", "", ""))
        self.assertRegex(line["mail_accepted"], r"^\d{4}-\d\d-\d\dT[\d:]{8}Z$")
        # Woken, the bot reads exactly that request. Reading is not claiming.
        self.assertEqual(self.bot.get(f"/bot/dot/api/requests/{ident}").status_code, 401)
        self.assertEqual(self.bot.get("/bot/dot/api/requests/nope", headers=auth).status_code, 404)
        for _ in range(2):
            got = self.bot.get(f"/bot/dot/api/requests/{ident}", headers=auth).json()
            self.assertEqual((got["id"], got["text"], got["needs_reply"], got["status"]), (ident, "机密任务正文", True, "pending"))
        # Another bot's token opens nothing of it.
        other = {"Authorization": "Bearer " + self.register("grok")["token"]}
        self.assertEqual(self.bot.get(f"/bot/dot/api/requests/{ident}", headers=other).status_code, 401)
        self.assertEqual(self.bot.get(f"/bot/grok/api/requests/{ident}", headers=other).status_code, 404)
        self.assertEqual(self.bot.post(f"/bot/grok/api/requests/{ident}/claim", headers=other).status_code, 404)
        # Two wake-ups for one request: one claim wins, the other is told to stop.
        won = self.bot.post(f"/bot/dot/api/requests/{ident}/claim", headers=auth)
        self.assertEqual((won.status_code, won.json()["status"], won.json()["text"]), (200, "claimed", "机密任务正文"))
        self.assertAlmostEqual(won.json()["claim_expires"], time.time() + 1800, delta=30)
        lost = self.bot.post(f"/bot/dot/api/requests/{ident}/claim", headers=auth)
        self.assertEqual((lost.status_code, lost.json()["status"]), (409, "claimed"))
        self.assertEqual(self.bot.post("/bot/dot/api/requests/nope/claim", headers=auth).status_code, 404)
        self.assertRegex(won.json()["claim_token"], r"^[a-f0-9]{32}$")
        self.assertNotIn("claim_token", self.bot.get(f"/bot/dot/api/requests/{ident}", headers=auth).json())
        # Claimed, it takes its reply only from the claimant.
        for wrong in ({}, {"claim_token": "0" * 32}):
            refused = self.bot.post(f"/bot/dot/api/requests/{ident}/reply", headers=auth, json={"text": "做完了", **wrong})
            self.assertEqual((refused.status_code, refused.json()["reason"]), (409, "stale_claim"))
        self.assertEqual(self.tmux.sent, [])
        self.bot.post(f"/bot/dot/api/requests/{ident}/reply", headers=auth,
                      json={"text": "做完了", "claim_token": won.json()["claim_token"]}).raise_for_status()
        self.assertEqual(self.bot.get(f"/bot/dot/api/requests/{ident}", headers=auth).json()["status"], "replied")
        done = self.bot.post(f"/bot/dot/api/requests/{ident}/claim", headers=auth)
        self.assertEqual((done.status_code, done.json()["status"]), (409, "replied"))
        self.assertEqual(len(self.tmux.sent), 1)
        self.assertIn("做完了", self.tmux.sent[0][1])
        line = self.owner.get("/api/ext-bots/dot/requests").json()["requests"][0]
        self.assertTrue(line["status"] == "replied" and line["claimed"] and line["replied"])
        self.assertEqual(line["reply_handoff"], "sent")

    def test_a_claim_is_a_lease_and_the_owner_can_release_it(self):
        made = self.register()
        auth = {"Authorization": "Bearer " + made["token"]}
        self.owner.post("/api/relay/message", json={
            "target": "ext:dot", "text": "要答复的", "caller": "%4", "return_result": True}).raise_for_status()
        self.owner.post("/api/relay/message", json={"target": "ext:dot", "text": "仅通知"}).raise_for_status()
        ask, fyi = [r["id"] for r in self.bot.get("/bot/dot/api/requests", headers=auth).json()["requests"]]
        for bad in (59, 86401, "x"):
            self.assertEqual(self.bot.post(f"/bot/dot/api/requests/{ask}/claim", headers=auth, json={"lease": bad}).status_code, 422)
        held = self.bot.post(f"/bot/dot/api/requests/{ask}/claim", headers=auth, json={"lease": 120}).json()
        self.assertAlmostEqual(held["claim_expires"], time.time() + 120, delta=30)
        note = self.bot.post(f"/bot/dot/api/requests/{fyi}/claim", headers=auth).json()
        self.assertEqual((note["status"], note["claim_expires"]), ("claimed", None))
        self.assertEqual(self.bot.get("/bot/dot/api/requests", headers=auth).json()["requests"], [])
        # The claimant died: when the lease is over the request is pending again and can be claimed anew.
        with patch.object(bot_mailbox.time, "time", return_value=time.time() + 121):
            listed = self.bot.get("/bot/dot/api/requests", headers=auth).json()["requests"]
            self.assertEqual([(r["id"], r["status"], r["claim_expires"]) for r in listed], [(ask, "pending", None)])
            expired = self.bot.post(f"/bot/dot/api/requests/{ask}/reply", headers=auth,
                                    json={"text":"expired", "claim_token":held["claim_token"]})
            self.assertEqual((expired.status_code,expired.json()["reason"]), (409,"stale_claim"))
            # The one overtaken cannot write over the one now working.
            second = self.bot.post(f"/bot/dot/api/requests/{ask}/claim", headers=auth).json()
            self.assertNotEqual(second["claim_token"], held["claim_token"])
            late = self.bot.post(f"/bot/dot/api/requests/{ask}/reply", headers=auth,
                                 json={"text": "旧领取者", "claim_token": held["claim_token"]})
            self.assertEqual((late.status_code, late.json()["reason"]), (409, "stale_claim"))
            # A claimed notice is finished, however long ago.
            self.assertEqual(self.bot.get(f"/bot/dot/api/requests/{fyi}", headers=auth).json()["status"], "claimed")
        # The owner need not wait for the lease.
        self.assertEqual(self.bot.post(f"/api/ext-bots/dot/requests/{ask}/release").status_code, 401)
        self.assertEqual(self.owner.post("/api/ext-bots/dot/requests/nope/release").status_code, 404)
        self.assertEqual(self.owner.post(f"/api/ext-bots/dot/requests/{ask}/release").json(), {"released": True})
        self.assertEqual(self.owner.post(f"/api/ext-bots/dot/requests/{ask}/release").json(), {"released": False})
        self.assertEqual(self.bot.get(f"/bot/dot/api/requests/{ask}", headers=auth).json()["status"], "pending")
        # Released, it is nobody's: the old token is void, and a reply without a claim is accepted.
        self.assertEqual(self.bot.post(f"/bot/dot/api/requests/{ask}/reply", headers=auth,
                                       json={"text": "旧", "claim_token": second["claim_token"]}).status_code, 409)
        self.bot.post(f"/bot/dot/api/requests/{ask}/reply", headers=auth, json={"text": "好"}).raise_for_status()
        self.assertEqual(self.owner.post(f"/api/ext-bots/dot/requests/{ask}/release").json(), {"released": False})
        self.assertEqual(self.bot.get(f"/bot/dot/api/requests/{ask}", headers=auth).json()["status"], "replied")

    def test_pending_requests_are_listed_in_pages_without_being_consumed(self):
        made = self.register()
        auth = {"Authorization": "Bearer " + made["token"]}
        for number in range(5):
            self.owner.post("/api/relay/message", json={"target": "ext:dot", "text": "通知 %d" % number}).raise_for_status()
        self.assertEqual(self.bot.get("/bot/dot/api/requests").status_code, 401)
        self.assertEqual(self.bot.get("/bot/dot/api/requests?after=x", headers=auth).status_code, 422)
        first = self.bot.get("/bot/dot/api/requests?limit=2", headers=auth).json()
        self.assertEqual([r["text"] for r in first["requests"]], ["通知 0", "通知 1"])
        self.assertEqual({(r["needs_reply"], r["status"]) for r in first["requests"]}, {(False, "pending")})
        second = self.bot.get("/bot/dot/api/requests?limit=2&after=" + first["next"], headers=auth).json()
        last = self.bot.get("/bot/dot/api/requests?limit=2&after=" + second["next"], headers=auth).json()
        self.assertEqual([r["text"] for r in second["requests"] + last["requests"]], ["通知 2", "通知 3", "通知 4"])
        self.assertIsNone(last["next"])
        # Listing took nothing: the notices are all still there, until each is claimed.
        self.assertEqual(len(self.bot.get("/bot/dot/api/requests", headers=auth).json()["requests"]), 5)
        taken = first["requests"][0]["id"]
        self.bot.post(f"/bot/dot/api/requests/{taken}/claim", headers=auth).raise_for_status()
        left = self.bot.get("/bot/dot/api/requests", headers=auth).json()
        self.assertEqual((len(left["requests"]), left["next"]), (4, None))
        self.assertNotIn(taken, [r["id"] for r in left["requests"]])
        # The first interface does not hand out again what was claimed.
        self.assertNotIn(taken, [r["id"] for r in self.bot.get("/bot/dot/api/inbox", headers=auth).json()["requests"]])

    def test_a_notice_that_cannot_be_sent_is_shown_to_the_owner(self):
        made = self.register()
        self.assertEqual(self.owner.post("/api/ext-bots/dot/notify-test").status_code, 409)
        self.assertEqual(self.bot.patch("/api/ext-bots/dot", json={"notify_email": "a@b.co"}).status_code, 401)
        self.assertEqual(self.owner.patch("/api/ext-bots/dot", json={"notify_email": "nope"}).status_code, 422)
        self.assertEqual(self.owner.patch("/api/ext-bots/gone", json={"notify_email": "a@b.co"}).status_code, 404)
        self.assertEqual(self.owner.patch("/api/ext-bots/dot", json={"notify_email": "owner@gmail.com"}).json(),
                         {"name": "dot", "notify_email": "owner@gmail.com"})
        # No sending account yet: the test says so and sends nothing.
        with patch.object(bot_mailbox, "send_mail") as send:
            missing = self.owner.post("/api/ext-bots/dot/notify-test")
        self.assertEqual(missing.status_code, 502)
        self.assertIn("还没有设置发信邮箱", missing.json()["detail"])
        send.assert_not_called()
        self.mail()
        refused = smtplib.SMTPAuthenticationError(535, b"authentication failed")
        with patch.object(bot_mailbox, "send_mail", side_effect=refused):
            self.assertEqual(self.owner.post("/api/ext-bots/dot/notify-test").status_code, 502)
            self.owner.post("/api/relay/message", json={"target": "ext:dot", "text": "x"}).raise_for_status()
            self.assertTrue(self.wait_for(lambda: self.owner.get("/api/ext-bots").json()["bots"][0]["notify_error"]))
        self.assertIn("发信失败", self.owner.get("/api/ext-bots").json()["bots"][0]["notify_error"])
        line = self.owner.get("/api/ext-bots/dot/requests").json()["requests"][0]
        self.assertEqual((line["mail_accepted"], line["mail_attempts_failed"]), ("", 1))
        self.assertTrue(line["mail_retry_at"])
        with patch.object(bot_mailbox, "send_mail") as send:
            ok = self.owner.post("/api/ext-bots/dot/notify-test").json()
        self.assertEqual((ok["sent"], ok["to"]), (True, "owner@gmail.com"))
        self.assertRegex(send.call_args.args[2], r"^\[TmuxWeb-Bot\] dot test test-[a-f0-9]{8}$")
        # The request is still collected the ordinary way.
        auth = {"Authorization": "Bearer " + made["token"]}
        self.assertEqual(len(self.bot.get("/bot/dot/api/requests", headers=auth).json()["requests"]), 1)

    def test_a_refused_notice_is_retried_with_the_same_id_then_given_up(self):
        connection = sqlite3.connect(":memory:", check_same_thread=False)
        connection.row_factory = sqlite3.Row
        box = bot_mailbox.Mailbox(connection, threading.Lock())
        box.create("dot", notify_email="owner@gmail.com")
        box.create("quiet")
        ask = box.add("dot", "任务", needs_reply=True)
        box.add("quiet", "任务", needs_reply=True)
        # The notice is queued with the request; a bot without an address has none.
        due = box.due()
        self.assertEqual([(row["id"], row["notify_email"]) for row in due], [(ask, "owner@gmail.com")])
        notification = due[0]["notification_id"]
        self.assertRegex(notification, r"^[a-f0-9]{16}$")
        start = time.time()
        for attempt, wait in enumerate(bot_mailbox.RETRY, 1):
            box.noticed(ask, "发信失败：x")
            self.assertEqual(box.due(), [], "not before its wait is over")
            with patch.object(bot_mailbox.time, "time", return_value=start + sum(bot_mailbox.RETRY[:attempt]) + attempt):
                again = box.due()
                self.assertEqual([(row["id"], row["notification_id"]) for row in again], [(ask, notification)])
        # One more refusal and it is given up: nothing is due, the error stays for the owner.
        with patch.object(bot_mailbox.time, "time", return_value=start + 5000):
            box.noticed(ask, "发信失败：最后一次")
        with patch.object(bot_mailbox.time, "time", return_value=start + 90000):
            self.assertEqual(box.due(), [])
        line = box.timeline("dot")[0]
        self.assertEqual((line["mail_attempts_failed"], line["mail_error"], line["mail_accepted"], line["mail_retry_at"]),
                         (4, "发信失败：最后一次", "", ""))
        # Accepted: nothing more is due, however long the bot takes. There is no repeat for an unanswered request.
        other = box.add("dot", "任务二", needs_reply=True)
        box.noticed(other)
        with patch.object(bot_mailbox.time, "time", return_value=time.time() + 86400):
            self.assertEqual(box.due(), [])
        subject, body = bot_mailbox.notice("dot", ask, created=0, notification_id=notification)
        self.assertEqual(subject, "[TmuxWeb-Bot] dot request " + ask)
        self.assertIn("notification_id: " + notification, body)
        self.assertIn("\nserver: -\n", body)
        self.assertIn("\nserver: node-a.example\n",
                      bot_mailbox.notice("dot", ask, created=0, notification_id=notification, server="node-a.example")[1])
        self.assertIn("\nserver: a-b-c\n",
                      bot_mailbox.notice("dot", ask, created=0, notification_id=notification, server="a b\nc")[1])


if __name__ == "__main__":
    unittest.main()
