"""Native Hermes gateway delivery and exact Kimi ACP restoration, no external clients."""
import sys
import unittest
from unittest.mock import AsyncMock, Mock, call, patch

import hermes_forms
import kimi_acp
from tmuxweb import kimi_modes
from tests import test_tmux_web
import tmux_web


class KimiRestoreTests(unittest.IsolatedAsyncioTestCase):
    async def test_resume_no_history_then_load_only_if_advertised(self):
        sid = "session_work"
        for caps, expected in (({"sessionCapabilities":{"resume":{}}, "loadSession":True}, "session/resume"),
                               ({"loadSession":True}, "session/load")):
            call = AsyncMock(return_value={})
            self.assertEqual(await kimi_acp.open_session(call, {"agentCapabilities":caps}, sid), (sid, {}))
            call.assert_awaited_once()
            self.assertEqual(call.await_args.args[0], expected)
            self.assertEqual(call.await_args.args[1]["sessionId"], sid)
            call.return_value = {"sessionId":"session_another"}
            with self.assertRaises(ValueError):
                await kimi_acp.open_session(call, {"agentCapabilities":caps}, sid)
            self.assertEqual(call.await_count, 2)
        call = AsyncMock()
        with self.assertRaises(ValueError):
            await kimi_acp.open_session(call, {}, sid)
        call.assert_not_called()

    def test_switch_keeps_explicit_trust_and_launch_flags(self):
        for prefix in ([], [sys.executable, "-I", str(kimi_modes.ROOT/"tmuxweb/launch_trust.py"), "kimi", "/work"]):
            cmd = prefix+["/bin/kimi", "--auto", "--session", "session_12345"]
            mode, base = kimi_modes.split_launch(cmd)
            self.assertEqual(mode, "native")
            structured = kimi_modes.launch("structured", base)
            self.assertEqual(kimi_modes.split_launch(structured), ("structured", base))
            self.assertEqual(kimi_modes.launch("native", base), cmd)
            self.assertEqual(kimi_acp.resume_args(structured[-3:]), (["--auto"], "session_12345"))
        self.assertIsNone(kimi_modes.split_launch(["kimi", "--print"]))
        for args in (["--session"], ["--session","../x"], ["--session","session_1","--session","session_2"]):
            with self.assertRaises(ValueError):
                kimi_acp.resume_args(args)

    def test_second_pending_request_can_be_answered_without_affecting_first(self):
        owner = kimi_acp.Owner()
        owner.session = "session_local"
        for n in (1, 2):
            owner.register(n, "session/request_permission", dict(sessionId=owner.session,
                toolCall={"toolCallId":str(n),"title":"Command"},
                options=[{"kind":"reject_once","name":"No","optionId":"no"}]))
        first, second = owner.handle(None, None)["forms"]
        writes = []
        action = {"revision":second["revision"], "answers":{"permission":{"indices":[0]}}}
        self.assertEqual(owner.handle(action, writes.append)["status"], "resolved")
        self.assertEqual(writes[0]["id"], 2)
        self.assertEqual(owner.handle(None, None)["forms"], [first])


class HermesDeliveryTests(unittest.IsolatedAsyncioTestCase):
    notice = ("session-id","tty:21:999","live","")
    action = {"session":"session-id", "text":"hello", "input_id":"a"*32}
    active = {"sessions":[{"id":"session-id", "status":"idle"}]}
    snapshot = {"session_id":"session-id", "running":False}

    async def test_attaches_without_replaying_history_and_requires_receipt(self):
        for receipt, expected in (({"status":"started","admission_id":"receipt"},"submitted"),
                                  ({"status":"started"},"unconfirmed"), ({},"unconfirmed")):
            client = Mock(rpc=AsyncMock(side_effect=[self.active, self.snapshot, receipt]))
            result = await hermes_forms.gateway_prompt(client, self.notice, self.action, lambda:True)
            self.assertEqual(result["status"], expected)
            self.assertEqual(client.rpc.await_args_list[1].kwargs, {"session_id":"session-id","omit_messages":True})
            self.assertEqual(client.rpc.await_args.args, ("prompt.submit",))
            self.assertEqual(client.rpc.await_args.kwargs["input_id"], "a"*32)

    async def test_no_prompt_on_probe_stale_waiting_and_busy(self):
        for extra, current, status in (({}, False, "stale"),({"running":True}, True, "busy"),
                                       ({"pending":[1]}, True, "busy"), ({"open_requests":[{}]},True,"busy"),
                                       ({"prompts":[1]},True,"busy"), ({"session_id":"wrong"},True,"stale"),
                                       ({},True,"idle")):
            client = Mock(rpc=AsyncMock(side_effect=[self.active, dict(self.snapshot, **extra)]))
            result = await hermes_forms.gateway_prompt(client, self.notice,
                dict(self.action,probe=status=="idle"), Mock(side_effect=[True,current]))
            self.assertEqual(result["status"], status)
            self.assertEqual(client.rpc.await_count, 2)

    def test_ambiguous_submission_does_not_paste(self):
        pane = dict(id="%4", pane_pid="111", hermes_gateway=tmux_web.gateway_key("session-id"))
        backend = tmux_web.TmuxBackend()
        with patch.object(backend, "_run") as run, patch("hermes_forms.terminal_session",return_value=self.notice), \
                patch("hermes_forms.on_host",side_effect=TimeoutError) as helper:
            with self.assertRaisesRegex(tmux_web.TmuxError,"未确认"):
                backend.send("%4","hello",pane=pane)
            with self.assertRaisesRegex(tmux_web.TmuxError,"会话已变化"):
                backend.send("%4","hello",pane=dict(pane,hermes_gateway="stale"))
            helper.assert_called_once()
            run.assert_not_called()


class InterfaceApiTests(unittest.TestCase):
    def setUp(self):
        self.app = test_tmux_web.TmuxWebTests()
        self.app.setUp()
        self.addCleanup(self.app.doCleanups)
        self.app.login()
        self.pane = self.app.tmux.panes[0]
        self.client = self.app.client
        self.body = dict(mode="structured",session="session_example",child=123)

    def test_hermes_toggles_without_restart(self):
        self.pane.update(provider="hermes",command="hermes",pane_pid="600")
        url = "/api/panes/%254/hermes-mode"
        with patch("tmux_web.hermes_identity",return_value=("session_example",123,None)), \
             patch.object(self.app.tmux,"_run") as run, patch("tmux_web.gateway_delivery") as probe:
            self.assertEqual(self.client.get(url).json()["mode"],"native")
            self.assertEqual(self.client.post(url,json=dict(self.body,child=99)).status_code,409)
            # only the gateway-default option read, no writes yet
            self.assertTrue(all(c.args[0] == "show-options" for c in run.call_args_list))
            run.reset_mock()
            probe.assert_not_called()
            self.assertEqual(self.client.post(url,json=self.body).status_code,200)
            self.pane["hermes_gateway"] = tmux_web.gateway_key("session_example")
            self.assertIn(call("set-option","-p","-t","%4","@tmuxweb_hermes_gateway",self.pane["hermes_gateway"]), run.call_args_list)
            self.assertEqual(self.client.post(url,json=dict(self.body,mode="native")).status_code,200)
            probe.assert_called_once()
            self.assertEqual(run.call_args.args[-1],"")

    def test_kimi_tied_to_owner_child_and_session(self):
        self.pane.update(provider="kimi",command="kimi",sleep_owner="kimi",pane_pid="600")
        url = "/api/panes/%254/kimi-mode"
        status = dict(phase="awake",session="session_example",child=123,kimi_mode="native")
        after = dict(status,child=456,kimi_mode="structured")
        with patch("tmux_web.sleep_owner.exchange",side_effect=[
                status, status, dict(after,phase="parking"),dict(after,phase="restoring"),after]) as owner, \
             patch("tmux_web.kimi_interface_ready",return_value=True):
            self.assertEqual(self.client.get(url).json()["mode"], "native")
            result = self.client.post(url,json=self.body)
            self.assertEqual(result.status_code,200,result.text)
            self.assertEqual([c.args[1] for c in owner.call_args_list],["kimi-mode","kimi-mode","to-structured","status","ready"])


class HermesCanonicalTests(unittest.IsolatedAsyncioTestCase):
    async def test_prompt_generation_and_exactly_one_answer(self):
        notice = ("session","tty:21:999","live","")
        prompt = dict(kind="clarify",execution_generation=3,prompt_id="question-1",
                      choices=["Blue","Green"],question="Color?")
        snapshot = dict(execution_generation=3, prompts=[prompt], open_requests=[],session_id="session")
        response = [{"events":[],"last_sequence":4,"replay_epoch":"epoch"},
                    {"sessions":[{"id":"session","status":"waiting"}]}, snapshot]
        client = Mock(rpc=AsyncMock(side_effect=[*response,*response,{"status":"resolved"}]))
        result = await hermes_forms.exchange(client, notice, "%4", "21", None, lambda:True)
        form = result["form"]
        answer = dict(revision=form["revision"],answers={"answer":{"indices":[1]}})
        reply = await hermes_forms.exchange(client, notice, "%4", "21", answer, lambda:True)
        self.assertEqual(reply["status"], "resolved")
        client.rpc.assert_awaited_with("clarify.respond", session_id="session",prompt_id="question-1",
                                       execution_generation=3,answer="Green")
        for extra in ({"execution_generation":2},{"password":True},{"answers":{"answer":"Blue"}},
                      {"multi_select":1},{"choices":["a","a"]},{"session_id":"wrong"}):
            current = dict(snapshot,prompts=[dict(prompt,**extra)])
            self.assertEqual(hermes_forms.project_queue(current,notice,"%4","21"),[])
