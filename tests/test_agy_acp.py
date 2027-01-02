"""Antigravity's ACP owner, launch controls, and HTTP endpoints."""
import os
from pathlib import Path
import shlex
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

import agy_acp
import chat_ipc
from tests import test_tmux_web
import tmux_web
from tmuxweb import agent_catalog


class ProjectionTests(unittest.IsolatedAsyncioTestCase):
    async def test_load_uses_explicit_id_and_does_not_replay_thoughts(self):
        owner = agy_acp.Antigravity("abc-123")
        async def call(method, params):
            self.assertEqual((method, params["sessionId"]), ("session/load", "abc-123"))
            for role, text in (("user","Hi"), ("agent_thought","private"), ("agent","Hello"), ("agent","!")):
                owner.update(dict(sessionUpdate=role+"_message_chunk" if role!="agent_thought" else role+"_chunk",
                                  content=dict(type="text",text=text)))
            return {"sessionId":"abc-123","models":{"currentModelId":"A","availableModels":[{"modelId":"A"}]}}
        owner.session, _ = await owner.open(call, {"agentCapabilities":{"loadSession":True}})
        owner.update(dict(sessionUpdate="user_message_chunk",content=dict(type="text",text="echo")))
        owner.update(dict(sessionUpdate="tool_call",toolCallId="t1",kind="read"))
        owner.update(dict(sessionUpdate="tool_call_update",toolCallId="t1",status="completed"))
        page = owner.page(500,False)
        self.assertEqual([msg["text"] for msg in page["messages"]],["Hi","Hello!"])
        self.assertEqual(page["tool_steps"]["items"][0]["status"],"returned")
        self.assertEqual((await owner.model(call, {"set_model":"unknown"},False))["status"],"invalid")
        self.assertEqual((await owner.model(call, {"set_model":"A"},True))["status"],"busy")

    async def test_resume_rejects_mismatch_and_unsupported_load(self):
        async def call(method, params):
            self.assertEqual(method,"session/load")
            return {"sessionId":"other"}
        for supported in (True,False):
            with self.assertRaises(ValueError):
                await agy_acp.Antigravity("original").open(call, {"agentCapabilities":{"loadSession":supported}})

    def test_bounded_messages_and_ipc(self):
        owner = agy_acp.Antigravity()
        owner.session = "one"
        for n in range(525):
            owner.append("user",str(n))
        self.assertEqual(len(owner.page(600,True)["messages"]),500)
        self.assertEqual(owner.page(1,False)["messages"][0]["text"],"524")
        for _ in range(9):
            owner.append("assistant","中"*300000)
        page = owner.page(500,False)
        self.assertTrue(page["has_more"])
        self.assertTrue(owner.page(500,False,page["mtime"])["unchanged"])
        owner.append("user","new")
        self.assertNotIn("unchanged",owner.page(500,False,page["mtime"]))
        self.assertTrue(page["messages"][-1]["truncated"])
        self.assertLess(len(chat_ipc.encode(page)),chat_ipc.MAX_FRAME)

    @unittest.skipUnless(sys.platform.startswith("linux") and shutil.which("tmux"),"requires Linux tmux")
    def test_real_socket_dispatch_and_approval_in_isolated_tmux(self):
        peer = Path(__file__).parent/"fixtures/kimi_acp_peer.py"
        with tempfile.TemporaryDirectory(dir="/tmp") as d, patch.dict(os.environ,{"HOME":""}):
            os.environ["HOME"] = d
            tm = ["tmux","-S",d+"/tm.sock","-f","/dev/null"]
            launch = shlex.join([sys.executable, agy_acp.__file__, str(peer.resolve())])
            pane,pid = subprocess.check_output(tm+["new-session","-dP","-F","#{pane_id} #{pane_pid}",
                                                   "-c",d,launch],text=True).split()
            def until(fn):
                deadline = time.monotonic()+10
                while time.monotonic()<deadline:
                    if result:=fn():
                        return result
                    time.sleep(.05)
                self.fail("ACP peer did not respond")
            def query(action=None):
                return chat_ipc.query(pid,pane,action,"agy")
            try:
                until(lambda:query({"binding":True}).get("session"))
                self.assertFalse(chat_ipc.available(pid,"kimi"))
                self.assertEqual(chat_ipc.query(pid,"%999",None,"agy")["status"], "closed")
                session = query({"mode_status": True})["session"]
                self.assertEqual(query({"room_session": "wrong", "prompt": "blocked"})["status"], "stale")
                backend = tmux_web.TmuxBackend()
                info = dict(id=pane, pane_pid=pid,provider="agy")
                self.assertTrue(backend.send(pane,"hello\nworld",pane=info))
                form = until(lambda:query().get("form"))
                self.assertEqual(form["provider"],"Antigravity")
                self.assertEqual(query({"room_session": session, "prompt": "blocked"})["status"], "busy")
                action = {"revision":form["revision"],"answers":{"permission":{"indices":[1]}}}
                self.assertEqual(query(dict(action,revision="stale"))["status"],"closed")
                for _ in range(2):
                    self.assertEqual(query(action)["status"],"resolved")
                until(lambda:query({"mode_status":True}).get("completed"))
                self.assertEqual((Path(d)/"count").read_text(),"1")
                page = backend.transcript(pane,pane=info)
                self.assertEqual(page["messages"][0]["text"],"hello\nworld")
                self.assertFalse(page["waiting"])
            finally:
                subprocess.run(tm+["kill-server"],capture_output=True)


class AntigravityRoutes(unittest.TestCase):
    def setUp(self):
        self.fixture = test_tmux_web.TmuxWebTests()
        self.fixture.setUp()
        self.addCleanup(self.fixture.doCleanups)
        self.fixture.login()
        self.client = self.fixture.client

    def test_catalog_and_exact_launch(self):
        installed = agent_catalog.parse_probe("agy\t/fixture/agy\n")
        with patch.object(agent_catalog, "probe_local",return_value=installed):
            self.assertIn("agy",self.client.get("/api/hosts/localhost/agents").json()["structured_chat"])
            for i,args in enumerate(("", "--conversation session-id", "--continue", "--conversation ../bad", "--model arbitrary")):
                response=self.client.post("/api/sessions",json={"name":"case"+str(i),"agent":"agy",
                                           "structured_chat":True, "agent_args":args})
                self.assertEqual(response.status_code,201 if i<2 else 422,response.text)
                if i<2:
                    command=self.fixture.tmux.created_commands[-1][1]
                    self.assertEqual(command,[sys.executable,agy_acp.__file__,"/fixture/agy",*shlex.split(args)])

    def test_model_and_form_forward_to_bound_owner(self):
        self.fixture.tmux.panes[0].update(provider="agy",pane_pid="601")
        with patch("chat_ipc.query", side_effect=[dict(provider="agy",presets=["m"]),
                {"status":"applied","model":"m"},{"status":"closed"}]) as ipc:
            base="/api/panes/%254/"
            self.assertEqual(self.client.get(base+"models").json()["presets"],["m"])
            self.assertEqual(self.client.post(base+"model",json={"model":"m"}).json()["status"],"applied")
            self.assertEqual(self.client.get(base+"native-form").json()["status"],"closed")
            self.assertEqual([c.args[2] for c in ipc.call_args_list],[{"models":True},{"set_model":"m"},None])
            self.assertTrue(all(c.args[-1]=="agy" for c in ipc.call_args_list))
        self.assertFalse(self.fixture.tmux.sent or self.fixture.tmux.keys)
