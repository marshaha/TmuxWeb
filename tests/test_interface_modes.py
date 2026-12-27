import unittest

from tmuxweb import interface_modes as im


class InterfaceModesTests(unittest.TestCase):
    def test_defaults_builtin_native_and_pref_override(self):
        self.assertEqual(im.parse_defaults(None),
                         {h: "native" for h in im.HARNESSES})
        got = im.parse_defaults(
            '{"claude":"structured","hermes":"structured","bogus":"x"}')
        self.assertEqual(got["claude"], "structured")
        self.assertEqual(got["hermes"], "structured")
        self.assertEqual(got["kimi"], "native")
        self.assertEqual(im.parse_defaults("not json")["claude"], "native")

    def test_validate_defaults(self):
        self.assertEqual(im.validate_defaults('{"kimi":"structured"}'),
                         '{"kimi":"structured"}')
        for bad in ('{"kimi":"weird"}', '{"nope":"native"}', '[1]'):
            with self.assertRaises(ValueError):
                im.validate_defaults(bad)

    def test_resolve_precedence(self):
        prefs = '{"claude":"structured"}'
        self.assertEqual(
            im.resolve_new_session_mode("claude", "native", False, prefs),
            "native")
        self.assertEqual(
            im.resolve_new_session_mode("claude", "", False, prefs),
            "structured")
        self.assertEqual(
            im.resolve_new_session_mode("kimi", "", True, prefs),
            "structured")
        self.assertEqual(
            im.resolve_new_session_mode("kimi", "", False, prefs), "native")

    def test_catalog_includes_codex_and_hermes(self):
        ids = [row["id"] for row in im.catalog()]
        self.assertEqual(ids, ["claude", "codex", "kimi", "agy", "hermes"])
        self.assertEqual(
            im.validate_defaults('{"codex":"structured"}'),
            '{"codex":"structured"}')
        self.assertEqual(
            im.resolve_new_session_mode(
                "codex", "", False, '{"codex":"structured"}'),
            "structured")

    def test_plugin_harness_registers_and_unregisters(self):
        self.assertTrue(im.register_harness("my-cli", "My CLI"))
        try:
            self.assertIn("my-cli", im.harnesses())
            self.assertEqual(
                im.validate_defaults('{"my-cli":"structured"}'),
                '{"my-cli":"structured"}')
            row = im.catalog()[-1]
            self.assertEqual(row["label"], "My CLI")
        finally:
            im.unregister_harness("my-cli")
        self.assertNotIn("my-cli", im.harnesses())
        with self.assertRaises(ValueError):
            im.validate_defaults('{"my-cli":"native"}')
        # Built-ins cannot be shadowed, junk ids rejected.
        self.assertFalse(im.register_harness("codex", "Fake"))
        self.assertFalse(im.register_harness("bad id!", "Bad"))

    def test_ledger_lock_revision_events(self):
        led = im.ModeLedger()
        self.assertEqual(led.state("%1", "native")["revision"], 0)
        self.assertIsNotNone(led.begin_switch("%1", 0))
        self.assertIsNone(led.begin_switch("%1", 0))
        ev = led.finish_switch("%1", "structured", True, "claude")
        self.assertEqual(ev["revision"], 1)
        self.assertEqual(ev["type"], "mode_changed")
        self.assertIsNone(led.begin_switch("%1", 0))
        self.assertIsNotNone(led.begin_switch("%1", 1))
        ev2 = led.finish_switch("%1", "structured", False, "claude")
        self.assertEqual(ev2["revision"], 2)
        self.assertFalse(ev2["ok"])
        self.assertEqual([e["seq"] for e in led.events(1)], [2])


if __name__ == "__main__":
    unittest.main()
