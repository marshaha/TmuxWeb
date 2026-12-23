import unittest

import terminal_selection as nav
from tests.test_terminal_selection import MenuBackend, viewport


def cache_rows(selected=0):
    choices = [
        ("Compact and continue", "one-time compact cost · cheapest way to keep this topic"),
        ("Start a new session", "zero context cost · best for a new task"),
        ("Continue as-is", "full history kept · highest cost per turn"),
        ("Don't ask me again", ""),
    ]
    rows = [" ─────────────────", " \x1b[1;36mThis session has been idle for 35m and is ~295k tokens.\x1b[0m",
            " \x1b[2m↑↓ navigate · Enter select · Esc cancel\x1b[0m", "",
            " Cache expired — the next message re-sends the entire history at full price."]
    for i, (label, desc) in enumerate(choices):
        prefix = "   \x1b[36m❯ \x1b[1m" if i == selected else "     "
        rows.append(prefix + label + "\x1b[0m" + ("    "+desc if desc else ""))
    return rows + ["", " ─────────────────", " Never Ask   K3.1 Pro thinking: high   ~/workspace/sample"]


class CacheHintBackend(MenuBackend):
    def position_key(self, menu, key):
        if key == "Enter":
            assert self.live and menu.selected == self.selected
            nav.guarded_key_args(menu, key)
            self.position_keys.append(key)
            self.live = False
            return True
        return super().position_key(menu, key)

    def cursor_frame(self, target):
        if not self.live:
            return ""
        return viewport(cache_rows(self.selected), cursor=0).replace("%4 123 ", "%4 "+self.pid+" ")


class CacheHintTests(unittest.TestCase):
    def detect(self, rows):
        return nav.inspect(viewport(rows, cursor=0), "%4", "123", "kimi")

    def test_four_choices_keep_identity_and_report_the_cache_wait(self):
        first = self.detect(cache_rows())
        self.assertIn("35m", first.summary)
        self.assertIn("295k", first.summary)
        for i in range(4):
            rows = cache_rows(i)
            self.assertTrue(nav.possible("\n".join(rows)))
            menu = self.detect(rows)
            self.assertEqual((menu.identity, menu.selected), (first.identity, i))
            for writable in (False, True):
                delivered = nav.from_evidence(menu.evidence(), writable)
                self.assertEqual(delivered["blocking_reason"], "kimi_cache_expiry")
                self.assertEqual("navigation" in delivered, writable)
                self.assertEqual(len(delivered["choices"]), 4)

    def test_the_message_just_sent_above_the_prompt_keeps_the_choices_usable(self):
        # Kimi shows this prompt right after a send, with that message (or its queue row) still on screen.
        for above in (" \x1b[1m❯ \x1b[0m继续上次的任务", "   ❯ 继续上次的任务", "❯ Compact it please"):
            for selected in range(4):
                menu = self.detect([" ● worked for 2h 43m", above, "", *cache_rows(selected)])
                self.assertTrue(menu.guardable, above)
                self.assertIn("navigation", nav.from_evidence(menu.evidence(), True))
        # A copy of the selected row itself still cannot be told apart, so that stays view-only.
        twin = self.detect(["   ❯ Compact and continue    one-time", "", *cache_rows(0)])
        self.assertFalse(twin.guardable)

    def test_confirmation_rechecks_the_last_frame_and_refuses_other_menus(self):
        menu = self.detect(cache_rows())
        other = MenuBackend().read()
        other.confirmable = False  # A legacy position-only frame must never inherit the cache action.
        for first, last in ((menu, None), (menu, other), (other, other)):
            frames = iter([first, last])
            with self.assertRaises(nav.Changed):
                nav.reconcile(lambda: next(frames), self.fail, first.snapshot, first.selected, None, confirm_cache=True)
        with self.assertRaises(ValueError):
            nav.guarded_key_args(other, "Enter")

    def test_federated_owner_verifies_scope_and_consumes_cache_confirmation_once(self):
        from unittest.mock import patch
        from fastapi.testclient import TestClient
        from tests.test_federation import federation_app, memory_stores
        backend = CacheHintBackend()
        stores = memory_stores()
        with TestClient(federation_app(backend, *stores)) as owner, patch.object(
                nav.runtime_identity, "foreground_stamp", return_value="fixture/1"):
            owner.post("/login", data={"password":"unit-test-admin-password"})
            owner.post("/api/fed/policy", json={"input":True}).raise_for_status()
            prefix = "/api/fed/panes/%254"
            def auth(scopes):
                return {"Authorization":"Bearer "+stores[1].issue("parent", scopes, ["%4"], 600)["token"]}
            view, write = auth(["view"]), auth(["view","input"])
            self.assertNotIn("navigation", owner.get(prefix+"/cursor-menu",headers=view).json()["menu"])
            ticket = owner.get(prefix+"/cursor-menu",headers=write).json()["menu"]["navigation"]
            self.assertTrue(ticket["confirm_cache"])
            body = {k:ticket[k] for k in ("snapshot","state")}
            body.update(target=0, confirm_cache=True)
            self.assertEqual(owner.post(prefix+"/position",headers=view,json=body).status_code,403)
            self.assertTrue(owner.post(prefix+"/position",headers=write,json=body).json()["confirmed"])
            backend.live = True  # simulate a repaint still showing the same menu
            self.assertEqual(owner.post(prefix+"/position",headers=write,json=body).status_code,409)
            self.assertEqual(backend.position_keys, ["Enter"])

    def test_narrow_terminal_preserves_complete_choices_and_omits_missing_counts(self):
        rows = cache_rows()
        rows[1] = " \x1b[1;36mThis session has been idle for 35m and...\x1b[0m"
        rows[4] = " Cache expired — the next message re-..."
        rows[5] = "   \x1b[36m❯ \x1b[1mCompact and continue\x1b[0m    one-time c..."
        menu = self.detect(rows)
        self.assertEqual(menu.selected, 0)
        self.assertNotIn("295k", menu.summary)

    def test_model_switch_history_and_incomplete_dialog_do_not_block_chat(self):
        rows = cache_rows()
        for bad in (rows[:-1]+["$ "], rows+["│ >"], rows[:5]+rows[6:],
                    rows[:1]+["Switch to a new model?"]+rows[2:],
                    rows[:4]+[" Some other message"]+rows[5:],
                    [r.replace("Don't ask me again", "Cancel") for r in rows],
                    [r.replace("     Start", "   ❯ Start") for r in rows],
                    [nav.SGR.sub("", r) for r in rows]):
            self.assertIsNone(self.detect(bad))
        self.assertIsNone(nav.inspect(viewport(rows, cursor=0, foreground="bash"), "%4", "123", "kimi"))
