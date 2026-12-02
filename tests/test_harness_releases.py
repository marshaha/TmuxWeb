import asyncio
import io
import unittest
from unittest.mock import patch

from tmuxweb.harness_releases import ReleaseCache, read_release


class ReleaseTests(unittest.IsolatedAsyncioTestCase):
    async def test_concurrent_settings_views_share_lookup_and_keep_last_success_on_failure(self):
        cache = ReleaseCache()
        with patch("tmuxweb.harness_releases.read_release", return_value="2.3.4") as lookup:
            results = await asyncio.gather(*(cache.get("hermes") for _ in range(8)))
            lookup.assert_called_once_with("hermes")
        cache.values["hermes"] = (0, results[0])
        with patch("tmuxweb.harness_releases.read_release", side_effect=OSError()) as lookup:
            for _ in range(2):
                item = await cache.get("hermes")
                self.assertTrue(item["unavailable"])
                self.assertEqual(item["version"], "2.3.4")
            lookup.assert_called_once()

    def test_release_formats(self):
        for name, payload in [("hermes", b'{"tag_name":"v2.3.4"}'), ("codex", b'{"latest":"2.3.4"}'),
                              ("kimi", b"2.3.4\n"), ("kimi-python", b'{"info":{"version":"2.3.4"}}')]:
            with self.subTest(name=name), patch("tmuxweb.harness_releases.urlopen", return_value=io.BytesIO(payload)):
                self.assertEqual(read_release(name), "2.3.4")
