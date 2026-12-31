"""子 agent 调用图：父子边、状态、环形剪枝，以及 relay ask 真的会落一条记录。"""
import sys
import tempfile
import time
import unittest
from unittest.mock import patch
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from tmuxweb import agent_calls
import tmux_web
from fastapi.testclient import TestClient

from tests.test_tmux_web import FakeRemoteStore, FakeSSHRunner, FakeTerminalFactory, FakeTmux


class AgentCallStoreTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.store = agent_calls.AgentCallStore(str(Path(self.tmp.name) / "calls.db"))
        self.addCleanup(self.store.close)

    def test_sent_history_survives_ack_expiry_and_reopening(self):
        stamp=time.time()-172800
        with patch("tmuxweb.agent_calls.time.time",return_value=stamp):
            sent=self.store.start("%1","node~%2","完整问题"*160,"message",return_session="chat-a")
            self.store.start("%1","%3","另一段对话","message",return_session="chat-b")
        with self.store._connection:
            self.store._connection.execute("UPDATE calls SET return_state='received' WHERE id=?",(sent.id,))
        self.assertEqual(self.store.outbound("%1"),[])
        reader=agent_calls.AgentCallStore(str(Path(self.tmp.name)/"calls.db"))
        self.addCleanup(reader.close)
        page=reader.sender_history("%1","chat-a",stamp+1,False)
        self.assertEqual([c["id"] for c in page["calls"]],[sent.id])
        self.assertEqual(page["calls"][0]["question"],sent.question)
        self.assertNotIn("calls",reader.sender_history("%1","chat-a",stamp+1,False,page["revision"]))
        self.assertEqual(reader.sender_history("%1","chat-a",stamp+1,True)["calls"],[])

    def test_sender_history_revision_bumps_on_middle_row_and_window_changes(self):
        ids=[]
        for i in range(3):
            call=self.store.start("%1","%2",f"q{i}","message",return_session="chat-a")
            self.store.progress(call.id,"submitted"); ids.append(call.id)
        page=self.store.sender_history("%1","chat-a",0,False)
        self.assertNotIn("calls",self.store.sender_history("%1","chat-a",0,False,page["revision"]))
        # A middle row changing only progress must still bump the revision:
        # count and boundary rows are unchanged.
        self.store.progress(ids[1],"working")
        page=self.store.sender_history("%1","chat-a",0,False,page["revision"])
        self.assertEqual(page["calls"][1]["progress"],"working")
        # Direct-SQL writers bump too, and a row leaving a full 500-row
        # window lets the next oldest row in with a fresh revision.
        stamp=time.time()-10000
        with self.store._connection:
            self.store._connection.executemany(
                "INSERT INTO calls (id,parent,child,question,status,source,created,progress,"
                "return_state,return_session) VALUES (?,?,?,?,?,?,?,?,?,?)",
                [(f"L{i:011d}","%9","%2","q","ok","message",stamp+i,"submitted","received","chat-a")
                 for i in range(501)])
        page=self.store.sender_history("%9","chat-a",0,False)
        self.assertEqual(len(page["calls"]),500)
        self.assertEqual(page["calls"][0]["id"],"L00000000001")
        with self.store._connection:
            self.store._connection.execute(
                "UPDATE calls SET return_session='chat-b' WHERE id='L00000000250'")
        page=self.store.sender_history("%9","chat-a",0,False,page["revision"])
        self.assertEqual(page["calls"][0]["id"],"L00000000000")
        self.assertNotIn("L00000000250",[c["id"] for c in page["calls"]])

    def test_sender_history_and_revision_share_one_wal_snapshot(self):
        call = self.store.start("%1", "%2", "first", "message", return_session="chat-a")
        other = agent_calls.AgentCallStore(self.store.path)
        self.addCleanup(other.close)
        original = self.store.sender_history("%1", "chat-a", 0, False)
        changed = []

        def rebind(sql):
            if "SELECT id, parent, child, created, question" in sql:
                with other._connection:
                    other._connection.execute(
                        "UPDATE calls SET return_session='chat-b', question='second' WHERE id=?", (call.id,))
                changed.append(True)

        db = self.store._connection
        db.set_trace_callback(rebind)
        try:
            page = self.store.sender_history("%1", "chat-a", 0, False)
        finally:
            db.set_trace_callback(None)
        self.assertEqual(changed, [True])
        self.assertFalse(db.in_transaction)
        self.assertEqual(page, original)
        updated = self.store.sender_history("%1", "chat-a", 0, False, page["revision"])
        self.assertEqual(updated["calls"], [])
        moved = self.store.sender_history("%1", "chat-b", 0, False)
        self.assertEqual(moved["calls"][0]["question"], "second")

    def test_sender_history_migrates_a_legacy_database(self):
        import sqlite3
        path=str(Path(self.tmp.name)/"legacy.db")
        db=sqlite3.connect(path)
        db.execute("""CREATE TABLE calls (id TEXT PRIMARY KEY,parent TEXT,child TEXT,question TEXT,
            reply TEXT,status TEXT,source TEXT,created REAL,finished REAL,error TEXT,progress TEXT,
            deadline REAL,received_at REAL,receipt_session TEXT,receipt_message TEXT,wire_hash TEXT,
            task_stage TEXT,task_result TEXT,return_state TEXT,return_session TEXT,
            reply_message TEXT,reply_digest TEXT,receipt_changed REAL DEFAULT 0)""")
        db.execute("INSERT INTO calls (id,parent,child,question,status,source,created,progress,"
                   "return_state,return_session,wire_hash) VALUES "
                   "('legacy000001','%1','%2','q','ok','message',?,'submitted','received','chat-a','')",
                   (time.time()-60,))
        db.commit(); db.close()
        store=agent_calls.AgentCallStore(path); self.addCleanup(store.close)
        page=store.sender_history("%1","chat-a",0,False)
        self.assertEqual([c["id"] for c in page["calls"]],["legacy000001"])
        self.assertNotIn("calls",store.sender_history("%1","chat-a",0,False,page["revision"]))
        store.progress("legacy000001","working")
        page=store.sender_history("%1","chat-a",0,False,page["revision"])
        self.assertEqual(page["calls"][0]["progress"],"working")

    def test_outbound_previews_are_truncated_but_flags_survive(self):
        call=self.store.start("%1","%2","😀"*400,"message",delegate=True,return_session="chat-a")
        self.store.progress(call.id,"submitted")
        self.store.finish(call.id,reply="答"*5000,status="ok")
        with self.store._connection:
            self.store._connection.execute(
                "UPDATE calls SET task_result=? WHERE id=?",("果"*5000,call.id))
        row,=self.store.outbound("%1")
        self.assertEqual(row["question"],"😀"*280)
        self.assertEqual(row["reply_preview"],"答"*280)
        self.assertEqual(row["task_result"],"果"*280)
        self.assertTrue(row["return_result"])
        review=self.store.file_review("%2","%1","read","/tmp/"+"长"*400)
        rows={r["id"]:r for r in self.store.outbound("%1")}
        self.assertEqual(rows[review["id"]]["question"],"/tmp/"+"长"*400)

    def test_verified_receipt_cache_still_rejects_a_reused_ordinal(self):
        text="[TMUXWEB_RELAY ask] "+"长"*500
        call=self.store.start("%3","%2",text,"relay",wire_hash=agent_calls.wire_hash(text))
        self.store.progress(call.id,"submitted")
        message={"id":"m","role":"user","text":text,"timestamp":call.created+1}
        data={"session_id":"s","messages":[message]}
        self.assertEqual(self.store.match_receipts("%2",data)["m"]["id"],call.id)
        # Second poll hits the verified cache; same id, timestamp and length
        # with different text must not.
        self.assertEqual(self.store.match_receipts("%2",data)["m"]["id"],call.id)
        reused=dict(message,text="[TMUXWEB_RELAY ask] "+"短"*500)
        self.assertEqual(self.store.match_receipts("%2",{"session_id":"s","messages":[reused]}),{})
        self.assertEqual(self.store.match_receipts("%2",data)["m"]["id"],call.id)

    def test_a_finished_call_keeps_the_answer_and_the_duration(self):
        call = self.store.start("%1", "%2", "几点了？")
        self.assertEqual(call.status, "running")
        done = self.store.finish(call.id, reply="三点", status="ok")
        self.assertIsNotNone(done)
        self.assertEqual(done.status, "ok")
        self.assertEqual(done.reply, "三点")
        self.assertGreaterEqual(done.duration, 0)
        self.assertEqual(self.store.open_calls(), [])

    def test_only_a_unique_new_user_turn_confirms_delivery(self):
        text = "[#1 → #2] " + "long message " * 40
        call = self.store.start("%1", "%2", text, "message")
        self.store.progress(call.id, "submitted")
        message = {"id": "m", "timestamp": call.created+1, "role": "user", "text": text}
        def check(msg, child="%2"):
            return self.store.match_receipts(child, {"session_id":"s", "messages":[msg]})
        for changes in ({"role":"assistant"}, {"text":text[:280]}, {"timestamp":call.created-5},
                        {"timestamp":None}, {"text":text+" extra"}):
            self.assertEqual(check(dict(message, **changes)), {})
        self.assertEqual(check(message, "%3"), {})
        self.assertEqual(self.store.get(call.id).received_at, 0)
        self.assertEqual(check(message)["m"]["id"], call.id)
        self.assertEqual(check(dict(message, text="reused ordinal")), {})
        reader = agent_calls.AgentCallStore(self.store.path)
        self.addCleanup(reader.close)
        self.assertEqual(reader.outbound("%1")[0]["received_at"], message["timestamp"])
        self.assertEqual(reader.pending_recipients(), {})
        second = self.store.start("%3", "%2", text, "message")
        self.store.progress(second.id, "submitted")
        self.assertEqual(check(message)["m"]["id"], call.id)
        self.assertEqual(self.store.get(second.id).received_at, 0)
        third = self.store.start("%4", "%2", text, "message")
        self.store.progress(third.id, "submitted")
        self.assertEqual(check(dict(message, id="ambiguous", timestamp=third.created+1)), {})

    def test_only_terminal_statuses_can_finish_a_call(self):
        call = self.store.start("%1", "%2", "hi")
        with self.assertRaises(ValueError):
            self.store.finish(call.id, status="running")
        with self.assertRaises(ValueError):
            self.store.finish(call.id, status="whatever")

    def test_recent_sees_both_sides_of_the_edge(self):
        self.store.start("%1", "%2", "下")
        self.store.start("%3", "%1", "上")
        self.store.start("%8", "%9", "无关")
        children = [item.question for item in self.store.recent("%1")]
        self.assertEqual(sorted(children), ["上", "下"], "父边和子边都要算")

    def test_relationships_include_aliases_and_distinguish_both_directions(self):
        old = self.store.start("%1", "%2", "first")
        self.store.finish(old.id, "old answer")
        self.store.start("#3", "%2", "next")
        self.store.start("%2", "%1", "reverse")
        self.store.start("", "%1", "human")
        rows = self.store.relationships({"%1", "#3"}, 40)
        self.assertEqual([(r["relation"], r["peer"], r["question"]) for r in rows],
                         [("parent", "%2", "reverse"), ("child", "%2", "next")])

    def test_two_reporters_cannot_publish_conflicting_results(self):
        from concurrent.futures import ThreadPoolExecutor
        from threading import Barrier
        call = self.store.start("%1","%2","review","message",delegate=True)
        self.store.progress(call.id, "submitted")
        self.store.finish(call.id)
        self.store.update_task(call.id,call.child,"working")
        other = agent_calls.AgentCallStore(self.store.path)
        self.addCleanup(other.close)
        barrier = Barrier(2)
        def publish(store, stage):
            barrier.wait(timeout=4)
            try:
                store.update_task(call.id,call.child,stage,stage)
                return True
            except ValueError:
                return False
        with ThreadPoolExecutor(2) as workers:
            outcomes = [workers.submit(publish,store,stage) for store,stage in
                        ((self.store,"delivered"),(other,"failed"))]
            self.assertCountEqual([future.result() for future in outcomes],[True,False])
        self.assertEqual(len(other.results()["items"]),1)

    def test_recent_receipt_extends_old_task_and_ambiguous_return_is_not_replayed(self):
        call = self.store.start("%1", "%2", "long", "message", delegate=True, return_session="parent")
        self.store.progress(call.id, "submitted")
        self.store.finish(call.id)
        with self.store._connection as db:
            db.execute("UPDATE calls SET created=1,finished=2 WHERE id=?", (call.id,))
        self.assertIn("%2", self.store.pending_recipients())
        self.assertTrue(self.store.return_transition(call.id, "waiting", "sending"))
        with self.store._connection as db:
            db.execute("UPDATE calls SET receipt_changed=? WHERE id=?", (time.time()-600, call.id))
        self.assertFalse(self.store.ready_return_ids())
        self.assertEqual(self.store.get(call.id).return_state, "uncertain")
        self.assertIn("%1", self.store.pending_recipients())
        self.assertTrue(self.store.unsettled_for("%1"))

    def test_delegated_return_binds_both_sessions_and_can_only_be_claimed_once(self):
        call=self.store.start("%1","node~%2","review","message",delegate=True,return_session="parent-session")
        self.store.progress(call.id,"submitted")
        self.store.finish(call.id)
        question={"id":"q","role":"user","text":"review","timestamp":call.created+1}
        answer={"id":"a","role":"assistant","text":"verified","timestamp":call.created+3,"turn_final":True}
        data={"session_id":"child-session","messages":[question, dict(answer,turn_final=False)]}
        routes=self.store.match_receipts(call.child,data)
        self.store.observe_answers(call.child,data,routes)
        self.assertFalse(self.store.ready_return_ids())
        data["messages"]=[question,dict(question,id="q2",text="unrelated"),answer]
        self.store.observe_answers(call.child,data,routes)
        self.assertFalse(self.store.ready_return_ids())
        data["messages"]=[question,answer]
        self.store.observe_answers(call.child,data,routes)
        returned,=self.store.ready_return_ids()
        result=self.store.get(returned)
        self.assertEqual(result.task_result,"verified")
        self.assertEqual(self.store.return_routes(call.child,data)["a"]["parent"],"%1")
        self.assertTrue(self.store.return_transition(call.id,"ready","sending"))
        self.assertFalse(self.store.return_transition(call.id,"ready","sending"))
        data["messages"]=[dict(question,text=result.return_text())]
        self.assertFalse(self.store.return_routes("%1",data))
        self.assertEqual([row["id"] for row in self.store.outbound("%1")], [call.id])
        data["session_id"]="parent-session"
        self.assertIn("q",self.store.return_routes("%1",data))
        self.assertEqual(self.store.get(call.id).return_state,"received")
        self.assertEqual(self.store.outbound("%1"), [])
        self.assertEqual(self.store.return_routes("%1",data)["q"]["body"], "verified")
        self.assertEqual(len(self.store.results()["items"]),1)

    def test_task_receipt_and_result_have_independent_lifecycles(self):
        call = self.store.start("%1", "remote~%2", "review", "message", delegate=True)
        self.store.progress(call.id, "submitted")
        self.store.finish(call.id)
        turns = {"session_id": "fixture", "messages": [{"role": "user", "text": "review",
                 "id": "msg", "timestamp": call.created + 0.5}]}
        linked = self.store.match_receipts(call.child, turns)
        self.assertEqual(linked["msg"]["task_stage"], "assigned")
        self.assertEqual(self.store.results()["items"], [])
        with self.assertRaises(KeyError):
            self.store.update_task(call.id, "%2", "working")
        self.store.update_task(call.id, call.child, "working")
        other = agent_calls.AgentCallStore(self.store.path)
        self.addCleanup(other.close)
        for store in (other, self.store):
            store.update_task(call.id, call.child, "delivered", "report.md")
        with self.assertRaises(ValueError):
            other.update_task(call.id, call.child, "failed", "changed")
        feed = self.store.results()
        self.assertEqual([c["task_result"] for c in feed["items"]], ["report.md"])
        self.assertEqual(other.results(feed["cursor"])["items"], [])
        self.assertEqual(other.pending_tasks(), [])
        self.assertEqual(other.match_receipts(call.child, turns, True)["msg"]["task_result"], "report.md")

    def test_the_tree_nests_and_cuts_cycles(self):
        a = self.store.start("%1", "%2", "A 问 B")
        self.store.finish(a.id, reply="B 答", status="ok")
        b = self.store.start("%2", "%3", "B 问 C")
        self.store.finish(b.id, reply="C 答", status="ok")
        # 互相问：C 又问回 A —— 画图时必须剪掉，否则前端无限递归
        c = self.store.start("%3", "%1", "C 又问 A")
        self.store.finish(c.id, reply="A 又答", status="ok")
        tree = self.store.tree("%1")
        first = tree["children"][0]
        self.assertEqual(first["child"], "%2")
        self.assertEqual(first["children"][0]["child"], "%3")
        # 边保留（"C 又问回 A" 是事实），但不再往下递归，否则前端无限展开
        cycle = first["children"][0]["children"][0]
        self.assertEqual(cycle["child"], "%1")
        self.assertEqual(cycle["children"], [], "环在这里断掉")

    def test_full_detail_carries_the_whole_reply(self):
        long_reply = "长" * 5000
        call = self.store.start("%1", "%2", "要长回答")
        self.store.finish(call.id, reply=long_reply, status="ok")
        preview = self.store.get(call.id).as_dict()
        self.assertLessEqual(len(preview["reply_preview"]), 280)
        self.assertEqual(self.store.get(call.id).as_dict(full=True)["reply"], long_reply)


class AgentCallApiTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        root = Path(self.tmp.name)
        self.tmux = FakeTmux()
        self.app = tmux_web.create_app(
            self.tmux, password="pw", session_secret="s3cret",
            terminal_factory=FakeTerminalFactory(),
            share_db=str(root / "shares.db"),
            calls_db=str(root / "calls.db"),
            remote_store=FakeRemoteStore(), remote_runner_factory=FakeSSHRunner,
        )
        self.client = TestClient(self.app)
        self.login_response = self.client.post("/login", data={"password": "pw"})

    def test_collaboration_tabs_share_one_verified_pane_across_routes(self):
        import federation
        from tmuxweb import pane_aliases
        self.tmux.panes[0]["pane_pid"] = "314"
        fingerprint = pane_aliases.fingerprint(self.tmux.panes[0])
        fed = federation.FederationStore(":memory:")
        fed.add("alias", "old", "http://node.invalid", "", "fed_x.y")
        ref = fed.listing()[0]["id"] + "~%4"
        path = str(Path(self.tmp.name) / "alias-calls.db")
        store = agent_calls.AgentCallStore(path)
        self.addCleanup(store.close)
        store.start("%4", "%21", "direct")
        store.start("%22", ref, "federated")
        store.start("%22", "old#32", "again")
        store.start("other~%4", "%23", "unrelated")
        initial = store.start("", "%4", "anonymous")
        store.finish(initial.id, "ok")
        app = tmux_web.create_app(self.tmux, password="pw", session_secret="unit",
                terminal_factory=FakeTerminalFactory(), share_db=":memory:", calls_db=path,
                home_db=":memory:", fed_store=fed, remote_store=FakeRemoteStore(),
                remote_runner_factory=FakeSSHRunner)
        with TestClient(app) as client, patch.object(federation.FedTransport, "ping"), \
             patch.object(federation.FedTransport, "list_panes", return_value=[
                 dict(id=ref, pane_id="%4", number=32, pane_fingerprint=fingerprint)]):
            client.post("/login", data={"password":"pw"})
            hosts = client.get("/api/hosts?refresh=1").json()["hosts"]
            number = hosts[0]["panes"][0]["number"]
            def read(pane, **opts):
                res = client.get("/api/agents/calls", params=dict(pane=pane, **opts))
                self.assertEqual(res.status_code, 200, res.text)
                return res.json()["calls"]
            expected = ["anonymous", "again", "federated", "direct"]
            for route in ("%4", f"#{number}", ref, "old#32"):
                with self.subTest(pane=route):
                    rows = read(route)
                    self.assertEqual([c["question"] for c in rows], expected)
                    self.assertEqual([c["peer"] for c in rows], ["", "%22", "%22", "%21"])
                    self.assertEqual(rows[2]["child"], ref)
                    self.assertEqual(rows[2]["relation"], "parent")
                    self.assertEqual(rows[3]["relation"], "child")
                    self.assertEqual([c["question"] for c in read(route,limit=2)], expected[:2])
                    self.assertEqual([c["question"] for c in read(route,relations=True)], ["again", "direct"])
            self.tmux.panes[0]["pane_pid"] = "315"
            client.get("/api/hosts?refresh=1")
            self.assertEqual([c["question"] for c in read("%4")], ["anonymous", "direct"])
            self.assertEqual([c["question"] for c in read(ref)], ["again", "federated"])

    def test_history_never_follows_labels_ambiguous_or_stale_pairs(self):
        from tmuxweb import pane_aliases
        a = dict(id="ssh~%2", pane_pid="432", session="s", number=413)
        b = dict(id="fed~%2", pane_fingerprint=pane_aliases.fingerprint(a), number=32)
        hosts = [dict(kind="ssh",status="online",panes=[a]),
                 dict(kind="fed",status="online",prefix="old",panes=[b])]
        self.assertEqual(pane_aliases.history_ids(hosts, a["id"]), {a["id"],b["id"]})
        hosts[1]["stale"] = True
        self.assertEqual(pane_aliases.history_ids(hosts, a["id"]), {a["id"]})
        hosts[1]["stale"] = False
        hosts[0]["panes"].append(dict(a, id="other~%2"))
        self.assertEqual(pane_aliases.history_ids(hosts, b["id"]), {b["id"]})
        hosts[0]["panes"].pop()
        b.update(search_aliases=["#413"],pane_fingerprint="")
        self.assertEqual(pane_aliases.history_ids(hosts, a["id"]), {a["id"]})

    def test_file_review_needs_destination_browser_and_does_not_touch_pane(self):
        info = {"target":"%4", "requester":"remote#5", "operation":"read", "path":"some/file.txt"}
        created = self.client.post("/api/relay/file-reviews", json=info)
        self.assertEqual(created.status_code, 200, created.text)
        ident = created.json()["id"]
        decide = "/api/relay/file-reviews/" + ident
        self.assertEqual(TestClient(self.app).post(decide+"/acknowledged", json={}).status_code, 403)
        self.assertEqual(self.client.post(decide+"/acknowledged", json={}, headers={"Origin":"https://other.test"}).status_code, 403)
        pending = self.client.get("/api/relay/tasks").json()["items"]
        self.assertIn(ident, [row["id"] for row in pending])
        for unused in range(2):
            self.assertEqual(self.client.post(decide+"/declined", json={}).json()["task_stage"], "declined")
        self.assertEqual(self.client.post(decide+"/acknowledged", json={}).status_code, 409)
        result = self.client.get("/api/relay/results").json()
        self.assertEqual([row["id"] for row in result["items"]], [ident])
        self.assertFalse(self.tmux.sent or self.tmux.keys)

    def test_shared_mcp_rejects_missing_invalid_or_unknown_caller_before_delivery(self):
        catalogue = self.client.post("/mcp", json={"jsonrpc":"2.0", "id":1, "method":"tools/list"}).json()
        schemas = {tool["name"]: tool["inputSchema"] for tool in catalogue["result"]["tools"]}
        for name, content in (("send_agent", {"text":"test"}), ("ask_agent", {"question":"test"})):
            self.assertIn("caller", schemas[name]["required"])
            for extra in ({}, {"caller":None}, {"caller":32}, {"caller":"old##32"}, {"caller":"%99999"}):
                with self.subTest(name=name, extra=extra):
                    result = self.client.post("/mcp", json={"jsonrpc":"2.0", "id":1, "method":"tools/call",
                        "params":{"name":name, "arguments":dict(content, target="%4", **extra)}}).json()["result"]
                    self.assertTrue(result["isError"])
                    self.assertIn("old#32", result["content"][0]["text"])
        self.assertFalse(self.tmux.sent or self.tmux.keys)
        self.assertEqual(self.client.get("/api/agents/calls").json()["calls"], [])

    def test_mcp_notification_and_invalid_return_requests(self):
        import json
        def send(**options):
            args = {"target":"%4","text":"fixture notification",**options}
            return self.client.post("/mcp", json={"jsonrpc":"2.0","id":1,"method":"tools/call",
                                    "params":{"name":"send_agent","arguments":args}}).json()["result"]
        for options in ({"return_result":True},{"return_result":"false"},{"return_result":True,"submit":False}):
            self.assertTrue(send(**options)["isError"])
        self.assertFalse(self.tmux.sent)
        reply = send(return_result=False, caller="%4")
        self.assertFalse(reply["isError"])
        self.assertFalse(json.loads(reply["content"][0]["text"])["return_result"])
        self.assertEqual(self.tmux.sent, [("%4","fixture notification",True)])

    def test_chat_result_returns_to_original_agent_and_both_transcripts(self):
        self.check_result_return(via_mcp=False)

    def test_mcp_send_returns_final_result_to_original_agent_and_both_transcripts(self):
        self.check_result_return(via_mcp=True)

    def check_result_return(self, via_mcp):
        import json
        import re
        self.tmux.panes.append(dict(self.tmux.panes[0],id="%5",title="peer"))
        turns={"%4":[], "%5":[]}
        def transcript(pid,limit=200,refresh=False,pane=None):
            return {"pane":pid,"provider":"codex","session_id":"session"+pid,
                    "mtime":len(turns[pid]),"messages":turns[pid][-limit:]}
        self.tmux.transcript=transcript
        def send(pid,text,submit=True,pane=None):
            self.tmux.sent.append((pid,text,submit))
            stamp=time.time()
            turns[pid].append({"id":"q"+pid,"role":"user","text":text,"timestamp":stamp})
            if pid=="%5":
                marker=re.search(r"TMUXWEB_REPLY_[a-f0-9]{24}:",text)[0]
                turns[pid].append({"id":"answer","role":"assistant","text":marker+' "verified result"',"timestamp":stamp+0.01})
            return True
        self.tmux.send=send
        wakes = []
        def wake(pane):
            wakes.append(pane["sleep_session"])
            self.tmux.panes[0].pop("sleep_session")
            return {"phase":"awake"}
        self.tmux.wake_sleeping = wake
        with self.client as client:
            args = {"target":"%5","caller":"%4","text":"check","return_result":True}
            if via_mcp:
                rpc = client.post("/mcp", json={"jsonrpc":"2.0","id":1,"method":"tools/call",
                                  "params":{"name":"send_agent","arguments":args}}).json()["result"]
                self.assertFalse(rpc["isError"],rpc)
                receipt = json.loads(rpc["content"][0]["text"])
            else:
                response=client.post("/api/relay/message",json=dict(args,delegate=True,submit=True))
                self.assertEqual(response.status_code,200,response.text)
                receipt=response.json()
            self.assertTrue(receipt["return_result"])
            self.assertEqual(receipt["return_state"], "waiting")
            ident=receipt["call"]
            if via_mcp:
                self.tmux.panes[0]["sleep_session"] = "session%4"
            end=time.monotonic()+40
            while len(self.tmux.sent)<2 and time.monotonic()<end:
                time.sleep(.15)
            self.assertEqual([p for p,_,_ in self.tmux.sent],["%5","%4"])
            self.assertEqual(wakes, ["session%4"] if via_mcp else [])
            self.assertEqual(self.tmux.sent[-1][1],f"[TmuxWeb 委派结果 {ident}]\nverified result")
            for target in ("%4","%5"):
                data=client.get("/api/panes/"+target.replace("%","%25")+"/transcript?refresh=1").json()
                route=data["messages"][-1]["relay_return"]
                self.assertEqual((route["id"],route["body"]),(ident,"verified result"))
            self.assertEqual(client.get("/api/agents/calls/"+ident).json()["return_state"],"received")

    def test_an_ask_records_a_parent_child_edge(self):
        """真正的 relay ask 走完要留下一条 ok 记录，别人问的也算。"""
        self.tmux.auto_reply = "子 agent 的回答"
        response = self.client.post("/api/relay/ask", json={
            "target": "%4", "question": "看一下磁盘", "timeout": 10,
            "source": "unit-test", "caller": "%99"})
        self.assertEqual(response.status_code, 200, response.text)
        call_id = response.json()["call"]
        self.assertTrue(call_id)

        calls = self.client.get("/api/agents/calls", params={"pane": "%99"}).json()["calls"]
        self.assertEqual(len(calls), 1)
        self.assertEqual(calls[0]["status"], "ok")
        self.assertEqual(calls[0]["parent"], "%99")
        self.assertEqual(calls[0]["child"], "%4")

        detail = self.client.get(f"/api/agents/calls/{call_id}").json()
        self.assertEqual(detail["reply"], "子 agent 的回答")
        self.assertEqual(detail["question"], "看一下磁盘")

        wire = self.tmux.sent[-1][1]
        turn = {"id":"incoming","role":"user","timestamp":detail["created"]+1,"text":wire}
        transcript = {"provider":"codex","session_id":"session","mtime":1,"messages":[turn]}
        with patch.object(self.tmux, "transcript", return_value=transcript):
            turn["text"] = wire.replace("看一下磁盘", "改写的问题")
            item = self.client.get("/api/panes/%254/transcript?refresh=1").json()["messages"][0]
            self.assertNotIn("relay_receipt", item)
            turn["text"] = wire
            item = self.client.get("/api/panes/%254/transcript?refresh=1").json()["messages"][0]
            self.assertEqual(item["relay_receipt"]["id"], call_id)
            self.assertEqual(item["relay_receipt"]["parent"], "%99")
            context = self.client.get(f"/api/panes/%254/relay-context/{call_id}?side=received").json()
            self.assertEqual(context["anchor"]["id"], "incoming")

        tree = self.client.get("/api/agents/tree", params={"pane": "%99"}).json()
        self.assertEqual(tree["children"][0]["child"], "%4")

    def test_worker_confirms_message_before_receiver_opens_chat(self):
        text = "[#99 → #4] review"
        sent = self.client.post("/api/relay/message", json={"target":"%4","caller":"%99","text":text}).json()
        stamp = time.time()
        data = {"session_id":"s","mtime":1,"messages":[{"id":"turn","text":text,"role":"user","timestamp":stamp}]}
        with patch.object(self.tmux, "transcript", return_value=data), self.client:
            deadline = time.monotonic()+12
            while time.monotonic()<deadline:
                item = self.client.get("/api/agents/calls/"+sent["call"]).json()
                if item.get("received_at"):
                    break
                time.sleep(.1)
            self.assertEqual(item.get("received_at"), stamp)
            received = self.client.get("/api/panes/%254/transcript").json()["messages"][0]
            self.assertEqual(received["relay_receipt"], {"id":sent["call"], "child":"%4", "parent":"%99"})
            self.assertEqual(self.tmux.sent, [("%4",text,True)])

    def test_a_failed_ask_is_recorded_as_an_error_not_dropped(self):
        response = self.client.post("/api/relay/ask", json={
            "target": "#9999", "question": "hi", "timeout": 5, "caller": "%99"})
        self.assertEqual(response.status_code, 404)
        calls = self.client.get("/api/agents/calls", params={"pane": "%99"}).json()["calls"]
        self.assertEqual(calls, [], "连目标都解析不了时不该假装有一条在跑")

    def test_unknown_call_and_missing_pane(self):
        self.assertEqual(self.client.get("/api/agents/calls/nope").status_code, 404)
        self.assertEqual(self.client.get("/api/agents/tree").status_code, 422)

    def test_the_panel_is_wired_into_the_console(self):
        page = self.client.get("/").text
        self.assertIn('id="agents-panel"', page)
        self.assertIn('id="agents-button"', page)
        self.assertIn('id="agents-close"', page)
        module = self.client.get("/assets/agents-panel.js").text
        for marker in ("/api/agents/calls?pane=", "ag-dot", "open: () => setOpen(true)",
                       "CSS.escape", "在等回复"):
            self.assertIn(marker, module)
        app = self.client.get("/assets/console-app.js").text
        self.assertIn("TmuxAgents.mount({getPane:()=>state.selected", app)
        css = self.client.get("/assets/console.css").text
        self.assertIn(".agents-panel{position:fixed", css)


if __name__ == "__main__":
    unittest.main()
