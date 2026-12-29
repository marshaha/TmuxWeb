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
        self.enterContext(patch.dict(os.environ, TMUXWEB_TRANSLATE_KEY=""))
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
        self.assertEqual(result.json(), {"text": "Check `foo.py`."})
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
        self.enterContext(patch.dict(os.environ, TMUXWEB_TRANSLATE_KEY=""))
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

    def test_undefined_model_falls_back_to_google2(self):
        options = self.options()
        self.assertEqual(options["freeProvider"], "google2")
        self.assertTrue(options["ready"])
        result = self.translate(options["revision"])
        self.assertEqual(result.json(), {"text": "Check `foo.py`."})
        self.assertEqual(self.fake.call_args.args[0], "google2")

    def test_undefined_harness_falls_back_to_specified_free(self):
        saved = self.client.post("/api/translate/settings", headers=self.headers, json={
            "revision": self.options()["revision"], "engine": "harness", "harness": "",
            "freeProvider": "yandexfree", "model": "deepseek-flash",
            "prompts": self.options()["prompts"]})
        self.assertEqual(saved.status_code, 200, saved.text)
        self.assertEqual(self.translate(saved.json()["revision"]).json(),
                         {"text": "Check `foo.py`."})
        self.assertEqual(self.fake.call_args.args[0], "yandexfree")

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
            result = self.translate(self.options()["revision"])
        self.assertEqual(result.json(), {"text": "Check `foo.py`."})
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
