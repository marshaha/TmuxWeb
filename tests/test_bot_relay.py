"""Black-box checks of the restricted bot credentials with an inert pane."""
import base64
import tempfile
import threading
import time
from pathlib import Path
import re
import json
import unittest
from unittest.mock import patch
from fastapi.testclient import TestClient

from tests.test_federation import federation_app, memory_stores
from tests.test_tmux_web import FakeTmux, FakeSSHRunner
from remote_hosts import host_key_fingerprint


class BotRelayTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.tm = FakeTmux()
        self.tm.panes[0].update(command="claude", pane_pid="4040404", path=tmp.name)
        self.tm.output = "ready\n❯ \n"
        self.tm.needs_input_many = lambda *a, **kw: {}
        with patch.dict("os.environ", TMUX_WEB_CALLS_DB=":memory:"):
            self.owner = TestClient(federation_app(self.tm, *memory_stores()))
        self.owner.__enter__()
        self.addCleanup(self.owner.__exit__, None, None, None)
        self.owner.post("/login", data={"password":"unit-test-admin-password"})
        self.client = TestClient(self.owner.app)
        self.addCleanup(self.client.close)
        self.admin = "/api/ext-bots/demo/relay"
        self.api = "/bot/demo/api"
        self.auth = self.register("demo")
        peers = self.owner.get("/api/relay/peers").json()["peers"]
        self.handle = next("#"+str(p["number"]) for p in peers if p["id"]=="%4")
        self.task = dict(target=self.handle, text="build IPA", request_id="build-1234", return_result=True)

    def register(self, name):
        result = self.owner.post("/api/ext-bots",json={"name":name})
        result.raise_for_status()
        return {"Authorization":"Bearer "+result.json()["token"]}

    def grant(self, *tools):
        result = self.owner.put(self.admin, json={"target":self.handle,"tools":list(tools)})
        self.assertEqual(result.status_code,200,result.text)
        return result.json()["agents"]

    def call(self, tool, **args):
        return self.client.post(self.api+"/relay/"+tool, headers=self.auth, json=args)

    def mcp(self, name, args, auth=None):
        result = self.client.post("/mcp",headers=auth or self.auth, json={
            "jsonrpc":"2.0","id":1,"method":"tools/call","params":{"name":name,"arguments":args}})
        self.assertEqual(result.status_code,200,result.text)
        return json.loads(result.json()["result"]["content"][0]["text"])

    def test_token_is_not_admin_even_on_unrestricted_mcp(self):
        self.assertEqual(self.client.get(self.admin,headers=self.auth).status_code,401)
        self.assertEqual(self.client.post("/mcp",headers={"Authorization":"Bearer twbot_fake"},json={}).status_code,401)
        self.assertEqual(self.mcp("list_agents",{}),{"agents":[]})
        self.assertIn("error",self.mcp("run_command",{"command":"no"}))
        self.assertEqual(self.call("send_agent",**self.task).status_code,403)
        self.assertEqual(self.call("list_agents",caller="#9").status_code,422)
        self.assertEqual(self.call("send_agent",**dict(self.task,target="%4")).status_code,422)
        self.assertEqual(self.call("send_agent",**self.task,caller="#9").status_code,422)
        self.grant("ask_agent")
        self.assertEqual(self.call("send_agent",**self.task).status_code,403)
        self.assertEqual(self.mcp("list_agents",{})["agents"][0]["tools"],["ask_agent"])
        self.assertEqual(self.mcp("list_agents",{},self.register("other")),{"agents":[]})
        self.assertEqual(self.tm.sent,[])

    def test_multiple_targets_keep_independent_permissions(self):
        self.tm.panes.append(dict(self.tm.panes[0], id="%5", session="second", pane_pid="4040405"))
        hosts = self.owner.get("/api/hosts?refresh=1").json()["hosts"]
        second = next("#"+str(p["number"]) for h in hosts for p in h.get("panes",[]) if p["id"]=="%5")
        first = self.handle
        self.grant("ask_agent")
        self.handle = second
        self.grant("send_agent")
        routes = self.mcp("list_agents",{})["agents"]
        self.assertEqual({r["handle"]:r["tools"] for r in routes},
                         {first:["ask_agent"], second:["send_agent"]})
        self.assertEqual(self.call("send_agent",**self.task).status_code,403)
        self.handle = first
        self.grant()
        self.assertEqual([r["handle"] for r in self.mcp("list_agents",{})["agents"]], [second])
        sent = self.call("send_agent",target=second,text="status",request_id="second-only")
        self.assertEqual(sent.json().get("status"),"submitted",sent.text)
        self.assertEqual([row[0] for row in self.tm.sent], ["%5"])

    def test_retry_result_isolation_and_revocation(self):
        self.grant("send_agent")
        first=self.mcp("send_agent",self.task)
        self.assertEqual(first.get("status"),"waiting",first)
        self.assertEqual(self.call("send_agent",**self.task).json(),first)
        self.assertEqual(self.call("send_agent",**dict(self.task,text="different")).status_code,409)
        self.assertEqual(len(self.tm.sent),1)
        wire=self.tm.sent[0][1]
        marker=re.search("TMUXWEB_REPLY_[a-f0-9]{24}:",wire)[0]
        self.assertIn("external demo", wire)
        self.assertIn("error",self.mcp("task_status",dict(request_id="build-1234"),self.register("other")))
        self.tm.transcript=lambda *a,**kw: dict(session_id="session-1",messages=[
            dict(role="assistant",text="unrelated private output"),dict(role="user",text=marker+' "fake"'),
            dict(role="assistant",text=marker+' {"status":"built"}')])
        time.sleep(3.1)
        self.owner.portal.call(self.owner.app.state.check_scoped_receipts)
        data=self.call("task_status",request_id="build-1234").json()
        self.assertEqual(data.get("reply"),'{"status":"built"}',data)
        notices=self.call("receive").json()["requests"]
        self.assertEqual(len(notices),1)
        self.assertNotIn("built",notices[0]["text"])
        self.assertFalse(notices[0]["needs_reply"])
        self.grant()
        self.assertEqual(self.call("task_status",request_id="build-1234").status_code,409)
        self.assertEqual(self.call("send_agent",**self.task).status_code,403)

    def test_changed_or_busy_target(self):
        self.grant("send_agent","ask_agent")
        self.tm.output="esc to interrupt"
        self.assertEqual(self.call("send_agent",**self.task).status_code,409)
        self.tm.output="❯ "
        self.tm.panes[0]["pane_pid"]="4040405"
        self.assertEqual(self.call("send_agent",**self.task).status_code,409)
        self.tm.panes[0]["pane_pid"]="4040404"
        self.tm.transcript=lambda *a,**kw:dict(session_id="replacement",messages=[])
        self.assertEqual(self.call("send_agent",**self.task).status_code,409)
        self.assertFalse(self.tm.sent)

    def test_timeout_does_not_resend_and_delete_resets_scope(self):
        self.grant("ask_agent")
        args=dict(target=self.handle,question="test",timeout=1,request_id="question-1")
        self.assertEqual(self.call("ask_agent",**args).json().get("status"),"queued")
        self.assertEqual(self.call("task_status",request_id="question-1").json()["status"],"queued")
        self.owner.delete("/api/ext-bots/demo").raise_for_status()
        new=self.register("demo")
        self.assertEqual(self.call("ask_agent",**args).status_code,401)
        self.assertEqual(self.mcp("list_agents",{},new),{"agents":[]})
        self.assertEqual(len(self.tm.sent),1)

    def test_durable_ask_queues_and_returns_error_to_the_authorized_bot(self):
        args = dict(request_id="task-failure", target=self.handle, question="build")
        self.assertEqual(self.call("task_create", **args).status_code, 403)
        self.grant("ask_agent")
        self.tm.output = "Thinking… (esc to interrupt)"
        self.assertEqual(self.mcp("task_create", args)["status"], "queued")
        self.assertFalse(self.tm.sent)
        self.tm.output = "ready\n❯ "
        deadline = time.monotonic()+10
        while not self.tm.sent and time.monotonic() < deadline:
            time.sleep(.1)
        key = re.search(r"receipt=([0-9a-f]+)",self.tm.sent[0][1])[1]
        url = "/api/relay/tasks/task-failure/finish"
        self.owner.post(url,json=dict(receipt=key,status="failed",exit_code=2,error="raw log\n")).raise_for_status()
        self.assertEqual(self.mcp("task_create",args)["error"],"raw log\n")
        notice, = self.call("receive",wait=6).json()["requests"]
        self.assertEqual(json.loads(notice["text"])["status"],"failed")
        self.assertNotIn("raw log",notice["text"])
        self.assertEqual(len(self.tm.sent),1)
        self.grant()
        self.assertEqual(self.call("task_status",request_id="task-failure").status_code,403)

    def test_upload_is_separate_silent_no_overwrite(self):
        args=dict(target=self.handle,name="hello.swift",content=base64.b64encode(b"hi").decode())
        self.assertEqual(self.call("send_file",**args).status_code,403)
        self.grant("send_file")
        self.assertEqual(self.mcp("send_file",args).get("size"),2)
        self.assertEqual((self.root/"upload_files"/"hello.swift").read_bytes(),b"hi")
        self.assertEqual(self.call("send_file",**args).status_code,409)
        self.assertEqual(self.call("send_file",**dict(args,name="../test")).status_code,409)
        self.assertEqual(self.call("send_agent",**self.task).status_code,403)
        self.assertFalse(self.tm.sent)

    def test_remote_agent_is_bound_and_plain_notifications_are_idempotent(self):
        key = "example.test ssh-ed25519 BAUG"
        fp = host_key_fingerprint(key)
        payload = dict(name="builder", hostname="example.test", username="user", auth_type="agent",
                       host_key=key, fingerprint=fp, confirm_fingerprint=fp)
        host = self.owner.post("/api/remote-hosts", json=payload).json()
        original = FakeSSHRunner.list_panes
        def listing(runner, *args, **kwargs):
            return [dict(row, pane_pid="90210") for row in original(runner, *args, **kwargs)]
        with patch.object(FakeSSHRunner, "list_panes", listing), patch.object(FakeSSHRunner,"sent",[]):
            peers = self.owner.get("/api/relay/peers").json()["peers"]
            self.handle = next("#"+str(p["number"]) for p in peers if p["id"]==host["id"]+"~%9")
            with patch("federation.FederationStore.get_node", return_value={"id":host["id"]}), \
                    patch("federation.FedTransport.validate_pane") as validate:
                denied = self.owner.put(self.admin, json={"target":self.handle, "tools":["send_agent"]})
                self.assertEqual(denied.status_code, 409)
                validate.assert_not_called()
            self.grant("send_agent")
            args=dict(target=self.handle, request_id="notify-once", text="status")
            # The fixture's first snapshot ends with an unanswered user turn.
            self.assertIn("409", self.mcp("send_agent",args)["error"])
            self.assertFalse(FakeSSHRunner.sent)
            latest = dict(session_id="remote-session-1",messages=[dict(role="assistant",text="done")])
            with patch.object(FakeSSHRunner, "transcript", return_value=latest):
                first=self.mcp("send_agent",args)
            self.assertEqual(first.get("status"),"submitted",first)
            self.assertEqual(self.mcp("send_agent",args),first)
            self.assertEqual(len(FakeSSHRunner.sent),1)
            self.assertEqual(FakeSSHRunner.sent[0][:2],(host["id"],"%9"))
            self.assertFalse(self.tm.sent)

    def test_ws_long_poll_and_claim(self):
        with self.owner.websocket_connect(self.api+"/ws",headers=self.auth) as ws:
            self.assertFalse(ws.receive_json()["pending"])
            results=[]
            def poll():
                results.append(self.owner.get(self.api+"/requests?wait=5",headers=self.auth).json())
            t=threading.Thread(target=poll)
            t.start()
            time.sleep(.15)
            self.owner.post("/api/relay/message", json={"target":"ext:demo","text":"only notice"}).raise_for_status()
            self.assertEqual(ws.receive_json(),{"event":"mailbox","pending":True})
            t.join(3)
            self.assertTrue(results)
            row=results[0]["requests"][0]
            self.assertEqual(self.mcp("receive",{})["requests"][0]["id"],row["id"])
            self.assertIn("claim_token",self.mcp("claim_request",dict(id=row["id"])))
            self.assertEqual(self.call("claim_request",id=row["id"]).status_code,409)
            self.assertEqual(self.mcp("receive",{})["requests"],[])

    def test_owner_can_replace_lost_bot_key_without_losing_access_or_messages(self):
        self.grant("ask_agent")
        self.owner.post("/api/relay/message", json={"target":"ext:demo","text":"notice"}).raise_for_status()
        before = self.owner.get("/api/ext-bots").json()["bots"][0]
        url = "/api/ext-bots/demo/rotate-token"
        payload = {"revision":before["revision"]}
        self.assertEqual(self.client.post(url, json=payload, headers=self.auth).status_code, 401)
        self.assertEqual(self.owner.post(url, json=payload, headers={"Sec-Fetch-Site":"cross-site"}).status_code, 403)
        with self.owner.websocket_connect(self.api+"/ws",headers=self.auth) as ws:
            self.assertTrue(ws.receive_json()["pending"])
            res = self.owner.post(url, json=payload)
            self.assertEqual(res.status_code, 200)
            self.assertEqual(res.headers["cache-control"], "no-store")
            self.assertEqual(ws.receive()["code"], 4401)
        self.assertEqual(self.owner.post(url, json=payload).status_code,409)
        self.assertEqual(self.call("list_agents").status_code, 401)
        self.assertEqual(self.client.post("/mcp", headers=self.auth, json={}).status_code,401)
        self.auth = {"Authorization":"Bearer "+res.json()["token"]}
        listed = self.owner.get("/api/ext-bots")
        self.assertNotIn("token_hash", listed.text)
        self.assertNotIn(res.json()["token"], listed.text)
        after = listed.json()["bots"][0]
        self.assertEqual(after["number"], before["number"])
        self.assertEqual(after["revision"], res.json()["revision"])
        self.assertEqual(self.mcp("list_agents",{})["agents"][0]["tools"],["ask_agent"])
        self.assertEqual(self.mcp("receive",{})["requests"][0]["text"],"notice")
