"""Headless Muse accounts + optional server browser login."""

import json
import os
import stat
import time
from unittest import TestCase

from plugins.muse.accounts import AccountStore, validate_credential, AccountError
from plugins.muse.browser_login import (
    BrowserLoginManager, is_tailnet_client)
from tests.test_muse_link import muse_app, TOKEN, CHAT

CREDENTIAL = {
    "version": 1,
    "origin": "https://muse.ai/",
    "cookies": [
        {"name": "session", "value": "SECRET-COOKIE-VALUE",
         "domain": ".metaaivm.com", "path": "/",
         "expires": time.time() + 86400, "secure": True,
         "httpOnly": True},
    ],
    "storage": {"local": {"k": "SECRET-STORAGE"}},
}


def create_account(client, **overrides):
    body = {"credential": CREDENTIAL, "name": "主账号",
            "muse_id": "juyan", "source": "test"}
    body.update(overrides)
    return client.post("/api/muse/accounts", json=body, headers=CHAT)


class AccountApiTest(TestCase):
    def test_crud_redacts_and_encrypts_at_rest(self):
        with muse_app() as (client, data_dir):
            response = create_account(client)
            self.assertEqual(response.status_code, 201, response.text)
            row = response.json()
            self.assertNotIn("SECRET", response.text)
            self.assertEqual(row["cookie_count"], 1)
            self.assertEqual(row["ingress_host"], "hatch.metaaivm.com")
            account_id = row["id"]

            listed = client.get("/api/muse/accounts")
            self.assertEqual(listed.status_code, 200)
            self.assertNotIn("SECRET", listed.text)
            self.assertEqual(len(listed.json()["items"]), 1)
            # Default off, both switches.
            self.assertEqual(listed.json()["settings"], {
                "headless_enabled": False,
                "browser_login_enabled": False})

            store = data_dir / "accounts.json"
            key = data_dir / "accounts.key"
            self.assertEqual(stat.S_IMODE(store.stat().st_mode), 0o600)
            self.assertEqual(stat.S_IMODE(key.stat().st_mode), 0o600)
            self.assertNotIn("SECRET", store.read_text())

            patched = client.patch(
                "/api/muse/accounts/" + account_id,
                json={"name": "改名", "headless_enabled": True},
                headers=CHAT)
            self.assertEqual(patched.status_code, 200, patched.text)
            self.assertEqual(patched.json()["name"], "改名")
            self.assertTrue(patched.json()["headless_enabled"])
            self.assertNotIn("SECRET", patched.text)

            deleted = client.delete(
                "/api/muse/accounts/" + account_id, headers=CHAT)
            self.assertEqual(deleted.status_code, 200)
            self.assertEqual(
                client.get("/api/muse/accounts/" + account_id).status_code,
                404)

            audit = client.get("/api/muse/audit").json()["items"]
            actions = [entry["action"] for entry in audit]
            for expected in ("account.created", "account.updated",
                             "account.deleted"):
                self.assertIn(expected, actions)
            self.assertNotIn("SECRET", json.dumps(audit))

    def test_write_requires_chat_header_and_login(self):
        with muse_app() as (client, _):
            response = client.post("/api/muse/accounts", json={
                "credential": CREDENTIAL})
            self.assertEqual(response.status_code, 403)
        with muse_app(login=False) as (client, _):
            self.assertEqual(
                client.get("/api/muse/accounts").status_code, 401)

    def test_ingress_whitelist_and_cookie_domains(self):
        with muse_app() as (client, _):
            for credential in (
                    {**CREDENTIAL, "ingress_url":
                     "https://evil.example.com/ws"},
                    {**CREDENTIAL, "host": "169.254.169.254"},
                    {"cookies": [{"name": "a", "value": "b",
                                  "domain": "evil.example.com"}]},
                    {"cookies": []},
                    {"unrelated": True}):
                response = create_account(client, credential=credential)
                self.assertEqual(response.status_code, 422, response.text)
            ok = create_account(client, credential={
                **CREDENTIAL,
                "ingress_url": "wss://hatch.metaaivm.com/ws"})
            self.assertEqual(ok.status_code, 201, ok.text)

    def test_duplicate_id_conflicts_and_patch_credential(self):
        with muse_app() as (client, _):
            first = create_account(client, id="main")
            self.assertEqual(first.status_code, 201, first.text)
            self.assertEqual(create_account(client, id="main").status_code,
                             409)
            rotated = {"cookie": "session=NEW-SECRET"}
            patched = client.patch("/api/muse/accounts/main",
                                   json={"credential": rotated},
                                   headers=CHAT)
            self.assertEqual(patched.status_code, 200, patched.text)
            self.assertNotIn("NEW-SECRET", patched.text)
            self.assertNotEqual(patched.json()["fingerprint"],
                                first.json()["fingerprint"])

    def test_probe_expired_and_injected(self):
        expired = {"cookies": [{
            "name": "s", "value": "v", "domain": "muse.ai",
            "expires": time.time() - 10}]}
        with muse_app() as (client, _):
            account_id = create_account(
                client, credential=expired).json()["id"]
            probe = client.post(
                "/api/muse/accounts/%s/probe" % account_id,
                json={}, headers=CHAT)
            self.assertEqual(probe.status_code, 200, probe.text)
            self.assertEqual(probe.json()["probe"]["state"], "expired")
            self.assertFalse(probe.json()["probe"]["auth_verified"])

            plugin = client.app.state.plugins.loaded["muse"]
            plugin.ctx.config["headless_probe"] = (
                lambda _id, _cred: {"state": "connected",
                                    "detail": "fake core ok",
                                    "auth_verified": True})
            fresh = create_account(client).json()["id"]
            probe = client.post("/api/muse/accounts/%s/probe" % fresh,
                                json={}, headers=CHAT)
            self.assertEqual(probe.json()["probe"]["state"], "connected")
            row = client.get("/api/muse/accounts/" + fresh).json()
            self.assertEqual(row["last_probe"]["state"], "connected")

    def test_probe_goes_through_worker_with_proxy(self):
        # Default probe must spawn the headless worker with the host
        # 7890 proxy (same route as live sends), never a direct TLS
        # check that misreports network_blocked on robo.
        import sys
        import tempfile
        from pathlib import Path
        script = (
            "import json,sys\n"
            "req=json.loads(sys.stdin.readline())\n"
            "assert req['type']=='probe'\n"
            "assert req['proxy']=='http://127.0.0.1:7890', req['proxy']\n"
            "assert req['ingress_host']=='hatch.metaaivm.com'\n"
            "print(json.dumps({'type':'probe_result',"
            "'state':'connected','detail':'Noise 连接建立'}))\n")
        with tempfile.TemporaryDirectory() as tmp:
            worker = Path(tmp) / "fake_worker.py"
            worker.write_text(script)
            with muse_app() as (client, _):
                plugin = client.app.state.plugins.loaded["muse"]
                plugin.ctx.config["headless_worker"] = [
                    sys.executable, str(worker)]
                plugin.ctx.config.pop("headless_proxy", None)
                account_id = create_account(client).json()["id"]
                probe = client.post(
                    "/api/muse/accounts/%s/probe" % account_id,
                    json={}, headers=CHAT)
                self.assertEqual(probe.status_code, 200, probe.text)
                result = probe.json()["probe"]
                self.assertEqual(result["state"], "connected")
                self.assertTrue(result["auth_verified"])
                self.assertEqual(result["via"], "worker")
                self.assertEqual(result["proxy"],
                                 "http://127.0.0.1:7890")
                self.assertNotIn("SECRET", probe.text)
                row = client.get(
                    "/api/muse/accounts/" + account_id).json()
                self.assertEqual(row["last_probe"]["state"],
                                 "connected")

    def test_link_credential_fetch_gates(self):
        with muse_app() as (client, _):
            account_id = create_account(
                client, headless_enabled=True).json()["id"]
            headers = {"X-Muse-Link-Token": TOKEN, "X-Muse-Id": "juyan"}
            # Global switch off by default: no credential leaves.
            response = client.get(
                "/api/muse/link/accounts/" + account_id, headers=headers)
            self.assertEqual(response.status_code, 403)
            client.patch("/api/muse/headless/settings",
                         json={"headless_enabled": True}, headers=CHAT)
            # Wrong Muse binding / bad token.
            self.assertEqual(client.get(
                "/api/muse/link/accounts/" + account_id,
                headers={**headers, "X-Muse-Id": "other"}).status_code,
                404)
            self.assertEqual(client.get(
                "/api/muse/link/accounts/" + account_id,
                headers={**headers,
                         "X-Muse-Link-Token": "wrong"}).status_code, 403)
            response = client.get(
                "/api/muse/link/accounts/" + account_id, headers=headers)
            self.assertEqual(response.status_code, 200, response.text)
            self.assertEqual(
                response.json()["credential"]["cookies"][0]["value"],
                "SECRET-COOKIE-VALUE")
            audit = client.get("/api/muse/audit").json()["items"]
            self.assertIn("account.credential_fetched",
                          [entry["action"] for entry in audit])
            self.assertNotIn("SECRET", json.dumps(audit))

    def test_settings_patch_audited_and_browser_default_off(self):
        with muse_app() as (client, _):
            settings = client.get("/api/muse/headless/settings").json()
            self.assertFalse(settings["settings"]["headless_enabled"])
            self.assertFalse(
                settings["settings"]["browser_login_enabled"])
            # Start is refused while the switch is off (and the test
            # client is not on the tailnet either way).
            response = client.post("/api/muse/browser-login/start",
                                   json={}, headers=CHAT)
            self.assertIn(response.status_code, (403,))
            client.patch("/api/muse/headless/settings",
                         json={"browser_login_enabled": True},
                         headers=CHAT)
            response = client.post("/api/muse/browser-login/start",
                                   json={}, headers=CHAT)
            # Enabled but not tailnet: still refused.
            self.assertEqual(response.status_code, 403)
            self.assertIn("tailnet", response.json()["detail"])


class BrowserLoginTest(TestCase):
    def test_tailnet_judgement(self):
        self.assertTrue(is_tailnet_client("100.123.123.3"))
        self.assertTrue(is_tailnet_client("127.0.0.1"))
        self.assertFalse(is_tailnet_client("8.8.8.8"))
        self.assertFalse(is_tailnet_client("192.168.1.5"))
        self.assertFalse(is_tailnet_client("testclient"))
        self.assertTrue(is_tailnet_client("192.168.1.5",
                                          ["192.168.1.0/24"]))

    def test_manager_lifecycle_with_fake_container(self):
        calls = []

        class Result:
            def __init__(self, stdout="", returncode=0):
                self.stdout = stdout
                self.stderr = ""
                self.returncode = returncode

        def fake_run(argv, timeout=30):
            calls.append(argv)
            if argv[1] == "port":
                port = "32768" if "6080" in argv[3] else "32769"
                return Result("127.0.0.1:%s\n" % port)
            return Result("container-id\n")

        caps = {"available": True, "missing": [],
                "runtime": "/usr/bin/docker",
                "image": "tmuxweb-muse-login:latest"}
        manager = BrowserLoginManager(
            run=fake_run, caps_fn=lambda: caps)
        session = manager.start(account_name="a", muse_id="juyan")
        run_argv = calls[0]
        joined = " ".join(run_argv)
        # Disposable: --rm, no volumes, tmpfs profile, loopback ports.
        self.assertIn("--rm", run_argv)
        self.assertNotIn("-v", run_argv)
        self.assertNotIn("--volume", joined)
        self.assertIn("--tmpfs", run_argv)
        self.assertIn("127.0.0.1::6080", run_argv)
        self.assertIn("127.0.0.1::9223", run_argv)
        # Host proxy on 7890.
        self.assertIn("host.docker.internal:host-gateway", run_argv)
        self.assertIn(
            "HTTPS_PROXY=http://host.docker.internal:7890", run_argv)
        self.assertIn("TZ=America/Los_Angeles", run_argv)
        self.assertIn("LANG=en_US.UTF-8", run_argv)
        self.assertIsNone(manager.session_for(session["id"], "wrong"))
        self.assertIsNotNone(
            manager.session_for(session["id"], session["token"]))
        with self.assertRaises(Exception):
            manager.export_credential(session["id"], "wrong")
        # Stop destroys the container (profile with it).
        self.assertTrue(manager.stop())
        self.assertEqual(calls[-1][1:3], ["rm", "-f"])
        self.assertFalse(manager.status()["active"])
        # Next account: a brand-new container name.
        first_container = run_argv[run_argv.index("--name") + 1]
        manager.start(account_name="b")
        second = [c for c in calls if c[1] == "run"][-1]
        self.assertNotEqual(
            second[second.index("--name") + 1], first_container)
        manager.stop()

    def test_manager_missing_components_named(self):
        caps = {"available": False,
                "missing": ["docker/podman"],
                "runtime": None, "image": "tmuxweb-muse-login:latest"}
        manager = BrowserLoginManager(caps_fn=lambda: caps)
        self.assertFalse(manager.status()["available"])
        with self.assertRaises(Exception) as caught:
            manager.start()
        self.assertIn("docker", str(caught.exception))

    def test_browser_export_flow_into_account_store(self):
        config = {"browser_login_allowlist": ["127.0.0.1/32",
                                              "testclient"]}
        # TestClient reports host "testclient"; allowlist entries are
        # IPs/CIDRs, so also patch the judgement via a real session:
        # start is exercised through the manager directly instead.
        with muse_app(config_extra=config) as (client, _):
            plugin = client.app.state.plugins.loaded["muse"]
            client.patch("/api/muse/headless/settings",
                         json={"browser_login_enabled": True},
                         headers=CHAT)
            plugin.browser_login.session = {
                "id": "sess1", "token": "tok1",
                "container": "tmuxweb-muse-login-x",
                "runtime": "/usr/bin/docker",
                "ws_port": 1, "cdp_port": 2,
                "started_at": time.time(),
                "expires_at": time.time() + 600,
                "account_name": "", "muse_id": "juyan"}
            plugin.browser_login.export_credential = (
                lambda sid, token: CREDENTIAL)
            # Non-tailnet client is refused even with a live session.
            response = client.post(
                "/api/muse/browser-login/sess1/export",
                json={"token": "tok1", "name": "srv",
                      "muse_id": "juyan"}, headers=CHAT)
            self.assertEqual(response.status_code, 403)


class AccountStoreUnitTest(TestCase):
    def test_validate_shapes(self):
        self.assertTrue(validate_credential({"cookie": "a=b"}))
        self.assertTrue(validate_credential(
            {"headers": {"authorization": "Bearer x"}}))
        with self.assertRaises(AccountError):
            validate_credential({"ingress_url": "https://x.example",
                                 "cookie": "a=b"})
        with self.assertRaises(AccountError):
            validate_credential("nope")

    def test_store_roundtrip_and_settings(self):
        import tempfile
        from pathlib import Path
        with tempfile.TemporaryDirectory() as tmp:
            store = AccountStore(Path(tmp))
            self.assertEqual(store.get_settings(), {
                "headless_enabled": False,
                "browser_login_enabled": False})
            row = store.create(CREDENTIAL, name="n", muse_id="juyan",
                               headless_enabled=True)
            self.assertEqual(store.for_muse("juyan")["id"], row["id"])
            reopened = AccountStore(Path(tmp))
            self.assertEqual(
                reopened.decrypt(reopened.row(row["id"]))["cookies"][0]
                ["value"], "SECRET-COOKIE-VALUE")
            self.assertNotIn("SECRET", json.dumps(reopened.list()))


class AccountEditTest(TestCase):
    def test_proxy_edit_clear_and_validation(self):
        with muse_app() as (client, _):
            row = create_account(
                client, proxy="http://127.0.0.1:7890").json()
            self.assertEqual(row["proxy"], "http://127.0.0.1:7890")
            account_id = row["id"]
            patched = client.patch(
                "/api/muse/accounts/" + account_id,
                json={"name": "别名", "enabled": False,
                      "proxy": "socks5://127.0.0.1:1080"},
                headers=CHAT)
            self.assertEqual(patched.status_code, 200, patched.text)
            self.assertEqual(patched.json()["name"], "别名")
            self.assertFalse(patched.json()["enabled"])
            self.assertEqual(patched.json()["proxy"],
                             "socks5://127.0.0.1:1080")
            cleared = client.patch(
                "/api/muse/accounts/" + account_id,
                json={"clear_proxy": True}, headers=CHAT)
            self.assertIsNone(cleared.json()["proxy"])
            for bad in ("ftp://127.0.0.1:21",
                        "http://user:pass@127.0.0.1:7890",
                        "http://127.0.0.1:99999",
                        "not-a-proxy"):
                rejected = client.patch(
                    "/api/muse/accounts/" + account_id,
                    json={"proxy": bad}, headers=CHAT)
                self.assertEqual(rejected.status_code, 422, bad)

    def test_relogin_replaces_credential_in_place(self):
        with muse_app() as (client, _):
            row = create_account(client).json()
            fresh = dict(CREDENTIAL)
            fresh["cookies"] = [dict(CREDENTIAL["cookies"][0],
                                     value="FRESH-SECRET")]
            patched = client.patch(
                "/api/muse/accounts/" + row["id"],
                json={"credential": fresh, "source": "relogin"},
                headers=CHAT)
            self.assertEqual(patched.status_code, 200, patched.text)
            self.assertNotEqual(patched.json()["fingerprint"],
                                row["fingerprint"])
            self.assertIsNone(patched.json()["last_probe"])
            self.assertNotIn("FRESH-SECRET", patched.text)
            listed = client.get("/api/muse/accounts").json()["items"]
            self.assertEqual(len(listed), 1)


class WidgetUnitTest(TestCase):
    def test_strip_and_sanitize(self):
        from plugins.muse.plugin import (
            sanitize_widgets, strip_widget_tokens)
        self.assertEqual(
            strip_widget_tokens(
                "想吃点啥？\n[[hatch_widget:widget-1]]"),
            "想吃点啥？")
        self.assertEqual(strip_widget_tokens(None), "")
        rows = sanitize_widgets([
            {"kind": "option", "widget_id": "w1",
             "options": ["帮我找附近吃的", "给我几个外卖灵感"],
             "status": "pending", "selected_text": None},
            {"kind": "html", "widget_id": "w2", "unknown": True},
            {"kind": "option", "widget_id": "", "options": ["x"]},
            "junk",
        ])
        self.assertEqual(rows[0]["options"],
                         ["帮我找附近吃的", "给我几个外卖灵感"])
        self.assertEqual(rows[0]["status"], "pending")
        self.assertTrue(rows[1]["unknown"])
        self.assertTrue(rows[2]["unknown"])
        selected = sanitize_widgets([
            {"kind": "option", "widget_id": "w1",
             "options": ["a", "b"], "selected_text": "b"}])
        self.assertEqual(selected[0]["status"], "selected")
        self.assertEqual(selected[0]["selected_index"], 1)
        self.assertIsNone(sanitize_widgets([]))
        self.assertIsNone(sanitize_widgets("nope"))

    def test_transcript_signature_tracks_widgets(self):
        # 0.176: widgets added to the existing tail row move
        # neither mtime nor count nor last id; the poll signature
        # must still change or iOS gets `unchanged` forever.
        from tmux_web import (signature_widget_digest,
                              transcript_signature,
                              transcript_widget_digest)
        rows = [{"id": "a", "role": "user", "text": "有点饿"},
                {"id": "b", "role": "assistant", "text": "挑一个"}]
        before = transcript_signature(200.0, rows)
        self.assertEqual(signature_widget_digest(before), "")
        rows[1]["widgets"] = [{"kind": "option", "widget_id": "w1",
                               "options": ["牛肉面", "麻辣烫"]}]
        after = transcript_signature(200.0, rows)
        self.assertNotEqual(before, after)
        self.assertEqual(signature_widget_digest(after),
                         transcript_widget_digest(rows))
        # Tail id stays the last segment (since-anchor extraction).
        self.assertEqual(after.rsplit("|", 1)[-1], "b")
        # Selection state changes also move the signature.
        rows[1]["widgets"][0]["status"] = "selected"
        self.assertNotEqual(after, transcript_signature(200.0, rows))
        # Pre-0.176 signatures parse as no digest.
        self.assertEqual(signature_widget_digest("200.0|2|b"), "")

    def test_widget_respond_requires_account_session(self):
        with muse_app() as (client, _):
            missing = client.post(
                "/api/muse/chats/nope/widget/respond",
                json={"widget_id": "w1", "option_index": 0},
                headers=CHAT)
            self.assertEqual(missing.status_code, 404, missing.text)


class ApprovalEndpointTest(TestCase):
    def test_approvals_requires_session(self):
        with muse_app() as (client, _):
            missing = client.get("/api/muse/chats/nope/approvals")
            self.assertEqual(missing.status_code, 404, missing.text)
            decide = client.post(
                "/api/muse/chats/nope/approvals/ap-1/decide",
                json={"decision": "deny"}, headers=CHAT)
            self.assertEqual(decide.status_code, 404, decide.text)


class SessionStateModelTest(TestCase):
    def test_state_priority(self):
        # Unit-level: waiting_approval > running > idle via the
        # plugin's single _session_state model.
        from plugins.muse.plugin import MuseLink as MusePlugin
        plugin = object.__new__(MusePlugin)
        plugin.sessions = {"s1": {"id": "s1", "mode": "account",
                                  "account_id": "a1",
                                  "muse_id": "m1"}}
        plugin.approval_pending = {}
        plugin.remote_running = set()
        plugin.daemon_running = set()
        plugin.running_sids = set()
        plugin.pending = {}
        plugin.labels = {}
        self.assertEqual(plugin._session_state("s1")[0], "idle")
        plugin.remote_running.add("s1")
        plugin.labels["s1"] = "工具运行中 · web_search"
        state, label = plugin._session_state("s1")
        self.assertEqual(state, "running")
        self.assertIn("工具运行中", label)
        plugin.approval_pending["a1"] = 1
        self.assertEqual(plugin._session_state("s1"),
                         ("waiting_approval", "等待授权"))


class WidgetEchoSyncTest(TestCase):
    """0.178: incomplete assistant echo placeholder + widget poll.

    Robo evidence: seq148 user 文艺复古, seq149 assistant 文艺复古
    (remote assistant-msg-...) imported from history while the
    reply was still generating; the widget poll stopped on that
    new remote_id after 24x5s and 生成中 stayed stuck 25m+.
    """

    SID = "s1"

    def make_plugin(self, histories, stored):
        from plugins.muse.plugin import MuseLink as MusePlugin
        plugin = object.__new__(MusePlugin)
        row = {"id": self.SID, "mode": "account",
               "account_id": "a1", "muse_id": "m1",
               "remote_created": True, "remote_chat_id": "chat-1"}
        plugin.sessions = {self.SID: row}
        plugin.messages = {self.SID: list(stored)}
        plugin.next_seq = {self.SID: max(
            [m["seq"] for m in stored], default=0) + 1}
        plugin.pending = {}
        plugin.remote_running = set()
        plugin.daemon_running = set()
        plugin.running_sids = set()
        plugin.approval_pending = {}
        plugin.labels = {}
        plugin.history_sync = {}
        plugin.history_sync_locks = {}
        plugin.published = []
        plugin.states = []
        plugin.saves = 0
        plugin._config_float = lambda key, default, low, high: default
        plugin._account_credential = lambda account_id: {}
        plugin._headless_proxy = lambda account_id: None
        queue = list(histories)

        async def worker_call(payload, timeout):
            return [{"type": "history_result",
                     "messages": queue.pop(0)}]
        plugin._worker_call = worker_call

        async def save_now():
            plugin.saves += 1
        plugin.save_now = save_now
        plugin.publish = lambda sid, frame: plugin.published.append(frame)
        plugin.publish_event = lambda frame: None
        plugin.publish_state = (
            lambda sid, label=None: plugin.states.append(sid))
        return plugin, row

    @staticmethod
    def msg(role, text, remote_id, complete=True):
        return {"role": role, "text": text, "id": remote_id,
                "complete": complete}

    def sync_once(self, plugin, row, **kwargs):
        import asyncio
        return asyncio.run(
            plugin._sync_history(row, force=True, **kwargs))

    def test_echo_placeholder_not_imported_then_reply_lands(self):
        stored = [{"seq": 148, "role": "user", "text": "文艺复古",
                   "at": 1.0, "id": "local-user"}]
        plugin, row = self.make_plugin([
            [self.msg("user", "文艺复古", "u1"),
             self.msg("assistant", "文艺复古", "a1", complete=False)],
            [self.msg("user", "文艺复古", "u1"),
             self.msg("assistant", "真正的回复", "a1")],
        ], stored)
        self.sync_once(plugin, row)
        rows = plugin.messages[self.SID]
        self.assertEqual([m["role"] for m in rows], ["user"])
        self.assertEqual(rows[0]["remote_id"], "u1")
        self.assertEqual(plugin.remote_running, {self.SID})
        self.assertEqual(plugin.labels[self.SID], "生成中")
        self.assertEqual(
            plugin.history_sync[self.SID]["remote_turn"],
            {"assistant_id": "a1", "complete": False})
        self.sync_once(plugin, row)
        rows = plugin.messages[self.SID]
        self.assertEqual([m["text"] for m in rows],
                         ["文艺复古", "真正的回复"])
        self.assertEqual(plugin.remote_running, set())
        self.assertEqual(plugin.labels[self.SID], "")

    def test_stored_echo_row_cleaned_with_snapshot(self):
        stored = [
            {"seq": 148, "role": "user", "text": "文艺复古",
             "at": 1.0, "id": "remote:u1", "remote_id": "u1"},
            {"seq": 149, "role": "assistant", "text": "文艺复古",
             "at": 2.0, "id": "remote:a1", "remote_id": "a1"},
        ]
        plugin, row = self.make_plugin([
            [self.msg("user", "文艺复古", "u1"),
             self.msg("assistant", "文艺复古", "a1", complete=False)],
            [self.msg("user", "文艺复古", "u1"),
             self.msg("assistant", "真正的回复", "a1")],
        ], stored)
        self.sync_once(plugin, row)
        rows = plugin.messages[self.SID]
        self.assertEqual([m["seq"] for m in rows], [148])
        snapshots = [f for f in plugin.published
                     if f.get("type") == "snapshot"]
        self.assertEqual(len(snapshots), 1)
        self.assertEqual(
            [m["seq"] for m in snapshots[0]["messages"]], [148])
        self.assertGreaterEqual(plugin.saves, 1)
        self.assertEqual(plugin.remote_running, {self.SID})
        # The completed reply re-imports under the same remote_id.
        self.sync_once(plugin, row)
        rows = plugin.messages[self.SID]
        self.assertEqual([m["text"] for m in rows],
                         ["文艺复古", "真正的回复"])
        self.assertEqual(rows[1]["remote_id"], "a1")
        self.assertEqual(plugin.remote_running, set())

    def test_complete_repeat_and_incomplete_partial_kept(self):
        plugin, row = self.make_plugin([[
            self.msg("user", "你好", "u1"),
            self.msg("assistant", "你好", "a1"),
        ]], [])
        self.sync_once(plugin, row)
        self.assertEqual(
            [m["text"] for m in plugin.messages[self.SID]],
            ["你好", "你好"])
        self.assertEqual(plugin.remote_running, set())

        plugin, row = self.make_plugin([[
            self.msg("user", "问题", "u1"),
            self.msg("assistant", "部分回答", "a1", complete=False),
        ]], [])
        self.sync_once(plugin, row)
        self.assertEqual(
            [m["text"] for m in plugin.messages[self.SID]],
            ["问题", "部分回答"])
        self.assertEqual(plugin.remote_running, {self.SID})

    def test_hold_running_until_new_turn_registered(self):
        stored = [{"seq": 10, "role": "assistant", "text": "挑一个风格",
                   "at": 1.0, "id": "remote:a0", "remote_id": "a0"}]
        plugin, row = self.make_plugin([
            # Lagging history: last assistant is still the old
            # complete widget message.
            [self.msg("assistant", "挑一个风格", "a0")],
            [self.msg("assistant", "挑一个风格", "a0"),
             self.msg("user", "文艺复古", "u1"),
             self.msg("assistant", "文艺复古", "a1", complete=False)],
            [self.msg("assistant", "挑一个风格", "a0"),
             self.msg("user", "文艺复古", "u1"),
             self.msg("assistant", "真正的回复", "a1")],
        ], stored)
        plugin.remote_running.add(self.SID)
        plugin.labels[self.SID] = "生成中"
        self.sync_once(plugin, row, hold_running_for={"a0"})
        self.assertEqual(plugin.remote_running, {self.SID})
        self.assertEqual(plugin.labels[self.SID], "生成中")
        self.sync_once(plugin, row, hold_running_for={"a0"})
        self.assertEqual(plugin.remote_running, {self.SID})
        self.assertNotIn(
            "a1", [m.get("remote_id")
                   for m in plugin.messages[self.SID]])
        self.sync_once(plugin, row, hold_running_for={"a0"})
        self.assertEqual(plugin.remote_running, set())
        self.assertEqual(plugin.messages[self.SID][-1]["text"],
                         "真正的回复")

    def run_widget_sync(self, plugin, row, interval=0, timeout=5):
        import asyncio
        from unittest.mock import patch
        import plugins.muse.plugin as plugin_module
        with patch.object(plugin_module,
                          "WIDGET_REPLY_SYNC_INTERVAL_S", interval), \
                patch.object(plugin_module,
                             "WIDGET_REPLY_SYNC_TIMEOUT_S", timeout):
            asyncio.run(plugin._widget_reply_sync(row))

    def scripted_sync(self, plugin, steps):
        calls = []

        async def fake_sync(row, force=False, hold_running_for=None):
            calls.append(hold_running_for)
            step = steps[min(len(calls) - 1, len(steps) - 1)]
            step()
            return 0
        plugin._sync_history = fake_sync
        return calls

    def test_widget_poll_continues_past_incomplete_new_assistant(self):
        stored = [{"seq": 10, "role": "assistant", "text": "挑一个风格",
                   "at": 1.0, "id": "remote:a0", "remote_id": "a0"}]
        plugin, row = self.make_plugin([], stored)
        plugin.remote_running.add(self.SID)
        plugin.labels[self.SID] = "生成中"

        def incomplete():
            # A new assistant remote_id exists but is incomplete:
            # the old poll stopped here and pinned 生成中.
            if not any(m.get("remote_id") == "a1"
                       for m in plugin.messages[self.SID]):
                plugin.messages[self.SID].append(
                    {"seq": 11, "role": "assistant", "text": "部分",
                     "at": 2.0, "id": "remote:a1", "remote_id": "a1"})
            plugin.history_sync[self.SID] = {"remote_turn": {
                "assistant_id": "a1", "complete": False}}
            plugin.remote_running.add(self.SID)

        def complete():
            plugin.history_sync[self.SID] = {"remote_turn": {
                "assistant_id": "a1", "complete": True}}
            plugin.remote_running.discard(self.SID)
            plugin.labels[self.SID] = ""

        calls = self.scripted_sync(
            plugin, [incomplete, incomplete, complete])
        self.run_widget_sync(plugin, row)
        self.assertEqual(len(calls), 3)
        self.assertEqual(calls[0], {"a0"})
        self.assertEqual(plugin.remote_running, set())

    def test_widget_poll_lagging_history_then_complete(self):
        stored = [{"seq": 10, "role": "assistant", "text": "挑一个风格",
                   "at": 1.0, "id": "remote:a0", "remote_id": "a0"}]
        plugin, row = self.make_plugin([], stored)
        plugin.remote_running.add(self.SID)
        plugin.labels[self.SID] = "生成中"

        def lagging():
            plugin.history_sync[self.SID] = {"remote_turn": {
                "assistant_id": "a0", "complete": True}}
            # hold_running_for keeps the preset state set.

        def complete():
            plugin.history_sync[self.SID] = {"remote_turn": {
                "assistant_id": "a1", "complete": True}}
            plugin.remote_running.discard(self.SID)
            plugin.labels[self.SID] = ""

        calls = self.scripted_sync(plugin, [lagging, complete])
        self.run_widget_sync(plugin, row)
        self.assertEqual(len(calls), 2)
        self.assertEqual(plugin.remote_running, set())

    def test_widget_poll_timeout_clears_generating_state(self):
        plugin, row = self.make_plugin([], [])
        plugin.remote_running.add(self.SID)
        plugin.labels[self.SID] = "生成中"

        def stuck():
            plugin.history_sync[self.SID] = {"remote_turn": {
                "assistant_id": "a1", "complete": False}}
            plugin.remote_running.add(self.SID)

        calls = self.scripted_sync(plugin, [stuck])
        self.run_widget_sync(plugin, row, interval=0.01, timeout=0.035)
        self.assertGreaterEqual(len(calls), 2)
        self.assertLessEqual(len(calls), 10)
        self.assertEqual(plugin.remote_running, set())
        self.assertEqual(plugin.labels[self.SID], "")
        self.assertTrue(plugin.states)  # final state published


class AccountEmailTest(TestCase):
    def test_email_full_display_sources(self):
        import tempfile
        from pathlib import Path
        with tempfile.TemporaryDirectory() as td:
            store = AccountStore(Path(td))
            row = store.create(dict(CREDENTIAL, email="a@b.com"),
                               name="x")
            self.assertEqual(row["email"], "a@b.com")
            row2 = store.create(CREDENTIAL, name="c@d.com")
            self.assertEqual(row2["email"], "c@d.com")
            row3 = store.create(CREDENTIAL, name="y",
                                email="e@f.com")
            self.assertEqual(row3["email"], "e@f.com")
            row4 = store.create(CREDENTIAL, name="z",
                                email="13800000000")
            self.assertIsNone(row4["email"])
            patched = store.patch(row4["id"], {"email": "g@h.com"})
            self.assertEqual(patched["email"], "g@h.com")
            # Credential replacement without email keeps stored email.
            patched = store.patch(row4["id"],
                                  {"credential": CREDENTIAL})
            self.assertEqual(patched["email"], "g@h.com")
