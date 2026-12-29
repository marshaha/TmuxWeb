"""Free providers (KISS Translator shapes) with intercepted HTTP only."""
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from plugins.translate import free, provider
from tests.test_plugins import PASSWORD, make_app

RESPONSES = {
    "microsoft": [{"translations": [{"text": "你好世界"}]}],
    "google": {"sentences": [{"trans": "你好"}, {"trans": "世界"}]},
    "google2": [["你好<br>世界"], ["en"]],
    "yandexfree": {"text": ["你好世界"], "lang": "en-zh"},
    "deeplfree": {"translations": [{"detected_source_language": "en", "text": "你好世界"}]},
}


class FreeShapeTests(unittest.TestCase):
    def test_request_and_parse_shapes(self):
        for name in free.PROVIDERS:
            method, url, kwargs = free._request(name, "hello\nworld", "zh")
            self.assertTrue(url.startswith("https://"), name)
            self.assertIn("你好", free._parse(name, RESPONSES[name]), name)
        # language codes per KISS mappings
        self.assertEqual(free._request("microsoft", "x", "zh")[2]["params"]["to"], "zh-Hans")
        method, url, kwargs = free._request("deeplfree", "x", "zh")
        self.assertEqual(url, "https://oneshot-free.www.deepl.com/v1/translate")
        self.assertEqual(kwargs["json"]["target_lang"], "zh-Hans")
        self.assertEqual(kwargs["json"]["text"], ["x"])
        self.assertEqual(kwargs["headers"]["Authorization"], "None")
        self.assertEqual(free._request("deeplfree", "x", "en")[2]["json"]["target_lang"], "en-US")


class FreeEngineTests(unittest.TestCase):
    def setUp(self):
        tmp = self.enterContext(TemporaryDirectory())
        self.enterContext(patch.object(provider, "directory", return_value=Path(tmp)))
        self.enterContext(patch.dict(os.environ, TMUXWEB_TRANSLATE_KEY="", DEEPSEEK_API_KEY=""))
        self.client = self.enterContext(make_app(plugins="translate"))
        self.headers = {"X-Tmuxweb-Translate": "chat"}
        self.client.post("/login", data={"password": PASSWORD})
        self.fake = self.enterContext(patch.object(free, "translate"))

        async def fake(name, text, target):
            return "Check __TW1__."
        self.fake.side_effect = fake

    def test_free_engine_save_and_translate(self):
        options = self.client.get("/api/translate/options", headers=self.headers).json()
        self.assertEqual(options["freeProviders"], list(free.PROVIDERS))
        saved = self.client.post("/api/translate/settings", headers=self.headers, json={
            "revision": options["revision"], "engine": "free", "freeProvider": "google2",
            "model": "deepseek-flash", "prompts": options["prompts"]})
        self.assertEqual(saved.status_code, 200, saved.text)
        self.assertTrue(saved.json()["ready"])
        self.assertEqual(saved.json()["freeProvider"], "google2")
        result = self.client.post("/api/translate", headers=self.headers, json={
            "tone": "technical", "target": "en", "revision": saved.json()["revision"],
            "text": "检查 `foo.py`"})
        self.assertEqual(result.json(), {"text": "Check `foo.py`.", "engine": "free", "freeProvider": "google2", "fallback": False})
        self.assertEqual(self.fake.call_args.args[0], "google2")
        self.assertNotIn("foo.py", self.fake.call_args.args[1])

    def test_bad_provider_rejected(self):
        options = self.client.get("/api/translate/options", headers=self.headers).json()
        saved = self.client.post("/api/translate/settings", headers=self.headers, json={
            "revision": options["revision"], "engine": "free", "freeProvider": "nope",
            "model": "deepseek-flash", "prompts": options["prompts"]})
        self.assertEqual(saved.status_code, 400)


class FallbackTests(unittest.TestCase):
    def setUp(self):
        tmp = self.enterContext(TemporaryDirectory())
        self.enterContext(patch.object(provider, "directory", return_value=Path(tmp)))
        self.enterContext(patch.dict(os.environ, TMUXWEB_TRANSLATE_KEY="", DEEPSEEK_API_KEY=""))
        self.client = self.enterContext(make_app(plugins="translate"))
        self.headers = {"X-Tmuxweb-Translate": "chat"}
        self.client.post("/login", data={"password": PASSWORD})
        self.fake = self.enterContext(patch.object(free, "translate"))
        async def fake(name, text, target):
            return "Check __TW1__."
        self.fake.side_effect = fake

    def options(self):
        return self.client.get("/api/translate/options", headers=self.headers).json()

    def translate(self, revision):
        return self.client.post("/api/translate", headers=self.headers, json={
            "tone": "technical", "target": "en", "revision": revision,
            "text": "检查 `foo.py`"})

    def test_missing_model_requires_explicit_opt_in(self):
        opts = self.options()
        self.assertFalse(opts["ready"])
        self.assertFalse(opts["allowFreeFallback"])
        self.assertEqual(self.translate(opts["revision"]).status_code, 409)
        self.fake.assert_not_called()
        cfg = {"revision": opts["revision"], "model": "deepseek-flash", "engine": "model",
               "freeProvider": "microsoft", "allowFreeFallback": True}
        saved = self.client.post("/api/translate/settings", headers=self.headers, json=cfg).json()
        self.assertTrue(saved["allowFreeFallback"])
        self.assertTrue(self.translate(saved["revision"]).json()["fallback"])
        self.assertEqual(self.fake.call_args.args[0], "microsoft")
        cfg.update(revision=saved["revision"], allowFreeFallback=False)
        off = self.client.post("/api/translate/settings", headers=self.headers, json=cfg).json()
        self.assertEqual(self.translate(off["revision"]).status_code, 409)
        self.assertEqual(self.fake.await_count, 1)

    def test_probe_fixed_input_and_cooldown(self):
        path = "/api/translate/probe"
        cfg = {"freeProvider": "microsoft"}
        self.assertEqual(self.client.post(path, json=cfg).status_code, 403)
        self.assertEqual(self.client.post(path, headers=self.headers, json=dict(cfg, text="private")).status_code, 400)
        self.assertEqual(self.client.post(path, headers=self.headers, json={"freeProvider": "custom"}).status_code, 400)
        self.fake.assert_not_called()
        self.fake.side_effect = None
        self.fake.return_value = "你好，世界"
        response = self.client.post(path, headers=self.headers, json=cfg)
        self.assertEqual(set(response.json()), {"provider", "latencyMs"})
        self.fake.assert_awaited_once_with("microsoft", "Hello world", "zh")
        self.assertEqual(self.client.post(path, headers=self.headers, json=cfg).status_code, 429)

    def test_markdown_repair(self):
        source = "## Hello\n\n- First\n- Second __TW1__"
        self.assertEqual(free.restore_blocks(source, "##标题\n一\n-二 __TW1__"),
                         "## 标题\n\n- 一\n- 二 __TW1__")
        with self.assertRaises(ValueError):
            free.restore_blocks(source, "标题\n合并两行")

    def test_only_free_provider_specified_selects_free_engine(self):
        saved = self.client.post("/api/translate/settings", headers=self.headers, json={
            "revision": self.options()["revision"], "freeProvider": "deeplfree",
            "model": "deepseek-flash", "prompts": self.options()["prompts"]})
        self.assertEqual(saved.status_code, 200, saved.text)
        self.assertEqual((saved.json()["engine"], saved.json()["freeProvider"]),
                         ("free", "deeplfree"))
        self.translate(saved.json()["revision"])
        self.assertEqual(self.fake.call_args.args[0], "deeplfree")

    def test_model_exception_falls_back_to_google2(self):
        with patch.dict(os.environ, TMUXWEB_TRANSLATE_KEY="fake-secret"), \
                patch.object(provider, "call", side_effect=ValueError("boom")):
            opts = self.options()
            self.assertEqual(self.translate(opts["revision"]).status_code, 502)
            self.fake.assert_not_called()
            cfg = {"revision": opts["revision"], "model": "deepseek-flash", "allowFreeFallback": True}
            saved = self.client.post("/api/translate/settings", headers=self.headers, json=cfg).json()
            result = self.translate(saved["revision"])
            self.assertEqual(self.translate(saved["revision"]).json(), result.json())
        self.assertEqual(result.json(), {"text": "Check `foo.py`.", "engine": "free", "freeProvider": "google2", "fallback": True})
        self.assertEqual(self.fake.call_args.args[0], "google2")


class ProbeTests(unittest.TestCase):
    def test_probe_all_reports_each_provider(self):
        import asyncio
        async def fake(name, text, target):
            if name == "google":
                raise ValueError("429")
            return "你好世界"
        with patch.object(free, "translate", side_effect=fake):
            results = asyncio.run(free.probe_all())
        self.assertEqual(set(results), set(free.PROVIDERS))
        self.assertFalse(results["google"][0])
        self.assertTrue(results["google2"][0])

    @unittest.skipUnless(os.environ.get("TMUXWEB_TRANSLATE_LIVE") == "1",
                         "live free-provider connectivity (regression runs set this)")
    def test_live_free_provider_connectivity(self):
        import asyncio
        results = asyncio.run(free.probe_all())
        for name, (ok, detail) in results.items():
            print(f"free-translate {name}: {'ok' if ok else 'FAIL'} {detail}")
        self.assertTrue(results[free.DEFAULT_PROVIDER][0], results)
