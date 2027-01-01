"""Exercise the CLI through the real owner routes with an in-process Slack fixture."""
import contextlib
import hashlib
import hmac
import io
import json
import time
import unittest
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

import httpx
from fastapi.testclient import TestClient

from tests.test_federation import federation_app, memory_stores
from tests.test_tmux_web import FakeTmux
from tmuxweb import bot_slack, slack_bridge as cli, slack_setup


BASE = "https://tmuxweb.test"
PATH = "/api/ext-bots/dot/slack"
LINK = "https://example.slack.com/archives/C1234567/p1730000000123456"
APP = "A1234567"
SIGN = "synthetic-signing-secret"
TOKEN = "xoxb-synthetic-test"
CONFIG = "test-config-token"
CODE = "temporary-install-code"
CLIENT = "hidden-client-secret"


class SlackSetupTests(unittest.TestCase):
    def setUp(self):
        self.tmux = FakeTmux()
        app = federation_app(self.tmux, *memory_stores())
        self.owner = TestClient(app, base_url=BASE)
        self.guest = TestClient(app, base_url=BASE)
        self.addCleanup(self.owner.close)
        self.addCleanup(self.guest.close)
        self.owner.post("/login",data={"password":"unit-test-admin-password"}).raise_for_status()
        self.owner.post("/api/ext-bots",json={"name":"dot"}).raise_for_status()
        self.api = httpx.Client(base_url="https://slack.com/api/",transport=httpx.MockTransport(self.fixture))
        self.addCleanup(self.api.close)
        self.calls = []
        self.output = []
        self.ts = "1730000000.123456"
        self.granted = "chat:write,groups:history"
        self.conf = patch.object(bot_slack,"call",return_value=dict(team_id="T1234567",user_id="UBRIDGE"))
        self.auth = self.conf.start()
        self.addCleanup(self.conf.stop)

    def challenge(self, secret=SIGN):
        ts = str(int(time.time()))
        raw = json.dumps(dict(type="url_verification",challenge="check")).encode()
        sig = hmac.new(secret.encode(),b"v0:"+ts.encode()+b":"+raw,hashlib.sha256).hexdigest()
        return self.guest.post(PATH+"/events",content=raw,headers={
            "x-slack-request-timestamp":ts,"x-slack-signature":"v0="+sig})

    def fixture(self, request):
        self.assertEqual(request.url.host,"slack.com")
        action = request.url.path.split("/")[-1]
        self.calls.append(action)
        fields = parse_qs(request.content.decode())
        if action.startswith("apps.manifest."):
            self.assertEqual(request.headers["authorization"],"Bearer "+CONFIG)
            data = json.loads(fields["manifest"][0])
            self.assertEqual(data["oauth_config"],{"redirect_urls":[BASE+PATH+"/oauth"],
                             "scopes":{"bot":["chat:write","groups:history"]}})
            if action == "apps.manifest.create":
                self.assertNotIn("settings",data)
                return httpx.Response(200,json=dict(ok=True,app_id=APP,credentials=dict(
                    client_id="133.456",client_secret=CLIENT,signing_secret=SIGN)))
            self.assertEqual(fields["app_id"],[APP])
            self.assertEqual(data["settings"]["event_subscriptions"],{
                "request_url":BASE+PATH+"/events","bot_events":["message.groups"]})
            self.assertEqual(self.challenge("incorrect").status_code,403)
            self.assertEqual(self.challenge().json(),{"challenge":"check"})
            return httpx.Response(200,json=dict(ok=True,app_id=APP))
        if action == "oauth.v2.access":
            self.assertTrue(request.headers["authorization"].startswith("Basic "))
            self.assertEqual(fields,{"code":[CODE],"redirect_uri":[BASE+PATH+"/oauth"]})
            return httpx.Response(200,json=dict(ok=True,scope=self.granted,team={"id":"T1234567"},
                app_id=APP,token_type="bot",access_token=TOKEN,bot_user_id="UBRIDGE"))
        self.assertEqual(action,"conversations.history")
        self.assertEqual(request.headers["authorization"],"Bearer "+TOKEN)
        self.assertEqual(dict(request.url.params),dict(channel="C1234567",oldest="1730000000.123456",
            latest="1730000000.123456",inclusive="true",limit="1"))
        return httpx.Response(200,json=dict(ok=True,messages=[dict(user="UDOT123",ts=self.ts,text="private")]))

    def authorize(self, delay):
        self.assertEqual(self.guest.get(PATH+"/install",follow_redirects=False).status_code,303)
        begin = self.owner.get(PATH+"/install",follow_redirects=False)
        url = urlsplit(begin.headers["location"])
        self.assertEqual(url.hostname,"slack.com")
        fields = parse_qs(url.query)
        self.assertEqual(fields["redirect_uri"],[BASE+PATH+"/oauth"])
        params = {"state":fields["state"][0],"code":CODE}
        self.assertEqual(self.guest.get(PATH+"/oauth",params=params).status_code,403)
        self.assertEqual(self.owner.get(PATH+"/oauth",params=dict(params,state="wrong")).status_code,403)
        res = self.owner.get(PATH+"/oauth",params=params)
        self.assertEqual(res.status_code,200,res.text)
        self.assertNotIn(CODE,res.text)
        self.assertEqual(self.owner.get(PATH+"/oauth",params=params).status_code,403)

    def go(self, answer="yes", **opts):
        inputs = iter([LINK,answer] if not opts.get("channel") else [answer])
        cli.setup(self.owner,self.api,"dot",BASE,"private",CONFIG,output=self.output.append,
                  sleep=self.authorize,prompt=lambda _:next(inputs),**opts)

    def test_install_with_exact_message_and_no_pane_side_effect(self):
        self.go()
        self.assertEqual(self.calls,["apps.manifest.create","apps.manifest.update",
                                     "oauth.v2.access","conversations.history"])
        view = self.owner.get(PATH).json()
        self.assertEqual(view["peer"],"UDOT123")
        self.assertGreater(view["callback_at"],0)
        self.auth.assert_awaited_once_with("auth.test",TOKEN,{})
        self.assertFalse(self.tmux.sent)
        for secret in (CLIENT,CONFIG,SIGN,TOKEN,CODE,"private message body"):
            self.assertNotIn(secret,str(self.output)+str(view))
        with self.assertRaises(cli.SetupError):
            self.go()
        self.assertEqual(len(self.calls),4)

    def test_preview_no_request_and_public_minimal_scopes(self):
        capture = io.StringIO()
        with patch("httpx.Client",side_effect=AssertionError()),contextlib.redirect_stdout(capture):
            self.assertEqual(cli.main(["dot","--origin",BASE,"--public"]),0)
        self.assertIn("message.channels",capture.getvalue())
        self.assertNotIn("groups:history",capture.getvalue())
        for bad in ("http://host","https://admin:value@host","https://host?a=b","https://host/path"):
            with self.assertRaises(ValueError):
                slack_setup.origin(bad)
        for bad in (LINK+"?thread_ts=1",LINK.replace("slack.com","slack.com.example"),"https://slack.com/"):
            with self.assertRaises(cli.SetupError):
                cli.target(bad)

    def test_expiry_owner_and_reservation(self):
        path = PATH+"/bootstrap"
        data = {"action":"reserve","kind":"private","origin":BASE}
        self.assertEqual(self.guest.post(path,json=data).status_code,403)
        ticket = self.owner.post(path,json=data).json()["ticket"]
        self.assertEqual(self.owner.post(path,json=data).status_code,409)
        poll = {"action":"poll","ticket":ticket}
        self.assertEqual(self.owner.post(path,json=dict(poll,ticket="bad")).status_code,409)
        with patch.object(slack_setup.time,"monotonic",return_value=time.monotonic()+1000):
            self.assertEqual(self.owner.post(path,json=poll).status_code,409)
        self.assertEqual(self.owner.post(path,json=data).status_code,200)

    def test_cancel_explicit_ids_no_history(self):
        with self.assertRaises(cli.SetupError):
            self.go("no",channel="C1234567",peer="UDOT123")
        self.assertNotIn("conversations.history",self.calls)
        self.assertFalse(self.owner.get(PATH).json()["enabled"])
        self.assertEqual(self.challenge().status_code,403)

    def test_stale_link_cannot_select_another_user(self):
        self.ts = "1730000000.123457"
        with self.assertRaises(cli.SetupError):
            self.go()
        self.assertFalse(self.owner.get(PATH).json()["enabled"])

    def test_unexpected_scope_aborts(self):
        self.granted += ",users:read"
        with self.assertRaises(cli.SetupError):
            self.go()
        self.assertNotIn("conversations.history",self.calls)
        self.assertFalse(self.owner.get(PATH).json()["enabled"])

    def browser(self):
        stack = contextlib.ExitStack()
        self.addCleanup(stack.close)
        stack.enter_context(self.owner)
        stack.enter_context(patch.object(slack_setup, "provider", lambda op, *args: op(self.api, *args)))
        self.start = dict(action="start", kind="private", config=CONFIG)

    def post(self, **fields):
        return self.owner.post(PATH+"/automatic", headers={"origin":BASE}, json=fields)

    def wait(self, phase):
        for _ in range(100):
            res = self.owner.get(PATH)
            for secret in (CLIENT, CONFIG, SIGN, TOKEN, CODE, "ticket", "client_secret"):
                self.assertNotIn(secret, res.text)
            job = res.json()["setup"]
            if job["phase"] == phase:
                return job
            time.sleep(.02)
        self.fail(str(job))

    def test_background_browser_setup(self):
        self.browser()
        self.assertEqual(self.post(**self.start).status_code, 202)
        self.assertEqual(self.post(**self.start).status_code, 409)
        job = self.wait("install")
        self.assertTrue(job["callback"])
        self.assertEqual(self.owner.post(PATH+"/bootstrap",json=dict(
            action="poll",ticket=job["id"])).status_code,409)
        self.authorize(0)
        self.wait("channel")
        self.assertEqual(self.post(action="lookup",id=job["id"],link=LINK).status_code,200)
        destination = self.wait("confirm")
        self.assertFalse(self.owner.get(PATH).json()["enabled"])
        confirm = dict(action="confirm",id=job["id"],peer="UDOT123",channel="C1234567")
        self.assertEqual(destination["peer"],confirm["peer"])
        self.assertEqual(self.post(**dict(confirm,peer="UOTHER1")).status_code,409)
        self.assertEqual(self.post(**confirm).status_code,200)
        self.assertEqual(self.post(**confirm).status_code,409)
        self.assertEqual(self.post(**self.start).status_code,409)
        view = self.owner.get(PATH).json()
        self.assertNotIn("setup",view)
        self.assertTrue(view["enabled"])
        self.assertEqual(view["peer"],"UDOT123")
        self.assertEqual(self.calls,["apps.manifest.create","apps.manifest.update",
                                     "oauth.v2.access","conversations.history"])
        self.assertFalse(self.tmux.sent)

    def test_web_origin_owner_cancel_and_stale_link(self):
        self.browser()
        self.assertEqual(self.guest.post(PATH+"/automatic",headers={"origin":BASE},json=self.start).status_code,403)
        self.assertEqual(self.owner.post(PATH+"/automatic",headers={"origin":"https://other.test"},
                                         json=self.start).status_code,403)
        self.assertEqual(self.post(**dict(self.start,config=TOKEN)).status_code,422)
        self.assertFalse(self.calls)
        self.post(**self.start)
        job = self.wait("install")
        self.authorize(0)
        self.wait("channel")
        self.ts = "1730000000.123457"
        self.post(action="lookup",id=job["id"],link=LINK)
        self.assertTrue(self.wait("channel")["error"])
        self.assertEqual(self.post(action="cancel",id="old").status_code,409)
        self.assertEqual(self.post(action="cancel",id=job["id"]).status_code,200)
        self.assertEqual(self.challenge().status_code,403)
        self.assertNotIn("setup",self.owner.get(PATH).json())

    def test_background_provider_error_never_reflected_or_retried(self):
        self.browser()
        with patch.object(cli,"create_app",side_effect=RuntimeError(CONFIG)) as create:
            self.post(**self.start)
            job = self.wait("failed")
            self.assertTrue(job["error"])
            self.assertEqual(self.post(**self.start).status_code,409)
            create.assert_called_once()
