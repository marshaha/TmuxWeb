"""Exercise native and ACP launches without exposing a live gateway or tmux."""
import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from agy_acp import Antigravity
from tmuxweb import agent_catalog
from tmuxweb.agy_gateway import PREFIX, launch_config, native_args


EXPORTS = r"""
export MM_API_KEY='fake-key'
export AGY_LLM_GATEWAY_URL="https://example.invalid"
export AGY_LLM_GATEWAY_API_KEY="${MM_API_KEY}"
export AGY_LLM_GATEWAY_WIRE_PROTOCOL=openai
export AGY_LLM_GATEWAY_MODELS="one,\
two,three"
export AGY_LLM_GATEWAY_TIER_PRO=two # preferred
export AGY_LLM_GATEWAY_UNKNOWN=ignored
export UNRELATED=unused
"""


class GatewayTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.home = Path(directory.name)
        self.rc = self.home / ".zshrc"
        self.rc.touch(mode=0o600)
        self.rc.write_text(EXPORTS)
        env = patch.dict(os.environ, {"HOME": directory.name, "PATH":"/usr/bin:/bin"}, clear=True)
        env.start()
        self.addCleanup(env.stop)

    def test_allowlist_and_model_precedence(self):
        env, default = launch_config()
        self.assertEqual(default, "two")
        self.assertEqual(env[PREFIX+"MODELS"], "one,two,three")
        self.assertEqual(env[PREFIX+"API_KEY"], "fake-key")
        self.assertEqual(set(env)-set(os.environ), {PREFIX+k for k in ("MODELS","API_KEY","URL","WIRE_PROTOCOL","TIER_PRO")})
        settings = self.home / ".gemini/antigravity-cli/settings.json"
        settings.parent.mkdir(parents=True)
        settings.touch(mode=0o600)
        for value, expected in (("three","three"),("missing","two"),(["one"],"two")):
            settings.write_text(json.dumps(dict(defaultModel=value)))
            self.assertEqual(launch_config()[1], expected)
        self.assertNotIn(PREFIX+"API_KEY", os.environ)

    def test_no_cross_account_merge(self):
        for key in ("URL", "API_KEY", "MODELS"):
            with patch.dict(os.environ, {PREFIX+key:"different"}):
                self.assertEqual(launch_config(), (dict(os.environ), ""))

    def test_reject_unsafe_exports_and_files(self):
        for text in (EXPORTS.replace("https:", "http:"),
                     EXPORTS.replace("fake-key", "$(touch nope)"),
                     EXPORTS.replace("${MM_API_KEY}", "$OTHER_KEY"),
                     EXPORTS + "export AGY_LLM_GATEWAY_URL=$UNSET"):
            self.rc.write_text(text)
            self.assertEqual(launch_config(), (dict(os.environ), ""))
        self.rc.write_text(EXPORTS)
        self.rc.chmod(0o666)
        self.assertEqual(launch_config(), (dict(os.environ), ""))
        self.rc.chmod(0o600)
        self.rc.rename(self.home/"other")
        self.rc.symlink_to(self.home/"other")
        self.assertEqual(launch_config(), (dict(os.environ), ""))

    def test_native_child_only_local_and_remote(self):
        self.rc.write_text("touch should-not-run\n" + EXPORTS)
        binary = self.home/"agy"
        binary.write_text("""#!/bin/sh
test "$AGY_LLM_GATEWAY_API_KEY" = fake-key && test -z "$MM_API_KEY" || exit 2
printf '%s\\n' "$@"
""")
        binary.chmod(0o700)
        for remote in (False, True):
            shell = agent_catalog.session_shell([str(binary), "--print", "hi there"], False, remote=remote)
            self.assertNotIn("fake-key", shell)
            out = subprocess.check_output(["sh","-c",shell], cwd=self.home, text=True)
            self.assertEqual(out.splitlines(), ["--model", "two", "--print", "hi there"])
            self.assertFalse((self.home/"should-not-run").exists())

    def test_native_overrides_resume_and_subcommands(self):
        for args in (["--model=three"],["-m","three"],["--conversation","abc"],["acp"],["--continue"]):
            self.assertEqual(native_args(["agy", *args], "two"), ["agy", *args])
        self.assertEqual(native_args(["agy"], ""), ["agy"])


class SessionTests(unittest.IsolatedAsyncioTestCase):
    async def test_set_only_on_new_session_with_advertised_default(self):
        for resume, model, change in ((None,"two",True),("id","two",False),(None,"missing",False),(None,"one",False)):
            calls = []
            async def call(method, params):
                calls.append((method,params))
                return {"sessionId":"id","models":{"currentModelId":"one",
                        "availableModels":[{"modelId":"one"},{"modelId":"two"},{"modelId":"extra"}]}}
            owner = Antigravity(resume, default_model=model, allowed_models={"one","two","missing"})
            await owner.open(call, {"agentCapabilities":{"loadSession":True}})
            self.assertEqual(owner.models, ["one","two"])
            self.assertEqual(owner.current, "two" if change else "one")
            self.assertEqual(calls[1:], [("session/set_model",{"sessionId":"id","modelId":"two"})] if change else [])
