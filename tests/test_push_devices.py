"""APNs push registry + sender + device endpoints.

Sender tests inject a fake transport, so no network and no real
Apple key: the .p8 is a throwaway EC key generated in setUp, which
also exercises the ES256 JWT signing path end to end.
"""
import base64
import json
import tempfile
import unittest
from pathlib import Path

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec
from fastapi.testclient import TestClient

import push_devices
from push_devices import APNsConfig, APNsSender, PushDeviceStore
from tmux_web import create_app

_PASSWORD = "unit-test-" + "admin-password"
_SECRET = "push-test-" + "secret"
_TOKEN = "a1b2c3d4" * 8  # 64 hex chars, device-token shaped


class _EmptyBackend:
    def list_panes(self):
        return []


class _NoRemoteHosts:
    def list_hosts(self):
        return []

    def get_host(self, host_id, include_credential=False):
        raise KeyError(host_id)


def _write_test_key(directory: str) -> str:
    key = ec.generate_private_key(ec.SECP256R1())
    pem = key.private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption())
    path = Path(directory) / "AuthKey_TEST.p8"
    path.write_bytes(pem)
    return str(path)


class StoreTests(unittest.TestCase):
    def setUp(self):
        self.store = PushDeviceStore(":memory:")

    def tearDown(self):
        self.store.close()

    def test_register_upsert_and_masked_list(self):
        first = self.store.register(token=_TOKEN, bundle_id="xyz.example.app")
        again = self.store.register(token=_TOKEN, bundle_id="xyz.example.app2")
        self.assertEqual(first["created_at"], again["created_at"])
        self.assertEqual(again["bundle_id"], "xyz.example.app2")
        devices = self.store.list_devices()
        self.assertEqual(len(devices), 1)
        self.assertNotIn(_TOKEN, devices[0]["token"])
        self.assertTrue(devices[0]["token"].startswith(_TOKEN[:6]))
        self.assertEqual(self.store.all_tokens()[0]["token"], _TOKEN)

    def test_unregister(self):
        self.store.register(token=_TOKEN)
        self.assertTrue(self.store.unregister(_TOKEN))
        self.assertFalse(self.store.unregister(_TOKEN))
        self.assertEqual(self.store.list_devices(), [])

    def test_validation(self):
        with self.assertRaises(ValueError):
            self.store.register(token="")
        with self.assertRaises(ValueError):
            self.store.register(token=_TOKEN, platform="android")


class SenderTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.store = PushDeviceStore(":memory:")
        self.store.register(token=_TOKEN, bundle_id="xyz.example.app")
        self.config = APNsConfig(
            key_path=_write_test_key(self.directory.name),
            key_id="ABC123DEFG", team_id="TEAM123456",
            bundle_id="xyz.example.app", env="sandbox")

    def tearDown(self):
        self.store.close()
        self.directory.cleanup()

    def test_unconfigured_is_noop(self):
        sender = APNsSender(self.store, APNsConfig())
        self.assertFalse(sender.enabled)
        summary = sender.notify_needs_you(
            title="claude", summary="Proceed?", pane_id="%1")
        self.assertTrue(summary["skipped"])
        self.assertEqual(summary["sent"], 0)
        self.assertEqual(len(self.store.list_devices()), 1)

    def test_send_signs_jwt_and_payload(self):
        seen = {}

        def transport(token, headers, payload):
            seen.update(token=token, headers=headers, payload=json.loads(payload))
            return 200, {}

        sender = APNsSender(self.store, self.config, transport=transport)
        summary = sender.notify_needs_you(
            title="claude", summary="Do you want to proceed? — Yes / No",
            pane_id="localhost~%12", badge=1)
        self.assertEqual(summary, {"sent": 1, "pruned": 0,
                                   "failed": 0, "skipped": False})
        self.assertEqual(seen["token"], _TOKEN)
        self.assertEqual(seen["headers"]["apns-topic"], "xyz.example.app")
        self.assertEqual(seen["payload"]["pane_id"], "localhost~%12")
        self.assertEqual(seen["payload"]["aps"]["badge"], 1)
        jwt = seen["headers"]["authorization"].removeprefix("bearer ")
        header, claims, signature = jwt.split(".")
        pad = lambda part: part + "=" * (-len(part) % 4)
        self.assertEqual(json.loads(base64.urlsafe_b64decode(pad(header))),
                         {"alg": "ES256", "kid": "ABC123DEFG", "typ": "JWT"})
        claims = json.loads(base64.urlsafe_b64decode(pad(claims)))
        self.assertEqual(claims["iss"], "TEAM123456")
        # ES256 raw signature is r||s, 64 bytes — not DER.
        self.assertEqual(len(base64.urlsafe_b64decode(pad(signature))), 64)

    def test_410_prunes_device(self):
        sender = APNsSender(
            self.store, self.config,
            transport=lambda *_: (410, {"reason": "Unregistered"}))
        summary = sender.notify(title="t", body="b", pane_id="%1")
        self.assertEqual(summary["pruned"], 1)
        self.assertEqual(self.store.list_devices(), [])

    def test_bad_device_token_prunes_and_other_errors_keep(self):
        self.store.register(token="f" * 64, bundle_id="xyz.example.app")
        replies = iter([(400, {"reason": "BadDeviceToken"}),
                        (500, {"reason": "InternalServerError"})])
        sender = APNsSender(self.store, self.config,
                            transport=lambda *_: next(replies))
        summary = sender.notify(title="t", body="b")
        self.assertEqual(summary["pruned"], 1)
        self.assertEqual(summary["failed"], 1)
        self.assertEqual(len(self.store.list_devices()), 1)

    def test_config_from_env(self):
        config = APNsConfig.from_env({
            "APNS_KEY_PATH": "/k.p8", "APNS_KEY_ID": "K",
            "APNS_TEAM_ID": "T", "APNS_ENV": "production"})
        self.assertTrue(config.configured)
        self.assertEqual(config.host, "api.push.apple.com")
        self.assertEqual(APNsConfig.from_env({}).host,
                         "api.sandbox.push.apple.com")


class DeviceApiTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.client = TestClient(create_app(
            _EmptyBackend(),
            password=_PASSWORD,
            session_secret=_SECRET,
            share_db=":memory:",
            home_db=":memory:",
            needs_you_inbox_db=str(Path(self.directory.name) / "inbox.db"),
            push_db=str(Path(self.directory.name) / "push.db"),
            remote_store=_NoRemoteHosts(),
        ))

    def tearDown(self):
        self.directory.cleanup()

    def login(self):
        response = self.client.post(
            "/login", data={"password": _PASSWORD}, follow_redirects=False)
        self.assertEqual(response.status_code, 303)

    def test_endpoints_require_login(self):
        self.assertEqual(self.client.get("/api/devices").status_code, 401)
        self.assertEqual(self.client.post(
            "/api/devices/push-token", json={"token": _TOKEN}).status_code, 401)
        self.assertEqual(self.client.request(
            "DELETE", "/api/devices/push-token",
            json={"token": _TOKEN}).status_code, 401)

    def test_register_list_unregister(self):
        self.login()
        created = self.client.post("/api/devices/push-token", json={
            "token": _TOKEN, "platform": "ios",
            "bundle_id": "xyz.122990.tmuxweb"})
        self.assertEqual(created.status_code, 200)
        self.assertTrue(created.json()["ok"])
        # No APNS_* env in the test process: registration still works,
        # the sender reports itself unconfigured.
        self.assertFalse(created.json()["push_configured"])
        # Re-register (every app launch) is an upsert, not a duplicate.
        self.client.post("/api/devices/push-token", json={"token": _TOKEN})
        devices = self.client.get("/api/devices").json()["devices"]
        self.assertEqual(len(devices), 1)
        self.assertNotIn(_TOKEN, devices[0]["token"])
        removed = self.client.request(
            "DELETE", "/api/devices/push-token", json={"token": _TOKEN})
        self.assertEqual(removed.json(), {"ok": True, "removed": True})
        self.assertEqual(self.client.get("/api/devices").json()["devices"], [])

    def test_register_validation(self):
        self.login()
        self.assertEqual(self.client.post(
            "/api/devices/push-token", json={"token": ""}).status_code, 422)
        self.assertEqual(self.client.post(
            "/api/devices/push-token",
            json={"token": _TOKEN, "platform": "android"}).status_code, 422)


if __name__ == "__main__":
    unittest.main()
