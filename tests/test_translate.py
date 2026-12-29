"""Only fake credentials and intercepted providers. No actual harness or API traffic."""
import concurrent.futures
import asyncio
import os
import socket
import sys
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
from urllib.parse import urlsplit

from fastapi import HTTPException

from plugins.translate import free, provider
from tests.test_plugins import PASSWORD, make_app
from tmux_web import RelayTimeoutError


class TranslationTests(unittest.TestCase):
    def setUp(self):
        tmp = self.enterContext(TemporaryDirectory())
        self.enterContext(patch.object(provider, "directory", return_value=Path(tmp)))
        self.enterContext(patch.dict(os.environ, TMUXWEB_TRANSLATE_KEY="fake-secret"))
        self.client = self.enterContext(make_app(plugins="translate"))
        self.headers = {"X-Tmuxweb-Translate": "chat"}
        self.client.post("/login", data={"password": PASSWORD})
        self.call = self.enterContext(patch.object(provider, "call"))
        self.call.return_value = "Check __TW1__."

        self.free = self.enterContext(patch.object(free, "translate"))
        async def free_fake(name, text, target):
            return "Check __TW1__." if "__TW1__" in text else "Translated."
        self.free.side_effect = free_fake

    def post(self, path="", **extra):
        data = dict(tone="technical", target="en", revision="initial", text="检查 `foo.py`")
        return self.client.post("/api/translate"+path, headers=self.headers, json={**data, **extra})

    def test_auth_and_disable(self):
        self.assertEqual(self.client.get("/api/translate/options").status_code, 403)
        self.client.post("/api/plugins/translate/disable")
        self.assertEqual(self.post().status_code, 404)
        self.client.post("/api/plugins/translate/enable")
        self.client.cookies.clear()
        self.assertEqual(self.post().status_code, 401)
        self.call.assert_not_called()

    def test_single_flight_cache_and_preservation(self):
        async def delay(item, payload):
            await asyncio.sleep(.05)
            return "Check __TW1__."
        self.call.side_effect = delay
        with concurrent.futures.ThreadPoolExecutor(4) as pool:
            results = list(pool.map(lambda _: self.post().json(), range(5)))
        self.assertEqual(results, [{"text":"Check `foo.py`.","engine":"model","fallback":False}]*5)
        self.call.assert_called_once()
        item, payload = self.call.call_args.args
        self.assertNotIn("foo.py", str(payload))
        self.assertEqual(item["model"], "deepseek-flash")
        self.assertEqual(payload["thinking"]["type"], "disabled")
        self.post(target="zh", text="Check `foo.py`")
        self.assertEqual(self.call.call_count, 2)

    def test_target_language_ratio_and_masking_skip_before_provider_lookup(self):
        with patch.object(provider, "default_route") as route:
            for target, text in [
                    ("zh", "  這條回覆已經是中文。\n"), ("zh", "API 已经恢复"),
                    ("en", "Please check this log 日"), ("en", "ＯＫ！"),
                    ("en", "Don't change `这个中文变量`."),
                    ("en", "Please check [docs](路径/很长的文档.md)."),
                    ("zh", "请重试 /tmp/files/a.py --debug https://example.org/docs"),
                    ("zh", "**通过**\n```js\nconsole.log('keep this in English');\n```"),
                    ("zh", "https://example.org/english 123 🫡"), ("en", "🎉 323.1")]:
                with self.subTest(target=target, text=text):
                    self.assertEqual(self.post(target=target, text=text).json(), {"text": text, "engine": "none", "fallback": False})
            route.assert_not_called()
        self.call.assert_not_called()

    def test_target_below_threshold_or_ambiguous_script_still_translates(self):
        self.call.return_value = "translated"
        for target, text in [("zh", "API 已恢复"), ("en", "Check this log 日"),
                             ("zh", "Build passed."), ("en", "测试"),
                             ("en", "Привет!"), ("zh", "東京駅周辺です"),
                             ("en", "¡Buenos días!"), ("zh", "테스트")]:
            with self.subTest(target=target, text=text):
                self.assertEqual(self.post(target=target, text=text).json(), {"text": "translated", "engine": "model", "fallback": False})
        self.assertEqual(self.call.call_count, 8)

    def test_matching_language_does_not_contact_harness_or_bypass_checks(self):
        self.worker_client()
        saved = self.post("/settings", engine="harness", harness="%5").json()
        def send(text, target="en", revision=saved["revision"]):
            return self.post(revision=revision, source="%4", target=target, text=text)
        with patch("relay.ask") as ask:
            self.assertEqual(send("All done.").json(), {"text": "All done.", "engine": "none", "fallback": False})
            self.assertEqual(send("更新完成", "zh").json(), {"text": "更新完成", "engine": "none", "fallback": False})
            self.assertEqual(send("All done.", revision="old").status_code, 409)
            for text in ("Please check token=private", "hello __TW1__", "/reset"):
                self.assertEqual(send(text).status_code, 400)
            ask.assert_not_called()
        self.call.assert_not_called()

    def test_block_sensitive_invalid_and_incomplete(self):
        for text in ["token=abc", "/reset", "info sk-1234567890abcdefgh", "x"*16001, "\x1b", ""]:
            self.assertEqual(self.post(text=text).status_code, 400)
        code = "```python\nprint(1)\n```"
        self.assertEqual(self.post(text=code).json(), {"text":code, "engine":"none", "fallback":False})
        self.call.assert_not_called()
        for value in ["", "/reset __TW1__", "lost placeholder", "hello __TW1__\x1b"]:
            self.call.return_value = value
            self.assertEqual(self.post().status_code, 502)
            self.free.assert_not_called()

    def test_write_only_model_and_no_default_credential_reuse(self):
        self.call.return_value = ["sample"]
        url = "https://example.invalid/v1"
        key = "fake-custom"
        self.assertEqual(self.post("/models", custom=True, url=url).status_code, 502)
        self.call.assert_not_called()
        self.assertEqual(self.post("/models", custom=True, url=url, key=key).json()["models"], ["sample"])
        route = self.call.call_args.args[0]
        self.assertEqual(route, {"url":url, "key":key})
        result = self.post("/settings", custom=True, url=url, key=key, model="new").json()
        self.assertTrue(result["custom"])
        self.assertEqual((provider.directory()/"translate.json").stat().st_mode & 0o777, 0o600)
        body = self.client.get("/api/translate/options", headers=self.headers).text
        self.assertNotIn(key, body)
        self.assertNotIn(url, body)
        self.assertEqual(self.post().status_code, 409)
        self.post(revision=result["revision"])
        self.assertEqual(self.call.call_args.args[0]["model"], "new")
        self.assertEqual(self.call.call_args.args[0]["key"], key)

    def test_prompts_by_direction_invalidate_cache_and_keep_markdown(self):
        self.post()
        prompts = {"en":"Keep the glossary.", "zh":"按技术规范翻译。"}
        for bad in ["", "x"*2001, "token=abc", 5]:
            self.assertEqual(self.post("/settings", model="deepseek-flash",
                                       prompts=dict(prompts, en=bad)).status_code, 400)
        saved = self.post("/settings", model="deepseek-flash", prompts=prompts).json()
        self.assertEqual(saved["prompts"], prompts)
        self.assertNotEqual(saved["defaults"], prompts)
        self.post(revision=saved["revision"])
        self.assertEqual(self.call.call_count, 2)
        self.assertIn(prompts["en"], self.call.call_args.args[1]["messages"][0]["content"])
        self.call.return_value = "## **标题**\n\n- [链接](__TW1__)\n\n__TW2__"
        source = "## **Title**\n\n- [link](docs/a(b).md)\n\n```js\nconst n=1;\n```"
        result = self.post(revision=saved["revision"], target="zh", text=source).json()
        self.assertEqual(result["text"], source.replace("Title","标题").replace("link","链接"))
        self.assertIn(prompts["zh"], self.call.call_args.args[1]["messages"][0]["content"])
        self.assertNotIn("docs/a", self.call.call_args.args[1]["messages"][1]["content"])

    def worker_client(self):
        from tests.test_chat_handoff import Fixture
        owner = Fixture()
        owner.panes[-1]["bot_chat"] = "translator/one"
        with patch("tests.test_plugins.FakeTmux", return_value=owner):
            self.client = self.enterContext(make_app(plugins="translate"))
        self.client.post("/login", data={"password":PASSWORD})
        return owner

    def test_worker_pinning_masking_and_no_api_fallback(self):
        owner = self.worker_client()
        with patch("relay.ask",return_value={"reply":"Check __TW1__.","elapsed":1}) as ask:
            saved = self.post("/settings",engine="harness",harness="%5")
            self.assertEqual(saved.status_code,200,saved.text)
            self.assertNotIn("binding",saved.json())
            self.assertEqual(saved.json()["harness"],"%5")
            rev = saved.json()["revision"]
            self.assertEqual(self.post(revision=rev,source="%5").status_code,409)
            self.assertEqual(self.post(revision=rev,source="%4",session="hermes-session").status_code,409)
            self.assertEqual(self.post(revision=rev,source="%4",text="token=private").status_code,400)
            ask.assert_not_called()
            for _ in range(2):
                result = self.post(revision=rev,source="%4",session="codex-session")
                self.assertEqual(result.json(),{"text":"Check `foo.py`.","engine":"harness","fallback":False},result.text)
            ask.assert_called_once()
            self.assertEqual(ask.call_args.args[1],"%5")
            self.assertFalse(ask.call_args.kwargs["force"])
            self.assertNotIn("foo.py",ask.call_args.args[2])
            self.assertNotIn("fake-secret",ask.call_args.args[2])
            self.assertIn("__TW1__",ask.call_args.args[2])
            ask.return_value={"reply":"**你好**","elapsed":1}
            result=self.post(revision=rev,source="%4",target="zh",text="**Hello**")
            self.assertEqual(result.json(),{"text":"**你好**","engine":"harness","fallback":False})
            self.assertIn("Simplified Chinese",ask.call_args.args[2])
            owner.panes[-1]["pane_pid"]="9911"
            self.assertEqual(self.post(revision=rev,source="%4",text="新问题").status_code,409)
            self.assertEqual(self.save_harness("%5",revision=rev).status_code,409)
            rebound = self.save_harness("%5",revision=rev,rebind=True)
            self.assertEqual(rebound.status_code,200)
            self.assertEqual(ask.call_count,2)
            self.call.assert_not_called()
            self.assertFalse(owner.sent)

    def test_worker_busy_or_bad_reply_does_not_fall_back_and_custom_is_retained(self):
        import relay
        self.worker_client()
        previous = self.post("/settings",custom=True,model="test",url="https://example.invalid",key="private-key")
        saved = self.post("/settings",revision=previous.json()["revision"],engine="harness",harness="%5")
        self.assertNotIn("private-key",saved.text)
        rev = saved.json()["revision"]
        with patch("relay.ask",side_effect=relay.RelayBusy("busy")) as ask:
            self.assertEqual(self.post(revision=rev,source="%4").status_code,409)
            ask.side_effect=None
            ask.return_value={"reply":"missing placeholder","elapsed":1}
            self.assertEqual(self.post(revision=rev,source="%4").status_code,502)
            self.assertNotIn("private-key",str(ask.call_args))
            self.call.assert_not_called()
        restored = self.post("/settings",engine="model",revision=rev,custom=True,model="test")
        self.assertEqual(restored.json()["engine"],"model")
        self.post(revision=restored.json()["revision"])
        self.assertEqual(self.call.call_args.args[0]["key"],"private-key")

    def test_worker_serializes_parallel_chats_and_coalesces_equal_requests(self):
        import time
        self.worker_client()
        saved = self.post("/settings",engine="harness",harness="%5").json()
        def reply(*args, **kwargs):
            time.sleep(.08)
            return {"reply":"Translated.","elapsed":.08}
        with patch("relay.ask",side_effect=reply) as ask, concurrent.futures.ThreadPoolExecutor(4) as pool:
            def translate(n):
                return self.post(revision=saved["revision"],source="%4",text="测试"+str(n % 2)).json()
            results = list(pool.map(translate,range(4)))
            self.assertEqual(results,[{"text":"Translated.","engine":"harness","fallback":False}]*4)
            self.assertEqual(ask.call_count,2)
        self.call.assert_not_called()

    def test_custom_https_pinning(self):
        for url in ["http://abc", "https://a@b", "https://a/?x", "https://aa/../", "https://a:0"]:
            with self.assertRaises(ValueError):
                provider.custom_route(url, "fake")
        for address in ("127.0.0.1", "169.254.169.254", "100.64.1.20", "::1", "10.10.1.1"):
            answers = [(socket.AF_INET, 1, 0, "", (ip,443)) for ip in ("1.1.1.1",address)]
            with patch("socket.getaddrinfo", return_value=answers), self.assertRaises(ValueError):
                provider.connect(urlsplit("https://example.invalid"), False)

    def test_preferences_persist_across_logins_and_provider_updates(self):
        endpoint = "/api/translate/preferences"
        self.assertEqual(self.client.get(endpoint).status_code, 403)
        first = self.client.get(endpoint, headers=self.headers).json()
        self.assertFalse(first["configured"])
        prefs = dict(first["preferences"], tone="literal", outgoing=True, preview=False)
        chat = '["%4","session-A"]'
        row = {"incoming": "manual", "review": "preview"}
        saved = self.post("/preferences", preferences=prefs, chats={chat: row}).json()
        self.assertEqual(saved["preferences"], prefs)
        self.assertTrue(saved["configured"])
        self.assertEqual(self.post("/preferences", preferences=prefs).status_code, 409)
        other = self.enterContext(make_app(plugins="translate"))
        self.assertEqual(other.get(endpoint, headers=self.headers).status_code, 401)
        other.post("/login", data={"password": PASSWORD})
        self.assertEqual(other.get(endpoint, headers=self.headers).json(), saved)
        unchanged = other.get(endpoint, headers=self.headers, params={"revision": saved["revision"]}).json()
        self.assertEqual(unchanged, {"revision": saved["revision"]})
        updated = self.post("/settings", revision=saved["revision"], custom=True,
                            url="https://example.invalid", key="fake-private", model="other").json()
        self.assertEqual(updated["chats"], {chat: row})
        second = '["%4","session-B"]'
        added = self.post("/preferences", revision=updated["revision"], preferences=prefs,
                          chats={second: {"outgoing": "off"}}).json()
        self.assertEqual(added["chats"], {chat: row, second: {"outgoing": "off"}})
        removed = self.post("/preferences", revision=added["revision"], preferences=prefs, chats={chat: {}}).json()
        self.assertEqual(removed["chats"], {second: {"outgoing": "off"}})
        self.assertNotIn("fake-private", str(removed))
        self.assertNotIn("example.invalid", str(removed))
        self.assertEqual(provider.read("translate.json")["key"], "fake-private")

    def options(self):
        return self.client.get("/api/translate/options", headers=self.headers).json()

    def save_harness(self, target="ext:muse", revision="initial", **extra):
        return self.post("/settings", revision=revision, engine="harness", harness=target, **extra)

    def test_harness_settings_validation_and_legacy_compat(self):
        self.assertEqual((self.options()["engine"], self.options()["harness"]), ("model", ""))
        for bad in ["", "a b", "x"*65, "%12\n", "https://example.invalid", "ext:Muse", "host~%12"]:
            self.assertEqual(self.save_harness(bad).status_code, 400, bad)
        self.assertEqual(self.post("/settings", engine="other", harness="ext:muse").status_code, 400)
        # Harness engine needs no valid model/custom route; the saved model is kept.
        saved = self.save_harness(model="!!", custom=True, url="http://bad", key="").json()
        self.assertEqual((saved["engine"], saved["harness"], saved["ready"]), ("harness", "ext:muse", True))
        self.assertEqual(saved["model"], "deepseek-flash")
        # An older client omitting engine/harness keeps the saved choice.
        kept = self.post("/settings", revision=saved["revision"], model="other").json()
        self.assertEqual((kept["engine"], kept["harness"]), ("harness", "ext:muse"))
        # Switching back to the model engine retains the harness target.
        back = self.post("/settings", revision=kept["revision"], engine="model",
                         model="deepseek-flash").json()
        self.assertEqual((back["engine"], back["harness"]), ("model", "ext:muse"))

    def test_harness_custom_route_survives_engine_switches(self):
        custom = self.post("/settings", custom=True, url="https://example.invalid/v1",
                           key="fake-custom", model="new").json()
        harness = self.save_harness(revision=custom["revision"]).json()
        self.assertTrue(harness["custom"])
        self.assertNotIn("fake-custom", str(harness))
        back = self.post("/settings", revision=harness["revision"], engine="model",
                         custom=True, model="new").json()
        self.assertTrue(back["custom"])
        self.post(revision=back["revision"])
        self.assertEqual(self.call.call_args.args[0]["key"], "fake-custom")

    def test_harness_translate_uses_saved_target_only(self):
        target = "ext:muse"
        saved = self.save_harness(target, model="deepseek-flash").json()
        seen = []

        async def fake_relay(payload):
            seen.append(payload)
            return {"reply": "Check __TW1__."}

        module = sys.modules["tmuxweb_plugin_translate"]
        with patch.object(module, "relay_ask", fake_relay), patch.dict(os.environ):
            os.environ.pop("TMUXWEB_TRANSLATE_KEY", None)
            # A request body naming its own engine/target must be ignored.
            result = self.post(revision=saved["revision"], engine="model", harness="ext:evil")
            self.assertEqual(result.json(), {"text": "Check `foo.py`.", "engine": "harness", "fallback": False})
            self.post(revision=saved["revision"])  # cached, no second ask
            self.assertEqual(self.post(revision=saved["revision"], text="token=abc").status_code, 400)
        self.assertEqual(len(seen), 1)
        payload = seen[0]
        self.assertEqual((payload.target, payload.source, payload.timeout), (target, "translate", 90))
        self.assertNotIn("foo.py", payload.question)
        self.assertIn("__TW1__", payload.question)
        self.assertIn("do not use tools", payload.question)
        self.call.assert_not_called()

    def test_external_translation_uses_dedicated_ask_contract(self):
        import inspect
        module = sys.modules["tmuxweb_plugin_translate"]
        inspect.signature(module.relay_ask).bind(object())
        saved = self.save_harness(allowFreeFallback=True).json()
        async def conflict(payload):
            raise HTTPException(409, "target changed")
        with patch.object(module, "relay_ask", conflict):
            self.assertEqual(self.post(revision=saved["revision"]).status_code, 409)
        self.free.assert_not_called()
        async def temporary(payload):
            raise HTTPException(504, "timeout")
        with patch.object(module, "relay_ask", temporary):
            self.assertTrue(self.post(revision=saved["revision"]).json()["fallback"])

    def test_harness_busy_timeout_missing_and_bad_reply(self):
        saved = self.save_harness().json()
        module = sys.modules["tmuxweb_plugin_translate"]
        cases = [
            (HTTPException(409, "pane tail secret"), 409),
            (RelayTimeoutError("tail secret", "tail"), 504),
            (HTTPException(404, "no such pane"), 409),
            (HTTPException(503, "host error detail"), 502),
        ]
        for error, status in cases:
            async def fail(payload, error=error):
                raise error
            with patch.object(module, "relay_ask", fail):
                result = self.post(revision=saved["revision"])
            self.assertEqual(result.status_code, status, error)
            self.assertNotIn("secret", result.text)
            self.assertNotIn("host error detail", result.text)

        for reply in ["lost the placeholder", "/reset __TW1__", "Check __TW1__.\x1b"]:
            async def bad_reply(payload, reply=reply):
                return {"reply": reply}
            with patch.object(module, "relay_ask", bad_reply):
                self.assertEqual(self.post(revision=saved["revision"]).status_code, 502, reply)
        self.call.assert_not_called()

    def test_harness_survives_preference_saves_and_bad_saved_target(self):
        saved = self.save_harness().json()
        prefs = dict(saved["preferences"], tone="literal")
        kept = self.post("/preferences", revision=saved["revision"], preferences=prefs).json()
        self.assertEqual(self.options()["engine"], "harness")
        # A hand-edited invalid target is reported unready, never relayed to.
        provider.write({"engine": "harness", "harness": "evil target; rm", "revision": "r2",
                        "preferences": prefs, "chats": {}})
        info = self.options()
        self.assertEqual((info["harness"], info["ready"]), ("", False))
        self.assertEqual(self.post(revision="r2").status_code, 409)

    def test_preference_validation_and_concurrent_edits(self):
        prefs = self.client.get("/api/translate/preferences", headers=self.headers).json()["preferences"]
        for bad in (dict(prefs, preview="off"), dict(prefs, key="fail"), {}, dict(prefs, tone="unknown")):
            self.assertEqual(self.post("/preferences", preferences=bad).status_code, 400)
        for bad in ({"x": {}}, {'["%2","s"]': {"text": "discard"}}, {'["%2","s"]': {"incoming": True}}):
            self.assertEqual(self.post("/preferences", preferences=prefs, chats=bad).status_code, 400)
        with concurrent.futures.ThreadPoolExecutor(2) as pool:
            statuses = list(pool.map(lambda mode: self.post(
                "/preferences", preferences=dict(prefs, preview=mode)).status_code, (True, False)))
        self.assertEqual(sorted(statuses), [200, 409])
