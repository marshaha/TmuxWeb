"""GET /api/hosts: ETag/304, merged-body cache, targeted pane numbering."""
import asyncio
import tempfile
from unittest.mock import patch
import unittest
from pathlib import Path

from fastapi.testclient import TestClient

from tests.test_federation import federation_app, memory_stores
from tests.test_tmux_web import FakeTmux
from tmuxweb.home_store import HomeStore


class HostsETagTests(unittest.TestCase):
    def setUp(self):
        self.tmux = FakeTmux()
        self.client = TestClient(federation_app(self.tmux, *memory_stores()))
        self.addCleanup(self.client.close)
        self.client.post("/login", data={"password": "unit-test-admin-password"})

    def test_etag_round_trip_and_304(self):
        first = self.client.get("/api/hosts")
        self.assertEqual(first.status_code, 200, first.text)
        etag = first.headers["etag"]
        self.assertTrue(etag.startswith('W/"') and etag.endswith('"'))
        self.assertEqual(first.headers["cache-control"], "private, no-cache")
        pane = first.json()["hosts"][0]["panes"][0]
        self.assertTrue(pane["number"])  # numbered at snapshot time

        again = self.client.get("/api/hosts", headers={"If-None-Match": etag})
        self.assertEqual(again.status_code, 304)
        self.assertEqual(again.content, b"")
        self.assertEqual(again.headers["etag"], etag)

        for offered in (etag.removeprefix("W/"), f'"stale", {etag}', "*"):
            resp = self.client.get("/api/hosts", headers={"If-None-Match": offered})
            self.assertEqual(resp.status_code, 304, offered)

        miss = self.client.get("/api/hosts", headers={"If-None-Match": '"stale"'})
        self.assertEqual(miss.status_code, 200)
        self.assertEqual(miss.headers["etag"], etag)
        self.assertEqual(miss.json()["hosts"][0]["panes"][0]["number"], pane["number"])

    def test_merged_cache_window_and_refresh_bypass(self):
        first = self.client.get("/api/hosts")
        etag = first.headers["etag"]
        self.tmux.panes[0]["title"] = "changed under the cache"
        # A revalidation inside the short merged window is answered from
        # the rendered body without re-merging.
        cached = self.client.get("/api/hosts", headers={"If-None-Match": etag})
        self.assertEqual(cached.status_code, 304)
        # A plain GET always merges fresh: freshness is unchanged there.
        plain = self.client.get("/api/hosts")
        self.assertIn("changed under the cache", plain.text)
        self.assertNotEqual(plain.headers["etag"], etag)
        # ?refresh=1 always re-probes and re-merges.
        self.tmux.panes[0]["title"] = "changed again"
        fresh = self.client.get("/api/hosts", params={"refresh": 1, "host": "localhost"})
        self.assertEqual(fresh.status_code, 200, fresh.text)
        self.assertIn("changed again", fresh.text)
        # The refreshed body is what revalidation now matches.
        again = self.client.get(
            "/api/hosts", headers={"If-None-Match": fresh.headers["etag"]})
        self.assertEqual(again.status_code, 304)

    def test_slow_merge_cannot_replace_newer_body(self):
        manager = self.client.app.state.plugins
        for force in (0, 1):
            with self.subTest(refresh=force):
                rows = []

                async def merge(source):
                    if rows:
                        return dict(source, catalog="new")
                    rows.append(None)
                    # The older provider call finishes after the newer GET.
                    rows[0] = await asyncio.to_thread(
                        self.client.get, "/api/hosts", params={"refresh": force})
                    return dict(source, catalog="old")

                with patch.object(manager, "with_chat_sessions", merge):
                    old = self.client.get("/api/hosts")
                    self.assertEqual(old.json()["catalog"], "old")
                    self.assertEqual(rows[0].json()["catalog"], "new")
                    again = self.client.get("/api/hosts", headers={"If-None-Match": old.headers["etag"]})
                    self.assertEqual(again.status_code, 200)
                    self.assertEqual(again.json()["catalog"], "new")

    def test_etag_cache_never_answers_anonymous(self):
        etag = self.client.get("/api/hosts").headers["etag"]
        anon = TestClient(self.client.app)
        self.addCleanup(anon.close)
        resp = anon.get("/api/hosts", headers={"If-None-Match": etag})
        self.assertEqual(resp.status_code, 401)

    def test_gzip_answer_keeps_etag(self):
        for i in range(60):  # past the compression minimum body size
            self.tmux.panes.append(dict(
                self.tmux.panes[0], id=f"%{100 + i}", pane_id=f"%{100 + i}",
                session=f"s{i}", title=f"pane {i} " + "x" * 40))
        resp = self.client.get("/api/hosts", params={"refresh": 1},
                               headers={"Accept-Encoding": "gzip"})
        self.assertEqual(resp.status_code, 200, resp.text)
        self.assertEqual(resp.headers.get("content-encoding"), "gzip")
        self.assertIn("etag", resp.headers)
        self.assertTrue(resp.json()["hosts"])
        self.assertEqual(resp.headers["vary"].lower().count("accept-encoding"), 1)
        tag = resp.headers["etag"]
        again = self.client.get("/api/hosts", headers={
            "Accept-Encoding": "identity", "If-None-Match": tag})
        self.assertEqual(again.status_code, 304)
        self.assertIn("accept-encoding", again.headers["vary"].lower())
        self.assertNotIn("content-encoding", again.headers)
        plain = self.client.get("/api/hosts", headers={"Accept-Encoding": "identity"})
        self.assertEqual(plain.headers["etag"], tag)
        self.assertEqual(plain.content, resp.content)


class EnsureNumbersTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = tmp.name
        self.home = HomeStore(Path(self.dir) / "home.db")
        self.addCleanup(self.home.close)

    def test_targeted_lookup_assigns_only_missing(self):
        first = self.home.ensure_numbers(["a~%1", "b~%2", "a~%1", " ", ""])
        self.assertEqual(set(first), {"a~%1", "b~%2"})
        self.assertNotEqual(first["a~%1"], first["b~%2"])
        again = self.home.ensure_numbers(["b~%2", "c~%3"])
        self.assertEqual(again["b~%2"], first["b~%2"])  # stable
        self.assertGreater(again["c~%3"], max(first.values()))  # never reused
        self.assertEqual(self.home.pane_for_number(first["a~%1"]), "a~%1")

    def test_chunked_lookup_over_500(self):
        ids = [f"host~%{i}" for i in range(1200)]
        numbers = self.home.ensure_numbers(ids)
        self.assertEqual(len(numbers), 1200)
        self.assertEqual(len(set(numbers.values())), 1200)
        self.assertEqual(self.home.ensure_numbers(ids), numbers)


if __name__ == "__main__":
    unittest.main()
