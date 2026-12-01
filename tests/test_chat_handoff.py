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
