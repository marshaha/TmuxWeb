"""Only fake credentials and intercepted providers. No actual harness or API traffic."""
import concurrent.futures
import asyncio
import os
import socket
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
from urllib.parse import urlsplit

from plugins.translate import provider
from tests.test_plugins import PASSWORD, make_app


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
        self.assertEqual(results, [{"text":"Check `foo.py`."}]*5)
        self.call.assert_called_once()
        item, payload = self.call.call_args.args
        self.assertNotIn("foo.py", str(payload))
        self.assertEqual(item["model"], "deepseek-flash")
        self.assertEqual(payload["thinking"]["type"], "disabled")
        self.post(target="zh")
        self.assertEqual(self.call.call_count, 2)

    def test_block_sensitive_invalid_and_incomplete(self):
        for text in ["token=abc", "/reset", "info sk-1234567890abcdefgh", "x"*16001, "\x1b", ""]:
            self.assertEqual(self.post(text=text).status_code, 400)
        code = "```python\nprint(1)\n```"
        self.assertEqual(self.post(text=code).json(), {"text":code})
        self.call.assert_not_called()
        for value in ["", "/reset __TW1__", "lost placeholder", "hello __TW1__\x1b"]:
            self.call.return_value = value
            self.assertEqual(self.post().status_code, 502)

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
