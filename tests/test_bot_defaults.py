import json
import os
import tempfile
import tomllib
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import patch

import yaml
from dotenv import dotenv_values

from tmuxweb import bot_home


class BotDefaultsTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name)
        self.host = root/"host"
        self.host.mkdir()
        env = {key:str(self.host) for key, _ in bot_home.PROFILES.values()}
        env.update(TMUXWEB_BOTS_DIR=str(root/"bots"), HOME=str(root))
        patcher = patch.dict(os.environ, env, clear=True)
        patcher.start()
        self.addCleanup(patcher.stop)

    def bot(self, agent, name="first"):
        bot = bot_home.create(name, agent)
        return bot_home.directory(bot["id"])/bot_home.PROFILES[agent][1]

    def test_codex_route_and_login_only(self):
        (self.host/"config.toml").write_text('model="fixture"\nmodel_provider="local"\n'
            '[model_providers.local]\nname="fixture"\nbase_url="https://example.invalid"\n'
            '[model_providers.other]\nname="omit"\n[projects.private]\ntrust_level="trusted"\n')
        auth = self.host/"auth.json"
        auth.write_text('{"OPENAI_API_KEY":"fixture"}')
        (self.host/"history.jsonl").write_text("private")
        with ThreadPoolExecutor(2) as pool:
            profiles = list(pool.map(lambda name:self.bot("codex",name), ["A","B"]))
        for prof in profiles:
            cfg = tomllib.loads((prof/"config.toml").read_text())
            self.assertEqual(set(cfg), {"model","model_provider","model_providers"})
            self.assertEqual(set(cfg["model_providers"]), {"local"})
            self.assertTrue((prof/"auth.json").samefile(auth))
            self.assertEqual((prof/"auth.lock").readlink(),self.host/"auth.lock")
            self.assertFalse((prof/"history.jsonl").exists())
        (self.host/"replacement").write_text("rotated")
        (self.host/"replacement").replace(auth)
        self.assertEqual((profiles[0]/"auth.json").read_text(),"rotated")
        (profiles[0]/"config.toml").write_text('model="mine"')
        self.assertIn("fixture",(profiles[1]/"config.toml").read_text())
        self.assertEqual((self.bot("codex","A")/"config.toml").read_text(),'model="mine"')

    def test_claude_auth_store_and_settings(self):
        (self.host/"settings.json").write_text(json.dumps({"model":"fixture","env":{
            "ANTHROPIC_BASE_URL":"https://example.invalid", "OTHER_SECRET":"omit"},"hooks":{"bad":"omit"}}))
        prof = self.bot("claude")
        cfg = json.loads((prof/"settings.json").read_text())
        self.assertEqual(cfg,{"model":"fixture","env":{"ANTHROPIC_BASE_URL":"https://example.invalid"}})
        bot = bot_home.get(prof.parent.name)
        self.assertEqual(bot_home.environment(bot)["CLAUDE_SECURESTORAGE_CONFIG_DIR"],str(self.host))
        del os.environ["CLAUDE_CONFIG_DIR"]
        self.assertEqual(bot_home.environment(bot)["CLAUDE_SECURESTORAGE_CONFIG_DIR"],"")
        self.assertTrue((prof/"CLAUDE.md").samefile(prof.parent/"SOUL.md"))

    def test_kimi_selected_provider_and_scoped_storage(self):
        (self.host/"config.toml").write_text('default_model="main"\n[models.main]\nprovider="lab"\nmodel="test"\n'
            '[providers.lab]\ntype="openai_legacy"\napi_key_env="LAB_KEY"\n[providers.other]\napi_key="omit"\n'
            '[workspace]\nrequire_trust=false\n')
        (self.host/"credentials").mkdir()
        prof = self.bot("kimi")
        cfg = tomllib.loads((prof/"config.toml").read_text())
        self.assertEqual(set(cfg),{"models","providers","default_model"})
        self.assertEqual(set(cfg["providers"]),{"lab"})
        self.assertFalse((prof/"credentials").exists())
        config = self.host/"config.toml"
        config.write_text(config.read_text().replace('api_key_env="LAB_KEY"',
                                                     'oauth={storage="file",key="fixture"}'))
        (self.host/"credentials/mcp").mkdir()
        token = self.host/"credentials/fixture.json"
        token.write_text("old")
        a, b = self.bot("kimi","second"), self.bot("kimi","third")
        self.assertTrue((a/"credentials/mcp").samefile(self.host/"credentials/mcp"))
        self.assertTrue((a/"oauth").samefile(b/"oauth"))
        tmp = a/"credentials/update.tmp"
        tmp.write_text("rotated")
        tmp.replace(a/"credentials/fixture.json")
        self.assertEqual(token.read_text(),"rotated")
        self.assertEqual((b/"credentials/fixture.json").read_text(),"rotated")
        with patch.dict(os.environ,TMUXWEB_KIMI_SHARE_CREDENTIALS="0"):
            self.assertFalse((self.bot("kimi","private")/"credentials").exists())

    def test_hermes_model_route_without_unrelated_secrets(self):
        (self.host/"config.yaml").write_text('model:\n  default: fixture\n  provider: custom:lab\n'
            'providers:\n  lab:\n    base_url: https://example.invalid\n    key_env: LAB_KEY\n'
            '  unrelated:\n    api_key: omit\ngateway: {token: omit}\n')
        (self.host/".env").write_text("LAB_KEY='fixture'\nOTHER_SECRET=omit\n")
        prof = self.bot("hermes")
        self.assertEqual(set(yaml.safe_load((prof/"config.yaml").read_text())),{"model","providers"})
        self.assertEqual(set(yaml.safe_load((prof/"config.yaml").read_text())["providers"]),{"lab"})
        self.assertEqual(dict(dotenv_values(prof/".env")),{"LAB_KEY":"fixture"})
        self.assertEqual((prof/".env").stat().st_mode & 0o777,0o600)
        self.assertFalse((prof/"auth.json").exists())

    def test_existing_blank_hermes_bot_inherits_on_next_launch(self):
        bot = bot_home.create("旧 Bot", "hermes")
        base = bot_home.directory(bot["id"])
        profile = base / ".hermes"
        before = {name:(base / name).read_bytes() for name in ("SOUL.md", "MEMORY.md")}
        owner = {"model":{"default":"fixture", "provider":"axera", "base_url":"https://example.invalid"},
                 "providers":{"axera":{"key_env":"AXERA_API_KEY"}}}
        (self.host / "config.yaml").write_text(yaml.safe_dump(owner))
        (self.host / ".env").write_text("AXERA_API_KEY=fixture\nOTHER_SECRET=omit\n")
        with ThreadPoolExecutor(4) as pool:
            list(pool.map(lambda _:bot_home.environment(bot), range(4)))
        self.assertEqual(yaml.safe_load((profile / "config.yaml").read_text()),owner)
        self.assertEqual(dict(dotenv_values(profile / ".env")),{"AXERA_API_KEY":"fixture"})
        self.assertEqual({name:(base / name).read_bytes() for name in before},before)
        (profile / "config.yaml").unlink()  # Retry after publishing only .env.
        bot_home.environment(bot)
        self.assertTrue((profile / "config.yaml").is_file())
        (profile / "config.yaml").write_text("model: private\n")
        bot_home.environment(bot)
        self.assertEqual((profile / "config.yaml").read_text(),"model: private\n")
        (profile / "config.yaml").unlink()
        (profile / ".env").write_text("CUSTOM_KEY=private\n")
        bot_home.environment(bot)
        self.assertFalse((profile / "config.yaml").exists())
        self.assertEqual((profile / ".env").read_text(),"CUSTOM_KEY=private\n")

    def test_invalid_settings_never_publish_or_echo_secrets(self):
        (self.host/"config.toml").write_text('SECRET FIXTURE = ]')
        with self.assertRaisesRegex(ValueError,"主机 codex") as caught:
            self.bot("codex")
        self.assertNotIn("FIXTURE",str(caught.exception))
        self.assertEqual(bot_home.listing(),[])
