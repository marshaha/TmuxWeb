import unittest
import io
from urllib.error import URLError
from unittest.mock import patch

from fastapi.testclient import TestClient
from tmuxweb import chat_handoff
import chat_ipc
import federation
from tests.test_federation import federation_app, memory_stores
from tests.test_tmux_web import FakeTmux


def message(i, text, role="user"):
    return {"id":str(i), "role":role, "text":text}


class Fixture(FakeTmux):
    def __init__(self):
        super().__init__()
        self.panes = [dict(self.panes[0], id=id, pane_id=id, pane_pid=str(12000+i),
                           provider=provider, command=provider, session=provider)
                      for i,(id,provider) in enumerate((("%4","codex"),("%5","hermes")))]
        self.records = {"%4":[message(1, "保持接口兼容"),message(2, "编译通过", "assistant")],
                        "%5":[message(3, "已有目标记录"), message(30, "已有回复", "assistant")]}

    def transcript(self, pane_id, limit=200, refresh=False, pane=None):
        provider = self.validate_pane(pane_id)["provider"]
        return {"session_id":provider+"-session", "provider":provider, "messages":self.records[pane_id][-limit:]}


class HandoffTests(unittest.TestCase):
    def setUp(self):
        self.tmux = Fixture()
        self.client = TestClient(federation_app(self.tmux,*memory_stores()))
        self.client.post("/login",data={"password":"unit-test-admin-password"})
        self.addCleanup(self.client.close)

    def post(self, **extra):
        return self.client.post("/api/chat/handoff",json={"source":"%4","target":"%5","request":"检查波形",**extra})

    def test_draft_receipt_and_incremental_return(self):
        plan = self.post().json()
        self.assertEqual(plan["count"],2)
        self.assertFalse(plan["direct"])
        self.assertEqual(self.post(revision=plan["revision"],delivery="direct").status_code,409)
        draft=self.post(revision=plan["revision"],delivery="draft").json()
        self.assertFalse(self.tmux.sent)
        self.tmux.records["%5"].extend([message(4,draft["text"]),message(5,"发现复位时序问题","assistant")])
        self.tmux.records["%4"].append(message(6,"约束已更新"))
        delta=self.post().json()
        self.assertTrue(delta["incremental"])
        self.assertEqual(delta["count"],1)
        reverse=self.post(source="%5",target="%4").json()
        self.assertIn("检查波形",reverse["history"])
        self.assertIn("发现复位时序问题",reverse["history"])
        self.assertNotIn("保持接口兼容",reverse["history"])
        self.assertNotIn("已有目标记录",reverse["history"])
        self.assertEqual(self.post(revision=draft["revision"],delivery="draft").status_code,409)
        self.assertEqual(self.client.post("/api/panes/%254/input",json={"text":draft["text"]}).status_code,409)
        self.assertEqual(self.client.post("/api/panes/%255/input",json={"text":draft["text"]+"x"}).status_code,409)
        self.assertFalse(self.tmux.sent)
        self.assertEqual(self.client.post("/api/panes/%255/input",json={"text":draft["text"]}).status_code,200)
        self.assertEqual(self.client.post("/api/panes/%255/input",json={"text":draft["text"]}).status_code,409)
        self.assertEqual(self.tmux.sent,[("%5",draft["text"],True)])

    def test_federated_delivery_does_not_retry_after_lost_write_response(self):
        peer=federation.FedClient("http://primary.invalid","http://secondary.invalid","dummy")
        attempts=[]
        def exchange(req, **kwargs):
            attempts.append((req.get_method(),req.host))
            if req.get_method()=="GET" and req.host=="secondary.invalid":
                return io.BytesIO(b'{"ok":true}')
            raise URLError("connection closed")
        with patch("federation.urllib.request.urlopen",side_effect=exchange), self.assertRaises(federation.FederationError):
            peer.input("%5",chat_handoff.PREFIX+"fixture")
        self.assertEqual(attempts,[("GET","primary.invalid"),("GET","secondary.invalid"),("POST","secondary.invalid")])

    def test_budget_and_roles(self):
        self.tmux.records["%4"]=[message(1,"始"*6000),message(2,"内部内容","tool"),message(3,"最近结果","assistant")]
        p=self.post().json()
        self.assertTrue(p["limited"])
        self.assertIn("最近结果",p["history"])
        self.assertNotIn("内部内容",p["text"])
        self.assertLessEqual(len(p["history"].encode()),chat_handoff.LIMIT)

    def test_managed_delivery_revalidates_and_deduplicates(self):
        self.tmux.panes[1].update(provider="claude",command="claude")
        self.tmux.records["%5"] = []
        class Owner:
            session="claude-session"
        owner=Owner()
        received=[]
        def query(pid,pane,action,provider):
            if "binding" in action:
                return {"handoff":1,"session":owner.session}
            def send(text):
                received.append(text)
                return {"status":"submitted"}
            return chat_ipc.deliver_handoff(owner,action,send)
        with patch.object(chat_ipc,"available",side_effect=lambda pid,p:pid=="12001" and p=="claude"),patch.object(chat_ipc,"query",side_effect=query):
            p=self.post().json()
            self.assertTrue(p["direct"])
            self.assertEqual(received,[])
            for _ in range(2):
                self.assertTrue(self.post(revision=p["revision"],delivery="direct").json()["submitted"])
            owner.session="different"
            self.assertEqual(self.post(revision=p["revision"],delivery="direct").status_code,409)
        self.assertEqual(received,[p["text"]])

    def demand(self):
        before=len(self.tmux.sent)
        import re
        plan=self.post(mode="demand").json()
        token=re.search(r"thx_[0-9a-f]{48}",plan["text"])[0]
        args=dict(caller="%5",grant=token)
        self.assertTrue(self.lookup(args)["isError"])
        draft=self.post(mode="demand",revision=plan["revision"],delivery="draft")
        self.assertEqual(draft.status_code,200,draft.text)
        self.assertTrue(self.lookup(args)["isError"])
        sent=self.client.post("/api/panes/%255/input",json={"text":draft.json()["text"]})
        self.assertEqual(sent.status_code,200,sent.text)
        self.assertEqual([row[0] for row in self.tmux.sent[before:]],["%5"])
        return args,plan

    def lookup(self,args,name="handoff_context"):
        return self.client.post("/mcp",json={"id":1,"method":"tools/call","params":{
            "name":name,"arguments":args}}).json()["result"]

    def test_demand_bound_frozen_paged_and_revocable(self):
        import json
        self.tmux.records["%4"]=[message(i,"波形"+str(i)) for i in range(650)]
        self.tmux.records["%4"][2]=message(2,"中"*18000)
        args,plan=self.demand()
        self.assertEqual(plan["snapshot_count"],650)
        self.tmux.records["%4"].append(message(650,"after grant"))
        self.assertFalse(self.lookup(args)["isError"])
        self.assertTrue(self.lookup(dict(args,caller="%4"))["isError"])
        self.assertTrue(self.lookup(dict(args,grant="thx_"+"a"*48))["isError"])
        self.assertTrue(self.lookup(dict(args,offset=-1),"handoff_read")["isError"])
        def query(name,**kw):
            result=self.lookup(dict(args,**kw),name)
            self.assertFalse(result["isError"],result)
            return json.loads(result["content"][0]["text"])
        self.assertEqual(query("handoff_search",query="波形649")["items"][0]["index"],649)
        self.assertFalse(query("handoff_search",query="after grant")["items"])
        more={"offset":2}
        text=""
        while more and more["offset"]==2:
            page=query("handoff_read",limit=1,**more)
            text+=page["items"][0]["text"]
            more=page["next"]
        self.assertEqual(text,"中"*18000)
        with patch.object(self.tmux,"transcript",return_value={"provider":"hermes","session_id":"other"}):
            self.assertTrue(self.lookup(args)["isError"])
        self.assertEqual(self.client.delete("/api/chat/handoff/grants/"+plan["revision"]).status_code,200)
        self.assertTrue(self.lookup(args)["isError"])

    def test_demand_expiry_and_source_change(self):
        from tmuxweb import handoff_context
        preview=self.post(mode="demand").json()
        self.tmux.records["%4"].append(message(999,"changed"))
        self.assertEqual(self.post(mode="demand",delivery="draft",revision=preview["revision"]).status_code,409)
        args,_=self.demand()
        with patch.object(handoff_context,"TTL",0):
            later,_=self.demand()
            self.assertTrue(self.lookup(later)["isError"])
        self.assertFalse(self.lookup(args)["isError"])

    def test_smart_explicit_consent_and_single_charge(self):
        import json
        config={"test":{"model":"small","url":"https://example.invalid/v1/chat/completions","key_env":"TEST_KEY"}}
        values=dict(mode="smart",model="test")
        self.tmux.records["%4"].append(message(7,"token=private-value"))
        with patch.dict("os.environ",{"TMUXWEB_HANDOFF_MODELS":json.dumps(config),"TEST_KEY":"dummy"}), \
                patch("urllib.request.build_opener") as opener:
            self.assertEqual(self.post(**values).status_code,422)
            self.assertFalse(opener.called)
            values["consent"]=True
            response=opener.return_value.open.return_value.__enter__.return_value
            response.read.return_value=b'{"choices":[{"message":{"content":"summary"}}]}'
            plan=self.post(**values).json()
            self.assertEqual(plan["history"],"summary")
            self.assertNotIn(b"private-value",opener.return_value.open.call_args[0][0].data)
            result=self.post(**values,revision=plan["revision"],delivery="draft")
            self.assertEqual(result.status_code,200,result.text)
            self.assertNotIn("thx_",result.json()["text"])
            self.assertEqual(opener.return_value.open.call_count,1)

    def test_default_flash_uses_operator_route_once_and_keeps_credentials_private(self):
        from tmuxweb.handoff_context import DEFAULT_ALIAS
        with patch("plugins.translate.provider.default_route", return_value={"key":"never-export"}), \
                patch("plugins.translate.provider.call",return_value="## 完成项\n编译通过") as model:
            options = self.client.get("/api/chat/handoff/options?source=%254")
            self.assertNotIn("never-export",options.text)
            self.assertEqual(options.json()["models"][0]["id"],DEFAULT_ALIAS)
            self.assertEqual(self.post(mode="smart").status_code,422)
            model.assert_not_called()
            args = dict(mode="smart",consent=True)
            result = self.post(**args)
            self.assertEqual(result.status_code,200,result.text)
            plan = result.json()
            self.assertIn("# handover.md",plan["text"])
            self.assertIn("编译通过",model.call_args.args[1]["messages"][1]["content"])
            self.assertEqual(model.call_args.args[1]["model"],"deepseek-flash")
            self.assertEqual(self.post(**args,delivery="draft",revision=plan["revision"]).status_code,200)
            model.assert_awaited_once()
            self.assertFalse(self.tmux.sent)

    def test_compression_relay_only_selected_bot_once(self):
        self.tmux.panes.append(dict(self.tmux.panes[0], id="%6", pane_id="%6", pane_pid="12006",
                                   provider="kimi", command="kimi", bot_chat="test/chat"))
        self.tmux.records["%6"]=[message(8,"hello")]
        self.tmux.records["%4"].append(message(9,"token=no-export"))
        args=dict(mode="harness",compressor="%6")
        with patch("relay.ask",return_value={"reply":"## 接力\n继续测试","elapsed":1}) as ask:
            self.assertEqual(self.post(**args).status_code,422)
            for bad in ("%4","%5",""):
                self.assertEqual(self.post(mode="harness",compressor=bad,consent=True).status_code,422)
            args["consent"]=True
            self.tmux.panes[-1]["provider"]="codex"
            self.assertEqual(self.post(**args).status_code,422)
            ask.assert_not_called()
            self.tmux.panes[-1]["provider"]="kimi"
            result=self.post(**args)
            self.assertEqual(result.status_code,200,result.text)
            plan=result.json()
            self.assertIn("继续测试",plan["history"])
            self.assertEqual(ask.call_args.args[1],"%6")
            self.assertIn("编译通过",ask.call_args.args[2])
            self.assertNotIn("no-export",ask.call_args.args[2])
            self.assertFalse(ask.call_args.kwargs["force"])
            self.assertEqual(self.post(**args,delivery="draft",revision=plan["revision"]).status_code,200)
            ask.assert_called_once()
            self.assertFalse(self.tmux.sent)

    def test_busy_compressor_never_forces_or_falls_back(self):
        import relay
        self.tmux.panes.append(dict(self.tmux.panes[0], id="%6", pane_id="%6", pane_pid="12006",
                                   provider="kimi", command="kimi"))
        self.tmux.records["%6"]=[message(8,"hello")]
        with patch("relay.ask",side_effect=relay.RelayBusy("no")) as ask, \
                patch("plugins.translate.provider.call") as model:
            result=self.post(mode="harness",compressor="%6",consent=True)
            self.assertEqual(result.status_code,409,result.text)
            ask.assert_called_once()
            model.assert_not_called()
            self.assertFalse(self.tmux.sent)

    def test_stdio_binds_caller(self):
        import mcp_relay
        with patch.dict("os.environ",{"TMUXWEB_CALLER":"%5"}), patch.object(mcp_relay,"request") as call:
            relay=mcp_relay.RelayTools()
            relay.dispatch("handoff_read",{"grant":"thx_"+"a"*48})
            self.assertEqual(call.call_args[0][1]["arguments"]["caller"],"%5")
            with self.assertRaises(ValueError):
                relay.dispatch("handoff_context",{"caller":"%4"})

    def test_large_snapshot_is_bounded_and_restart_forgets_grants(self):
        from tmuxweb import handoff_context as hc
        rows,limited=hc.history(b"key",{"messages":[message(i,"中"*50000) for i in range(75)]})
        self.assertTrue(limited)
        self.assertLessEqual(sum(len(m["text"].encode()) for m in rows),hc.MAX_HISTORY)
        args,plan=self.demand()
        self.assertTrue(chat_handoff.requires_grant(plan["text"]))
        with self.assertRaises(ValueError):
            hc.Grants().access(args["grant"])

    def test_failed_submit_does_not_authorize_access(self):
        import re
        plan=self.post(mode="demand").json()
        draft=self.post(mode="demand",revision=plan["revision"],delivery="draft").json()
        with patch.object(self.tmux,"send",return_value=False):
            res=self.client.post("/api/panes/%255/input",json={"text":draft["text"]})
            self.assertFalse(res.json()["submitted"])
        self.assertTrue(self.lookup({"caller":"%5","grant":re.search(r"thx_[0-9a-f]{48}",plan["text"])[0]})["isError"])

    def test_smart_errors_do_not_fall_back_to_sharing_history(self):
        import json
        config={"test":{"model":"small","url":"https://example.invalid/v1/chat/completions","key_env":"TEST_KEY"}}
        with patch.dict("os.environ",{"TMUXWEB_HANDOFF_MODELS":json.dumps(config),"TEST_KEY":"private-key"}), \
                patch("urllib.request.build_opener", side_effect=OSError("private-key")):
            response=self.post(mode="smart",model="test",consent=True)
            self.assertEqual(response.status_code,422)
            self.assertNotIn("private-key",response.text)
            self.assertEqual(self.tmux.sent,[])
            self.assertEqual(self.client.get("/api/chat/handoff/options?source=%254").json()["grants"],[])
