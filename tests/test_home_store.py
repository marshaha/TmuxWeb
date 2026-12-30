import sqlite3
import tempfile
import unittest
from pathlib import Path

from tmuxweb.home_store import HomeStore


class HomeStoreTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.store = HomeStore(Path(self.directory.name) / "home.db")

    def tearDown(self):
        self.store.close()
        self.directory.cleanup()

    def test_recent_visits_are_newest_first_and_bounded(self):
        for index in range(6):
            self.store.touch_recent(f"%{index}")
            self.store._conn.execute("UPDATE recent SET visited_at = ? WHERE pane_id = ?", (1000 + index, f"%{index}"))
        self.store._conn.commit()
        newest = self.store.recent(4)
        self.assertEqual([row["pane_id"] for row in newest], ["%5", "%4", "%3", "%2"])
        self.store.touch_recent("%2")       # visiting again moves it to the front
        self.assertEqual(self.store.recent(1)[0]["pane_id"], "%2")
        self.assertTrue(self.store.forget_recent("%2"))
        self.assertNotIn("%2", [row["pane_id"] for row in self.store.recent(10)])
        for index in range(40):             # the table stays bounded
            self.store.touch_recent(f"x{index}")
            self.store._conn.execute("UPDATE recent SET visited_at = ? WHERE pane_id = ?", (2000 + index, f"x{index}"))
        self.store._conn.commit()
        self.assertLessEqual(len(self.store.recent(100)), 30)

    def test_favourites_round_trip(self):
        self.assertEqual(self.store.favorites(), [])
        self.store.add_favorite("%7", "watch this")
        self.assertTrue(self.store.is_favorite("%7"))
        self.assertEqual(self.store.favorites()[0]["note"], "watch this")
        # adding twice keeps one row and updates the note
        self.store.add_favorite("%7", "renamed")
        rows = self.store.favorites()
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["note"], "renamed")
        self.assertTrue(self.store.remove_favorite("%7"))
        self.assertFalse(self.store.remove_favorite("%7"))
        self.assertEqual(self.store.favorites(), [])

    def test_favourites_reject_an_empty_pane(self):
        with self.assertRaises(ValueError):
            self.store.add_favorite("   ")

    def test_a_favourite_can_be_renamed(self):
        self.store.add_favorite("%7")
        self.assertEqual(self.store.favorites()[0]["title"], "")
        row = self.store.set_favorite_title("%7", "ETH 收敛")
        self.assertEqual(row["title"], "ETH 收敛")
        self.assertEqual(self.store.favorites()[0]["title"], "ETH 收敛")
        with self.assertRaises(KeyError):
            self.store.set_favorite_title("%99", "nope")
        # an explicit title wins on re-favouriting, an empty one keeps the old name
        self.store.add_favorite("%7")
        self.assertEqual(self.store.favorites()[0]["title"], "ETH 收敛")
        self.store.add_favorite("%7", title="新的名字")
        self.assertEqual(self.store.favorites()[0]["title"], "新的名字")

    def test_an_old_database_gains_the_title_column(self):
        legacy = Path(self.directory.name) / "legacy.db"
        connection = sqlite3.connect(legacy)
        connection.execute("CREATE TABLE favorites (pane_id TEXT PRIMARY KEY, note TEXT NOT NULL DEFAULT '',"
                           " created_at REAL NOT NULL)")
        connection.execute("INSERT INTO favorites VALUES ('%1', '', 1.0)")
        connection.commit()
        connection.close()

        store = HomeStore(legacy)
        try:
            self.assertEqual(store.favorites()[0]["pane_id"], "%1")
            self.assertEqual(store.favorites()[0]["title"], "")
            self.assertEqual(store.set_favorite_title("%1", "老库改名")["title"], "老库改名")
        finally:
            store.close()

    def test_cards_round_trip_and_kind_defaults(self):
        card = self.store.add_card("构建完成", "apk 已出包", "%7", "result")
        self.assertEqual(card["kind"], "result")
        self.assertEqual(self.store.card(card["id"])["title"], "构建完成")
        weird = self.store.add_card("随便", "", "", "not-a-kind")
        self.assertEqual(weird["kind"], "note")
        self.assertEqual(len(self.store.cards()), 2)
        self.assertTrue(self.store.delete_card(card["id"]))
        self.assertFalse(self.store.delete_card(card["id"]))
        self.assertEqual([item["title"] for item in self.store.cards()], ["随便"])

    def test_cards_require_a_title_and_stay_bounded(self):
        with self.assertRaises(ValueError):
            self.store.add_card("  ")
        for index in range(205):
            self.store.add_card(f"card {index}")
        self.assertEqual(len(self.store.cards(limit=500)), 200)


class HomeActivityTests(unittest.TestCase):
    def test_project_groups_and_alerts(self):
        from tmuxweb import home_activity
        store = HomeStore(":memory:")
        self.addCleanup(store.close)
        for pane in ("%4", "child~%6"):
            store.assign_project(pane, "A")
        store.create_project("B")
        store.update_memberships("%4", add=["B"], remove=[])
        store.add_card("Notice", "first", "", "alert")
        store.add_card("Notice", "second", "", "alert")
        store.add_card("Notice", "", "%9", "alert")
        post = store.add_card("Milestone", "- [x] done\n- [ ] next\n~~~\n- [x] sample\n~~~", "#24")
        cards = store.cards()
        states = {"%4":dict(handle="#24",status="busy"),
                  "child~%6":dict(handle="old#6",status="busy",needs_input=True)}
        groups = home_activity.build(cards, store.project_snapshot(), states, {}, [])
        self.assertEqual(len(groups),4)
        self.assertEqual([g["ids"] for g in groups[:2]], [[post["id"]]]*2)
        self.assertEqual((groups[0]["busy"],groups[0]["needs"]),(1,0))
        self.assertEqual([m["ref"] for m in groups[0]["members"]],["#24"])
        self.assertEqual(groups[0]["members"][0]["ids"],[post["id"]])
        self.assertEqual(cards[0]["progress"], {"done":1,"total":2,"next":"next"})
        self.assertEqual([len(g["ids"]) for g in groups[2:]], [1,2])

    def test_clear_shared_group_and_undo(self):
        store = HomeStore(":memory:")
        self.addCleanup(store.close)
        store.assign_project("%4", "A")
        store.create_project("B")
        store.update_memberships("%4", add=["B"], remove=[])
        key = store.add_card("Shared", pane_id="%4")["id"]
        fresh = store.add_card("New", pane_id="%4")
        cleared = store.clear_cards([key], "A")
        self.assertEqual(store.card_dismissals(), {(key,"A")})
        self.assertEqual(store.clear_cards([key],"A"), {"removed":0})
        self.assertEqual(store.undo_clear(cleared["undo"]), {"restored":1})
        self.assertFalse(store.card_dismissals())
        store.clear_cards([key],"A")
        last = store.clear_cards([key],"B")
        self.assertEqual(store.cards(),[fresh])
        self.assertEqual(store.undo_clear(last["undo"]), {"restored":1})
        self.assertEqual(store.card_dismissals(), {(key,"A")})

    def test_bulk_clear_only_removes_displayed_snapshot(self):
        store = HomeStore(":memory:")
        self.addCleanup(store.close)
        for i in range(200):
            store.add_card("Reminder", str(i), kind="alert")
        ids = [card["id"] for card in store.cards(200)]
        fresh = store.add_card("New")
        deleted = store.clear_cards(ids)
        self.assertEqual(deleted["removed"],199)
        self.assertEqual(store.cards(),[fresh])
        self.assertEqual(store.undo_clear(deleted["undo"]),{"restored":199})
        self.assertEqual(len(store.cards(200)),200)
        with self.assertRaises(ValueError):
            store.undo_clear(deleted["undo"])


if __name__ == "__main__":
    unittest.main()
