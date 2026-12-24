"""持久排队：存储语义 + worker（空闲才发、忙就等、steer 先中断）。"""
import asyncio
import os
import sys
import sqlite3
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from tmuxweb import message_queue
import tmux_web
from fastapi.testclient import TestClient

from tests.test_tmux_web import FakeRemoteStore, FakeSSHRunner, FakeTerminalFactory, FakeTmux


class QueueStoreTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.store = message_queue.QueueStore(str(Path(self.tmp.name) / "q.db"))
        self.addCleanup(self.store.close)

    def test_dispatch_boundary_survives_crash_and_prevents_parallel_paste(self):
        other = message_queue.QueueStore(self.store.path)
        self.addCleanup(other.close)
        first = self.store.add("%4", "once", pane_pid="12", session="thread")
        second = self.store.add("%4", "then")
        claim = self.store.claim_next("%4")
        self.assertIsNone(other.claim_next("%4"))
        self.assertEqual((claim.pane_pid, claim.session), ("12", "thread"))
        self.assertTrue(self.store.begin_dispatch(claim))
        self.assertFalse(other.begin_dispatch(claim))
        self.assertFalse(other.cancel(first.id))
        other.reset_inflight()
        self.assertTrue(other.get(first.id).as_dict()["uncertain"])
        self.assertEqual(other.claim_next("%4").id, second.id)
        self.assertTrue(other.cancel(first.id))

    def test_cancel_and_lost_claim_block_dispatch(self):
        item = self.store.add("%4", "stop")
        self.assertFalse(self.store.set_mode(item.id, "steer", "%5"))
        self.assertIsNone(self.store.claim_next("%4", item.id, "steer"))
        claim = self.store.claim_next("%4")
        self.store.reset_inflight()
        new = self.store.claim_next("%4")
        self.assertFalse(self.store.begin_dispatch(claim))
        self.store.finish(item.id, "sent", "", claim.attempts)
        self.store.retry_later(item.id, "late", claim.attempts)
        self.assertTrue(self.store.cancel(item.id))
        self.assertFalse(self.store.begin_dispatch(new))
        self.store.finish(item.id, "sent")
        self.assertEqual(self.store.get(item.id).state, "cancelled")

    def test_legacy_sending_is_ambiguous(self):
        path = str(Path(self.tmp.name)/"legacy.db")
        with sqlite3.connect(path) as db:
            db.execute("CREATE TABLE pane_queue (id,pane,text,submit,mode,state,attempts,created,updated,error)")
            db.execute("INSERT INTO pane_queue VALUES ('x','%4','msg',1,'queue','sending',1,2,3,'')")
        store = message_queue.QueueStore(path)
        self.addCleanup(store.close)
        store.reset_inflight()
        self.assertTrue(store.get("x").as_dict()["uncertain"])
        self.assertFalse(store.panes_with_pending())

    def test_items_survive_a_reopen(self):
        item = self.store.add("%4", "边跑边排队", submit=True, mode="queue")
        reopened = message_queue.QueueStore(self.store.path)
        self.addCleanup(reopened.close)
        self.assertEqual([entry.text for entry in reopened.list("%4")], ["边跑边排队"])
        self.assertEqual(reopened.get(item.id).state, "pending")

    def test_claim_marks_sending_and_finish_sends_it(self):
        item = self.store.add("%4", "hello")
        claimed = self.store.claim_next("%4")
        self.assertEqual(claimed.id, item.id)
        self.assertEqual(claimed.state, "sending")
        self.assertEqual(claimed.attempts, 1)
        self.assertIsNone(self.store.claim_next("%4"), "同一条不能被领两次")
        self.store.finish(item.id, "sent")
        self.assertEqual(self.store.list("%4"), [], "发完就从待发列表里消失")
        self.assertEqual(self.store.list("%4", include_done=True)[0].state, "sent")

    def test_cancel_leaves_sent_items_alone(self):
        item = self.store.add("%4", "x")
        self.assertTrue(self.store.cancel(item.id))
        self.assertFalse(self.store.cancel(item.id), "已经取消过的不再动")
        done = self.store.add("%4", "y")
        self.store.claim_next("%4")
        self.store.finish(done.id, "sent")
        self.assertFalse(self.store.cancel(done.id))

    def test_restart_puts_inflight_items_back(self):
        item = self.store.add("%4", "半路挂了的")
        self.store.claim_next("%4")
        self.assertEqual(self.store.reset_inflight(), 1)
        self.assertEqual(self.store.get(item.id).state, "pending")

    def test_attempts_are_capped_then_it_fails(self):
        item = self.store.add("%4", "一直发不出去")
        for _ in range(message_queue.MAX_ATTEMPTS):
            claimed = self.store.claim_next("%4")
            self.assertIsNotNone(claimed)
            self.store.retry_later(claimed.id, "boom")
        self.assertIsNone(self.store.claim_next("%4"), "用尽尝试次数就不该再被领")
        self.assertEqual(self.store.get(item.id).state, "failed")
        self.assertIn("boom", self.store.get(item.id).error)

    def test_empty_text_and_unknown_mode_are_rejected(self):
        with self.assertRaises(ValueError):
            self.store.add("%4", "   ")
        with self.assertRaises(ValueError):
            self.store.add("%4", "x", mode="teleport")


class QueueWorkerTests(unittest.TestCase):
    """真的把 app 跑起来（startup 会拉起 worker），看它有没有按时把消息送出去。"""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.tmux = FakeTmux()
        self.app = tmux_web.create_app(
            self.tmux, password="unit-test-admin-password", session_secret="test-secret",
            terminal_factory=FakeTerminalFactory(), share_db=":memory:",
            queue_db=str(Path(self.tmp.name) / "queue.db"),
            remote_store=FakeRemoteStore(), remote_runner_factory=FakeSSHRunner)

    def start(self):
        client = TestClient(self.app)
        client.__enter__()                       # startup: 重置 sending + 起 worker
        self.addCleanup(lambda: client.__exit__(None, None, None))
        client.post("/login", data={"password": "unit-test-admin-password"},
                    follow_redirects=False)
        return client

    def wait_for(self, predicate, timeout=8.0):
        deadline = time.time() + timeout
        while time.time() < deadline:
            if predicate():
                return True
            time.sleep(0.2)
        return False

    def test_failure_after_dispatch_not_retried(self):
        client = self.start()
        with mock.patch.object(self.tmux, "send", side_effect=OSError("ack lost")) as send:
            queue = "/api/panes/%254/queue"
            client.post(queue, json={"text": "first"})
            client.post(queue, json={"text": "second", "mode": "steer"})
            def done():
                return all(row["uncertain"] for row in client.get(queue).json()["items"])
            self.assertTrue(self.wait_for(done))
            self.assertEqual(send.call_count, 2)
            self.assertEqual([k for _,k in self.tmux.keys], ["Escape"])

    def test_shared_codex_steer_pins_turn_without_pressing_escape(self):
        client = self.start()
        self.tmux.panes[0].update(provider="codex", command="codex", pane_pid="123")
        with mock.patch("tmux_web.shared_codex", return_value=True), mock.patch(
                "chat_ipc.query", return_value={"session":"sid", "turn":"turn1"}), mock.patch.object(
                self.tmux, "send", return_value=True) as send:
            response = client.post("/api/panes/%254/queue", json={"text":"steer", "mode":"steer"})
            self.assertEqual(response.status_code, 200, response.text)
            self.assertTrue(self.wait_for(lambda: send.called))
            self.assertEqual(send.call_args.kwargs["pane"]["shared_turn"], "turn1")
            self.assertEqual(send.call_args.kwargs["pane"]["shared_session"], "sid")
            self.assertFalse(self.tmux.keys)

    def test_unsubmitted_paste_finishes_without_replaying_the_message(self):
        client = self.start()
        with mock.patch.object(self.tmux, "send", return_value=False) as send:
            item = client.post("/api/panes/%254/queue", json={"text": "fixture", "mode": "steer"}).json()["item"]
            path = Path(self.tmp.name) / "queue.db"
            with sqlite3.connect(path) as db:
                def result():
                    return db.execute("select state,attempts from pane_queue where id=?", (item["id"],)).fetchone()
                self.assertTrue(self.wait_for(lambda: result()[0] == "failed"))
                self.assertEqual(result(), ("failed", 1))
            send.assert_called_once()
            wrong = client.delete(f"/api/panes/%255/queue/{item['id']}")
            self.assertEqual(wrong.status_code, 404)
            visible = client.get("/api/panes/%254/queue").json()["items"]
            self.assertEqual([row["id"] for row in visible], [item["id"]])
            removed = client.delete(f"/api/panes/%254/queue/{item['id']}")
            self.assertEqual(removed.status_code, 200)
            self.assertEqual(client.get("/api/panes/%254/queue").json()["items"], [])
            send.assert_called_once()

    def test_an_idle_pane_gets_the_queued_message(self):
        client = self.start()
        response = client.post("/api/panes/%254/queue", json={"text": "排队的一条"})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["pending"], 1)
        self.assertTrue(self.wait_for(lambda: self.tmux.sent and self.tmux.sent[-1][1] == "排队的一条"),
                        self.tmux.sent)
        self.assertTrue(self.wait_for(
            lambda: client.get("/api/panes/%254/queue").json()["items"] == []))

    def test_a_busy_pane_holds_the_message_until_it_is_done(self):
        client = self.start()
        busy = mock.patch.object(tmux_web.agent_status, "status_for_pane",
                                 return_value=tmux_web.agent_status.BUSY)
        with busy:
            client.post("/api/panes/%254/queue", json={"text": "等它跑完"})
            time.sleep(3.2)                      # worker 至少扫过一轮
            self.assertEqual([text for _pane, text, _submit in self.tmux.sent], [],
                             "忙的时候不能往里塞")
            items = client.get("/api/panes/%254/queue").json()["items"]
            self.assertEqual([item["state"] for item in items], ["pending"])
        self.assertTrue(self.wait_for(lambda: self.tmux.sent and self.tmux.sent[-1][1] == "等它跑完"),
                        self.tmux.sent)

    def test_steer_interrupts_first(self):
        client = self.start()
        client.post("/api/panes/%254/queue", json={"text": "别干了，改成这个", "mode": "steer"})
        self.assertTrue(self.wait_for(lambda: bool(self.tmux.sent)), self.tmux.sent)
        self.assertTrue(self.tmux.keys, "steer 必须先按中断键")
        self.assertIn("Escape", [key for _pane, key in self.tmux.keys])

    def test_steering_kimi_uses_its_own_key_and_keeps_the_turn(self):
        client = self.start()
        self.tmux.panes[0]["provider"] = self.tmux.panes[0]["command"] = "kimi"
        client.post("/api/panes/%254/queue", json={"text": "顺便看下日志", "mode": "steer"})
        self.assertTrue(self.wait_for(lambda: len(self.tmux.keys) >= 2), self.tmux.keys)
        self.assertEqual([key for _pane, key in self.tmux.keys], ["C-s", "Enter"])
        self.assertEqual([(text, submit) for _pane, text, submit in self.tmux.sent], [("顺便看下日志", False)])
        self.assertTrue(self.wait_for(lambda: client.get("/api/panes/%254/queue").json()["items"] == []))

    KIMI_QUEUE = ("• 正在生成音频脚本\n\n" + "─" * 40 + "\n"
                  "  ❯ tts 也用高端一些的模型\n  ❯ 再检查一下语速\n"
                  "  ↑ to edit · %s\n" + "─" * 40 + "\n> \n")

    def test_kimi_own_queue_is_read_off_its_screen(self):
        from providers import kimi_screen
        screen = self.KIMI_QUEUE % "ctrl-s to steer immediately"
        self.assertEqual(kimi_screen.native_queue(screen),
                         {"items": ["tts 也用高端一些的模型", "再检查一下语速"], "steer": True})
        self.assertFalse(kimi_screen.native_queue(self.KIMI_QUEUE % "will send after current task")["steer"])
        self.assertTrue(kimi_screen.native_queue(screen.replace("  ↑ to edit", "  3 queued · ↑ to edit"))["steer"])
        # A reply that only quotes the hint, with no queue block above it, is not a queue.
        self.assertIsNone(kimi_screen.native_queue("说明：\n  ❯ 示例\n  ↑ to edit · ctrl-s to steer immediately\n"))
        self.assertIsNone(kimi_screen.native_queue("codex screen\n› Ask Codex"))

    def test_lightning_on_kimi_own_queue_presses_its_steer_key(self):
        client = self.start()
        self.tmux.panes[0]["provider"] = self.tmux.panes[0]["command"] = "kimi"
        waiting = self.KIMI_QUEUE % "will send after current task"
        self.tmux.capture = lambda pane_id, history=500, pane=None, visible_only=False: waiting
        listed = client.get("/api/panes/%254/queue").json()
        self.assertEqual(listed["native"], {"items": ["tts 也用高端一些的模型", "再检查一下语速"], "steer": False})
        self.assertEqual(client.post("/api/panes/%254/queue/native/steer").status_code, 409)
        self.assertEqual(self.tmux.keys, [])
        waiting = self.KIMI_QUEUE % "ctrl-s to steer immediately"
        self.assertEqual(client.post("/api/panes/%254/queue/native/steer").json(), {"sent": 2})
        self.assertEqual([key for _pane, key in self.tmux.keys], ["C-s"])
        # Another harness has no such queue: nothing is read and nothing is pressed.
        self.tmux.panes[0]["provider"] = self.tmux.panes[0]["command"] = "codex"
        self.assertNotIn("native", client.get("/api/panes/%254/queue").json())
        self.assertEqual(client.post("/api/panes/%254/queue/native/steer").status_code, 409)

    def test_the_api_refuses_empty_text_and_bad_mode(self):
        client = self.start()
        self.assertEqual(client.post("/api/panes/%254/queue", json={"text": "  "}).status_code, 422)
        self.assertEqual(client.post("/api/panes/%254/queue",
                                     json={"text": "x", "mode": "teleport"}).status_code, 422)

    def test_cancelling_removes_it_from_the_queue(self):
        client = self.start()
        item_id = client.post("/api/panes/%254/queue", json={"text": "算了不发了"}).json()["item"]["id"]
        self.assertEqual(client.delete(f"/api/panes/%254/queue/{item_id}").status_code, 200)
        self.assertEqual(client.get("/api/panes/%254/queue").json()["items"], [])
        self.assertEqual(client.delete(f"/api/panes/%254/queue/{item_id}").status_code, 404)


if __name__ == "__main__":
    unittest.main()
