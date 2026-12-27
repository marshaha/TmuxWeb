"""Headless login sessions (identifier + one-time code -> account).

The login worker is faked with a small Python script speaking the
login-worker.mjs JSON-lines protocol; the real worker/core are
covered by the node tests under clients/muse-link/headless/.
"""

import json
import sys
import tempfile
import time
from pathlib import Path
from unittest import TestCase

from plugins.muse.accounts import AccountError
from plugins.muse.headless_login import (
    find_chrome_path, validate_login_credential)
from tests.test_muse_accounts import CREDENTIAL, create_account
from tests.test_muse_link import muse_app, CHAT

IDENTIFIER = "person@example.test"
OTP = "123456"

FAKE_WORKER = r"""
import json, sys

def emit(obj):
    print(json.dumps(obj), flush=True)

start = json.loads(sys.stdin.readline())
assert start["type"] == "start", start
assert start["identifier"], start
assert start["proxy"] == "http://127.0.0.1:7890", start["proxy"]
assert start["chrome_path"] == "/fake/chrome", start["chrome_path"]
if start["identifier"].startswith("fail@"):
    emit({"type": "stage", "stage": "open-login"})
    emit({"type": "error", "code": "MUSE_HEADLESS_MANUAL_REQUIRED",
          "message": "需要人工接管", "stage": "identifier"})
    sys.exit(2)
emit({"type": "stage", "stage": "identifier-submitted"})
attempt = 0
while True:
    attempt += 1
    emit({"type": "need_otp", "attempt": attempt})
    line = sys.stdin.readline()
    if not line:
        sys.exit(2)
    code = json.loads(line)["code"]
    if code != "123456":
        continue
    emit({"type": "stage", "stage": "export"})
    emit({"type": "done", "credential": {
        "kind": "muse-session-export", "version": 1,
        "accountId": start["account_id"],
        "nodeId": "node-fake",
        "cookies": [{"name": "hatch_sess", "value": "LOGIN-SECRET",
                     "domain": ".muse.ai", "path": "/",
                     "secure": True, "httpOnly": True}],
        "client": {"userAgent": "fake"},
        "gateway": {"gatewayUrl": "wss://vm-fake.metaaivm.com/",
                    "vmId": "vm-fake"}}})
    sys.exit(0)
"""


def fake_worker_config(tmp):
    worker = Path(tmp) / "fake_login_worker.py"
    worker.write_text(FAKE_WORKER)
    return {"headless_login_worker": [sys.executable, str(worker)],
            "headless_login_chrome_path": "/fake/chrome",
            "headless_proxy": "http://127.0.0.1:7890"}


def wait_state(client, session_id, states, timeout=10.0):
    deadline = time.time() + timeout
    last = None
    while time.time() < deadline:
        response = client.get(
            "/api/muse/headless-login/" + session_id)
        assert response.status_code == 200, response.text
        last = response.json()
        if last["state"] in states:
            return last
        time.sleep(0.02)
    raise AssertionError("state never reached %s (last=%r)"
                         % (states, last))


def start_login(client, **overrides):
    body = {"name": "主账号", "identifier": IDENTIFIER}
    body.update(overrides)
    return client.post("/api/muse/headless-login/start",
                       json=body, headers=CHAT)


class HeadlessLoginApiTest(TestCase):
    def test_full_flow_creates_encrypted_account(self):
        with tempfile.TemporaryDirectory() as tmp, \
                muse_app(config_extra=fake_worker_config(tmp)) \
                as (client, data_dir):
            response = start_login(client, muse_id="juyan")
            self.assertEqual(response.status_code, 201, response.text)
            session = response.json()
            self.assertIn(session["state"], ("starting", "need_otp"))
            self.assertNotIn(IDENTIFIER, response.text)
            session_id = session["id"]

            waiting = wait_state(client, session_id, ("need_otp",))
            self.assertEqual(waiting["attempt"], 1)

            # Wrong code: back to need_otp with a retry detail.
            wrong = client.post(
                "/api/muse/headless-login/%s/otp" % session_id,
                json={"code": "000000"}, headers=CHAT)
            self.assertEqual(wrong.status_code, 200, wrong.text)
            self.assertEqual(wrong.json()["state"], "verifying")
            waiting = wait_state(client, session_id, ("need_otp",))
            self.assertEqual(waiting["attempt"], 2)
            self.assertIn("重新输入", waiting["detail"])

            ok = client.post(
                "/api/muse/headless-login/%s/otp" % session_id,
                json={"code": OTP}, headers=CHAT)
            self.assertEqual(ok.status_code, 200, ok.text)
            done = wait_state(client, session_id, ("done",))
            account = done["account"]
            self.assertEqual(account["source"], "headless_login")
            self.assertEqual(account["name"], "主账号")
            self.assertEqual(account["muse_id"], "juyan")
            self.assertTrue(account["headless_enabled"])
            self.assertEqual(done["account_id"], account["id"])
            self.assertNotIn("LOGIN-SECRET", json.dumps(done))
            # Owner asked account info to show the email in full: the
            # identifier appears exactly once, as account.email.
            self.assertEqual(account["email"], IDENTIFIER)
            self.assertEqual(json.dumps(done).count(IDENTIFIER), 1)

            listed = client.get("/api/muse/accounts").json()["items"]
            self.assertEqual([row["id"] for row in listed],
                             [account["id"]])
            store = (data_dir / "accounts.json").read_text()
            self.assertNotIn("LOGIN-SECRET", store)
            # Stored once, as the account's display email (see above).
            self.assertEqual(store.count(IDENTIFIER), 1)
            state = (data_dir / "state.json").read_text()
            self.assertNotIn(IDENTIFIER, state)
            self.assertNotIn('"%s"' % OTP, state)

            audit = client.get("/api/muse/audit").json()["items"]
            actions = [entry["action"] for entry in audit]
            self.assertIn("headless_login.started", actions)
            self.assertIn("headless_login.completed", actions)
            self.assertNotIn(IDENTIFIER, json.dumps(audit))
            self.assertNotIn("LOGIN-SECRET", json.dumps(audit))

            # Terminal session: no more OTP accepted.
            late = client.post(
                "/api/muse/headless-login/%s/otp" % session_id,
                json={"code": OTP}, headers=CHAT)
            self.assertEqual(late.status_code, 409)

    def test_relogin_patches_account_in_place(self):
        with tempfile.TemporaryDirectory() as tmp, \
                muse_app(config_extra=fake_worker_config(tmp)) \
                as (client, _):
            before = create_account(client).json()
            response = start_login(client, name="",
                                   account_id=before["id"])
            self.assertEqual(response.status_code, 201, response.text)
            session_id = response.json()["id"]
            self.assertTrue(response.json()["relogin"])
            wait_state(client, session_id, ("need_otp",))
            client.post("/api/muse/headless-login/%s/otp" % session_id,
                        json={"code": OTP}, headers=CHAT)
            done = wait_state(client, session_id, ("done",))
            account = done["account"]
            self.assertEqual(account["id"], before["id"])
            self.assertEqual(account["source"], "headless_login")
            self.assertNotEqual(account["fingerprint"],
                                before["fingerprint"])
            # Name and binding survive an unnamed re-login.
            self.assertEqual(account["name"], before["name"])
            self.assertEqual(account["muse_id"], before["muse_id"])
            listed = client.get("/api/muse/accounts").json()["items"]
            self.assertEqual(len(listed), 1)

    def test_cancel_replace_and_unknown_session(self):
        with tempfile.TemporaryDirectory() as tmp, \
                muse_app(config_extra=fake_worker_config(tmp)) \
                as (client, _):
            first = start_login(client).json()["id"]
            wait_state(client, first, ("need_otp",))
            # A second start cancels the first (one login at a time).
            second = start_login(client).json()["id"]
            cancelled = wait_state(client, first, ("cancelled",))
            self.assertIn("取代", cancelled["detail"])
            wait_state(client, second, ("need_otp",))
            response = client.post(
                "/api/muse/headless-login/%s/cancel" % second,
                json={}, headers=CHAT)
            self.assertEqual(response.status_code, 200, response.text)
            self.assertEqual(response.json()["state"], "cancelled")
            # Cancel is idempotent; OTP after cancel is a conflict.
            again = client.post(
                "/api/muse/headless-login/%s/cancel" % second,
                json={}, headers=CHAT)
            self.assertEqual(again.json()["state"], "cancelled")
            self.assertEqual(client.post(
                "/api/muse/headless-login/%s/otp" % second,
                json={"code": OTP}, headers=CHAT).status_code, 409)
            self.assertEqual(client.get(
                "/api/muse/headless-login/nope").status_code, 404)
            self.assertEqual(client.post(
                "/api/muse/headless-login/nope/otp",
                json={"code": OTP}, headers=CHAT).status_code, 404)
            self.assertEqual(client.post(
                "/api/muse/headless-login/nope/cancel",
                json={}, headers=CHAT).status_code, 404)
            audit = client.get("/api/muse/audit").json()["items"]
            self.assertIn("headless_login.cancelled",
                          [entry["action"] for entry in audit])
            self.assertNotIn(IDENTIFIER, json.dumps(audit))

    def test_worker_error_creates_no_account(self):
        with tempfile.TemporaryDirectory() as tmp, \
                muse_app(config_extra=fake_worker_config(tmp)) \
                as (client, _):
            response = start_login(client,
                                   identifier="fail@example.test")
            self.assertEqual(response.status_code, 201, response.text)
            failed = wait_state(client, response.json()["id"],
                                ("error",))
            self.assertEqual(failed["error"]["code"],
                             "MUSE_HEADLESS_MANUAL_REQUIRED")
            self.assertIsNone(failed["account"])
            self.assertEqual(
                client.get("/api/muse/accounts").json()["items"], [])
            audit = client.get("/api/muse/audit").json()["items"]
            self.assertIn("headless_login.failed",
                          [entry["action"] for entry in audit])
            self.assertNotIn("fail@example.test", json.dumps(audit))

    def test_gates_and_validation(self):
        with tempfile.TemporaryDirectory() as tmp, \
                muse_app(config_extra=fake_worker_config(tmp)) \
                as (client, _):
            # Writes need the chat header, like credential import.
            self.assertEqual(client.post(
                "/api/muse/headless-login/start",
                json={"identifier": IDENTIFIER}).status_code, 403)
            self.assertEqual(start_login(
                client, identifier="has space@example.test"
            ).status_code, 422)
            self.assertEqual(start_login(
                client, account_id="missing").status_code, 404)
            self.assertEqual(start_login(
                client, muse_id="bad id!").status_code, 422)
            session_id = start_login(client).json()["id"]
            wait_state(client, session_id, ("need_otp",))
            self.assertEqual(client.post(
                "/api/muse/headless-login/%s/otp" % session_id,
                json={"code": "!!"}, headers=CHAT).status_code, 422)
            client.post("/api/muse/headless-login/%s/cancel"
                        % session_id, json={}, headers=CHAT)
        with muse_app(login=False) as (client, _):
            self.assertEqual(client.get(
                "/api/muse/headless-login/x").status_code, 401)

    def test_missing_chrome_is_named(self):
        with tempfile.TemporaryDirectory() as tmp:
            config = fake_worker_config(tmp)
            config.pop("headless_login_chrome_path")
            # Empty Playwright cache + no system chrome on PATH.
            with muse_app(config_extra=config) as (client, _):
                plugin = client.app.state.plugins.loaded["muse"]
                plugin.headless_login._chrome_path = lambda: None
                response = start_login(client)
                self.assertEqual(response.status_code, 501,
                                 response.text)
                self.assertIn("Chromium", response.json()["detail"])


class HeadlessLoginUnitTest(TestCase):
    def test_find_chrome_path_cache_and_config(self):
        with tempfile.TemporaryDirectory() as tmp:
            cache = Path(tmp) / "ms-playwright"
            old = cache / "chromium-1000" / "chrome-linux" / "chrome"
            new = cache / "chromium-1259" / "chrome-linux64" / "chrome"
            shell = (cache / "chromium_headless_shell-1259"
                     / "chrome-headless-shell-linux64"
                     / "chrome-headless-shell")
            for path in (old, new, shell):
                path.parent.mkdir(parents=True)
                path.write_text("#!/bin/sh\n")
                path.chmod(0o755)
            env = {"PLAYWRIGHT_BROWSERS_PATH": str(cache),
                   "HOME": tmp, "PATH": ""}
            # Newest full Chromium wins over older and headless shell.
            self.assertEqual(find_chrome_path(env=env), str(new))
            # Config wins over everything, returned as set.
            self.assertEqual(
                find_chrome_path("/opt/chrome", env=env), "/opt/chrome")
            self.assertEqual(
                find_chrome_path(env={**env,
                                      "CHROME_PATH": "/env/chrome"}),
                "/env/chrome")
            new.unlink()
            old.unlink()
            self.assertEqual(find_chrome_path(env=env), str(shell))

    def test_validate_login_credential(self):
        good = {
            "kind": "muse-session-export", "accountId": "a",
            "nodeId": "node",
            "cookies": [{"name": "hatch_sess", "value": "v",
                         "domain": ".muse.ai"}],
            "gateway": {"gatewayUrl": "wss://vm.metaaivm.com/",
                        "vmId": "vm"}}
        self.assertIs(validate_login_credential(good), good)
        for bad in (
                {**good, "gateway": {
                    "gatewayUrl": "wss://evil.example.com/",
                    "vmId": "vm"}},
                {**good, "nodeId": ""},
                {**good, "gateway": {
                    "gatewayUrl": "wss://vm.metaaivm.com/"}},
                {**good, "cookies": [{
                    "name": "other", "value": "v",
                    "domain": ".muse.ai"}]},
                CREDENTIAL):
            with self.assertRaises(AccountError, msg=repr(bad)):
                validate_login_credential(bad)
