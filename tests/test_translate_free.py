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
