"""Chat rooms: store rules, delivery outbox, REST shape, MCP surfaces."""
import asyncio
import json
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from fastapi.testclient import TestClient

import mcp_relay
import tmux_web
from tmuxweb import bot_relay, rooms
from tmux_web import create_app
from tests.test_tmux_web import FakeRemoteStore, FakeSSHRunner, FakeTmux


def pane(ref, handle, provider):
    return {"member_ref": ref, "kind": "pane",
            "display_name": f"{handle} {provider}",
            "binding": {"handle": handle, "pane_pid": ref[1:] + "00",
                        "session": provider, "provider": provider}}


OWNER = pane("%4", "#1", "codex")
PEER = pane("%5", "#2", "claude")
THIRD = pane("%6", "#3", "kimi")
EXT = {"member_ref": "ext:demo", "kind": "ext",
       "display_name": "#9 demo", "binding": {"handle": "#9"}}


class RoomStoreTests(unittest.TestCase):
    def setUp(self):
        self.store = rooms.RoomStore(":memory:")

    def make_room(self, members=(PEER,), settings=None, join=True):
        made = self.store.create_room(OWNER, "brainstorm", "topic",
                                      list(members), settings=settings)
        room_id = made["room"]["id"]
        if join:
            for member in members:
                self.store.join_room(room_id, member)
        return room_id

    def test_create_invite_join_send_idempotent(self):
        made = self.store.create_room(OWNER, "brainstorm", "topic", [PEER])
        room = made["room"]
        self.assertEqual(room["owner_ref"], "%4")
        self.assertEqual(room["member_count"], 2)
        states = {m["member_ref"]: m["state"] for m in made["members"]}
        self.assertEqual(states, {"%4": "joined", "%5": "invited"})
        room_id = room["id"]
        # Invited members cannot send yet; strangers cannot join.
        with self.assertRaises(rooms.RoomError) as caught:
            self.store.send(room_id, PEER, "too soon")
        self.assertEqual(caught.exception.status, 403)
        with self.assertRaises(rooms.RoomError):
            self.store.join_room(room_id, THIRD)
        self.store.join_room(room_id, PEER)
        sent = self.store.send(room_id, OWNER, "hello", mentions=["%5"],
                               client_msg_id="c1")
        again = self.store.send(room_id, OWNER, "hello", mentions=["%5"],
                                client_msg_id="c1")
        self.assertEqual(sent["message"]["seq"], again["message"]["seq"])
        self.assertTrue(again["duplicate"])
        # Same body inside the dedupe window returns the original too.
        twin = self.store.send(room_id, OWNER, "hello")
        self.assertTrue(twin["duplicate"])
        read = self.store.read(room_id, PEER, after_seq=0)
        self.assertEqual(read["last_seq"], sent["message"]["seq"])
        bodies = [m["body"] for m in read["messages"]]
        self.assertEqual(bodies.count("hello"), 1)

    def test_permissions_and_ext_invite_only(self):
        room_id = self.make_room(members=(PEER, EXT))
        with self.assertRaises(rooms.RoomError) as caught:
            self.store.add_member(room_id, PEER, THIRD)
        self.assertEqual(caught.exception.status, 403)
        with self.assertRaises(rooms.RoomError):
            self.store.remove_member(room_id, PEER, "%4")
        with self.assertRaises(rooms.RoomError):
            self.store.add_member(room_id, EXT, THIRD)
        with self.assertRaises(rooms.RoomError):
            self.store.create_room(EXT, "ext room", members=[PEER])
        solo = self.store.create_room(EXT, "ext solo")
        self.assertEqual(solo["room"]["owner_ref"], "ext:demo")
        # The human owner-equivalent can invite/remove anywhere.
        self.store.add_member(room_id, rooms.HUMAN, THIRD, state="joined")
        self.store.remove_member(room_id, rooms.HUMAN, "%6")
        with self.assertRaises(rooms.RoomError):
            self.store.remove_member(room_id, rooms.HUMAN, "%4")

    def test_member_cap_and_rate_limit(self):
        room_id = self.make_room(members=(PEER,),
                                 settings={"max_members": 2, "rate_per_min": 2})
        with self.assertRaises(rooms.RoomError) as caught:
            self.store.add_member(room_id, OWNER, THIRD)
        self.assertEqual(caught.exception.status, 409)
        self.store.send(room_id, OWNER, "one")
        self.store.send(room_id, OWNER, "two")
        with self.assertRaises(rooms.RoomError) as caught:
            self.store.send(room_id, OWNER, "three")
        self.assertEqual(caught.exception.status, 429)

    def test_hop_limit(self):
        room_id = self.make_room(settings={"hop_limit": 2, "rate_per_min": 100})
        self.store.send(room_id, OWNER, "start")
        reply = self.store.send(room_id, PEER, "reply")
        self.assertEqual(reply["message"]["hop"], 2)
        with self.assertRaises(rooms.RoomError) as caught:
            self.store.send(room_id, OWNER, "again")
        self.assertEqual(caught.exception.status, 429)
        # A human message resets the chain.
        self.store.send(room_id, rooms.HUMAN, "human here")
        self.assertEqual(self.store.send(room_id, PEER, "fresh")["message"]["hop"], 1)

    def test_agent_streak_circuit_breaker(self):
        room_id = self.make_room(
            settings={"agent_streak_limit": 3, "rate_per_min": 100,
                      "hop_limit": 64})
        for index in range(4):
            sender = OWNER if index % 2 == 0 else PEER
            self.store.send(room_id, sender, f"agent {index}")
        room = self.store.get_room(room_id, rooms.HUMAN)["room"]
        self.assertTrue(room["agent_paused"])
        batches = self.store.pending_batches()
        delivered_kinds = {m["kind"] for batch in batches for m in batch["messages"]}
        # Agent deliveries are held; the system pause notice still goes out.
        self.assertNotIn("agent", delivered_kinds)
        self.assertIn("system", delivered_kinds)
        self.store.send(room_id, rooms.HUMAN, "back to work")
        room = self.store.get_room(room_id, rooms.HUMAN)["room"]
        self.assertFalse(room["agent_paused"])
        batches = self.store.pending_batches()
        delivered_kinds = {m["kind"] for batch in batches for m in batch["messages"]}
        self.assertIn("agent", delivered_kinds)

    def test_mention_only_skips_unmentioned_non_owner(self):
        room_id = self.make_room(members=(PEER, THIRD),
                                 settings={"mention_only": True})
        self.store.send(room_id, PEER, "for owner only")
        states = {(d["seq"], d["member_ref"]): d["state"]
                  for d in self.store.deliveries(room_id)}
        seq = self.store.get_room(room_id, rooms.HUMAN)["room"]["last_seq"]
        self.assertEqual(states[(seq, "%4")], "pending")   # owner exempt
        self.assertEqual(states[(seq, "%6")], "skipped")   # not mentioned
        self.store.send(room_id, PEER, "for kimi", mentions=["%6"])
        seq = self.store.get_room(room_id, rooms.HUMAN)["room"]["last_seq"]
        states = {(d["seq"], d["member_ref"]): d["state"]
                  for d in self.store.deliveries(room_id)}
        self.assertEqual(states[(seq, "%6")], "pending")

    def test_envelope_roster_and_digest(self):
        room_id = self.make_room()
        self.store.send(room_id, OWNER, "first", mentions=["%5"])
        self.store.send(room_id, OWNER, "second")
        batches = {b["member"]["member_ref"]: b
                   for b in self.store.pending_batches()}
        batch = batches["%5"]
        text = rooms.envelope(batch["room"], batch["member"],
                              batch["members"], batch["messages"])
        self.assertIn("[成员名册 v", text)
        self.assertIn("#1 codex[%4](owner)", text)
        self.assertIn(f'[TMUXWEB_ROOM room={room_id} name="brainstorm" '
                      f'seq=', text)
        self.assertIn("from=#1 codex mentions=#2 claude", text)
        self.assertIn("积压", text)  # invite + join + two messages merged
        self.assertIn(f"[回复请用 room_send(room={room_id})，无补充不要回复]", text)

    def test_dispatcher_states(self):
        room_id = self.make_room()
        self.store.send(room_id, OWNER, "hello peer")
        delivered = []

        async def ok(room, member, messages, text):
            delivered.append((member["member_ref"], text))

        dispatcher = rooms.RoomDispatcher(self.store, ok, {})
        states = asyncio.run(dispatcher.run_once())
        self.assertTrue(all(state == "submitted" for state in states))
        self.assertTrue(any(ref == "%5" and "hello peer" in text
                            for ref, text in delivered))
        # Roster was delivered: the next envelope has no roster line.
        self.store.send(room_id, OWNER, "again peer")
        asyncio.run(dispatcher.run_once())
        peer_texts = [text for ref, text in delivered if ref == "%5"]
        self.assertNotIn("[成员名册", peer_texts[-1])

        # Busy defers, uncertain is never resent.
        self.store.send(room_id, OWNER, "busy peer")

        async def busy(room, member, messages, text):
            if member["member_ref"] == "%5":
                raise rooms.DeliveryDefer(60, "busy")

        dispatcher = rooms.RoomDispatcher(self.store, busy, {})
        asyncio.run(dispatcher.run_once())
        pending = [d for d in self.store.deliveries(room_id)
                   if d["member_ref"] == "%5" and d["state"] == "pending"]
        self.assertTrue(pending)

    def test_archive_skips_pending(self):
        room_id = self.make_room()
        self.store.send(room_id, OWNER, "hello")
        self.assertEqual(self.store.archive_room(room_id), {"ok": True})
        states = {d["state"] for d in self.store.deliveries(room_id)}
        self.assertEqual(states, {"skipped"})
        with self.assertRaises(rooms.RoomError):
            self.store.get_room(room_id, rooms.HUMAN)


class RoomAppTests(unittest.TestCase):
    def setUp(self):
        self.tmux = FakeTmux()
        self.tmux.panes[0].update(pane_pid="111")
        self.tmux.panes.append({
            "id": "%5", "target": "claude:0.0", "session": "claude",
            "window": "0", "window_name": "editor", "index": "0",
            "command": "claude", "title": "Claude", "path": "/work/repo",
            "active": True, "pane_pid": "222"})
        self.app = create_app(
            self.tmux, password="unit-test-admin-password",
            session_secret="unit-test-session-secret",
            share_db=":memory:", queue_db=":memory:",
            needs_you_inbox_db=":memory:", calls_db=":memory:",
            rooms_db=":memory:", remote_store=FakeRemoteStore(),
            remote_runner_factory=FakeSSHRunner)
        self.client = TestClient(self.app)
        self.client.__enter__()
        self.addCleanup(self.client.__exit__, None, None, None)
        response = self.client.post(
            "/login", data={"password": "unit-test-admin-password"},
            follow_redirects=False)
        self.assertEqual(response.status_code, 303)

    def wait_sent(self, pane_id, needle, timeout=5.0):
        deadline = time.time() + timeout
        while time.time() < deadline:
            for sent_pane, text, _submit in self.tmux.sent:
                if sent_pane == pane_id and needle in text:
                    return text
            time.sleep(0.05)
        self.fail(f"no delivery to {pane_id} containing {needle!r}: {self.tmux.sent}")

    def mcp(self, name, arguments, headers=None):
        response = self.client.post("/mcp", headers=headers or {}, json={
            "jsonrpc": "2.0", "id": 1, "method": "tools/call",
            "params": {"name": name, "arguments": arguments}})
        self.assertEqual(response.status_code, 200, response.text)
        result = response.json()["result"]
        return result["isError"], json.loads(result["content"][0]["text"])

    def test_rest_shape_and_human_send(self):
        anonymous = TestClient(self.app)
        self.assertEqual(anonymous.get("/api/rooms").status_code, 401)
        made = self.client.post("/api/rooms", json={
            "name": "brainstorm", "topic": "design", "members": ["%5"],
            "project_name": "tmuxweb"})
        self.assertEqual(made.status_code, 200, made.text)
        body = made.json()
        room = body["room"]
        for field in ("id", "name", "topic", "owner_ref", "project_name",
                      "roster_version", "created_at", "member_count",
                      "last_seq", "last_message_at", "settings"):
            self.assertIn(field, room)
        self.assertEqual(room["owner_ref"], "human:owner")
        members = {m["member_ref"]: m for m in body["members"]}
        self.assertEqual(members["%5"]["state"], "joined")  # manual add joins
        self.assertNotIn("binding", members["%5"])
        room_id = room["id"]
        snapshot = self.client.get("/api/pane-projects").json()
        self.assertIn("tmuxweb", snapshot["memberships"].get("%5", []))
        listed = self.client.get("/api/rooms").json()["rooms"]
        self.assertEqual([r["id"] for r in listed], [room_id])
        patched = self.client.patch(f"/api/rooms/{room_id}", json={
            "topic": "design v2", "settings": {"mention_only": True}})
        self.assertEqual(patched.json()["room"]["settings"]["mention_only"], True)
        sent = self.client.post(f"/api/rooms/{room_id}/messages", json={
            "text": "please review", "mentions": ["%5"],
            "client_msg_id": "web-1"})
        self.assertEqual(sent.status_code, 200, sent.text)
        message = sent.json()["message"]
        self.assertEqual(message["sender_ref"], "human:owner")
        self.assertEqual(message["mentions"], ["%5"])
        envelope = self.wait_sent("%5", "please review")
        self.assertIn("[TMUXWEB_ROOM room=" + room_id, envelope)
        self.assertIn("[成员名册 v", envelope)
        read = self.client.get(
            f"/api/rooms/{room_id}/messages", params={"after_seq": 0}).json()
        self.assertEqual(read["last_seq"], message["seq"])
        self.assertEqual(read["messages"][-1]["body"], "please review")
        removed = self.client.post(f"/api/rooms/{room_id}/members/remove",
                                   json={"target": "%5"})
        self.assertEqual(removed.json(), {"ok": True})
        detail = self.client.get(f"/api/rooms/{room_id}").json()
        states = {m["member_ref"]: m["state"] for m in detail["members"]}
        self.assertEqual(states["%5"], "removed")
        self.assertEqual(self.client.delete(f"/api/rooms/{room_id}").json(),
                         {"ok": True})
        self.assertEqual(self.client.get(f"/api/rooms/{room_id}").status_code, 404)

    def test_mcp_room_flow(self):
        is_error, made = self.mcp("create_room", {
            "caller": "%4", "name": "agents", "topic": "plan",
            "members": ["%5"]})
        self.assertFalse(is_error, made)
        room_id = made["room"]["id"]
        self.wait_sent("%5", "join_room")  # invite envelope
        is_error, joined = self.mcp("join_room", {"caller": "%5", "room": room_id})
        self.assertFalse(is_error, joined)
        is_error, sent = self.mcp("room_send", {
            "caller": "%5", "room": room_id, "text": "claude reporting"})
        self.assertFalse(is_error, sent)
        self.wait_sent("%4", "claude reporting")
        is_error, read = self.mcp("room_read", {
            "caller": "%4", "room": room_id, "after_seq": 0})
        self.assertFalse(is_error, read)
        self.assertTrue(any(m["body"] == "claude reporting"
                            for m in read["messages"]))
        is_error, roster = self.mcp("room_members",
                                    {"caller": "%4", "room": room_id})
        self.assertFalse(is_error, roster)
        self.assertEqual({m["member_ref"] for m in roster["members"]},
                         {"%4", "%5"})
        is_error, listing = self.mcp("list_rooms", {"caller": "%5"})
        self.assertFalse(is_error, listing)
        self.assertEqual([r["id"] for r in listing["rooms"]], [room_id])
        # Non-owner cannot invite; caller is required.
        is_error, denied = self.mcp("room_invite", {
            "caller": "%5", "room": room_id, "target": "%4"})
        self.assertTrue(is_error)
        self.assertIn("403", denied["error"])
        is_error, denied = self.mcp("list_rooms", {})
        self.assertTrue(is_error)
        is_error, left = self.mcp("leave_room", {"caller": "%5", "room": room_id})
        self.assertFalse(is_error, left)
        self.assertEqual(left, {"ok": True})

    def test_create_harness_rest_and_mcp(self):
        made = self.client.post("/api/rooms", json={"name": "harness room"})
        room_id = made.json()["room"]["id"]
        installed = [{"name": "codex", "label": "Codex", "path": "/bin/codex"}]
        with tempfile.TemporaryDirectory() as directory, \
                mock.patch.object(tmux_web.agent_catalog, "probe_local",
                                  return_value=installed):
            response = self.client.post(
                f"/api/rooms/{room_id}/create-harness",
                json={"agent": "codex", "name": "room-codex", "path": directory})
        self.assertEqual(response.status_code, 200, response.text)
        body = response.json()
        self.assertEqual(body["pane"]["id"], "%12")
        self.assertTrue(body["pane"]["handle"].startswith("#"))
        self.assertEqual(body["member"]["member_ref"], "%12")
        self.assertEqual(body["member"]["state"], "joined")

    def test_mcp_create_harness(self):
        is_error, made = self.mcp("create_room", {"caller": "%4", "name": "spawn"})
        self.assertFalse(is_error, made)
        room_id = made["room"]["id"]
        installed = [{"name": "codex", "label": "Codex", "path": "/bin/codex"}]
        with tempfile.TemporaryDirectory() as directory, \
                mock.patch.object(tmux_web.agent_catalog, "probe_local",
                                  return_value=installed):
            is_error, body = self.mcp("room_create_harness", {
                "caller": "%4", "room": room_id, "agent": "codex",
                "name": "spawned", "path": directory})
        self.assertFalse(is_error, body)
        self.assertEqual(body["pane"]["id"], "%12")
        self.assertEqual(body["member"]["state"], "joined")
        # A non-owner member cannot spawn into the room.
        is_error, denied = self.mcp("room_create_harness", {
            "caller": "%5", "room": room_id, "agent": "codex"})
        self.assertTrue(is_error)

    def test_ext_bot_room_surface(self):
        registered = self.client.post("/api/ext-bots", json={"name": "demo"})
        self.assertEqual(registered.status_code, 201, registered.text)
        auth = {"Authorization": "Bearer " + registered.json()["token"]}
        made = self.client.post("/api/rooms", json={
            "name": "with bot", "members": ["%4"]})
        room_id = made.json()["room"]["id"]
        added = self.client.post(f"/api/rooms/{room_id}/members",
                                 json={"target": "ext:demo"})
        self.assertEqual(added.status_code, 200, added.text)
        self.assertEqual(added.json()["member"]["kind"], "ext")
        # Bot face: same tool names, identity from the credential.
        listed = self.client.post("/bot/demo/api/relay/list_rooms",
                                  headers=auth, json={})
        self.assertEqual(listed.status_code, 200, listed.text)
        self.assertEqual([r["id"] for r in listed.json()["rooms"]], [room_id])
        sent = self.client.post("/bot/demo/api/relay/room_send", headers=auth,
                                json={"room": room_id, "text": "bot reporting"})
        self.assertEqual(sent.status_code, 200, sent.text)
        self.assertEqual(sent.json()["message"]["sender_ref"], "ext:demo")
        self.wait_sent("%4", "bot reporting")
        invited = self.client.post("/bot/demo/api/relay/room_invite",
                                   headers=auth,
                                   json={"room": room_id, "target": "%5"})
        self.assertEqual(invited.status_code, 403, invited.text)
        created = self.client.post("/bot/demo/api/relay/create_room",
                                   headers=auth,
                                   json={"name": "bot room", "members": ["%4"]})
        self.assertEqual(created.status_code, 403, created.text)
        # Human message to the bot member lands in its mailbox as a notice.
        self.client.post(f"/api/rooms/{room_id}/messages",
                         json={"text": "hello bot", "mentions": ["ext:demo"]})
        deadline = time.time() + 5
        while time.time() < deadline:
            inbox = self.client.get("/bot/demo/api/requests", headers=auth)
            texts = [item["text"] for item in inbox.json()["requests"]]
            if any("hello bot" in text and "TMUXWEB_ROOM" in text
                   for text in texts):
                break
            time.sleep(0.05)
        else:
            self.fail(f"room notice never reached the bot mailbox: {texts}")

    def test_schema_three_surfaces_agree(self):
        core = {tool["name"]: tool for tool in
                mcp_relay.tool_schemas(require_project_caller=True,
                                       require_relay_caller=True)}
        for name in mcp_relay.ROOM_TOOLS:
            self.assertIn(name, core)
            self.assertIn("caller", core[name]["inputSchema"]["required"])
        bot = {tool["name"] for tool in bot_relay.schemas()}
        self.assertTrue(set(mcp_relay.ROOM_TOOLS) <= bot)
        response = self.client.post("/mcp", json={
            "jsonrpc": "2.0", "id": 1, "method": "tools/list", "params": {}})
        served = {tool["name"] for tool in response.json()["result"]["tools"]}
        self.assertTrue(set(mcp_relay.ROOM_TOOLS) <= served)
        # Host-relay surface stays closed to rooms.
        from tmuxweb import host_relay
        scoped = {tool["name"] for tool in host_relay.schemas("#1")}
        self.assertFalse(set(mcp_relay.ROOM_TOOLS) & scoped)

    def test_stdio_dispatch_forwards_room_tools(self):
        calls = []
        original = mcp_relay.request
        mcp_relay.request = lambda path, payload=None, **kw: calls.append(
            (path, payload)) or {"ok": True}
        try:
            result = mcp_relay.RelayTools().dispatch(
                "room_send", {"caller": "#1", "room": "room_x", "text": "hi"})
        finally:
            mcp_relay.request = original
        self.assertEqual(result, {"ok": True})
        self.assertEqual(calls, [("/api/relay/rooms", {
            "tool": "room_send", "caller": "#1",
            "arguments": {"room": "room_x", "text": "hi"}})])


if __name__ == "__main__":
    unittest.main()
