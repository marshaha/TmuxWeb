"""Real relay/HTTP mailbox with a fake Slack workspace and fake panes."""
import hashlib
import hmac
import json
import threading
import time
import unittest
from unittest.mock import patch

from tests import test_bot_mailbox as fixtures
from tmuxweb import bot_slack


class DotSlackTests(unittest.TestCase):
    path = "/api/ext-bots/dot/slack"
    settings = dict(channel="C1234567",peer="UDOT1234",token="xoxb-fixture-token",
                    secret="fixture-signing-secret",revision="")
    register = fixtures.BotMailboxTests.register

    def setUp(self):
        fixtures.BotMailboxTests.setUp(self)
        self.auth = {"Authorization":"Bearer "+self.register()["token"]}
        self.sent = []
        self.error = None

        async def slack(method, token, data):
            self.assertEqual(token, self.settings["token"])
            if method == "auth.test":
                return dict(team_id="T123", user_id="UBRIDGE")
            self.assertEqual(method, "chat.postMessage")
            self.sent.append(data)
            if self.error:
                raise self.error
            return dict(channel=data["channel"],ts=f"1234.{len(self.sent)}")

        fake = patch.object(bot_slack,"call",slack)
        fake.start()
        self.addCleanup(fake.stop)
        res = self.owner.put(self.path,json=self.settings)
        self.assertEqual(res.status_code,200,res.text)
        self.rev = res.json()["revision"]

    def event(self, payload, age=0, secret=None):
        raw = json.dumps(payload).encode()
        ts = str(int(time.time())-age)
        sig = hmac.new((secret or self.settings["secret"]).encode(),
                       b"v0:"+ts.encode()+b":"+raw,hashlib.sha256).hexdigest()
        return self.bot.post(self.path+"/events",content=raw,headers={
            "X-Slack-Request-Timestamp":ts, "X-Slack-Signature":"v0="+sig})

    def callback(self, team="T123", **fields):
        event=dict(type="message",user="UDOT1234",channel="C1234567",thread_ts="1234.1",
                   ts="1235.1",text="dot answer",subtype="bot_message")
        event.update(fields)
        self.event(dict(type="event_callback",team_id=team,event=event)).raise_for_status()

    def wait_for(self, state, count=1):
        for _ in range(100):
            rows = self.owner.get(self.path).json()["recent"]
            if len(rows) == count and all(x["state"] == state for x in rows):
                return rows
            time.sleep(.02)
        self.fail(str(rows))

    def test_dot_roundtrip(self):
        result = {}
        def ask():
            result["value"] = self.owner.post("/api/relay/ask",json={
                "target":"ext:dot","question":"hello <!channel>","timeout":8,"caller":"%4"})
        t = threading.Thread(target=ask)
        t.start()
        self.addCleanup(t.join,10)
        row = self.wait_for("posted")[0]
        self.assertIn(row["id"],self.sent[0]["text"])
        self.assertIn("<@UDOT1234>",self.sent[0]["text"])
        self.assertNotIn("<!channel>",self.sent[0]["text"])
        for endpoint in ("inbox","requests"):
            self.assertFalse(self.bot.get("/bot/dot/api/"+endpoint,headers=self.auth).json()["requests"])
        for bad in (dict(team="T1234"),dict(channel="COTHER"),dict(user="UBRIDGE"),
                    dict(user="UOTHER"),dict(thread_ts="1234.2"),dict(subtype="message_changed")):
            self.callback(**bad)
        self.assertTrue(t.is_alive())
        self.callback()
        t.join(3)
        self.assertEqual(result["value"].json()["reply"],"dot answer")
        self.callback(text="duplicate")
        self.assertEqual(self.tmux.sent,[])
        self.assertEqual(self.wait_for("posted")[0]["handoff"],"returned")

    def test_dot_unauthorized_and_bad_signature(self):
        self.assertEqual(self.bot.get(self.path,headers=self.auth).status_code,403)
        self.assertEqual(self.bot.put(self.path,json=self.settings).status_code,403)
        for res in (self.owner.get(self.path),self.owner.get("/api/ext-bots"),
                    self.owner.put(self.path,json=dict(self.settings,peer=5))):
            for key in ("token","secret"):
                self.assertNotIn(self.settings[key],res.text)
        body = dict(type="url_verification",challenge="verify")
        self.assertEqual(self.event(body).json(),{"challenge":"verify"})
        self.assertEqual(self.event(body,age=320).status_code,403)
        self.assertEqual(self.event(body,secret="wrong").status_code,403)
        self.assertEqual(self.owner.put(self.path,json=self.settings).status_code,409)

    def test_dot_order_disconnect_and_recreate(self):
        url=self.path+"/test?revision="+self.rev
        for _ in range(2):
            self.owner.post(url).raise_for_status()
        self.wait_for("posted",2)
        self.callback(thread_ts="1234.2")
        rows=self.wait_for("posted",2)
        self.assertTrue(rows[0]["answered"])
        self.assertFalse(rows[1]["answered"])
        self.owner.delete(self.path+"?revision="+self.rev).raise_for_status()
        self.assertEqual(self.owner.post(url).status_code,409)
        self.assertEqual(self.event({}).status_code,403)
        self.assertEqual(len(self.bot.get("/bot/dot/api/inbox",headers=self.auth).json()["requests"]),1)
        self.owner.put(self.path,json=self.settings).raise_for_status()
        self.callback()
        self.assertEqual(self.tmux.sent,[])
        self.owner.delete("/api/ext-bots/dot").raise_for_status()
        self.register()
        self.assertFalse(self.owner.get(self.path).json()["enabled"])

    def test_dot_notice_and_failure_fallback(self):
        send = lambda text:self.owner.post("/api/relay/message",json={"target":"ext:dot","text":text})
        send("notice").raise_for_status()
        self.wait_for("posted")
        self.callback()
        self.assertFalse(self.wait_for("posted")[0]["answered"])
        self.error=bot_slack.SlackError("not_in_channel")
        send("recover").raise_for_status()
        for _ in range(80):
            latest=self.owner.get(self.path).json()["recent"][0]
            if latest["state"]=="fallback":
                break
            time.sleep(.02)
        self.assertEqual(latest["error"],"not_in_channel")
        rows=self.bot.get("/bot/dot/api/inbox",headers=self.auth).json()["requests"]
        self.assertEqual([x["text"] for x in rows],["recover"])

    def test_uncertain_does_not_redeliver_or_leak_to_the_inbox(self):
        self.error = bot_slack.SlackError("transport_uncertain")
        self.owner.post(self.path + "/test?revision=" + self.rev).raise_for_status()
        self.wait_for("uncertain")
        self.assertFalse(self.bot.get("/bot/dot/api/inbox", headers=self.auth).json()["requests"])
        self.assertEqual(len(self.sent), 1)

    def test_scoped_and_previously_queued_are_never_rerouted(self):
        self.owner.delete(self.path + "?revision=" + self.rev).raise_for_status()
        self.owner.post("/api/relay/message", json={"target":"ext:dot", "text":"original"}).raise_for_status()
        self.owner.put(self.path, json=self.settings).raise_for_status()
        self.assertEqual(self.owner.post("/api/relay/message",json={
            "target":"ext:dot", "text":"side", "chat_id":"side:1", "in_reply_to":"test-request",
            "caller":"%4"}).status_code, 409)
        self.assertEqual(self.sent, [])
        rows = self.bot.get("/bot/dot/api/inbox", headers=self.auth).json()["requests"]
        self.assertEqual([r["text"] for r in rows], ["original"])

    def test_wizard_callback_bound_to_config_and_webhook_conflict(self):
        self.register("hook", webhook_url="https://example.test/webhook")
        path = "/api/ext-bots/hook/slack"
        self.assertTrue(self.owner.get(path).json()["webhook_conflict"])
        with patch.object(bot_slack, "call", side_effect=AssertionError("no Slack call")):
            self.assertEqual(self.owner.put(path, json=self.settings).status_code, 409)
        body = dict(type="url_verification", challenge="sample")
        self.assertEqual(self.event(body, secret="wrong").status_code, 403)
        self.assertFalse(self.owner.get(self.path).json()["callback_at"])
        self.event(body).raise_for_status()
        self.assertGreater(self.owner.get(self.path).json()["callback_at"], 0)
        invalid = dict(self.settings, revision=self.rev, channel_type="both")
        self.assertEqual(self.owner.put(self.path,json=invalid).status_code,422)
        saved = self.owner.put(self.path,json=dict(invalid, channel_type="public")).json()
        self.assertGreater(saved["authorized_at"], 0)
        self.assertEqual(saved["channel_type"],"public")
        self.assertFalse(saved["callback_at"])
        self.assertIsNone(saved["probe"])
        self.assertNotIn(self.settings["secret"], str(saved))

    def test_wizard_synthetic_probe_isolated_from_normal_answers(self):
        url = self.path+"/test?probe=1&revision="+self.rev
        ident = self.owner.post(url,json={"caller":"%4", "text":"untrusted"}).json()["id"]
        self.wait_for("posted")
        self.assertNotIn("untrusted",self.sent[0]["text"])
        self.assertIn("connection test",self.sent[0]["text"])
        self.owner.post(self.path+"/test?revision="+self.rev).raise_for_status()
        self.wait_for("posted", 2)
        self.callback(thread_ts="1234.2")
        for bad in (dict(ts="1234.1"), dict(user="UBRIDGE"), dict(channel="COTHER"),
                    dict(team="TOTHER"),dict(thread_ts="1234.7"),dict(ts=None)):
            self.callback(**bad)
        probe = self.owner.get(self.path).json()["probe"]
        self.assertEqual(probe["id"],ident)
        self.assertFalse(probe["matched_at"])
        self.callback()
        answered = self.owner.get(self.path).json()["probe"]["matched_at"]
        self.assertGreater(answered, 0)
        self.callback(text="duplicate")
        self.assertEqual(self.owner.get(self.path).json()["probe"]["matched_at"],answered)
        self.assertEqual(self.tmux.sent, [])

    def test_wizard_failure_and_retry_never_feed_inbox(self):
        url = self.path+"/test?probe=1&revision="+self.rev
        self.error = bot_slack.SlackError("not_in_channel")
        first = self.owner.post(url).json()["id"]
        self.wait_for("failed")
        self.error = None
        second = self.owner.post(url).json()["id"]
        self.assertNotEqual(first, second)
        for _ in range(80):
            row = self.owner.get(self.path).json()["probe"]
            if row["state"] == "posted":
                break
            time.sleep(.02)
        self.assertEqual(row["state"], "posted")
        self.assertEqual(row["id"], second)
        self.callback(thread_ts="1234.1")
        self.assertFalse(self.owner.get(self.path).json()["probe"]["matched_at"])
        self.owner.delete(self.path+"?revision="+self.rev).raise_for_status()
        self.assertFalse(self.bot.get("/bot/dot/api/inbox", headers=self.auth).json()["requests"])
        self.assertEqual(self.tmux.sent, [])
