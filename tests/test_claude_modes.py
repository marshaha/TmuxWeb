import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

import claude_chat
import claude_hook
from tmuxweb import agent_catalog, claude_modes
from tests import test_tmux_web


class ClaudeBridgeTests(unittest.TestCase):
    def test_only_one_outstanding_main_call_can_be_answered(self):
        with tempfile.TemporaryDirectory() as d:
            config = Path(d)/".claude"
            path = config/"projects"/"work"/"fixture.jsonl"
            path.parent.mkdir(parents=True)
            tool = {"type":"tool_use","name":"Bash","input":{"command":"echo x"},"id":"one"}
            event = {"hook_event_name":"PermissionRequest","session_id":"fixture","prompt_id":"p",
                     "transcript_path":str(path),"tool_name":"Bash","tool_input":tool["input"]}
            def write(role, block, **extra):
                with path.open("a") as f:
                    print(json.dumps(dict(sessionId="fixture", type=role,
                                          message={"content":[block]}, **extra)), file=f)
            write("assistant", tool)
            self.assertEqual(claude_hook.matching_call(event, config), "one")
            for invalid in ({"agent_id":"sub"}, {"session_id":"sibling"}, {"prompt_id":""},
                            {"tool_input":{"command":"other"}}, {"tool_name":"ExitPlanMode"}):
                self.assertIsNone(claude_hook.matching_call(dict(event, **invalid), config))
            write("assistant", dict(tool, id="sub"), isSidechain=True)
            self.assertEqual(claude_hook.matching_call(event, config), "one")
            write("assistant", dict(tool, id="two"))
            self.assertIsNone(claude_hook.matching_call(event, config))
            write("user", {"type":"tool_result","tool_use_id":"one"})
            self.assertEqual(claude_hook.matching_call(event, config), "two")
            write("user", {"type":"text","text":"next prompt"})
            self.assertIsNone(claude_hook.matching_call(event, config))

    def test_launch_injection_and_mode_round_trip(self):
        args = ["/bin/claude","--model","sonnet","--permission-mode","default"]
        native = agent_catalog.claude_native_command(args)
        self.assertIn("PermissionRequest", native[2])
        self.assertEqual(agent_catalog.claude_native_command(native), native)
        self.assertNotIn("claude_hook.py", agent_catalog.session_shell(args, False, remote=True))
        with patch("tmuxweb.hibernation.enabled", return_value=True):
            self.assertEqual(claude_modes.split_launch(native), ("native", args))
            other = claude_modes.launch("structured", args)
            self.assertEqual(other[:2], [sys.executable, claude_modes.WRAPPER])
            self.assertEqual(claude_modes.split_launch(other), ("structured", args))
            self.assertEqual(claude_modes.launch("native", args), native)
            for flags in (["--settings","custom.json"], ["--settings=custom.json"], ["--print"], ["-p"]):
                self.assertEqual(agent_catalog.claude_native_command(args+flags), args+flags)
                self.assertIsNone(claude_modes.split_launch(args+flags))
            self.assertIsNone(claude_modes.split_launch(args+["do not replay"]))

    def test_switch_reservation_and_background_work(self):
        owner = claude_chat.Owner()
        def send(action):
            return owner.handle(action, lambda frame: self.fail("unexpected input"))
        owner.receive({"type":"system","subtype":"task_started","task_id":"task"}, None)
        self.assertEqual(send({"mode_status":True})["status"], "busy")
        owner.receive({"type":"system","subtype":"task_notification","task_id":"task"}, None)
        self.assertEqual(send({"reserve_switch":"different"})["status"], "stale")
        self.assertEqual(send({"reserve_switch":owner.session})["status"], "idle")
        self.assertEqual(send({"prompt":"do not send"})["status"], "busy")


class ClaudeModeApiTests(unittest.TestCase):
    def setUp(self):
        self.app = test_tmux_web.TmuxWebTests()
        self.app.setUp()
        self.addCleanup(self.app.doCleanups)
        self.pane = self.app.tmux.panes[0]
        self.pane.update(provider="claude",command="claude",sleep_owner="claude",pane_pid="601")
        self.client = self.app.client
        self.url = "/api/panes/%254/claude-mode"
        self.body = {"mode":"structured","child":123,"session":"captured-thread"}
        self.current = dict(phase="awake",session="captured-thread",child=123,claude_mode="native")

    def test_reject_stale_remote_cross_site_and_busy(self):
        self.assertEqual(self.client.post(self.url,json=self.body).status_code, 401)
        self.app.login()
        with patch("tmux_web.sleep_owner.exchange",return_value=self.current) as rpc:
            self.assertEqual(self.client.post(self.url,json=self.body,headers={"Sec-Fetch-Site":"cross-site"}).status_code,403)
            self.assertEqual(self.client.get("/api/panes/0123456789abcdef~%254/claude-mode").status_code,409)
            rpc.assert_not_called()
            self.assertEqual(self.client.get(self.url).json()["mode"],"native")
            for diff in ({"child":456},{"session":"stale"},{"mode":"native"},{"mode":"arbitrary"}):
                self.assertEqual(self.client.post(self.url,json=dict(self.body,**diff)).status_code,409)
            self.assertTrue(all(c.args[1]=="claude-mode" for c in rpc.call_args_list))
            self.assertEqual(self.client.post(self.url,json=self.body).status_code,409)
            self.assertEqual(rpc.call_args.args[1],"to-structured")

    def test_verified_restart_and_native_endpoint(self):
        self.app.login()
        after = dict(self.current, child=789, claude_mode="structured")
        with patch("tmux_web.sleep_owner.exchange", side_effect=[
                self.current,dict(after,phase="parking"),dict(after,phase="restoring"),after]) as rpc, patch(
                "tmux_web.claude_interface_ready", return_value=True):
            answer = self.client.post(self.url,json=self.body)
            self.assertEqual(answer.status_code,200,answer.text)
            self.assertEqual([c.args[1] for c in rpc.call_args_list],["claude-mode","to-structured","status","ready"])
        with patch("chat_ipc.available",side_effect=lambda pid,provider="kimi":provider=="claude_hook"), patch(
                "chat_ipc.query",return_value={"status":"closed"}) as ipc:
            self.assertEqual(self.client.get("/api/panes/%254/native-form").json(),{"status":"closed"})
            ipc.assert_called_once_with("601","%4",None,"claude_hook")


class ClaudeMultifaceTests(unittest.TestCase):
    def test_queue_mirror_dedup_events_and_drain(self):
        owner = claude_chat.Owner()
        frames = []
        first = owner.handle({"prompt": "one", "source": "ios", "client_id": "a"}, frames.append)
        second = owner.handle({"prompt": "two", "source": "terminal", "client_id": "b"}, frames.append)
        dup = owner.handle({"prompt": "two", "source": "ios", "client_id": "b"}, frames.append)
        self.assertEqual(first["status"], "submitted")
        self.assertEqual(second["status"], "queued")
        self.assertEqual(dup["status"], "duplicate")
        self.assertEqual(len(frames), 1)
        owner.receive({"type": "assistant", "session_id": owner.session,
                       "message": {"content": [{"type": "tool_use", "name": "Bash", "id": "t1"}]}}, frames.append)
        owner.receive({"type": "result", "session_id": owner.session, "subtype": "success"}, frames.append)
        self.assertEqual(len(frames), 2)  # queued prompt drained in FIFO order
        self.assertEqual(frames[1]["message"]["content"], "two")
        events = owner.handle({"events": 0}, frames.append)
        kinds = [e["kind"] for e in events["events"]]
        self.assertEqual(kinds, ["user_prompt", "user_prompt", "tool", "turn_done"])
        self.assertEqual([e["source"] for e in events["events"][:2]], ["ios", "terminal"])
        self.assertEqual(events["caps"]["terminal"], "control")
        self.assertEqual(owner.handle({"events": events["seq"]}, frames.append)["events"], [])

    def test_terminal_answer_once_and_cancel_clears_queue(self):
        owner = claude_chat.Owner()
        frames = []
        owner.handle({"prompt": "go", "source": "web"}, frames.append)
        owner.handle({"prompt": "later", "source": "ios"}, frames.append)
        owner.receive({"type": "control_request", "request_id": "r1", "session_id": owner.session,
                       "request": {"subtype": "can_use_tool", "tool_name": "Bash",
                                   "input": {"command": "echo x"}, "tool_use_id": "t1"}}, frames.append)
        self.assertEqual(owner.answer_terminal(1, frames.append)["status"], "resolved")
        self.assertEqual(owner.answer_terminal(1, frames.append)["status"], "closed")
        self.assertEqual(frames[-1]["response"]["response"]["behavior"], "allow")
        result = owner.handle({"cancel": True, "source": "terminal"}, frames.append)
        self.assertEqual(result["status"], "cancelled")
        self.assertEqual(owner.queue, [])
        self.assertEqual(frames[-1]["request"]["subtype"], "interrupt")
        kinds = [e["kind"] for e in owner.events_since(0)["events"]]
        self.assertIn("approval_pending", kinds)
        self.assertIn("approval_resolved", kinds)
        self.assertEqual(kinds[-1], "cancelled")

    def test_terminal_answer_rejects_multi_question(self):
        owner = claude_chat.Owner()
        frames = []
        owner.receive({"type": "control_request", "request_id": "r2", "session_id": owner.session,
                       "request": {"subtype": "can_use_tool", "tool_name": "AskUserQuestion",
                                   "tool_use_id": "t2", "input": {"questions": [
                                       {"question": "A?", "multiSelect": True,
                                        "options": [{"label": "x"}, {"label": "y"}]}]}}}, frames.append)
        self.assertEqual(owner.answer_terminal(1, frames.append)["status"], "invalid")
        form = owner.handle(None, frames.append)["form"]  # Chat path untouched
        answers = {"0": {"indices": [0, 1]}}
        self.assertEqual(owner.handle({"revision": form["revision"], "answers": answers},
                                      frames.append)["status"], "resolved")
