"""Hot JSON routes must not pay FastAPI's jsonable_encoder walk.

A 500-message transcript and a full hosts snapshot are already plain
dicts/lists; returning them as dicts made FastAPI re-walk every node on
the event loop, once per reader (measured: about half the warm full-read
cost, and the dominant cost of a warm /api/hosts hit). These tests pin
the bypass: with jsonable_encoder rigged to explode, the routes still
answer byte-for-byte the same JSON.
"""
import dataclasses
import datetime
import decimal
import enum
import json
import unittest
import uuid
from pathlib import Path
from unittest import mock

from fastapi.encoders import jsonable_encoder
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

import tmux_web
from tests import test_tmux_web as _fixture_module


class PlainJSONRenderTests(unittest.TestCase):
    def render(self, value):
        return json.loads(tmux_web.PlainJSONResponse(value).body)

    def test_plain_payload_round_trips(self):
        payload = {"messages": [{"id": "a1", "role": "assistant", "text": "你好 **世界**"}],
                   "waiting": False, "mtime": 1767000000.5, "has_more": True, "x": None}
        self.assertEqual(self.render(payload), payload)

    def test_private_keys_and_aliases_match_fastapi(self):
        class Entry(BaseModel):
            name: str = Field(serialization_alias="displayName")

        for data in (
            {"rows": [{"_sa_private": "hidden", "text": "你好"}]},
            {"row": Entry(name="test"), "id": decimal.Decimal("9007199254740993")},
            {"text": 'literal "_sa in text', "sent": True},
        ):
            expected = JSONResponse(jsonable_encoder(data)).body
            self.assertEqual(tmux_web.PlainJSONResponse(data).body, expected)

    def test_unknown_object_is_not_stringified(self):
        class Opaque:
            __slots__ = ()

            def __str__(self):
                raise AssertionError("unexpected string conversion")

        with self.assertRaises((TypeError, ValueError)):
            self.render({"data": Opaque()})

    def test_non_plain_types_degrade_like_the_encoder(self):
        class Colour(enum.Enum):
            RED = "red"

        @dataclasses.dataclass
        class Row:
            id: str
            count: int

        ident = uuid.uuid4()
        out = self.render({
            "tags": {"b", "a"}, "path": Path("/work/repo"),
            "at": datetime.datetime(2026, 12, 30, 23, 0, 0),
            "price": decimal.Decimal("1.5"), "id": ident,
            "colour": Colour.RED, "row": Row("r1", 2), "pair": (1, "x"),
        })
        self.assertEqual(sorted(out["tags"]), ["a", "b"])
        self.assertEqual(out["path"], "/work/repo")
        self.assertEqual(out["at"], "2026-12-30T23:00:00")
        self.assertEqual(out["price"], 1.5)
        self.assertEqual(out["id"], str(ident))
        self.assertEqual(out["colour"], "red")
        self.assertEqual(out["row"], {"id": "r1", "count": 2})
        self.assertEqual(out["pair"], [1, "x"])


class HotRoutesSkipEncoderTests(unittest.TestCase):
    def setUp(self):
        # Compose, don't inherit: TmuxWebTests carries the whole suite.
        self.fixture = _fixture_module.TmuxWebTests()
        self.addCleanup(self.fixture.doCleanups)
        self.fixture.setUp()
        self.tmux = self.fixture.tmux
        self.client = self.fixture.client

    def login(self):
        self.fixture.login()

    def no_encoder(self):
        failure = AssertionError("jsonable_encoder on a hot route")
        for name in ("tmux_web.jsonable_encoder", "fastapi.routing.jsonable_encoder"):
            self.enterContext(mock.patch(name, side_effect=failure))
        return mock.patch("fastapi.encoders.jsonable_encoder", side_effect=failure)

    def test_transcript_full_unchanged_and_hosts_skip_encoder(self):
        self.login()
        self.tmux.panes[0]["command"] = "claude"
        with self.no_encoder():
            full = self.client.get("/api/panes/%254/transcript", params={"limit": 200})
            self.assertEqual(full.status_code, 200, full.text)
            body = full.json()
            self.assertEqual([m["id"] for m in body["messages"]], ["u1", "a1"])
            self.assertIn("application/json", full.headers["content-type"])

            stub = self.client.get("/api/panes/%254/transcript",
                                   params={"limit": 200, "sig": body["signature"], "since": "a1"})
            self.assertEqual(stub.status_code, 200, stub.text)
            self.assertTrue(stub.json()["unchanged"])

            hosts = self.client.get("/api/hosts")
            self.assertEqual(hosts.status_code, 200, hosts.text)
            self.assertEqual(hosts.json()["hosts"][0]["panes"][0]["id"], "%4")

            status = self.client.get("/api/hosts", params={"status_only": 1})
            self.assertEqual(status.status_code, 200, status.text)
            self.assertIn("hosts", status.json())

    def test_search_pane_content_cold_snapshot_still_reads_hosts(self):
        # search_pane_content used to await the list_hosts route function
        # for a dict; it now reads hosts_payload directly. Cold snapshot
        # (nothing cached yet) must still find the pane.
        self.login()
        self.tmux.panes[0].update(provider="hermes")
        self.tmux.transcript = mock.Mock(return_value={"messages": [{"text": "hello perf"}]})
        response = self.client.post("/api/search/pane-content",
                                    json=[{"pane": "%4", "terms": ["hello"]}])
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.json()["results"][0]["snippet"], "hello perf")


if __name__ == "__main__":
    unittest.main()
