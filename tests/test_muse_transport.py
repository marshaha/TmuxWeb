"""Real ASGI sockets with temporary stores, no daemon, network or pane."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
import hashlib
import json
import os
import tempfile
import time
import unittest
from unittest.mock import patch

from starlette.websockets import WebSocketDisconnect
from tests.test_plugins import make_app, PASSWORD

ADMIN = {"x-tmuxweb-muse":"chat"}


class TransportTest(unittest.TestCase):
    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        tmp = stack.enter_context(tempfile.TemporaryDirectory())
        stack.enter_context(patch.dict(os.environ,TMUX_WEB_PLUGIN_MUSE_CONFIG=json.dumps(
            {"token":"legacy","data_dir":tmp})))
        self.c = stack.enter_context(make_app(calls_db=":memory:"))
        self.c.post("/login",data={"password":PASSWORD})
        self.p = self.c.app.state.plugins.loaded["muse"]
        made = self.c.post("/api/ext-bots",json={"name":"sample"}).json()
        self.auth = {"Authorization":"Bearer "+made["token"]}
        self.req = "/bot/sample/api/requests"
        self.key = self.change("issue",bot="sample")

    def change(self,action,**fields):
        result=self.c.post("/api/muse/links/"+action,headers=ADMIN,json=dict(muse_id="mars",**fields))
        self.assertEqual(result.status_code,200,result.text[:100] if not result.is_success else "")
        self.assertEqual(result.headers.get("cache-control"),"no-store")
        return result.json()

    def connect(self, channels=None):
        return self.c.websocket_connect("/api/muse/link",headers={"x-muse-link-token":self.key["token"]})

    def hello(self,ws,channels=None):
        ws.send_json(dict(type="hello",muse_id="mars",scopes={"delegate":True},
                          capabilities=["chat","relay"],channels=channels or []))
        self.assertEqual(ws.receive_json()["type"],"hello_ok")

    def prompt(self,ws):
        for _ in range(200):
            if any(e["dispatched"] for e in self.p.pending.values()):
                break
            time.sleep(.01)
        else:
            self.fail("no WSS dispatch")
        frame=ws.receive_json()
        self.assertEqual(frame["type"],"prompt")
        return frame

    def test_keys_are_owner_only_and_isolated(self):
        url="/api/muse/links"
        self.assertNotIn(self.key["token"], self.c.get(url,headers=ADMIN).text)
        self.assertEqual(self.c.get(url).status_code,403)
        self.assertEqual(self.c.post(url+"/issue",headers={**ADMIN,"sec-fetch-site":"cross-site"},
                                     json={"muse_id":"bad"}).status_code,403)
        self.assertFalse(self.p._token_authorized("other",self.key["token"]))
        self.assertFalse(self.p._token_authorized("mars","legacy"))
        self.assertEqual(self.c.post(url+"/issue",headers=ADMIN,json={"muse_id":"two","bot":"sample"}).status_code,409)
        self.assertEqual(self.c.get("/api/muse/link/accounts/foo",headers={
            "x-muse-id":"mars","x-muse-link-token":self.key["token"]}).status_code,403)
        with self.connect() as ws:
            self.hello(ws)
            new=self.change("rotate",revision=self.key["revision"])
            with self.assertRaises(WebSocketDisconnect):
                ws.receive_json()
        self.assertFalse(self.p._token_known(self.key["token"]))
        self.assertTrue(self.p._token_authorized("mars",new["token"]))
        revoked=self.change("revoke",revision=new["revision"])
        self.assertFalse(self.p._token_authorized("mars",new["token"]))
        self.assertFalse(self.p._token_authorized("mars","legacy"))

        self.key=self.change("rotate",revision=revoked["revision"],bot="sample")
        self.assertTrue(self.p._token_authorized("mars",self.key["token"]))
        self.assertEqual(self.c.get(url, headers=ADMIN).json()["items"][0]["bot"],"sample")

    def test_missing_capability_does_not_take_mail(self):
        with self.connect() as ws:
            ws.send_json(dict(type="hello",muse_id="mars",scopes={"delegate":True},capabilities=["chat"]))
            self.assertEqual(ws.receive_json()["type"],"hello_ok")
            box=self.p.links.box
            ident=box.add("sample","ordinary mail")
            self.assertEqual(box.pending("sample")[0][0]["id"],ident)

    def test_duplicate_dispatch_same_socket_and_revocation(self):
        with self.connect() as ws:
            self.hello(ws)
            box=self.p.links.box
            ident=box.add("sample","once")
            frame=self.prompt(ws)
            self.c.portal.call(self.p._dispatch,self.p.pending[frame["id"]])
            ws.send_json({"type":"ping"})
            self.assertEqual(ws.receive_json()["type"],"pong")
            self.change("revoke",revision=self.key["revision"])
            self.assertEqual(box.pending("sample")[0][0]["id"],ident)
            self.assertFalse(self.p.pending)

    def test_ask_stream_without_claim(self):
        with self.connect() as ws, ThreadPoolExecutor(1) as pool:
            self.hello(ws)
            result=pool.submit(self.c.post,"/api/relay/ask",
                json={"target":"ext:sample","question":"test","timeout":5})
            prompt=self.prompt(ws)
            self.assertTrue(prompt["needs_reply"])
            self.assertEqual(prompt["text"],"test")
            self.assertEqual(self.c.get(self.req,headers=self.auth).json()["requests"],[])
            self.assertEqual(self.c.get("/bot/sample/api/inbox",headers=self.auth).json()["requests"],[])
            self.assertEqual(self.c.post(self.req+"/"+prompt["request_id"]+"/claim",headers=self.auth).status_code,409)
            scope=dict(id=prompt["id"],session=prompt["session"])
            ws.send_json(dict(scope,type="delta",text="hello"))
            ws.send_json(dict(scope,type="done"))
            self.assertEqual(result.result().json()["reply"],"hello")

    def test_offline_claim_wins_and_reconnect_replays_only_unclaimed(self):
        box=self.p.links.box
        old=box.add("sample","already picked")
        box.claim("sample",old)
        ident=box.add("sample","new")
        with self.connect() as ws:
            self.hello(ws)
            prompt=self.prompt(ws)
            self.assertEqual(prompt["request_id"],ident)
        with self.connect() as ws:
            self.hello(ws)
            again=self.prompt(ws)
            self.assertEqual(again["id"],prompt["id"])
            self.assertEqual(len(self.p.pending),1)
            ws.send_json(dict(type="error",session=again["session"],id=again["id"],error="failed"))
            ws.send_json({"type":"ping"})
            self.assertEqual(ws.receive_json()["type"],"pong")
            self.assertEqual([r["id"] for r in box.pending("sample")[0]],[ident])

    def test_side_chat_scoped_notice_and_unknown_channel_fallback(self):
        box=self.p.links.box
        with box.lock,box.db:
            box.db.execute("INSERT INTO ext_routes VALUES ('sample','#4','grant','%4','1','/','codex','x','[]')")
        with self.connect() as ws:
            self.hello(ws,[dict(channel_id="channel",route_tag=hashlib.sha256(b"side").hexdigest())])
            box.add("sample","unknown",caller="%4",chat_id="other",grant_id="grant",needs_reply=False)
            ident=box.add("sample","ready",caller="%4",chat_id="side",grant_id="grant",
                          request_id="build",needs_reply=False)
            prompt=self.prompt(ws)
            self.assertEqual((prompt.get("channel_id"),prompt["request_id"],prompt["text"]),("channel","build","ready"))
            self.assertEqual(len(box.pending("sample",chat_id="other")[0]),1)
            self.assertEqual(len(box.pending("sample",chat_id="side")[0]),0)
            scope=dict(type="done",session=prompt["session"],id=prompt["id"],text="ok")
            ws.send_json(scope)
            self.assertEqual(ws.receive_json()["code"],"channel_mismatch")
            ws.send_json(dict(scope,channel_id="channel"))
            ws.send_json({"type":"ping"})
            self.assertEqual(ws.receive_json()["type"],"pong")
            self.assertEqual(box.read("sample",ident,"side")["status"],"claimed")
