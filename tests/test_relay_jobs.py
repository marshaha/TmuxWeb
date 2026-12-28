import asyncio
from concurrent.futures import ThreadPoolExecutor
import hashlib
import io
import json
import os
from pathlib import Path
import re
import tempfile
import time
import unittest
from contextlib import redirect_stdout
from unittest.mock import patch

from fastapi import HTTPException
from fastapi.testclient import TestClient

from scripts import relay_client
from tests.test_tmux_web import FakeTmux, FakeRemoteStore, FakeSSHRunner
from tmux_web import create_app
from tmuxweb import agent_calls, pane_aliases, relay_jobs


class JobTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name)/"test.db"

    def store(self):
        calls = agent_calls.AgentCallStore(str(self.path))
        self.addCleanup(calls.close)
        return relay_jobs.Store(calls)

    def make(self, store, rid="build-1", question="compile"):
        return store.create(rid, "", relay_jobs.digest(question), "#6", "%6",
            dict(host="localhost",provider="claude"), "%5", "session-A", question, "mcp")

    def test_idempotent_across_connections_and_fifo(self):
        a, b = self.store(), self.store()
        with ThreadPoolExecutor(8) as pool:
            rows = list(pool.map(self.make, [a,b]*8))
            self.assertEqual(len({r["call"] for r in rows}), 1)
            self.assertEqual(sum(pool.map(lambda s:s.claim(rows[0]), [a,b]*8)), 1)
        with self.assertRaises(HTTPException):
            self.make(b, question="different")
        self.make(a, "build-2")
        self.assertEqual([r["request_id"] for r in b.schedule()], ["build-1"])
        self.assertEqual(self.store().lookup("build-1")["delivery"], "dispatching")
        self.assertFalse(b.claim(rows[0]))
        key = rows[0]["receipt"]
        self.assertNotIn(key, json.dumps(relay_jobs.public(rows[0])))
        with self.assertRaises(HTTPException):
            b.write("build-1", relay_jobs.Receipt(receipt="f"*24))
        a.write("build-1", relay_jobs.Receipt(receipt=key))
        with patch.object(time, "time", return_value=time.time()+301):
            state = relay_jobs.public(b.lookup("build-1"))
            self.assertTrue(state["stale"])
            self.assertEqual(state["status"], "running")
        error = "  编译失败\nline 4: missing symbol\n"*2000
        result = relay_jobs.Result(receipt=key, status="failed", exit_code=2, error=error)
        a.write("build-1", result)
        self.assertEqual(relay_jobs.public(self.store().write("build-1",result))["error"], error)
        self.assertEqual([r["request_id"] for r in b.schedule()], ["build-2"])
        call = b.db.execute("SELECT * FROM calls WHERE id=?", (rows[0]["call"],)).fetchone()
        self.assertEqual(call["return_state"], "ready")
        self.assertTrue(json.loads(call["task_result"])["truncated"])
        for attempt in (relay_jobs.Receipt(receipt=key), result.model_copy(update={"status":"cancelled"})):
            with self.assertRaises(HTTPException) as exc:
                b.write("build-1", attempt)
            self.assertEqual(exc.exception.status_code, 409)

    def test_http_mcp_roundtrip_and_sender_return(self):
        tm = FakeTmux()
        tm.panes[0].update(command="claude",pane_pid="400")
        tm.panes.append(dict(tm.panes[0],id="%5",pane_id="%5",pane_pid="500"))
        app = create_app(tm, password="unit-test-password", session_secret="test", calls_db=str(self.path),
                         remote_store=FakeRemoteStore(),remote_runner_factory=FakeSSHRunner,
                         share_db=":memory:",queue_db=":memory:")
        client = TestClient(app)
        self.addCleanup(client.close)
        url = "/api/relay/tasks"
        data = dict(target="%4", caller="%5", question="compile", request_id="job-42")
        self.assertEqual(client.post(url,json=data).status_code,401)
        client.post("/login",data={"password":"unit-test-password"})
        def mcp(name, **args):
            response = client.post("/mcp", json=dict(jsonrpc="2.0",id=1,method="tools/call",
                                    params=dict(name=name,arguments=args))).json()["result"]
            self.assertFalse(response.get("isError"),response)
            return json.loads(response["content"][0]["text"])
        created = mcp("task_create", **data)
        self.assertEqual(created["status"],"queued")
        self.assertFalse(tm.sent)
        self.assertEqual(client.post(url,json=dict(data,source="mcp")).json()["call"],created["call"])
        self.assertEqual(client.post(url,json=dict(data,question="change")).status_code,409)
        jobs = app.state.relay_jobs
        asyncio.run(jobs.process(jobs.store.schedule()[0]))
        key = re.search(r"receipt=([0-9a-f]+)",tm.sent[0][1])[1]
        path = url+"/job-42"
        self.assertEqual(client.post(path+"/heartbeat",json={"receipt":"0"*24}).status_code,403)
        self.assertEqual(mcp("task_heartbeat", request_id="job-42",receipt=key)["status"],"running")
        payload = dict(receipt=key,exit_code=0,status="succeeded",artifact="build.ipa")
        self.assertEqual(client.post(path+"/finish",json=payload).status_code,422)
        out = mcp("task_finish",request_id="job-42",sha256="b"*64,**payload)
        self.assertEqual(out["return_state"],"ready")
        self.assertEqual(out,client.get(path).json())
        self.assertEqual(mcp("task_status",request_id="job-42"),out)
        self.assertEqual(client.post(path+"/heartbeat",json={"receipt":key}).status_code,409)
        with client:
            deadline=time.monotonic()+15
            while time.monotonic()<deadline and len(tm.sent)<2:
                time.sleep(.1)
        self.assertEqual(len(tm.sent),2)
        self.assertEqual(tm.sent[1][0],"%5")
        self.assertIn("job-42",tm.sent[1][1])
        self.assertIn("build.ipa",tm.sent[1][1])

    def test_uncertain_send_cannot_be_replayed_and_marker_can_cancel(self):
        store = self.store()
        row = self.make(store)
        self.assertTrue(store.claim(row))
        store.defer(row, delivery="uncertain", delay=0)
        reopened = self.store()
        self.assertFalse(reopened.claim(reopened.schedule()[0]))
        with self.assertRaises(ValueError):
            relay_jobs.marked_result(row, '{"status":"running"}')
        result = relay_jobs.marked_result(row, '{"status":"cancelled","exit_code":130,"error":"SIGINT"}')
        state = relay_jobs.public(reopened.write(row["request_id"], result))
        self.assertEqual((state["status"],state["exit_code"]),("cancelled",130))
        self.assertEqual(store.schedule(),[])

    def test_cli_resume_and_hash(self):
        queued = dict(status="queued",still_running=True)
        with patch.object(relay_client, "call", return_value=queued), redirect_stdout(io.StringIO()) as output:
            self.assertEqual(relay_client.main(["wait","build-12","--max-wait","0"]),3)
            self.assertEqual(json.loads(output.getvalue())["wait"],"still-running")
        with patch.object(relay_client, "call", side_effect=[queued,relay_client.RelayError("busy",503),dict(status="succeeded",still_running=False,reply="ok")]), \
             patch.object(time,"sleep"),redirect_stdout(io.StringIO()) as output:
            self.assertEqual(relay_client.main(["wait","build-12"]),0)
            self.assertEqual(output.getvalue(),"ok\n")
        self.path.write_bytes(b"example")
        with patch.dict(os.environ,TMUXWEB_TASK_RECEIPT="a"*24), \
             patch.object(relay_client,"call",return_value={}) as send,redirect_stdout(io.StringIO()):
            relay_client.main(["finish","build-12","succeeded","--exit-code","0","--artifact",str(self.path)])
            self.assertEqual(send.call_args.args[1]["sha256"],hashlib.sha256(b"example").hexdigest())

    def test_aliases_require_unique_same_process_and_pane(self):
        a = dict(pane_id="%170",session="tweb",window="0",index="0",pane_pid="100",number=413)
        b = dict(pane_fingerprint=pane_aliases.fingerprint(a),number=32)
        hosts = [dict(kind="ssh",panes=[a]),dict(kind="fed",prefix="old",panes=[b])]
        pane_aliases.annotate(hosts)
        self.assertEqual((a["search_aliases"],b["search_aliases"]),(["old#32"],["#413"]))
        hosts[0]["panes"].append(dict(a))
        pane_aliases.annotate(hosts)
        self.assertNotIn("search_aliases",b)
        hosts[0]["panes"].pop()
        a["pane_pid"]="101"
        pane_aliases.annotate(hosts)
        self.assertNotIn("search_aliases",a)
