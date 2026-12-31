"""Chat entry and user-directed pagination with a bounded transfer budget."""
import sqlite3
import tempfile
import unittest
from pathlib import Path

import transcript_reader
from tests import test_tmux_web as fixtures


class TranscriptWindowTests(unittest.TestCase):
    def setUp(self):
        f = fixtures.TmuxWebTests()
        self.addCleanup(f.doCleanups)
        f.setUp()
        f.login()
        self.client = f.client
        f.tmux.panes[0]["command"] = "hermes"
        self.sid = "test-session"
        self.calls = []
        self.rows = [dict(id=str(i), role="user", text="question " + str(i), timestamp=i)
                     for i in range(550)]

        def read(pane_id, limit, refresh=False, pane=None):
            self.calls.append(limit)
            return dict(provider="hermes", session_id=self.sid, mtime=42, messages=self.rows[-limit:],
                        has_more=limit < len(self.rows))
        f.tmux.transcript = read

    def get(self, **args):
        return self.client.get("/api/panes/%254/transcript", params={"windowed": 1, **args})

    def test_switch_then_older_pages(self):
        first = self.get(limit=2000).json()
        self.assertEqual(self.calls, [40])
        self.assertEqual(len(first["messages"]), 40)
        self.assertTrue(self.get(sig=first["signature"], since="549").json()["unchanged"])
        self.assertEqual(len(self.get(since="lost").json()["messages"]), 40)
        page = first
        all_rows = page["messages"]
        while page.get("before_cursor"):
            page = self.get(before=page["before_cursor"], cached_session=self.sid).json()
            self.assertNotIn("signature", page)
            self.assertTrue(0 < len(page["messages"]) <= 40)
            all_rows = page["messages"] + all_rows
            self.assertLessEqual(len(all_rows), 500)
        self.assertEqual([r["id"] for r in all_rows], [str(i) for i in range(50,550)])

    def test_no_cross_session_or_ambiguous_append(self):
        cursor = self.get().json()["before_cursor"]
        self.assertEqual(self.get(before=cursor).status_code, 422)
        self.assertEqual(self.get(before="999."+("a"*32), cached_session=self.sid).status_code, 422)
        self.assertEqual(len(self.calls), 1)
        self.rows.append(dict(id="new", role="assistant", text="new"))
        older = self.get(before=cursor, cached_session=self.sid).json()
        self.assertEqual(older["messages"][-1]["id"], "509")
        self.assertNotIn("new", str(older))
        self.assertEqual(self.get(before=cursor, cached_session="other").status_code, 409)
        self.rows[510]["text"] = "changed"
        self.assertEqual(self.get(before=cursor, cached_session=self.sid).status_code, 409)

    def test_large_payload_drops_whole_rows(self):
        for row in self.rows[-4:]:
            row["text"] = "x"*400000
        page = self.get().json()
        self.assertEqual(len(page["messages"]), 2)
        self.assertTrue(page["before_cursor"])
        self.rows[-1]["text"] = "x"*1200000
        self.assertEqual(self.get().status_code, 413)


class BoundedSourcesTests(unittest.TestCase):
    def test_hermes_exact_boundary(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / ".hermes").mkdir()
            with sqlite3.connect(root / ".hermes/state.db") as db:
                db.executescript("create table sessions(id text); insert into sessions values('a');"
                                 "create table messages(id integer primary key,session_id text,active int,"
                                 "role text, content text, timestamp int);")
                db.executemany("insert into messages values(?,'a',1,'user','hi',1)", [(i,) for i in range(41)])
            page = transcript_reader.read_hermes(root, "", 40, hint="a")
            self.assertTrue(page["has_more"])
            self.assertEqual(len(page["messages"]), 40)
            older = transcript_reader.read_hermes(root, "", 4, hint="a", history_id=15)
            self.assertEqual([m["id"] for m in older["messages"]], ["12","13","14","15"])
            self.assertTrue(older["has_more"])
            self.assertFalse(transcript_reader.read_hermes(root, "", 41, hint="a")["has_more"])

    def test_reverse_floor_skips_partial_records(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp)/"tail"
            path.write_bytes(b"secret\n"+b"x"*256+b"\nvalid\n")
            self.assertEqual(list(transcript_reader.reverse_lines(path, chunk_size=13, budget=87)), ["valid"])
            self.assertEqual(list(transcript_reader.reverse_lines(path, chunk_size=13, max_line=32)), ["valid", "secret"])
