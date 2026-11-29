"""Admission, read sharing and ambiguous delivery for one physical terminal."""
import asyncio
from concurrent.futures import ThreadPoolExecutor
import io
import json
import tempfile
import threading
import unittest
from unittest.mock import patch
from urllib.error import URLError

import httpx
from fastapi.testclient import TestClient

import federation
import terminal_selection as nav
from tmux_web import RecentMenuSamples
from tests.test_federation import federation_app, memory_stores
from tests.test_terminal_selection import MenuBackend


class ReadSharingTests(unittest.TestCase):
    def test_join_inflight_and_prevent_old_read_repopulating_cache_after_write(self):
        samples = RecentMenuSamples()
        entered, finish = threading.Event(), threading.Event()
        key = ("%4", "123", "codex", "frame")
        def slow():
            entered.set()
            self.assertTrue(finish.wait(3))
            return "initial"
        with ThreadPoolExecutor(max_workers=2) as workers:
            first = workers.submit(samples.read, key, slow)
            try:
                self.assertTrue(entered.wait(2))
                samples.invalidate("%4")
                self.assertEqual(samples.read(key, lambda: "new"), "new")
            finally:
                finish.set()
            self.assertEqual(first.result(), "initial")
        self.assertEqual(samples.read(key, self.fail), "new")
        samples.invalidate("%4")
        with self.assertRaises(OSError):
            samples.read(key, lambda: (_ for _ in ()).throw(OSError("unavailable")))
        self.assertEqual(samples.read(key, lambda: "recovered"), "recovered")


class WriteDeliveryTests(unittest.TestCase):
    def test_recent_claims_survive_capacity_pressure_and_expire(self):
        with tempfile.TemporaryFile() as file, patch.object(nav.time, "monotonic", return_value=100):
            for i in range(nav.RECEIPT_LIMIT):
                nav._claim_operation(file.fileno(), nav.digest(i))
            with self.assertRaises(nav.Changed):
                nav._claim_operation(file.fileno(), nav.digest(100))
            with self.assertRaises(nav.Changed):
                nav._claim_operation(file.fileno(), nav.digest(0))
            with patch.object(nav.time, "monotonic", return_value=141):
                nav._claim_operation(file.fileno(), nav.digest(0))

    def test_partial_claim_preserves_prior_receipt_and_can_be_recovered(self):
        with tempfile.TemporaryFile() as file:
            nav._claim_operation(file.fileno(), nav.digest("first"))
            file.seek(0, 2)
            file.write(b"partial")
            file.flush()
            nav._claim_operation(file.fileno(), nav.digest("second"))
            self.assertEqual(file.seek(0, 2), 2*nav.RECEIPT.size)
            with self.assertRaises(nav.Changed):
                nav._claim_operation(file.fileno(), nav.digest("first"))

    def test_uncertain_federated_write_is_never_repeated_on_another_url(self):
        peer = federation.FedClient("http://first.invalid", "http://second.invalid", "fixture")
        attempts = []
        def exchange(request, **kwargs):
            attempts.append((request.get_method(), request.full_url.split("/")[2]))
            if request.get_method() == "GET" and "second.invalid" in request.full_url:
                return io.BytesIO(json.dumps({"ok":True}).encode())
            raise URLError("response unavailable")
        with patch("federation.urllib.request.urlopen", side_effect=exchange), self.assertRaises(federation.FederationError):
            peer.position_menu("%4", {"target":1})
        self.assertEqual(attempts, [("GET", "first.invalid"), ("GET", "second.invalid"), ("POST", "second.invalid")])

    @patch.object(nav.runtime_identity, "foreground_stamp", return_value="fixture/1")
    def test_disconnected_browser_keeps_owner_lock_until_verified(self, _stamp):
        sim = MenuBackend()
        admin = TestClient(federation_app(sim, *memory_stores()))
        admin.post("/login", data={"password":"unit-test-admin-password"})
        menu = admin.get("/api/panes/%254/tail?color=1").json()["cursor_menu_notice"]["navigation"]
        payload = {"state":menu["state"], "snapshot":menu["snapshot"], "target":2, "request_id":"a"*32}
        entered, finish, last = threading.Event(), threading.Event(), threading.Event()
        move = sim.position_key
        def wait_key(menu, key):
            entered.set()
            if not finish.wait(4):
                raise RuntimeError("fixture did not release key")
            result = move(menu, key)
            if sim.selected == 2:
                last.set()
            return result
        sim.position_key = wait_key
        async def exercise():
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=admin.app), base_url="http://testserver",
                                         cookies=admin.cookies) as client:
                path = "/api/panes/%254/position"
                task = asyncio.create_task(client.post(path, json=payload))
                try:
                    self.assertTrue(await asyncio.to_thread(entered.wait, 2))
                    task.cancel()
                    with self.assertRaises(asyncio.CancelledError):
                        await task
                    self.assertEqual((await client.post(path, json=payload)).status_code, 409)
                finally:
                    finish.set()
                self.assertTrue(await asyncio.to_thread(last.wait, 3))
                for _ in range(40):
                    await asyncio.sleep(.025)
                    current = await client.get("/api/panes/%254/tail?color=1")
                    fresh = current.json()["cursor_menu_notice"]
                    if fresh["selected"] != 2:
                        continue
                    back = {"state":fresh["navigation"]["state"], "snapshot":fresh["navigation"]["snapshot"],
                            "target":0,"request_id":"b"*32}
                    if (await client.post(path, json=back)).status_code == 200:
                        break
                else:
                    self.fail("owner did not release lock")
                self.assertEqual(sim.position_keys, ["Down","Down","Up","Up"])
                # Same screen, same explicit request is a replay. A new click can choose it again.
                self.assertEqual((await client.post(path, json=payload)).status_code, 409)
                self.assertEqual((await client.post(path, json=payload | {"request_id":"c"*32})).status_code, 200)
        try:
            asyncio.run(exercise())
        finally:
            admin.close()
