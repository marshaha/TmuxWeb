"""No live panes, model or Codex calls."""
from pathlib import Path
import tempfile
import unittest
from unittest.mock import AsyncMock, patch
import uuid

import codex_shared
import tmux_web
from tmuxweb import launch_trust


class SharedTests(unittest.IsolatedAsyncioTestCase):
    async def test_binding_rejects_second_user_but_ignores_ephemeral_title_thread(self):
        sid, title = str(uuid.uuid4()), str(uuid.uuid4())
        user = {"id": sid, "source": "vscode", "threadSource": "user", "canAcceptDirectInput": True,
                "cwd": str(Path.cwd()), "status": {"type":"idle"}}
        channel = AsyncMock()
        def responses(extra):
            return [{"data":[sid,title]}, {"thread":user}, {"thread":dict(user, id=title, **extra)}]
        channel.rpc.side_effect = responses({"ephemeral":True, "threadSource":"thread_title"})
        self.assertEqual((await codex_shared.binding(channel))["id"], sid)
        channel.rpc.side_effect = responses({})
        with self.assertRaises(ValueError):
            await codex_shared.binding(channel)
        channel.rpc.side_effect = [{"data":[sid], "nextCursor":"more"}]
        with self.assertRaises(ValueError):
            await codex_shared.binding(channel)

    async def test_ack_must_match_and_steering_is_turn_bound(self):
        thread = {"id":"a", "status":{"type":"active"}}
        channel = AsyncMock()
        channel.rpc.return_value = {"queuedSubmission":{"clientUserMessageId":"different"}}
        result = await codex_shared.submit(channel, thread, {"prompt":"abc"})
        self.assertEqual(result["status"], "unconfirmed")
        self.assertEqual(channel.rpc.call_args.args[0], "thread/queue/add")
        channel.rpc.return_value = {"data":[{"id":"new", "status":"inProgress"}]}
        result = await codex_shared.submit(channel, thread, {"prompt":"abc","turn":"old"})
        self.assertEqual(result["status"], "stale")
        self.assertEqual(channel.rpc.call_count, 2)
        channel.rpc.side_effect = [channel.rpc.return_value, {"turnId":"new"}]
        result = await codex_shared.submit(channel, thread, {"prompt":"abc","turn":"new"})
        self.assertEqual(result["status"], "submitted")
        self.assertEqual(channel.rpc.call_args.args[1]["expectedTurnId"], "new")

    async def test_multi_question_and_secret_refusal(self):
        thread = {"id":"a","cwd":"/tmp","status":{"type":"active","activeFlags":["waitingOnUserInput"]}}
        channel = AsyncMock()
        questions = [{"id":str(i),"question":"Which?", "options":[{"label":"one"},{"label":"two"}]} for i in (1,2)]
        channel.pending = {1:{"id":1, "method":"item/tool/requestUserInput",
                               "params":{"threadId":"a","turnId":"t","itemId":"i","questions":questions}}}
        channel.rpc.return_value = {"thread":thread,"data":[{"id":"t","status":"inProgress"}]}
        channel.answer.return_value = "resolved"
        async def ask(submission=None):
            return await codex_shared.native_form(channel,thread,"%2","23",submission)
        with tempfile.TemporaryDirectory() as d, patch.object(Path, "home", return_value=Path(d)):
            rev = (await ask())["form"]["revision"]
            answers = {"revision":rev, "answers":{"1":{"indices":[1]},"2":{"indices":[0]}}}
            questions[1]["isSecret"] = True
            self.assertEqual((await ask(answers))["status"], "closed")
            channel.answer.assert_not_called()
            del questions[1]["isSecret"]
            for _ in range(2):
                self.assertEqual((await ask(answers))["status"], "resolved")
            channel.answer.assert_awaited_once_with("a", 1, {"answers":{"1":{"answers":["two"]},"2":{"answers":["one"]}}})

    def test_no_key_fallback_after_uncertain_write(self):
        backend = tmux_web.TmuxBackend()
        with patch("tmux_web.shared_codex",return_value=True), patch("chat_ipc.query",return_value={}), patch.object(backend,"_run") as run:
            with self.assertRaises(tmux_web.TmuxError):
                backend.send("%1","text",pane={"pane_pid":"123"})
            run.assert_not_called()

    def test_workspace_config_stays_after_wrapper_and_binary(self):
        command = ["python","/tmp/codex_shared.py","/bin/codex","--no-daemon"]
        prepared = launch_trust.prepare("codex", str(Path.cwd()), command)
        self.assertEqual(prepared[:4], command[:3]+["-c"])
