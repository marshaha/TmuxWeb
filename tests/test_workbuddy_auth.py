"""WorkBuddy headless 登录（官方 state 轮询）+ Bearer + 静默续期链。"""
import io
import json
import os
import stat
import tempfile
import threading
import time
import unittest
import urllib.error
from pathlib import Path
from unittest.mock import patch

from plugins.workbuddy import auth as wb_auth
from plugins.workbuddy import wb_http


def transport_for(routes, seen=None):
    """routes: {(method, path-prefix): (status, dict)} 或 callable。"""
    def transport(method, url, headers, body, timeout=30):
        if seen is not None:
            seen.append((method, url, dict(headers), body))
        for (m, prefix), resp in routes.items():
            if m == method and prefix in url:
                if callable(resp):
                    return resp(method, url, headers, body)
                status, payload = resp
                return status, json.dumps(payload)
        return 404, json.dumps({"code": 404, "msg": "no route"})
    return transport


class AuthClientTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.store = wb_auth.TokenStore(Path(self.tmp.name) / "token.json")

    def tearDown(self):
        self.tmp.cleanup()

    def client(self, routes, seen=None):
        return wb_auth.AuthClient(self.store, transport=transport_for(routes, seen))

    def test_create_state_and_pending_then_token(self):
        seen = []
        polls = {"n": 0}

        def token_route(method, url, headers, body):
            polls["n"] += 1
            if polls["n"] == 1:
                return 200, json.dumps({"code": 11217, "msg": "login ing..."})
            return 200, json.dumps({"code": 0, "data": {
                "accessToken": "AT-1", "refreshToken": "RT-1",
                "expiresIn": 3600, "domain": "www.workbuddy.ai"}})

        client = self.client({
            ("POST", "/v2/plugin/auth/state"): (200, {"code": 0, "data": {
                "state": "st-1",
                "authUrl": "https://www.workbuddy.ai/login?platform=workbuddy-ai&state=st-1"}}),
            ("GET", "/v2/plugin/auth/token"): token_route,
        }, seen)
        state, url = client.create_state()
        self.assertEqual(state, "st-1")
        self.assertIn("workbuddy.ai/login", url)
        self.assertIsNone(client.poll_token(state))          # pending
        token = client.poll_token(state)
        self.assertEqual(token["access_token"], "AT-1")
        self.assertGreater(token["expires_at"], time.time() + 3000)

    def test_create_state_rejects_foreign_auth_url(self):
        client = self.client({("POST", "/v2/plugin/auth/state"): (200, {
            "code": 0, "data": {"state": "x", "authUrl": "https://evil.example/login"}})})
        with self.assertRaises(wb_auth.AuthError):
            client.create_state()

    def test_probe_bearer(self):
        seen = []
        client = self.client({("GET", "/console/account"):
                              (200, {"code": 0, "data": {"id": "u1"}})}, seen)
        self.assertTrue(client.probe("AT-9"))
        self.assertEqual(seen[0][2]["authorization"], "Bearer AT-9")
        client = self.client({("GET", "/console/account"): (401, {})})
        self.assertFalse(client.probe("AT-bad"))

    def test_bearer_headers_refreshes_when_expired_and_rotates(self):
        self.store.save({"access_token": "AT-old", "refresh_token": "RT-old",
                         "expires_at": time.time() - 10, "user_id": "u1"})
        seen = []
        client = self.client({("POST", "/v2/plugin/auth/token/refresh"):
                              (200, {"code": 0, "data": {
                                  "accessToken": "AT-new", "refreshToken": "RT-new",
                                  "expiresIn": 7200}})}, seen)
        self.assertEqual(client.bearer_headers(),
                         {"authorization": "Bearer AT-new"})
        saved = self.store.get()
        self.assertEqual(saved["refresh_token"], "RT-new")
        self.assertEqual(seen[0][2]["x-refresh-token"], "RT-old")
        # 未过期不再刷新
        self.assertEqual(client.bearer_headers(),
                         {"authorization": "Bearer AT-new"})
        self.assertEqual(len(seen), 1)

    def test_bearer_headers_none_when_refresh_fails_and_expired(self):
        self.store.save({"access_token": "AT-old", "refresh_token": "RT-old",
                         "expires_at": time.time() - 10})
        client = self.client({("POST", "/v2/plugin/auth/token/refresh"):
                              (400, {"code": 12153, "msg": "revoked"})})
        self.assertIsNone(client.bearer_headers())

    def test_refresh_single_flight_concurrent(self):
        """8 线程同时发现过期，只真刷新一次（RT 家族不能并发轮换）。"""
        self.store.save({"access_token": "AT-old", "refresh_token": "RT-old",
                         "expires_at": time.time() - 10, "user_id": "u1"})
        calls = {"n": 0}
        lock = threading.Lock()

        def refresh_route(method, url, headers, body):
            with lock:
                calls["n"] += 1
            time.sleep(0.05)
            return 200, json.dumps({"code": 0, "data": {
                "accessToken": "AT-new", "refreshToken": "RT-new",
                "expiresIn": 7200}})

        client = self.client({("POST", "/v2/plugin/auth/token/refresh"):
                              refresh_route})
        results = []
        threads = [threading.Thread(
            target=lambda: results.append(client.bearer_headers()))
            for _ in range(8)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        self.assertEqual(calls["n"], 1)
        self.assertEqual(results, [{"authorization": "Bearer AT-new"}] * 8)

    def test_readback_adopts_external_rotation(self):
        """别的进程已轮换落盘：回读采纳新 token，不用旧 RT 再刷新。"""
        self.store.save({"access_token": "AT-old", "refresh_token": "RT-old",
                         "expires_at": time.time() - 10})
        self.assertEqual(self.store.get()["access_token"], "AT-old")
        other = wb_auth.TokenStore(self.store.path)
        other.save({"access_token": "AT-ext", "refresh_token": "RT-ext",
                    "expires_at": time.time() + 7200})
        seen = []
        client = self.client({}, seen)
        self.assertEqual(client.bearer_headers(),
                         {"authorization": "Bearer AT-ext"})
        self.assertEqual(seen, [])          # 没有发出任何刷新请求

    def test_file_lock_blocks_other_store(self):
        """跨进程文件锁：第二个 store 的 locked() 必须等第一个释放。"""
        other = wb_auth.TokenStore(self.store.path)
        acquired = threading.Event()

        def contender():
            with other.locked():
                acquired.set()

        with self.store.locked():
            t = threading.Thread(target=contender)
            t.start()
            self.assertFalse(acquired.wait(0.2))
        t.join(timeout=5)
        self.assertTrue(acquired.is_set())

    def test_refresh_failure_adopts_disk_token(self):
        self.store.save({"access_token": "AT-old", "refresh_token": "RT-old",
                         "expires_at": time.time() - 10})

        def refresh_route(method, url, headers, body):
            # 外部写入者（不走文件锁的旧版）已把新 token 写进磁盘
            self.store.path.write_text(json.dumps({
                "access_token": "AT-ext", "refresh_token": "RT-ext",
                "expires_at": time.time() + 7200}))
            return 400, json.dumps({"code": 12153, "msg": "revoked"})

        client = self.client({("POST", "/v2/plugin/auth/token/refresh"):
                              refresh_route})
        self.assertEqual(client.bearer_headers(),
                         {"authorization": "Bearer AT-ext"})

    def test_auth_ua_fingerprint(self):
        """auth 路径桌面三段式 UA + 稳定 machine/session 指纹。"""
        self.store.save({"access_token": "AT-old", "refresh_token": "RT-old",
                         "expires_at": time.time() - 10, "user_id": "u1"})
        seen = []
        client = self.client({("POST", "/v2/plugin/auth/token/refresh"):
                              (200, {"code": 0, "data": {
                                  "accessToken": "AT-new",
                                  "refreshToken": "RT-new",
                                  "expiresIn": 7200}})}, seen)
        client.bearer_headers()
        headers = seen[0][2]
        self.assertEqual(headers["user-agent"],
                         f"WorkBuddy/{wb_auth.CLIENT_VERSION} "
                         f"WorkBuddy AI/{wb_auth.CLIENT_VERSION} "
                         f"CLI/{wb_auth.CLI_VERSION}")
        self.assertEqual(headers["origin"], "https://www.workbuddy.ai")
        self.assertEqual(headers["x-codebuddy-request"], "1")
        self.assertEqual(headers["accept-language"], "en-US")
        machine, session = headers["x-machine-id"], headers["x-session-id"]
        self.assertEqual(len(machine), 36)
        self.assertNotEqual(machine, session)
        # 同 uid 跨调用恒定、不同 uid 不同
        self.assertEqual(wb_auth._stable_id("u1", "machine"), machine)
        self.assertNotEqual(wb_auth._stable_id("u2", "machine"), machine)

    def test_refresh_preserves_expiry_when_missing(self):
        old_expiry = time.time() + 120          # 已进刷新窗口
        self.store.save({"access_token": "AT-old", "refresh_token": "RT-old",
                         "expires_at": old_expiry, "domain": "www.workbuddy.ai"})
        client = self.client({("POST", "/v2/plugin/auth/token/refresh"):
                              (200, {"code": 0, "data": {
                                  "accessToken": "AT-new"}})})
        self.assertEqual(client.bearer_headers(),
                         {"authorization": "Bearer AT-new"})
        saved = self.store.get()
        self.assertEqual(saved["expires_at"], old_expiry)
        self.assertEqual(saved["refresh_token"], "RT-old")
        self.assertEqual(saved["domain"], "www.workbuddy.ai")

    def test_token_store_0600_and_status_hides_values(self):
        self.store.save({"access_token": "AT-secret", "refresh_token": "RT-secret",
                         "expires_at": time.time() + 3600})
        mode = stat.S_IMODE(os.stat(self.store.path).st_mode)
        self.assertEqual(mode, 0o600)
        status = self.store.status()
        self.assertTrue(status["has_token"])
        self.assertNotIn("AT-secret", json.dumps(status))
        self.assertNotIn("RT-secret", json.dumps(status))


class LoginManagerTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.store = wb_auth.TokenStore(Path(self.tmp.name) / "token.json")

    def tearDown(self):
        self.tmp.cleanup()

    def manager(self, routes):
        client = wb_auth.AuthClient(self.store,
                                    transport=transport_for(routes))
        return wb_auth.LoginManager(client, poll_interval=0.01)

    def wait_state(self, manager, want, timeout=5):
        deadline = time.time() + timeout
        while time.time() < deadline:
            session = manager.status()
            if session and session["state"] == want:
                return session
            time.sleep(0.02)
        self.fail(f"login session never reached {want}: {manager.status()}")

    def routes(self, probe_status=200):
        polls = {"n": 0}

        def token_route(method, url, headers, body):
            polls["n"] += 1
            if polls["n"] < 2:
                return 200, json.dumps({"code": 11217, "msg": "login ing..."})
            return 200, json.dumps({"code": 0, "data": {
                "accessToken": "AT-1", "refreshToken": "RT-1", "expiresIn": 3600}})

        return {
            ("POST", "/v2/plugin/auth/state"): (200, {"code": 0, "data": {
                "state": "st-secret-value",
                "authUrl": "https://www.workbuddy.ai/login?state=st-secret-value"}}),
            ("GET", "/v2/plugin/auth/token"): token_route,
            ("GET", "/console/account"): (probe_status,
                                          {"code": 0, "data": {}} if probe_status == 200 else {}),
        }

    def test_login_done_saves_token_and_hides_state_value(self):
        manager = self.manager(self.routes())
        started = manager.start()
        self.assertEqual(started["state"], "waiting")
        self.assertNotIn("_state_value", started)
        done = self.wait_state(manager, "done")
        self.assertEqual(self.store.get()["access_token"], "AT-1")
        self.assertNotIn("AT-1", json.dumps(done))

    def test_bearer_rejected_does_not_save(self):
        manager = self.manager(self.routes(probe_status=401))
        manager.start()
        failed = self.wait_state(manager, "error")
        self.assertEqual(failed["error"]["code"], "bearer_rejected")
        self.assertIsNone(self.store.get())

    def test_cancel(self):
        routes = self.routes()
        routes[("GET", "/v2/plugin/auth/token")] = (
            200, {"code": 11217, "msg": "login ing..."})
        manager = self.manager(routes)
        manager.start()
        cancelled = manager.cancel()
        self.assertEqual(cancelled["state"], "cancelled")


class _FakeHeaders(dict):
    def get_all(self, name):
        return dict.get(self, name.lower(), [])

    def get(self, name, default=None):
        values = dict.get(self, name.lower())
        return values[0] if values else default


class _FakeResponse:
    def __init__(self, status, headers=None, body=b"{}"):
        self.status = status
        self.headers = _FakeHeaders(headers or {})
        self._body = body

    def read(self):
        return self._body

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


class RedirectChainTest(unittest.TestCase):
    def test_get_follows_renewal_chain_collecting_set_cookie(self):
        """过期 session + 活 SSO：302 链逐跳收 Set-Cookie，新 session 带进下一跳。"""
        hops = []

        def fake_open(req, timeout=0):
            hops.append((req.full_url, req.headers.get("Cookie", "")))
            if req.full_url.endswith("/console/account"):
                if "session=new" in req.headers.get("Cookie", ""):
                    return _FakeResponse(200, body=b'{"code":0,"data":{}}')
                raise urllib.error.HTTPError(
                    req.full_url, 302, "Found",
                    _FakeHeaders({"location": [
                        "https://www.workbuddy.ai/auth/realms/copilot/protocol/"
                        "openid-connect/auth?client_id=console"],
                        "set-cookie": ["session=new; Path=/; HttpOnly"]}),
                    io.BytesIO(b""))
            if "/auth/" in req.full_url:
                raise urllib.error.HTTPError(
                    req.full_url, 302, "Found",
                    _FakeHeaders({"location": [
                        "https://www.workbuddy.ai/console/account"]}),
                    io.BytesIO(b""))
            raise AssertionError(req.full_url)

        collected = []
        with patch.object(wb_http._OPENER, "open", fake_open):
            status, _ = wb_http.request(
                "session=old; KEYCLOAK_SESSION=sso", "/console/account",
                on_set_cookie=collected.extend)
        self.assertEqual(status, 200)
        self.assertIn("session=new; Path=/; HttpOnly", collected)
        self.assertEqual(len(hops), 3)
        self.assertIn("session=new", hops[-1][1])

    def test_post_redirect_is_401_not_followed(self):
        def fake_open(req, timeout=0):
            raise urllib.error.HTTPError(
                req.full_url, 302, "Found",
                _FakeHeaders({"location": ["https://www.workbuddy.ai/login"]}),
                io.BytesIO(b""))

        with patch.object(wb_http._OPENER, "open", fake_open):
            status, _ = wb_http.request("session=old", "/console/as/x", {"a": 1})
        self.assertEqual(status, 401)

    def test_bearer_auth_header_sent(self):
        seen = {}

        def fake_open(req, timeout=0):
            seen.update(req.headers)
            return _FakeResponse(200, body=b'{"code":0,"data":{}}')

        with patch.object(wb_http._OPENER, "open", fake_open):
            status, _ = wb_http.request({"authorization": "Bearer AT-1"},
                                        "/console/account")
        self.assertEqual(status, 200)
        self.assertEqual(seen.get("Authorization"), "Bearer AT-1")
        self.assertNotIn("Cookie", seen)


if __name__ == "__main__":
    unittest.main()
