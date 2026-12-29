"""Fleet health checks for full and partial packages."""
from pathlib import Path
import tempfile
import unittest

from scripts.release_fleet import console_digest, digest


class ReleaseConsoleTests(unittest.TestCase):
    def test_expected_asset_follows_package_contents(self):
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory)
            asset = "web/assets/console-app.js"
            with self.assertRaises(ValueError):
                console_digest(base, {})
            path = base / asset
            path.parent.mkdir(parents=True)
            path.write_text("existing node-specific console")
            self.assertEqual(console_digest(base, {}), digest(path))
            replacement = "a" * 64
            self.assertEqual(console_digest(base, {asset: {"after": replacement}}), replacement)
            with self.assertRaises(ValueError):
                console_digest(base, {asset: {"after": None}})
