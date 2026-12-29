import asyncio
import json
from pathlib import Path
import tempfile
import unittest

import codex_forms


class Owner:
    def __init__(self, home):
        self.home = home
        self.thread = "fixture-thread"
        self.name = "Color test"
        self.folder = home / ".codex/sessions"
        self.folder.mkdir(parents=True)
        (self.folder.parent / "session_index.jsonl").write_text(json.dumps({"id":self.thread,"thread_name":self.name}))
        self.path = self.folder / ("rollout-" + self.thread + ".jsonl")
        self.item = {"id":"question-id","type":"AgentMessage","delivery":"async","questions":[
            {"title":"Which color?", "options":["Blue","Green","Orange"]}]}
        self.path.write_text(json.dumps({"type":"event_msg","payload":{"type":"item_completed","turn_id":"turn","item":self.item}}))
        self.screen = ("• Queued follow-up inputs\n? 1 question\nshift+← to answer\n"
                       "› Ask Codex to do anything\nGPT · ~/workspace · Color test\n← for agents · ? for shortcuts")
        self.sent = []
        self.turn = "turn"

    async def rpc(self, method, args):
        if method == "thread/read":
            return {"thread":{"id":self.thread,"name":self.name,"path":str(self.path),"cwd":"/repo","status":{"type":"active"}}}
        if method == "thread/turns/list":
            return {"data":[{"id":self.turn,"status":"inProgress"}]}
        assert method == "turn/steer"
        self.sent.append(args)
        return {"turnId":self.turn}

    async def form(self, submission=None):
        return await codex_forms.exchange(self.home,"%4","135",lambda:(self.screen,self.name,"/repo"),submission,self.rpc)


MCP_TITLE = 'Allow the hub MCP server to run tool "tmuxweb_ask_agent"?'
MCP_SCREEN = (MCP_TITLE + "\n  timeout: 120\n"
              "  1. Allow                    Run the tool and\ncontinue\n"
              "› 2. Allow for this session   Run the tool and\nremember this choice for this session\n"
              "  3. Always allow             Run the tool and\nremember this choice for future tool calls\n"
              "  4. Cancel                   Cancel this tool\ncall\n"
              "  enter to submit | esc to cancel")


def permission_request(owner):
    return {"id": 1, "method": "mcpServer/elicitation/request", "params": {
        "threadId": owner.thread, "turnId": owner.turn, "serverName": "hub", "mode": "form",
        "message": MCP_TITLE, "requestedSchema": {"type": "object", "properties": {}},
        "_meta": {"codex_approval_kind": "mcp_tool_call", "tool_params": {"target": "%28"},
                  "persist": ["session", "always"]}}}


COMMAND_SCREEN = ("Would you like to run the following command?\n$ python3 check.py\n"
                  "› 1. Yes, proceed (y)\n  2. No, and tell Codex what to do differently (esc)\n"
                  "Press enter to confirm or esc to cancel")


def command_request(owner):
    return {"id": 5, "method": "item/commandExecution/requestApproval", "params": {
        "kind": "command", "threadId": owner.thread, "turnId": owner.turn, "itemId": "item",
        "command": "/usr/local/bin/zsh -lc 'python3 check.py'", "cwd": "/repo/subdir", "availableDecisions": ["accept", "cancel"]}}


class CodexFormTests(unittest.TestCase):
    def test_active_wrapped_followup_before_large_tool_result(self):
        with tempfile.TemporaryDirectory() as work:
            owner = Owner(Path(work))
            question = {"title": "测试节点仍离线，是否允许用临时副本低优先级验证？",
                        "options": ["允许临时副本限并发验证，恢复后再验双节点", "继续只在原节点测试"]}
            owner.item["questions"] = [question]
            row = {"type": "event_msg", "payload": {"type": "item_completed", "turn_id": owner.turn,
                                                     "thread_id": owner.thread, "item": owner.item}}
            tool = {"type": "response_item", "payload": {"type": "function_call_output", "output": "a"*3_000_000}}
            owner.path.write_text(json.dumps(row) + "\n" + json.dumps(tool) + "\n")
            owner.screen = ("• 测试节点仍离线，是否允许用临时副本\n  低优先级验证？\n"
                            "  • 允许临时副本限并发验证，恢复后\n    再验双节点\n  • 继续只在原节点测试\n"
                            + owner.screen.replace(" · Color test", ""))
            form = asyncio.run(owner.form())["form"]
            self.assertEqual(form["questions"][0]["choices"], question["options"])
            owner.screen = owner.screen.replace("  • ", "  - ")
            self.assertEqual(asyncio.run(owner.form())["status"], "open")
            owner.screen = owner.screen.replace("再验双节点", "再验单节点")
            self.assertEqual(asyncio.run(owner.form())["status"], "closed")
            self.assertFalse(owner.sent)

    def test_wrapping_cannot_merge_words_within_a_choice(self):
        fields = [{"title": "Choose", "choices": ["a b", "c"]}]
        self.assertTrue(codex_forms._question_visible("• Choose\n- a\n  b\n- c", fields))
        self.assertFalse(codex_forms._question_visible("• Choose\n- ab\n- c", fields))

    def test_old_question_after_interruption_and_compaction(self):
        with tempfile.TemporaryDirectory() as work:
            owner = Owner(Path(work))
            post = {"revision": asyncio.run(owner.form())["form"]["revision"], "answers": {"0": {"indices": [0]}}}
            original = owner.path.read_text()
            for event in [{"type": "turn_aborted"}, {"type": "task_complete"},
                          {"type": "item_completed", "item": {"type": "UserMessage"}}, {"type": "user_message"}]:
                owner.path.write_text(original + "\n" + json.dumps({"type": "event_msg", "payload": event}))
                self.assertEqual(asyncio.run(owner.form())["reason"], "stale_question")
            owner.turn = "next"
            with owner.path.open("a") as stream:
                for kind, data in [("event_msg", {"type": "turn_aborted", "turn_id": "turn"}),
                                   ("event_msg", {"type": "task_started", "turn_id": owner.turn}),
                                   ("compacted", {"message": "x"*655981}),
                                   ("response_item", {"role": "user", "content": "临时允许"})]:
                    stream.write("\n" + json.dumps({"type": kind, "payload": data}))
            self.assertEqual(asyncio.run(owner.form(post)), {"status": "closed", "reason": "stale_question"})
            self.assertFalse(owner.sent)

    def test_never_skip_unknown_large_or_unfinished_reply(self):
        with tempfile.TemporaryDirectory() as work:
            owner = Owner(Path(work))
            original = owner.path.read_text()
            for tail in ['{"type":"response_item","payload":', json.dumps({"type": "response_item",
                         "payload": {"type": "message", "role": "user", "content": "x"*600000}})]:
                owner.path.write_text(original + "\n" + tail)
                self.assertEqual(asyncio.run(owner.form())["status"], "closed")
            row = json.loads(original)
            row["payload"]["thread_id"] = "unrelated"
            owner.path.write_text(json.dumps(row))
            self.assertEqual(asyncio.run(owner.form())["status"], "closed")
            row["payload"]["thread_id"] = owner.thread
            row["payload"]["item"]["questions"][0]["isSecret"] = True
            owner.path.write_text(json.dumps(row))
            self.assertEqual(asyncio.run(owner.form())["status"], "closed")

    def test_writer_binding_and_changed_screen_before_submit(self):
        from unittest.mock import patch
        with tempfile.TemporaryDirectory() as work:
            owner = Owner(Path(work))
            with patch("transcript_reader.codex_live_thread") as writer:
                writer.return_value = ""
                self.assertEqual(asyncio.run(owner.form())["status"], "closed")
                writer.return_value = "another-thread"
                self.assertEqual(asyncio.run(owner.form())["status"], "closed")
                writer.return_value = owner.thread
                owner.screen = owner.screen.replace(" · Color test", "")
                snapshots = iter([(screen, "Renamed", "/repo") for screen in
                                  (owner.screen, owner.screen, owner.screen.replace("1 question", "2 questions"))])
                def form(submission=None):
                    return asyncio.run(codex_forms.exchange(owner.home, "%4", "135", lambda: next(snapshots),
                                                           submission, owner.rpc))
                post = {"revision": form()["form"]["revision"], "answers": {"0": {"indices": [0]}}}
                self.assertEqual(form(post)["status"], "closed")
                self.assertFalse(owner.sent)

    def test_followup_matches_new_turn_after_idle_and_same_count(self):
        with tempfile.TemporaryDirectory() as work:
            owner = Owner(Path(work))
            old = asyncio.run(owner.form())["form"]
            async def idle(method, args):
                response = await owner.rpc(method, args)
                response["thread"]["status"]["type"] = "idle"
                return response
            result = asyncio.run(codex_forms.exchange(owner.home, "%4", "135",
                                 lambda: (owner.screen, owner.name, "/repo"), None, idle))
            self.assertEqual(result, {"status": "closed", "reason": "stale_question"})
            owner.turn = "next-turn"
            with owner.path.open("a") as out:
                for event in [{"type": "turn_aborted"}, {"type": "task_started", "turn_id": owner.turn},
                              {"type": "item_completed", "item": dict(owner.item, id="new-question"),
                               "turn_id": owner.turn, "thread_id": owner.thread}]:
                    out.write("\n" + json.dumps({"type": "event_msg", "payload": event}))
            new = asyncio.run(owner.form())["form"]
            self.assertNotEqual(old["revision"], new["revision"])
            post = {"revision": old["revision"], "answers": {"0": {"indices": [0]}}}
            self.assertEqual(asyncio.run(owner.form(post))["status"], "closed")
            self.assertFalse(owner.sent)

    def test_ended_approval_is_not_a_stale_followup(self):
        from unittest.mock import AsyncMock
        with tempfile.TemporaryDirectory() as work:
            owner = Owner(Path(work))
            channel = AsyncMock()
            channel.pending = {}
            async def rpc(method, args):
                if method == "thread/turns/list":
                    return {"data": [{"id": owner.turn, "status": "interrupted"}]}
                return await owner.rpc("thread/read", args)
            response = asyncio.run(codex_forms.bound_approvals(owner.home, "%4", "135", None, None,
                                   rpc, channel, [(owner.thread,)], "/repo"))
            self.assertEqual(response, {"status": "closed"})
            channel.answer.assert_not_awaited()

    def test_shared_followup_verifies_the_visible_queue_count(self):
        from unittest.mock import AsyncMock, patch
        import codex_shared
        with tempfile.TemporaryDirectory() as work:
            owner = Owner(Path(work))
            channel = AsyncMock()
            channel.rpc.side_effect = owner.rpc
            thread = {"id": owner.thread, "status": {"type": "active"}, "path": str(owner.path)}
            proc = AsyncMock()
            proc.returncode = 0
            with patch("asyncio.create_subprocess_exec", return_value=proc):
                for count in (1, 2):
                    proc.communicate.return_value = (owner.screen.replace("1 question", f"{count} questions").encode(), b"")
                    result = asyncio.run(codex_shared.native_form(channel, thread, "%4", "135", None))
                    self.assertEqual(result["status"], "open" if count == 1 else "closed")
                self.assertEqual(proc.communicate.await_count, 2)
                self.assertFalse(owner.sent)

    def test_draft_submit_once_and_fail_closed(self):
        with tempfile.TemporaryDirectory() as work:
            owner = Owner(Path(work))
            form = asyncio.run(owner.form())["form"]
            self.assertEqual(form["questions"][0]["choices"], ["Blue","Green","Orange"])
            post = {"revision":form["revision"],"answers":{"0":{"indices":[1]}}}
            self.assertEqual(asyncio.run(owner.form(dict(post,answers={})))["status"],"invalid")
            self.assertEqual(asyncio.run(owner.form(dict(post,revision="old")))["status"],"closed")
            self.assertFalse(owner.sent)
            for _ in range(2):
                self.assertEqual(asyncio.run(owner.form(post))["status"],"resolved")
            self.assertEqual(len(owner.sent),1)
            self.assertEqual(owner.sent[0]["expectedTurnId"],"turn")
            self.assertIn("Which color?\nGreen",owner.sent[0]["input"][0]["text"])
            owner.turn = "new"
            self.assertEqual(asyncio.run(owner.form(post))["status"],"closed")
            owner.turn = "turn"
            owner.screen = owner.screen.replace(" · Color test"," · Another thread")
            self.assertEqual(asyncio.run(owner.form())["status"],"closed")
            self.assertEqual(len(owner.sent),1)

    def test_mcp_permission_requires_screen_and_current_native_request(self):
        from unittest.mock import AsyncMock
        with tempfile.TemporaryDirectory() as work:
            home = Path(work)
            owner = Owner(home)
            req = permission_request(owner)
            chan = AsyncMock()
            chan.answer.return_value = "resolved"
            menu = codex_forms.codex_tool_menu(MCP_SCREEN)
            self.assertEqual(menu, ("Allow", "Allow for this session", "Always allow", "Cancel"))
            def form(post=None):
                return asyncio.run(codex_forms.tool_approval(home, "%4", "135",
                    lambda: (owner.screen, owner.name, "/repo"), post, owner.thread, owner.name,
                    "/repo", owner.turn, menu, req, chan))
            owner.screen = MCP_SCREEN
            card = form()["form"]
            post = {"revision": card["revision"], "answers": {"decision": {"indices": [2]}}}
            for key, bad in (("threadId", "sibling"), ("turnId", "previous"), ("mode", "url"),
                             ("_meta", {}), ("message", "another tool"),
                             ("requestedSchema", {"type":"object","properties":{"name":{}}})):
                old = req["params"][key]
                req["params"][key] = bad
                self.assertEqual(form(post)["status"], "closed")
                req["params"][key] = old
            req["id"] = 2
            self.assertEqual(form(post)["status"], "closed")
            req["id"] = 1
            owner.screen += "\n› New input"
            self.assertEqual(form(post)["status"], "closed")
            owner.screen = MCP_SCREEN
            self.assertEqual(form(dict(post, answers={}))["status"], "invalid")
            chan.answer.assert_not_awaited()
            self.assertEqual(form(post)["status"], "resolved")
            self.assertEqual(form(post)["status"], "resolved")
            chan.answer.assert_awaited_once_with(owner.thread, 1, {"action":"accept","content":None,
                                                                  "_meta":{"persist":"always"}})

    def test_command_permission_requires_exact_live_owner_and_decision(self):
        from unittest.mock import AsyncMock
        with tempfile.TemporaryDirectory() as work:
            owner = Owner(Path(work))
            req = command_request(owner)
            chan = AsyncMock()
            chan.answer.return_value = "resolved"
            chan.pending = {5: req}
            self.assertEqual(codex_forms.thread_for_title(owner.home, "⠏ " + owner.name + " | repo"), (owner.thread, owner.name))
            async def rpc(method, args):
                return await owner.rpc("thread/read" if method == "thread/resume" else method, args)
            def form(post=None):
                return asyncio.run(codex_forms.exchange(owner.home, "%4", "135",
                    lambda: (COMMAND_SCREEN, owner.name, "/repo"), post, rpc, chan))
            card = form()["form"]
            self.assertEqual(card["questions"][0]["choices"], ["仅批准这一次", "拒绝此次命令"])
            self.assertIn("/repo/subdir", card["questions"][0]["description"])
            post = {"revision": card["revision"], "answers": {"decision": {"indices": [0]}}}
            chan.wait_replay.return_value = False
            self.assertEqual(form()["status"], "unavailable")
            self.assertEqual(form(post)["status"], "unavailable")
            chan.answer.assert_not_awaited()
            chan.wait_replay.return_value = True
            for field, bad in (("command", "python3  check.py"), ("command", "/usr/local/bin/zsh -lc 'python3 check.py' && echo unexpected"), ("turnId", "old"), ("threadId", "other"),
                               ("kind", "writeStdin"), ("additionalPermissions", {"network": True}),
                               ("availableDecisions", ["acceptForSession", "cancel"])):
                with self.subTest(field=field):
                    old = req["params"].get(field)
                    req["params"][field] = bad
                    self.assertEqual(form(post)["status"], "closed")
                    if old is None:
                        del req["params"][field]
                    else:
                        req["params"][field] = old
            chan.pending[6] = dict(req, id=6)
            self.assertEqual(form(post)["status"], "closed")
            del chan.pending[6]
            req["id"] = 7
            self.assertEqual(form(post)["status"], "closed")
            req["id"] = 5
            chan.answer.assert_not_awaited()
            for _ in range(2):
                self.assertEqual(form(post)["status"], "resolved")
            chan.answer.assert_awaited_once_with(owner.thread, 5, {"decision": "accept"})

    def test_new_user_message_clears_previous_question(self):
        with tempfile.TemporaryDirectory() as work:
            owner = Owner(Path(work))
            with owner.path.open('a') as stream:
                stream.write('\n' + json.dumps({"type":"response_item","payload":{"type":"message","role":"user"}}))
            self.assertEqual(asyncio.run(owner.form())["status"],"closed")
