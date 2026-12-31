"""Black-box checks of the restricted bot credentials with an inert pane."""
import asyncio
import base64
import sqlite3
import tempfile
import threading
import time
from pathlib import Path
import re
import json
import unittest
from unittest.mock import patch
from fastapi.testclient import TestClient

from tmuxweb import bot_mailbox, bot_relay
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
        with patch.dict("os.environ", TMUX_WEB_CALLS_DB=":memory:", TMUXWEB_BOT_FILES=str(self.root/"files")):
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
        self.task = dict(target=self.handle, text="build IPA", chat_id="side:A", request_id="build-1234", return_result=True)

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

    def activity(self, **query):
        response = self.owner.post("/api/ext-bots/demo/activity", json=query)
        response.raise_for_status()
        self.assertEqual(response.headers["cache-control"], "no-store")
        return response.json()

    def test_display_name_keeps_grants_number_and_route(self):
        self.grant("send_agent")
        def peer():
            return next(p for p in self.owner.get("/api/relay/peers").json()["peers"] if p["id"]=="ext:demo")
        number = peer()["number"]
        url = "/api/ext-bots/demo/display-name"
        label = {"display_name":"测试助手"}
        self.assertEqual(self.client.patch(url,headers=self.auth,json=label).status_code,401)
        self.assertEqual(self.owner.patch(url,json={"display_name":"bad\nname"}).status_code,422)
        self.owner.patch(url,json=label).raise_for_status()
        self.assertEqual((peer()["number"],peer()["title"]), (number,"测试助手"))
        self.mcp("send_agent",dict(self.task, return_result=False))
        calls = self.owner.get("/api/home?activity=true").json()["mcp_calls"]
        self.assertTrue(any(c["sender"]=="测试助手" for c in calls))
        self.assertNotIn("side:A",str(calls))
        self.owner.patch(url,json={"display_name":""}).raise_for_status()
        self.assertEqual(peer()["title"],"demo")

    def test_file_return_scoped_and_resumable(self):
        import hashlib
        self.grant("send_agent")
        self.mcp("send_agent", dict(self.task, return_result=False))
        scope = dict(chat_id="side:A", request_id="build-1234")
        args = dict(target="ext:demo", caller=self.handle, chat_id="side:A",
                    in_reply_to="build-1234", name="测试.ipa")
        path = "/api/relay/bot-files"
        raw = bytes(range(256))*1024
        for auth in ({}, self.auth):
            self.assertEqual(self.client.put(path, params=args, content=raw, headers=auth).status_code, 401)
        for invalid in (dict(chat_id="side:B"), dict(in_reply_to="unknown-id"), dict(caller="%5"),
                        dict(name="../bad"), dict(name="bad\nname")):
            with self.subTest(invalid=invalid):
                response = self.owner.put(path, params=dict(args, **invalid), content=raw)
                self.assertIn(response.status_code, (404,409,422), response.text)
        self.assertEqual(self.mcp("get_file", scope), {"files":[]})
        with patch.dict("os.environ", TMUXWEB_BOT_FILES_QUOTA="10"):
            self.assertEqual(self.owner.put(path, params=args, content=raw).status_code, 413)
        result = self.owner.put(path, params=args, content=raw)
        self.assertEqual(result.status_code, 200, result.text)
        file = result.json()
        self.assertEqual(file["sha256"], hashlib.sha256(raw).hexdigest())
        self.assertTrue(self.owner.put(path, params=args, content=raw).json()["duplicate"])
        self.assertEqual(self.owner.put(path, params=args, content=b"changed").status_code,409)
        self.assertEqual(len(list((self.root/"files").iterdir())),1)
        desc, = self.mcp("task_status", scope)["files"]
        self.assertEqual(self.call("get_file", **scope).json(), {"files":[desc]})
        notice, = self.mcp("receive", {"chat_id":"side:A"})["requests"]
        self.assertEqual(json.loads(notice["text"]), dict(event="file_ready", file_id=desc["file_id"], file=desc, **scope))
        self.assertEqual(self.mcp("receive", {"chat_id":"side:B"})["requests"], [])
        url = file["download_path"]
        for auth in ({}, self.register("other")):
            self.assertIn(self.client.get(url, headers=auth).status_code, (401,403,404))
        for bad in (url.replace("side%3AA","side%3AB"), url+"&chat_id=side:B", url.replace("build-1234","other-1234")):
            self.assertIn(self.client.get(bad, headers=self.auth).status_code, (404,422))
        full = self.client.get(url, headers=self.auth)
        self.assertEqual(full.content, raw)
        self.assertIn("no-store",full.headers["cache-control"])
        part = self.client.get(url, headers=dict(self.auth, Range="bytes=17-29"))
        self.assertEqual((part.status_code,part.content), (206,raw[17:30]))
        self.assertEqual(self.client.get(url, headers=dict(self.auth, Range="bytes=0-1,5-6")).status_code,416)
        data = b""
        for _ in range(2):
            block = self.mcp("get_file", dict(scope, file_id=file["file_id"], offset=len(data)))
            data += base64.b64decode(block["content"])
            self.assertEqual(block["next_offset"], len(data) if len(data)<len(raw) else None)
        self.assertEqual(data,raw)
        self.grant()
        self.grant("send_agent")
        self.assertEqual(self.client.get(url, headers=self.auth).status_code,404)
        self.assertEqual(self.owner.put(path, params=args, content=raw).status_code,409)

    def test_file_return_stdio(self):
        import mcp_relay
        from urllib.parse import parse_qs, urlsplit
        source = self.root/"file.ipa"
        source.write_bytes(b"test")
        args = dict(target="ext:demo", caller=self.handle, chat_id="side:A", in_reply_to="build-1234")
        def upload(url, stream):
            self.assertEqual(urlsplit(url).path,"/api/relay/bot-files")
            self.assertEqual(parse_qs(urlsplit(url).query),
                             {k:[v] for k,v in dict(args, name="file.ipa", notify="True").items()})
            self.assertEqual(stream.read(),b"test")
            return {"file_id":"abc"}
        with patch.object(mcp_relay, "request_raw", upload), patch.dict("os.environ", TMUXWEB_CALLER=self.handle):
            self.assertEqual(mcp_relay.RelayTools().send_file(dict(args,path=str(source))),{"file_id":"abc"})

    def test_owner_activity_is_read_only_and_scoped(self):
        url = "/api/ext-bots/demo/activity"
        for headers in ({}, self.auth):
            self.assertEqual(self.client.post(url, headers=headers, json={}).status_code, 401)
        self.register("other")
        self.grant("send_agent")
        self.call("send_agent", **dict(self.task, return_result=False)).raise_for_status()
        row, = self.activity(search="IPA")["items"]
        self.assertEqual((row["kind"], row["status"], row["target"]), ("send", "submitted", self.handle))
        self.assertEqual(self.activity(item=row["key"])["item"]["text"], self.task["text"])
        self.assertEqual(self.activity(search="side:B")["items"], [])
        self.assertEqual(self.owner.post(url.replace("demo","other"),json={"item":row["key"]}).status_code,404)
        response = self.owner.post("/api/relay/message", json={
            "target":"ext:demo", "caller":self.handle, "text":"check this",
            "chat_id":"side:A", "in_reply_to":"build-1234"})
        response.raise_for_status()
        ident = response.json()["call"]
        entry, = self.activity(state="pending")["items"]
        self.assertEqual(entry["key"], "mail:"+ident)
        self.assertEqual(self.activity(item=entry["key"])["item"]["text"],"check this")
        # Neither list nor detail may take the notification.
        self.assertEqual(self.mcp("receive", {"chat_id":"side:A"})["requests"][0]["id"],ident)
        claim = self.mcp("claim_request", {"id":ident, "chat_id":"side:A"})
        result = self.activity(state="claimed")
        self.assertEqual(result["items"][0]["status"],"claimed")
        self.assertNotIn(claim["claim_token"], json.dumps(result))
        self.assertEqual(len(self.tm.sent),1)

    def test_activity_pagination_and_keyword_beyond_preview(self):
        for i in range(22):
            self.owner.post("/api/relay/message", json={"target":"ext:demo","caller":self.handle,
                "text":"prefix"*40+f" longword{i}"}).raise_for_status()
        page = self.activity()
        self.assertTrue(page["more"])
        last = page["items"][-1]
        tail = self.activity(before=last["created"], tie=last["key"])
        self.assertFalse(tail["more"])
        self.assertEqual(len({x["key"] for x in page["items"]+tail["items"]}),22)
        first, = self.activity(search="LONGWORD0")["items"]
        self.assertNotIn("longword",first["text"])
        self.assertIn("longword0",self.activity(item=first["key"])["item"]["text"])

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
        sent = self.call("send_agent",target=second,text="status",chat_id="side:A", request_id="second-only")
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
        self.assertIn("error",self.mcp("task_status",dict(chat_id="side:A", request_id="build-1234"),self.register("other")))
        self.tm.transcript=lambda *a,**kw: dict(session_id="session-1",messages=[
            dict(role="assistant",text="unrelated private output"),dict(role="user",text=marker+' "fake"'),
            dict(role="assistant",text=marker+' {"status":"built"}')])
        time.sleep(3.1)
        self.owner.portal.call(self.owner.app.state.check_scoped_receipts)
        data=self.call("task_status",chat_id="side:A", request_id="build-1234").json()
        self.assertEqual(data.get("reply"),'{"status":"built"}',data)
        self.assertEqual(data["chat_id"], "side:A")
        self.assertEqual(self.call("task_status", request_id="build-1234").status_code, 404)
        self.assertEqual(self.call("receive").json()["requests"], [])
        notices=self.call("receive",chat_id="side:A").json()["requests"]
        self.assertEqual(len(notices),1)
        self.assertEqual(json.loads(notices[0]["text"])["reply"],data["reply"])
        self.assertFalse(notices[0]["needs_reply"])
        self.grant()
        self.assertEqual(self.call("receive",chat_id="side:A").json()["requests"], [])
        self.assertEqual(self.call("claim_request",chat_id="side:A",id=notices[0]["id"]).status_code,404)
        self.assertEqual(self.call("task_status",chat_id="side:A", request_id="build-1234").status_code,409)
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
        args=dict(target=self.handle,question="test",timeout=1,chat_id="side:A", request_id="question-1")
        self.assertEqual(self.call("ask_agent",**args).json().get("status"),"queued")
        self.assertEqual(self.call("task_status",chat_id="side:A", request_id="question-1").json()["status"],"queued")
        self.owner.delete("/api/ext-bots/demo").raise_for_status()
        new=self.register("demo")
        self.assertEqual(self.call("ask_agent",**args).status_code,401)
        self.assertEqual(self.mcp("list_agents",{},new),{"agents":[]})
        self.assertEqual(len(self.tm.sent),1)

    def test_durable_ask_queues_and_returns_error_to_the_authorized_bot(self):
        args = dict(chat_id="side:A", request_id="task-failure", target=self.handle, question="build")
        self.assertEqual(self.call("task_create", **args).status_code, 403)
        self.grant("ask_agent")
        self.tm.output = "Thinking… (esc to interrupt)"
        self.assertEqual(self.mcp("task_create", args)["status"], "queued")
        self.assertFalse(self.tm.sent)
        queued, = self.activity(state="queued")["items"]
        self.assertEqual(queued["queue_position"],1)
        self.tm.output = "ready\n❯ "
        deadline = time.monotonic()+10
        while not self.tm.sent and time.monotonic() < deadline:
            time.sleep(.1)
        key = re.search(r"receipt=([0-9a-f]+)",self.tm.sent[0][1])[1]
        self.owner.post("/api/relay/tasks/task-failure/heartbeat",json={"receipt":key}).raise_for_status()
        active, = self.activity(state="running")["items"]
        self.assertLessEqual(active["dispatched"], active["started"])
        self.assertFalse(active["stale"])
        with patch("tmuxweb.relay_jobs.STALE", -1):
            late, = self.activity(state="stale")["items"]
            self.assertEqual(late["status"],"running")
        url = "/api/relay/tasks/task-failure/finish"
        self.owner.post(url,json=dict(receipt=key,status="failed",exit_code=2,error="raw log\n")).raise_for_status()
        self.assertEqual(self.mcp("task_create",args)["error"],"raw log\n")
        self.assertIn("chat_id=side:A", self.tm.sent[0][1])
        bare = dict(target="ext:demo", caller=self.handle, text="unrouted")
        self.assertEqual(self.owner.post("/api/relay/message", json=bare).status_code, 422)
        self.assertEqual(self.call("task_create", **dict(args, chat_id="side:B")).status_code, 409)
        self.assertEqual(self.call("task_status", request_id=args["request_id"], chat_id="side:B").status_code, 404)
        notice, = self.call("receive",chat_id="side:A",wait=6).json()["requests"]
        self.assertEqual(json.loads(notice["text"])["status"],"failed")
        failed, = self.activity(state="failed")["items"]
        self.assertEqual((notice["error"], notice["exit_code"]), ("raw log\n", 2))
        self.assertEqual(failed["notice"]["status"],"pending")
        detail = self.activity(item=failed["key"])["item"]
        self.assertEqual((detail["error"],detail["exit_code"]),("raw log\n",2))
        self.assertNotIn(key,json.dumps(detail))
        self.assertNotIn("binding",detail)
        event = json.loads(notice["text"])
        self.assertEqual((event["error"],event["exit_code"]), ("raw log\n",2))
        self.assertNotIn(key, notice["text"])
        self.assertEqual(notice["chat_id"], "side:A")
        self.assertEqual(json.loads(notice["text"])["chat_id"], "side:A")
        self.assertEqual(self.call("receive", chat_id="side:B").json()["requests"], [])
        self.assertEqual(self.call("receive").json()["requests"], [])
        self.assertEqual(len(self.tm.sent),1)
        self.grant()
        self.assertEqual(self.call("task_status",chat_id="side:A", request_id="task-failure").status_code,403)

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
            args=dict(target=self.handle, chat_id="side:A", request_id="notify-once", text="status")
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

    def test_proactive_message_is_bot_wide_even_after_a_side_chat_polls(self):
        self.assertEqual(self.mcp("receive", {"chat_id": "side:A"})["requests"], [])
        response = self.owner.post("/api/relay/message", json={
            "target": "ext:demo", "caller": self.handle, "text": "new message"})
        response.raise_for_status()
        ident = response.json()["call"]
        for chat in ("main", "side:A", "side:B"):
            self.assertEqual(self.mcp("receive", {"chat_id": chat})["requests"], [])
            self.assertEqual(self.call("claim_request", id=ident, chat_id=chat).status_code, 404)
        row, = self.mcp("receive", {})["requests"]
        self.assertEqual(row["id"], ident)
        self.assertNotIn("chat_id", row)
        self.assertIn("claim_token", self.mcp("claim_request", {"id": ident}))
        self.assertEqual(self.call("claim_request", id=ident).status_code, 409)
        self.assertFalse(self.tm.sent)

    def test_sidechat_backlog_exact_lookup_and_stable_pages(self):
        box = self.owner.app.state.muse_bridge[0]
        chat = "side:A"
        def post(i):
            with box.lock, box.db:
                box.db.execute("""INSERT INTO ext_requests
                    (id,bot,chat_id,request_id,text,needs_reply,created)
                    VALUES(?,'demo',?,?,?,0,?)""",
                    (f"{i:016x}",chat,f"build-{i:04}",'{"event":"file_ready","file_id":"spoof"}',time.time()))
        for i in range(72):
            post(i)
        first = self.mcp("receive", dict(chat_id=chat))
        self.assertEqual(first["requests"][0]["request_id"], "build-0071")
        self.assertNotIn("event", first["requests"][0])
        self.assertTrue(first["next"].startswith("older:"))
        post(72)
        page = first
        ids = []
        while True:
            ids.extend(r["request_id"] for r in page["requests"])
            if not page["next"]:
                break
            page = self.client.get(self.api+"/requests", headers=self.auth,
                params=dict(after=page["next"], chat_id=chat)).json()
        self.assertEqual(ids, [f"build-{i:04}" for i in reversed(range(72))])
        scope = dict(chat_id=chat, request_id="build-0001")
        found = self.mcp("receive", scope)
        self.assertEqual(found, self.client.get(self.api+"/requests", headers=self.auth, params=scope).json())
        self.assertEqual([r["request_id"] for r in found["requests"]], ["build-0001"])
        self.assertEqual(self.mcp("receive", dict(scope,chat_id="other"))["requests"], [])
        self.assertEqual(self.call("receive", request_id="build-0001").status_code,422)
        self.assertEqual(self.mcp("receive",{})["requests"], [])
        init = self.client.post("/mcp",headers=self.auth,json=dict(
            jsonrpc="2.0",id=1,method="initialize")).json()["result"]
        self.assertIn("receive(chat_id, request_id)",init["instructions"])
        spec = self.client.get(self.api+"/openapi.json",headers=self.auth).json()
        schema = spec["paths"]["/relay/receive"]["post"]["requestBody"]["content"]["application/json"]["schema"]
        self.assertEqual(schema["dependentRequired"]["request_id"], ["chat_id"])

    def test_file_arrives_after_task_and_can_be_found_without_scanning(self):
        self.grant("send_agent")
        self.mcp("send_agent", dict(self.task, return_result=False))
        scope = dict(chat_id="side:A", request_id="build-1234")
        args = dict(target="ext:demo", caller=self.handle, chat_id=scope["chat_id"],
                    in_reply_to=scope["request_id"], name="sample.ipa", notify=True)
        published = self.owner.put("/api/relay/bot-files", params=args, content=b"proof")
        published.raise_for_status()
        item, = self.mcp("receive",scope)["requests"]
        self.assertEqual(item["event"], "file_ready")
        notification, = self.mcp("task_status",scope)["notifications"]
        self.assertEqual((notification["id"],notification["state"]), (item["id"],"pending"))
        self.assertEqual(item["request_id"],scope["request_id"])
        claimed = self.mcp("claim_request",dict(chat_id=scope["chat_id"],id=item["id"]))
        for data in (item,claimed,self.mcp("task_status",scope)):
            for key in ("file_id","size","sha256"):
                self.assertEqual(data[key],published.json()[key])
        notice, = self.mcp("task_status",scope)["notifications"]
        self.assertEqual(notice["state"],"claimed")
        self.assertTrue(notice["claimed_at"])
        self.assertNotIn(claimed["claim_token"], json.dumps(notice))
        self.assertFalse(self.mcp("receive",scope)["requests"])

    def test_dispatcher_watches_explicit_chats_and_replays_lost_claim(self):
        self.grant("send_agent")
        watch = dict(chat_ids=["side:A","side:B"])
        for i,chat in enumerate(["side:A","side:C","side:B"]):
            rid = f"build-{3000+i}"
            self.mcp("send_agent",dict(self.task,request_id=rid,chat_id=chat,return_result=False))
            self.owner.post("/api/relay/message",json=dict(target="ext:demo",caller=self.handle,
                chat_id=chat,in_reply_to=rid,text="report "+chat)).raise_for_status()
        page = self.mcp("receive",dict(watch,limit=1))
        item, = page["requests"]
        self.assertEqual(item["chat_id"],"side:B")
        rest = self.call("receive",**watch,after=page["next"]).json()
        self.assertEqual([r["chat_id"] for r in rest["requests"]], ["side:A"])
        self.assertEqual(self.mcp("receive",{})["requests"],[])
        for bad in (dict(chat_ids=[]),dict(chat_ids=[""]),dict(chat_ids=["a","a"]),
                    dict(watch,chat_id="side:C"),dict(watch,request_id="build-3000")):
            self.assertEqual(self.call("receive",**bad).status_code,422)
        claim = dict(chat_id="side:B",id=item["id"],claim_key="1"*32)
        original = self.mcp("claim_request",claim)
        again = self.client.post(self.api+"/requests/"+item["id"]+"/claim",
            headers=self.auth,params={"chat_id":"side:B"},json=dict(claim_key=claim["claim_key"])).json()
        self.assertTrue(again["duplicate"])
        self.assertEqual(original["claim_token"],again["claim_token"])
        self.assertNotIn(claim["claim_key"],json.dumps(again))
        self.assertEqual(self.call("claim_request",**dict(claim,claim_key="2"*32)).status_code,409)
        self.assertEqual(self.call("claim_request",**dict(claim,chat_id="side:A")).status_code,404)
        self.assertEqual(len(self.mcp("receive",watch)["requests"]),1)

    def test_owner_archive_is_scoped_atomic_idempotent_and_preserves_results(self):
        box = self.owner.app.state.muse_bridge[0]
        url = "/api/ext-bots/demo/archive-notices"
        first = box.add("demo","old",needs_reply=False)
        second = box.add("demo","old 2",needs_reply=False)
        later = box.add("demo","new",needs_reply=False)
        ask = box.add("demo","reply please")
        taken = box.add("demo","claimed",needs_reply=False)
        box.claim("demo",taken)
        batch = dict(ids=[first,second],chat_id="")
        self.assertIn(self.client.post(url,headers=self.auth,json=batch).status_code,(401,403))
        for bad in (dict(batch,chat_id="other"),dict(batch,ids=[first,ask]),dict(batch,ids=[second,taken])):
            self.assertEqual(self.owner.post(url,json=bad).status_code,409)
        self.assertEqual(self.owner.post(url,json=dict(batch,ids=[first,first])).status_code,422)
        self.assertEqual(self.owner.post(url,json=batch).json(),dict(archived=2,already_archived=0))
        self.assertEqual(self.owner.post(url,json=batch).json(),dict(archived=0,already_archived=2))
        self.assertEqual({r["id"] for r in self.mcp("receive",{})["requests"]},{later,ask})
        self.assertEqual({r["id"] for r in box.take("demo")},{later,ask})
        self.assertEqual(box.read("demo",first)["status"],"archived")
        self.assertEqual(self.call("claim_request",id=first).status_code,409)
        self.assertEqual(len(self.activity(state="archived")["items"]),2)
        for r in self.activity(state="archived")["items"]:
            self.assertFalse(r["claimed"] or r["delivered"] or r["answered"])
        self.assertEqual(box.listing()[0]["waiting"],1)
        self.assertFalse({r["id"] for r in box.timeline("demo")} & {first,second})

    def test_archive_file_notice_without_losing_file_or_replaying_it(self):
        self.grant("send_agent")
        self.mcp("send_agent",dict(self.task,return_result=False))
        scope = dict(chat_id="side:A",request_id="build-1234")
        params=dict(target="ext:demo",caller=self.handle,chat_id="side:A",
                    in_reply_to="build-1234",name="report.txt",notify=True)
        url="/api/relay/bot-files"
        file = self.owner.put(url,params=params,content=b"result").json()
        item, = self.mcp("receive",scope)["requests"]
        self.owner.post("/api/ext-bots/demo/archive-notices",
                        json=dict(chat_id="side:A",ids=[item["id"]])).raise_for_status()
        self.assertTrue(self.owner.put(url,params=params,content=b"result").json()["duplicate"])
        self.assertEqual(self.mcp("receive",scope)["requests"],[])
        status=self.mcp("task_status",scope)
        self.assertEqual(status["notifications"][0]["state"],"archived")
        self.assertEqual(status["file_id"],file["file_id"])
        self.assertEqual(self.mcp("get_file",scope)["files"][0]["size"],6)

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

    def test_missing_or_invalid_chat_never_dispatches(self):
        self.grant("send_agent", "ask_agent")
        for tool in ("send_agent", "task_create", "ask_agent"):
            args = dict(target=self.handle, request_id="build-1234")
            args["text" if tool == "send_agent" else "question"] = "build"
            self.assertIn("chat_id", self.mcp(tool, args)["error"])
            for bad in ("", "a]\nb", "a b", 1234, None, "z"*129):
                self.assertEqual(self.call(tool, **args, chat_id=bad).status_code, 422)
        self.assertFalse(self.tm.sent)

    def test_bot_openapi_and_mcp_executor_use_distinct_send_agent_contracts(self):
        def schema(client, headers=None):
            listing = client.post("/mcp", headers=headers, json={
                "jsonrpc":"2.0", "id":1, "method":"tools/list"}).json()["result"]["tools"]
            return next(item["inputSchema"] for item in listing if item["name"] == "send_agent")

        def executor(tool, **args):
            result = self.owner.post("/mcp", json={"jsonrpc":"2.0", "id":2, "method":"tools/call",
                "params":{"name":tool, "arguments":args}}).json()["result"]
            return json.loads(result["content"][0]["text"])

        spec = self.client.get(self.api+"/openapi.json").json()
        send = spec["paths"]["/relay/send_agent"]["post"]
        bot = send["requestBody"]["content"]["application/json"]["schema"]
        self.assertEqual(bot, schema(self.client, self.auth))
        self.assertFalse(bot["additionalProperties"])
        self.assertNotIn("in_reply_to", bot["properties"])
        self.assertIn("request_id", bot["required"])
        self.assertIn("in_reply_to", schema(self.owner)["properties"])
        self.assertIn("in_reply_to", send["summary"])
        self.grant("send_agent", "ask_agent")
        key = dict(chat_id="side:A", request_id="build-001")
        invalid = dict(target=self.handle, text="test", in_reply_to="build-002", **key)
        self.assertEqual(self.call("send_agent", **invalid).status_code, 422)
        self.assertIn("in_reply_to", self.mcp("send_agent", invalid)["error"])
        self.assertFalse(self.tm.sent)

        task = self.mcp("task_create", dict(target=self.handle, question="build", **key))
        self.assertEqual(task["request_id"], key["request_id"])
        deadline = time.monotonic()+10
        while not self.tm.sent and time.monotonic() < deadline:
            time.sleep(.1)
        self.assertEqual(len(self.tm.sent), 1)
        receipt = re.search(r"receipt=([0-9a-f]+)", self.tm.sent[0][1])[1]
        bot_number = self.owner.get("/api/ext-bots").json()["bots"][0]["number"]
        route = dict(caller=self.handle, target=f"#{bot_number}")
        self.assertIn("error", executor("send_agent", **route, text="request_id=build-001"))
        sent = executor("send_agent", **route, chat_id="side:A", in_reply_to="build-001", text="progress")
        self.assertTrue(sent.get("sent"), sent)
        notice, = self.mcp("receive", {"chat_id":"side:A"})["requests"]
        self.assertEqual(notice["id"], sent["call"])
        self.assertEqual(notice["request_id"], "build-001")
        self.assertEqual(notice["text"], "progress")
        self.assertIn("claim_token", self.mcp("claim_request", dict(chat_id="side:A", id=notice["id"])))
        done = executor("task_finish", request_id="build-001", receipt=receipt,
                        status="succeeded", exit_code=0, reply="artifact ready")
        self.assertEqual(done.get("status"), "succeeded", done)
        final, = self.mcp("receive", {"chat_id":"side:A", "wait":6})["requests"]
        records = self.activity(search="build-001")["items"]
        self.assertEqual(len(records),2)
        job = next(r for r in records if r["kind"]=="job")
        self.assertEqual(job["notice"]["status"],"pending")
        self.assertEqual(next(r for r in records if r["kind"]=="mail")["status"],"claimed")
        self.mcp("claim_request", dict(chat_id="side:A",id=final["id"]))
        self.assertEqual(self.activity(item=job["key"])["item"]["notice"]["status"],"claimed")
        self.assertEqual(final["request_id"], "build-001")
        self.assertEqual(self.mcp("task_status", key)["reply"], "artifact ready")
        upload = dict(**route, chat_id="side:A", in_reply_to="build-001", name="out.bin", notify=False)
        self.assertIn("error", executor("send_file", **upload, path="/tmp/inaccessible"))
        published = executor("send_file", **upload, content="SGk=")
        self.assertIn("file_id", published, published)
        self.assertEqual(self.mcp("get_file", key)["files"][0]["file_id"], published["file_id"])
        self.assertEqual(self.mcp("task_status", key)["files"][0]["size"], 2)
        self.assertEqual(self.mcp("receive", {})["requests"], [])
        self.assertEqual(self.mcp("receive", {"chat_id":"side:B"})["requests"], [])

    def test_full_review_and_published_artifact_survive_claim_and_retry(self):
        self.grant("ask_agent")
        scope = dict(chat_id="side:A", request_id="review-212")
        self.mcp("task_create", dict(**scope, target=self.handle, question="review"))
        deadline = time.monotonic() + 10
        while not self.tm.sent and time.monotonic() < deadline:
            time.sleep(.1)
        receipt = re.search(r"receipt=([0-9a-f]+)", self.tm.sent[0][1])[1]
        args = dict(target="ext:demo", caller=self.handle, chat_id=scope["chat_id"],
                    in_reply_to=scope["request_id"], name="review.txt", notify=False)
        file = self.owner.put("/api/relay/bot-files", params=args, content=b"test").json()
        body = "Review\n" + "详细反馈\n" * 4000 + "end"
        payload = dict(receipt=receipt, status="succeeded", exit_code=0, reply=body,
                       artifact="review.txt", sha256=file["sha256"])
        url = "/api/relay/tasks/review-212/finish"
        self.owner.post(url, json=payload).raise_for_status()
        notice, = self.mcp("receive", dict(chat_id="side:A",wait=6))["requests"]
        claimed = self.mcp("claim_request",dict(id=notice["id"],chat_id="side:A"))
        self.assertEqual(claimed["text"],notice["text"])
        self.assertNotIn(receipt, notice["text"])
        event = json.loads(notice["text"])
        status = self.call("task_status",**scope).json()
        self.assertEqual(notice["task_status"], "succeeded")
        for data in (notice, claimed, event, status, self.mcp("task_status",scope)):
            self.assertEqual(data["reply"],body)
            self.assertEqual((data["artifact"],data["sha256"]),("review.txt",file["sha256"]))
            self.assertEqual(data["file_id"],file["file_id"])
            self.assertEqual(data["files"][0]["file_id"],file["file_id"])
        self.assertEqual(len(self.activity()["items"]),1)
        self.assertEqual(self.mcp("get_file",dict(**scope,file_id=event["file_id"],offset=0))["content"],"dGVzdA==")
        jobs = self.owner.app.state.relay_jobs
        jobs.external.notify(jobs.store.lookup(scope["request_id"],"demo"))
        self.assertEqual(self.mcp("receive", {"chat_id":"side:A"})["requests"],[])
        self.assertEqual(self.mcp("receive", {"chat_id":"side:B"})["requests"],[])
        self.assertEqual(len(self.tm.sent),1)

    def test_same_bot_reverse_reports_and_no_cross_claim(self):
        self.grant("send_agent")
        a = dict(self.task, return_result=False)
        b = dict(a, chat_id="side:B", request_id="build-5678")
        for args in (a, b):
            self.assertEqual(self.mcp("send_agent", args)["chat_id"], args["chat_id"])
            self.assertIn("chat_id="+args["chat_id"], self.tm.sent[-1][1])
            self.assertIn("in_reply_to="+args["request_id"], self.tm.sent[-1][1])
        self.assertEqual(self.call("send_agent", **dict(a, chat_id=b["chat_id"])).status_code, 409)
        self.assertEqual(len(self.tm.sent), 2)
        self.assertEqual(self.call("task_status", request_id=a["request_id"], chat_id=b["chat_id"]).status_code, 404)
        def report(task, **overrides):
            data = dict(target="ext:demo", caller=self.handle, chat_id=task["chat_id"],
                        in_reply_to=task["request_id"], text="IPA "+task["chat_id"])
            return self.owner.post("/api/relay/message", json=dict(data, **overrides))
        bare = dict(target="ext:demo", caller=self.handle, text="unrouted")
        self.assertEqual(self.owner.post("/api/relay/message", json=bare).status_code, 422)
        self.assertEqual(report(b, chat_id=a["chat_id"]).status_code, 409)
        self.assertEqual(report(b, caller="%99").status_code, 409)
        self.assertEqual(report(b, target=self.handle).status_code, 422)
        self.assertEqual(report(b, in_reply_to="wrong-task").status_code, 409)
        report(b).raise_for_status()
        with self.owner.websocket_connect(self.api+"/ws?chat_id=side:A", headers=self.auth) as ws:
            self.assertFalse(ws.receive_json()["pending"])
            report(a).raise_for_status()
            self.assertTrue(ws.receive_json()["pending"])
        self.assertEqual(self.client.get(self.api+"/inbox", headers=self.auth).json()["requests"], [])
        self.assertEqual(self.mcp("receive", {})["requests"], [])
        for task, other in ((a,b), (b,a)):
            args = dict(chat_id=task["chat_id"])
            row, = self.mcp("receive", dict(args, limit=1))["requests"]
            self.assertEqual(row["chat_id"], task["chat_id"])
            self.assertEqual(row["request_id"], task["request_id"])
            self.assertEqual(row["text"], "IPA "+task["chat_id"])
            url = self.api+"/requests/"+row["id"]
            wrong = dict(chat_id=other["chat_id"])
            self.assertEqual(self.client.get(url, headers=self.auth, params=wrong).status_code, 404)
            self.assertEqual(self.client.post(url+"/claim", headers=self.auth, params=wrong).status_code, 404)
            self.assertEqual(self.client.post(url+"/reply", headers=self.auth, json={"text":"bad"}).status_code, 404)
            self.assertEqual(self.call("claim_request", id=row["id"], **wrong).status_code, 404)
            self.assertEqual(self.client.get(url, headers=self.auth, params=args).json(), row)
            self.assertEqual(self.mcp("claim_request", dict(args, id=row["id"]))["chat_id"], task["chat_id"])
            self.assertEqual(self.mcp("receive", args)["requests"], [])
        self.grant()
        self.assertEqual(report(a).status_code, 409)

    def test_migrate_and_reopen_mailbox_without_reassigning_old_notices(self):
        path = self.root / "routing.db"
        db = sqlite3.connect(path)
        db.row_factory = sqlite3.Row
        db.executescript(bot_mailbox.SCHEMA + bot_relay.SCHEMA)
        db.execute("INSERT INTO ext_requests(id,bot,text,needs_reply,created) VALUES('old','demo','old',0,?)",
                   (time.time(),))
        db.commit()
        mailbox = bot_mailbox.Mailbox(db, threading.Lock())
        store = bot_relay.Store(mailbox)
        self.assertIn("chat_id", [c[1] for c in db.execute("PRAGMA table_info(ext_tasks)")])
        db.execute("INSERT INTO ext_routes VALUES('demo','#4','g','%4','100','/tmp','kimi','s','[]')")
        with store.lock, db:
            for i, chat in enumerate(["A", "B", "A"]):
                store.notice(str(i), "demo", "build-000"+str(i), chat, "ready", "g")
        db.close()
        db = sqlite3.connect(path)
        self.addCleanup(db.close)
        db.row_factory = sqlite3.Row
        mailbox = bot_mailbox.Mailbox(db, threading.Lock())
        bot_relay.Store(mailbox)
        self.assertEqual([r["id"] for r in mailbox.take("demo")], ["old"])
        first, cursor = mailbox.pending("demo", limit=1, chat_id="A")
        second, end = mailbox.pending("demo", after=cursor, limit=1, chat_id="A")
        self.assertIsNone(end)
        self.assertEqual([r["id"] for r in first+second], ["2", "0"])
        self.assertEqual([r["id"] for r in mailbox.take("demo", "B")], ["1"])

class PollShutdownTests(unittest.IsolatedAsyncioTestCase):
    async def test_interrupt_only_authenticated_consumption_free_wait_before_headers(self):
        sent = []
        async def send(message):
            sent.append(message)

        async def run(path, reason="Task cancelled, timeout graceful shutdown exceeded", **options):
            async def app(scope, receive, send):
                if options.get("validated"):
                    scope["tmuxweb.poll"] = options.get("rpc_id")
                if options.get("started"):
                    await send({"type":"http.response.start","status":200})
                raise asyncio.CancelledError(reason)
            sent.clear()
            await bot_relay.PollDrain(app)({"type":"http","path":path},None,send)
            return json.loads(sent[-1]["body"])

        path = "/bot/demo/api/relay/receive"
        retry = await run(path, validated=True)
        self.assertTrue(retry["interrupted"])
        self.assertEqual(retry["requests"],[])
        result = await run("/mcp",validated=True,rpc_id=12)
        self.assertEqual(result["id"],12)
        self.assertEqual(json.loads(result["result"]["content"][0]["text"]),retry)
        with self.assertRaises(asyncio.CancelledError):
            await run("/bot/demo/api/relay/claim_request")
        with self.assertRaises(asyncio.CancelledError):
            await run(path, reason="client", validated=True)
        with self.assertRaises(asyncio.CancelledError):
            await run(path, validated=True, started=True)
