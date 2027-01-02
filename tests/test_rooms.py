"""Chat rooms phase 1: grant auth, roles, explicit-mention wake, outbox.

Covers the #413 PR1 list with fake panes: impersonation (shared token,
caller/grant mismatch, grant bound to another pane/room), revocation,
alias reuse, duplicate requests, crash recovery, busy defer, loops
(hop/rate/pause), mention wake vs silent note, @all permission,
observer read-only, and ext/muse/dsh deferred refusal.
"""
import asyncio
import json
import os
from pathlib import Path
import tempfile
import time
import unittest
from unittest import mock

from fastapi.testclient import TestClient

import mcp_relay
import tmux_web
from tmuxweb import bot_relay, rooms
from tmux_web import create_app
from tests.test_tmux_web import FakeRemoteStore, FakeSSHRunner, FakeTmux


def pane(ref, handle, provider, **binding):
    return {"member_ref": ref, "kind": "pane",
            "display_name": f"{handle} {provider}",
            "binding": {"handle": handle, "pane_pid": ref[1:] + "00",
                        "session": provider, "provider": provider, **binding}}


OWNER = pane("%4", "#1", "codex")
PEER = pane("%5", "#2", "claude")
THIRD = pane("%6", "#3", "kimi")
EXT = {"member_ref": "ext:demo", "kind": "ext",
       "display_name": "#9 demo", "binding": {"handle": "#9"}}

EIGHT = {"list_rooms", "create_room", "join_room", "leave_room",
         "room_invite", "room_members", "room_send", "room_read"}


class RoomStoreTests(unittest.TestCase):
    def setUp(self):
        self.store = rooms.RoomStore(":memory:")

    def make_room(self, members=(PEER,), settings=None, join=True, roles=None):
        made = self.store.create_room(OWNER, "brainstorm", "topic",
                                      list(members), settings=settings)
        room_id = made["room"]["id"]
        if join:
            for member in members:
                self.store.join_room(room_id, member)
        for ref, role in (roles or {}).items():
            self.store.set_role(room_id, OWNER, ref, role)
        return room_id

    def test_verified_restart_moves_only_matching_member_and_active_grants(self):
        peer = pane("%5", "#2", "claude", machine="localhost", bot_chat="team/one")
        rid = self.make_room(members=[peer])
        token = self.store.issue_grant(rid, "%5", ["read"])["grant"]["token"]
        revoked = self.store.issue_grant(rid, "%5", ["read"])["grant"]
        self.store.revoke_grant(rid, revoked["grant_id"])
        proof = dict(verified=True, previous_pid="500", pane_pid="501",
                     session_id="abc12345", provider="claude")
        live = dict(peer["binding"], pane_pid="501", conversation_id="abc12345")
        self.assertTrue(self.store.has_live_member("%5"))
        self.assertEqual(self.store.resume_member("%5", proof, live), 0)
        self.store.bind_conversation(rid, "%5", "abc12345", "team/one")
        for key in ("machine", "bot_chat", "provider", "conversation_id", "pane_pid", "session"):
            self.assertEqual(self.store.resume_member("%5", proof, dict(live, **{key:"wrong"})), 0)
        self.assertEqual(self.store.resume_member("%5", dict(proof, verified=False), live), 0)
        self.assertEqual(self.store.lookup_grant(token)["binding"]["pane_pid"], "500")
        self.assertEqual(self.store.resume_member("%5", proof, live), 1)
        self.assertEqual(self.store.resume_member("%5", proof, live), 0)
        self.assertEqual(self.store.lookup_grant(token)["binding"]["pane_pid"], "501")
        self.assertEqual(self.store.lookup_grant(token)["ops"], ["read"])
        with self.assertRaises(rooms.RoomError):
            self.store.lookup_grant(revoked["token"])

    def test_create_invite_join_send_idempotent_and_note(self):
        made = self.store.create_room(OWNER, "brainstorm", "topic", [PEER])
        room = made["room"]
        self.assertEqual(room["owner_ref"], "%4")
        self.assertEqual(room["member_count"], 2)
        self.assertFalse(room["agent_paused"])
        self.assertEqual(room["settings"]["rate_per_min"], 6)
        self.assertEqual(room["settings"]["hop_limit"], 8)
        self.assertEqual(room["settings"]["agent_streak_limit"], 12)
        states = {m["member_ref"]: m["state"] for m in made["members"]}
        self.assertEqual(states, {"%4": "joined", "%5": "invited"})
        room_id = room["id"]
        with self.assertRaises(rooms.RoomError) as caught:
            self.store.send(room_id, PEER, "too soon")
        self.assertEqual(caught.exception.status, 403)
        with self.assertRaises(rooms.RoomError):
            self.store.join_room(room_id, THIRD)  # invite-only
        self.store.join_room(room_id, PEER)
        # No mentions: silent note, stored, wakes nobody.
        note = self.store.send(room_id, OWNER, "note only")["message"]
        self.assertFalse(note["wake"])
        self.assertTrue(note["note"])
        self.assertEqual(note["deliveries"], [])
        sent = self.store.send(room_id, OWNER, "hello", mentions=["%5"],
                               client_msg_id="c1")
        self.assertTrue(sent["message"]["wake"])
        self.assertEqual(sent["message"]["deliveries"],
                         [{"member_ref": "%5", "state": "pending",
                           "attempts": 0, "error": "", "next_at": 0.0,
                           "updated_at": sent["message"]["deliveries"][0]["updated_at"]}])
        again = self.store.send(room_id, OWNER, "hello", mentions=["%5"],
                                client_msg_id="c1")
        self.assertEqual(sent["message"]["seq"], again["message"]["seq"])
        self.assertTrue(again["duplicate"])
        # client_msg_id is sender-scoped: another sender may reuse it.
        other = self.store.send(room_id, PEER, "mine", mentions=["%4"],
                                client_msg_id="c1")
        self.assertNotEqual(other["message"]["seq"], sent["message"]["seq"])
        read = self.store.read(room_id, PEER, after_seq=0)
        self.assertEqual([m["body"] for m in read["messages"]].count("hello"), 1)
        self.assertIn("deliveries", read["messages"][-1])

    def test_roles_coordinator_member_observer(self):
        room_id = self.make_room(members=(PEER, THIRD),
                                 roles={"%5": "coordinator", "%6": "observer"})
        # Coordinator invites and removes member/observer, uses @all.
        self.store.add_member(room_id, PEER, pane("%7", "#4", "hermes"))
        self.store.join_room(room_id, pane("%7", "#4", "hermes"))
        sent = self.store.send(room_id, PEER, "all hands", mentions=["@all"])
        woken = {d["member_ref"] for d in sent["message"]["deliveries"]}
        self.assertEqual(woken, {"%4", "%7"})  # sender + observer skipped
        self.store.remove_member(room_id, PEER, "%7")
        # Coordinator cannot appoint/remove coordinators or the owner.
        with self.assertRaises(rooms.RoomError):
            self.store.add_member(room_id, PEER, pane("%8", "#5", "agy"),
                                  role="coordinator")
        with self.assertRaises(rooms.RoomError):
            self.store.remove_member(room_id, PEER, "%4")
        with self.assertRaises(rooms.RoomError):
            self.store.set_role(room_id, PEER, "%6", "member")
        # Observer is read-only and is not woken even when mentioned.
        self.assertTrue(self.store.read(room_id, THIRD)["messages"])
        with self.assertRaises(rooms.RoomError) as caught:
            self.store.send(room_id, THIRD, "observer speaks")
        self.assertEqual(caught.exception.status, 403)
        sent = self.store.send(room_id, OWNER, "for observer", mentions=["%6"])
        self.assertEqual(sent["message"]["deliveries"], [])
        # ...but the system invite notice does reach an invited observer.
        self.store.add_member(room_id, OWNER, pane("%12", "#9", "agy"),
                              role="observer")
        invite = [d for d in self.store.deliveries(room_id)
                  if d["member_ref"] == "%12"]
        self.assertTrue(invite and invite[-1]["state"] == "pending")
        # Plain member: no invite, no @all.
        self.store.set_role(room_id, OWNER, "%6", "member")
        with self.assertRaises(rooms.RoomError):
            self.store.add_member(room_id, THIRD, pane("%9", "#6", "agy"))
        with self.assertRaises(rooms.RoomError) as caught:
            self.store.send(room_id, THIRD, "hey all", mentions=["@all"])
        self.assertEqual(caught.exception.status, 403)

    def test_deferred_kinds_refused(self):
        for target in (EXT,
                       {"member_ref": "muse:s1", "kind": "muse",
                        "display_name": "muse", "binding": {}},
                       {"member_ref": "dsh:s1", "kind": "dsh",
                        "display_name": "dsh", "binding": {}}):
            with self.assertRaises(rooms.RoomError) as caught:
                self.store.create_room(OWNER, "x", members=[target])
            self.assertEqual(caught.exception.status, 403)
            self.assertIn("deferred", caught.exception.detail)
        room_id = self.make_room()
        with self.assertRaises(rooms.RoomError):
            self.store.add_member(room_id, OWNER, EXT)
        with self.assertRaises(rooms.RoomError):
            self.store.create_room(EXT, "ext room")

    def test_alias_reuse_one_canonical_member(self):
        room_id = self.make_room()
        alias = {"member_ref": "#2", "kind": "pane",
                 "display_name": "#2 claude",
                 "binding": {"handle": "#2", "pane_pid": "500",
                             "session": "claude", "provider": "claude"}}
        result = self.store.add_member(room_id, OWNER, alias)
        self.assertEqual(result["member"]["member_ref"], "%5")
        members = self.store.members(room_id, OWNER)["members"]
        self.assertEqual([m["member_ref"] for m in members], ["%4", "%5"])
        # Same Bot chat under another ref is also the same member.
        bot = pane("%10", "#7", "codex", bot_chat="bot1/chat1")
        self.store.add_member(room_id, OWNER, bot, state="joined")
        again = self.store.add_member(
            room_id, OWNER, pane("%11", "#8", "codex", bot_chat="bot1/chat1"))
        self.assertEqual(again["member"]["member_ref"], "%10")

    def test_member_cap_rate_and_setting_caps(self):
        room_id = self.make_room(settings={"max_members": 2, "rate_per_min": 2})
        with self.assertRaises(rooms.RoomError) as caught:
            self.store.add_member(room_id, OWNER, THIRD)
        self.assertEqual(caught.exception.status, 409)
        self.store.send(room_id, OWNER, "one")
        self.store.send(room_id, OWNER, "two")
        with self.assertRaises(rooms.RoomError) as caught:
            self.store.send(room_id, OWNER, "three")
        self.assertEqual(caught.exception.status, 429)
        for bad in ({"rate_per_min": 7}, {"hop_limit": 9},
                    {"agent_streak_limit": 13}, {"max_members": 33}):
            with self.assertRaises(rooms.RoomError):
                rooms.checked_settings(bad)

    def test_hop_limit(self):
        room_id = self.make_room(settings={"hop_limit": 2, "rate_per_min": 6})
        self.store.send(room_id, OWNER, "start", mentions=["%5"])
        reply = self.store.send(room_id, PEER, "reply", mentions=["%4"])
        self.assertEqual(reply["message"]["hop"], 2)
        with self.assertRaises(rooms.RoomError) as caught:
            self.store.send(room_id, OWNER, "again", mentions=["%5"])
        self.assertEqual(caught.exception.status, 429)
        self.store.send(room_id, rooms.HUMAN, "human here")
        self.assertEqual(
            self.store.send(room_id, PEER, "fresh")["message"]["hop"], 1)

    def test_agent_streak_pause_and_human_resume(self):
        room_id = self.make_room(settings={"agent_streak_limit": 3,
                                           "rate_per_min": 6, "hop_limit": 8})
        for index in range(3):  # notes count too, across threads
            sender = OWNER if index % 2 == 0 else PEER
            self.store.send(room_id, sender, f"agent {index}",
                            mentions=["%5" if sender is OWNER else "%4"])
        room = self.store.get_room(room_id, rooms.HUMAN)["room"]
        self.assertTrue(room["agent_paused"])
        batches = self.store.pending_batches()
        kinds = {m["kind"] for b in batches for m in b["messages"]}
        self.assertNotIn("agent", kinds)
        self.assertIn("system", kinds)  # pause notice still goes out
        # Agents cannot resume themselves; the human can.
        with self.assertRaises(rooms.RoomError):
            self.store.set_paused(room_id, OWNER, False)
        resumed = self.store.set_paused(room_id, rooms.HUMAN, False)
        self.assertFalse(resumed["room"]["agent_paused"])
        kinds = {m["kind"] for b in self.store.pending_batches()
                 for m in b["messages"]}
        self.assertIn("agent", kinds)

    def test_envelope_roster_and_digest(self):
        room_id = self.make_room()
        self.store.send(room_id, OWNER, "first", mentions=["%5"])
        self.store.send(room_id, OWNER, "second", mentions=["%5"])
        batches = {b["member"]["member_ref"]: b
                   for b in self.store.pending_batches()}
        batch = batches["%5"]
        text = rooms.envelope(batch["room"], batch["member"],
                              batch["members"], batch["messages"])
        self.assertIn("roster=v", text)
        self.assertIn("room_members(", text)
        self.assertIn("sender_ref=%4", text)
        self.assertIn("room_read(", text)
        self.assertIn("start=true", text)
        self.assertNotIn("first", text)
        self.assertNotIn("second", text)
        self.assertTrue(all("body" not in m for m in batch["messages"]))
        self.assertIn("mentions=[sender_ref]", text)
        self.assertNotRegex(text, r"twroom_[0-9a-f]{64}")  # no secret in envelope

    def test_wake_context_is_member_scoped_and_never_replays_old_tasks(self):
        rid = self.make_room([PEER, THIRD])
        def post(text, targets=(), actor=rooms.HUMAN):
            return self.store.send(rid, actor, text, mentions=targets)["message"]["seq"]
        def accept(*seqs, actor=PEER):
            with self.store._lock, self.store._db:
                self.store._db.executemany(
                    "UPDATE room_deliveries SET state='submitted' WHERE room_id=? AND seq=? AND member_ref=?",
                    [(rid, seq, actor["member_ref"]) for seq in seqs])
            return self.store.read(rid, actor, seqs=list(seqs), start=True)
        post("first note")
        first = post("first task", ["%5"])
        self.assertNotIn("context", self.store.read(rid, PEER, seqs=[first]))
        initial = accept(first)
        self.assertEqual([r["body"] for r in initial["context"]["items"]], ["first note"])
        post("my own response", actor=PEER)
        old = post("never execute", ["%5"])
        self.store.resolve_delivery(rid, rooms.HUMAN, old, "%5", "skip")
        post("colleague", actor=THIRD)
        one = post("one", ["%5", "%6"])
        post("between tasks")
        two = post("two", ["%5"])
        post("future")
        data = accept(one, two)
        self.assertEqual([r["seq"] for r in data["messages"]], [one, two])
        self.assertEqual(data["context"]["after_seq"], first)
        self.assertEqual([r["body"] for r in data["context"]["items"]], ["colleague", "between tasks"])
        self.assertEqual(accept(one, two)["context"], data["context"])
        self.assertIn("first note", [r["body"] for r in accept(one, actor=THIRD)["context"]["items"]])
        next_seq = post("next", ["%5"])
        self.assertEqual([r["body"] for r in accept(next_seq)["context"]["items"]], ["future"])

    def test_context_window_and_queue_head(self):
        rid = self.make_room()
        for i in range(50):
            self.store.send(rid, rooms.HUMAN, str(i))
        def wake(text):
            return self.store.send(rid, rooms.HUMAN, text, mentions=["%5"])["message"]["seq"]
        def mark(seq, state):
            with self.store._db:
                self.store._db.execute("UPDATE room_deliveries SET state=? WHERE room_id=? AND seq=?",
                                       (state, rid, seq))
        first = wake("task")
        mark(first, "submitted")
        data = self.store.read(rid, PEER, seqs=[first], start=True)["context"]
        self.assertEqual([i["body"] for i in data["items"]], [str(i) for i in range(38,50)])
        self.assertTrue(data["truncated"])
        self.store.send(rid, rooms.HUMAN, "文"*20000)
        head = wake("unconfirmed")
        mark(head, "uncertain")
        tail = wake("later")
        def delivery():
            return self.store.read(rid, rooms.HUMAN, seqs=[tail])["messages"][0]["deliveries"][0]
        self.assertEqual(delivery()["blocked_by_seq"], head)
        self.store.resolve_delivery(rid, rooms.HUMAN, head, "%5", "skip")
        self.assertNotIn("blocked_by_seq", delivery())
        mark(tail, "submitted")
        data = self.store.read(rid, PEER, seqs=[tail], start=True)["context"]
        self.assertEqual(len(data["items"]), 1)
        self.assertEqual(data["items"][0]["body"], "文"*rooms.CONTEXT_CHARS)
        self.assertTrue(data["items"][0]["truncated"])

    def test_documented_pointer_and_tool_arguments(self):
        from pathlib import Path
        import re
        doc = (Path(__file__).resolve().parents[1] / "docs/chat-rooms.md").read_text(encoding="utf-8")
        rid = "room_ab12cd34ef56"
        wake = rooms.envelope(
            {"id": rid, "roster_version": 3},
            {"member_ref": "%5", "state": "joined"}, [],
            [{"seq": 7, "sender_ref": "%4", "mentions": ["%5"]}])
        self.assertIn(wake, doc)
        examples = re.findall(r"`{3}json\n([^\n]+)\n`{3}", doc.split(wake)[1])
        self.assertGreaterEqual(len(examples), 3)
        schemas = {tool["name"]: tool["inputSchema"] for tool in mcp_relay.grant_tool_schemas()}
        for tool, example in zip(["room_read", "room_read", "room_send"], examples):
            args = json.loads(example)
            self.assertEqual(args["room"], rid)
            self.assertTrue(set(schemas[tool]["required"]) <= args.keys())
            self.assertTrue(args.keys() <= schemas[tool]["properties"].keys())
        self.assertIn("idempotency_key", schemas["create_session"]["required"])

    def test_pointer_audience_and_conflicting_idempotency(self):
        rid = self.make_room(members=[PEER, THIRD])
        secret = "private" + "x" * 19993
        self.store.send(rid, OWNER, secret, mentions=["%5"], client_msg_id="m")
        for change in ({"text": "changed"}, {"mentions": ["%6"]}, {"reply_to": 1}):
            args = dict(text=secret, mentions=["%5"], client_msg_id="m")
            args.update(change)
            with self.assertRaises(rooms.RoomError) as err:
                self.store.send(rid, OWNER, **args)
            self.assertEqual(err.exception.status, 409)
        with self.assertRaises(rooms.RoomError):
            self.store.send(rid, OWNER, "hello", client_msg_id="x" * 129)
        self.assertNotIn("duplicate", self.store.send(rid, OWNER, secret, mentions=["%6"]))
        batch = next(b for b in self.store.pending_batches() if b["member"]["member_ref"] == "%5")
        text = rooms.envelope(batch["room"], batch["member"], batch["members"], batch["messages"])
        self.assertNotIn("private", text)
        self.assertLess(len(text), 1024)
        self.store.set_paused(rid, rooms.HUMAN, True)
        with self.assertRaises(rooms.DeliveryDefer):
            self.store.check_wake(rid, "%5", batch["messages"])
        self.store.remove_member(rid, OWNER, "%5")
        with self.assertRaises(rooms.DeliveryFailed):
            self.store.check_wake(rid, "%5", batch["messages"])

    def test_departed_members_are_history_only_and_can_rejoin(self):
        rid = self.make_room([PEER, THIRD])
        self.store.send(rid, PEER, "preserve history")
        self.store.leave_room(rid, PEER)
        self.store.remove_member(rid, OWNER, "%6")
        for detail in (self.store.get_room(rid, OWNER),self.store.members(rid, OWNER)):
            self.assertEqual([m["member_ref"] for m in detail["members"]], ["%4"])
            self.assertEqual(detail["room"]["member_count"], 1)
        self.assertIsNone(self.store.find_member(rid, "%6"))
        self.assertIn("preserve history", [m["body"] for m in self.store.read(rid, OWNER)["messages"]])
        self.store.add_member(rid, OWNER, PEER)
        self.store.join_room(rid, PEER)
        self.store.add_member(rid, OWNER, THIRD)
        self.assertEqual({m["member_ref"]:m["state"] for m in self.store.members(rid, OWNER)["members"]},
                         {"%4":"joined","%5":"joined","%6":"invited"})

    def test_archived_bot_detaches_only_on_exact_host(self):
        ident = "a"*24
        local = pane("%5","#2","claude",machine="localhost",bot_chat=ident+"/a")
        remote = pane("%6","#3","kimi",machine="remote",bot_chat=ident+"/b")
        rid = self.make_room([local,remote])
        self.store.detach_archived_bot("localhost",ident)
        self.assertEqual({m["member_ref"] for m in self.store.members(rid, OWNER)["members"]},{"%4","%6"})

    def test_dispatcher_busy_bounded_and_uncertain_resolve(self):
        room_id = self.make_room(roles={"%5": "coordinator"})
        self.store.send(room_id, OWNER, "hello peer", mentions=["%5"])

        async def busy(room, member, messages, text):
            if member["member_ref"] == "%5":
                raise rooms.DeliveryDefer(5.0, "busy")

        dispatcher = rooms.RoomDispatcher(self.store, busy, {})
        asyncio.run(dispatcher.run_once())
        pending = [d for d in self.store.deliveries(room_id)
                   if d["member_ref"] == "%5" and d["state"] == "pending"]
        self.assertTrue(pending)
        # Bounded: exhausting attempts turns defer into failed.
        batch = {"delivery_ids": [d["id"] if "id" in d else None
                                  for d in pending]}
        with self.store._lock, self.store._db:
            ids = [row[0] for row in self.store._db.execute(
                "SELECT id FROM room_deliveries WHERE room_id=? AND member_ref='%5'"
                " AND state='pending'", (room_id,))]
            self.store._db.execute(
                "UPDATE room_deliveries SET attempts=? WHERE id IN (%s)"
                % ",".join("?" * len(ids)),
                [rooms.MAX_DELIVERY_ATTEMPTS, *ids])
        self.store.settle({"delivery_ids": ids, "room": {"id": room_id},
                           "member": {"member_ref": "%5"}, "messages": []},
                          "pending", error="busy", delay=5.0)
        states = {d["state"] for d in self.store.deliveries(room_id)
                  if d["member_ref"] == "%5"}
        self.assertIn("failed", states)

        # Uncertain stops the FIFO queue; coordinator resolves manually.
        self.store.send(room_id, OWNER, "maybe landed", mentions=["%5"])
        seq = self.store.get_room(room_id, rooms.HUMAN)["room"]["last_seq"]
        with self.store._lock, self.store._db:
            self.store._db.execute(
                "UPDATE room_deliveries SET state='uncertain'"
                " WHERE room_id=? AND seq=?", (room_id, seq))
        self.store.send(room_id, OWNER, "queued behind", mentions=["%5"])
        batches = [b for b in self.store.pending_batches()
                   if b["member"]["member_ref"] == "%5"]
        self.assertEqual(batches, [])  # never jumps the uncertain head
        with self.assertRaises(rooms.RoomError):
            self.store.resolve_delivery(room_id, THIRD, seq, "%5", "retry")
        resolved = self.store.resolve_delivery(room_id, PEER, seq, "%5", "retry")
        self.assertEqual(resolved["delivery"]["state"], "pending")
        batches = [b for b in self.store.pending_batches()
                   if b["member"]["member_ref"] == "%5"]
        self.assertTrue(batches)
        resolved = self.store.resolve_delivery(
            room_id, rooms.HUMAN, seq, "%5", "skip")
        self.assertEqual(resolved["delivery"]["state"], "skipped")

    def test_restart_during_checks_requeues_but_never_replays_after_send_boundary(self):
        with tempfile.TemporaryDirectory() as directory:
            path = os.path.join(directory, "rooms.db")
            store = rooms.RoomStore(path)
            rid = store.create_room(OWNER, "r", members=[PEER])["room"]["id"]
            store.join_room(rid, PEER)
            store.send(rid, OWNER, "work", mentions=["%5"])
            batch = next(b for b in store.pending_batches() if b["member"]["member_ref"] == "%5")
            ids = batch["delivery_ids"]
            self.assertTrue(store.claim(ids, claim_id="old"))
            def states(db):
                return {d["state"] for d in db.deliveries(rid) if d["member_ref"] == "%5"}
            self.assertEqual(states(store), {"dispatching"})
            fresh = rooms.RoomStore(path)
            self.assertEqual(states(fresh), {"pending"})
            self.assertTrue(fresh.claim(ids, claim_id="new"))
            with self.assertRaises(rooms.DeliveryFailed):
                store.check_wake(rid, "%5", batch["messages"], claim_id="old")
            store.settle(dict(batch, claim_id="old"), "failed")
            fresh.check_wake(rid, "%5", batch["messages"], claim_id="new")
            restarted = rooms.RoomStore(path)
            self.assertEqual(states(restarted), {"uncertain"})
            fresh.settle(dict(batch, claim_id="new"), "submitted")
            self.assertEqual(states(restarted), {"uncertain"})

    def test_crash_recovery_dispatching_becomes_uncertain(self):
        with tempfile.TemporaryDirectory() as directory:
            path = os.path.join(directory, "rooms.db")
            store = rooms.RoomStore(path)
            made = store.create_room(OWNER, "r", members=[PEER])
            room_id = made["room"]["id"]
            store.join_room(room_id, PEER)
            store.send(room_id, OWNER, "in flight", mentions=["%5"])
            batches = store.pending_batches()
            ids = [i for b in batches if b["member"]["member_ref"] == "%5"
                   for i in b["delivery_ids"]]
            self.assertTrue(store.claim(ids))
            reopened = rooms.RoomStore(path)  # simulated restart
            states = {d["state"] for d in reopened.deliveries(room_id)
                      if d["member_ref"] == "%5"}
            self.assertIn("uncertain", states)
            self.assertNotIn("dispatching", states)

    def test_grants_issue_list_revoke_and_ops(self):
        room_id = self.make_room(members=(PEER, THIRD),
                                 roles={"%5": "coordinator", "%6": "observer"})
        issued = self.store.issue_grant(room_id, "%5")["grant"]
        self.assertRegex(issued["token"], r"^twroom_[0-9a-f]{64}$")
        self.assertTrue({"read", "send", "invite", "remove", "resolve"}
                        <= set(issued["ops"]))
        self.assertNotIn("create_harness", issued["ops"])  # explicit only
        listed = self.store.list_grants(room_id)["grants"]
        self.assertNotIn(issued["token"], json.dumps(listed))
        self.assertNotIn("token", listed[0])
        self.assertNotIn("pane_pid", json.dumps(listed))
        grant = self.store.lookup_grant(issued["token"])
        self.assertEqual(grant["member_ref"], "%5")
        self.assertEqual(grant["binding"]["pane_pid"], "500")
        observer = self.store.issue_grant(room_id, "%6")["grant"]
        self.assertNotIn("send", observer["ops"])
        with self.assertRaises(rooms.RoomError):
            self.store.issue_grant(room_id, "%6", ops=["create_harness"])
        with self.assertRaises(rooms.RoomError):
            self.store.issue_grant(room_id, "%5", ops=["bogus"])
        self.store.revoke_grant(room_id, issued["grant_id"])
        with self.assertRaises(rooms.RoomError) as caught:
            self.store.lookup_grant(issued["token"])
        self.assertEqual(caught.exception.status, 401)
        # Leaving revokes grants too.
        self.store.leave_room(room_id, THIRD)
        with self.assertRaises(rooms.RoomError):
            self.store.lookup_grant(observer["token"])

    def test_harness_limits(self):
        settings = rooms.checked_settings({"harness_limits": {
            "hosts": ["localhost"], "workspaces": ["/work"],
            "agents": ["codex"], "max_creations": 2}})
        rooms.check_harness_limits(settings, hosts=["localhost"],
                                   workspace="/work/repo", agent="codex",
                                   creations=1)
        for kwargs in ({"hosts": ["other"], "workspace": "", "agent": "codex",
                        "creations": 0},
                       {"hosts": ["localhost"], "workspace": "/etc",
                        "agent": "codex", "creations": 0},
                       {"hosts": ["localhost"], "workspace": "",
                        "agent": "claude", "creations": 0},
                       {"hosts": ["localhost"], "workspace": "",
                        "agent": "codex", "creations": 2}):
            with self.assertRaises(rooms.RoomError):
                rooms.check_harness_limits(settings, **kwargs)

    def test_archive_skips_pending_and_revokes_grants(self):
        room_id = self.make_room()
        token = self.store.issue_grant(room_id, "%5")["grant"]["token"]
        self.store.send(room_id, OWNER, "hello", mentions=["%5"])
        self.assertEqual(self.store.archive_room(room_id), {"ok": True})
        states = {d["state"] for d in self.store.deliveries(room_id)}
        self.assertEqual(states, {"skipped"})
        with self.assertRaises(rooms.RoomError):
            self.store.lookup_grant(token)
        with self.assertRaises(rooms.RoomError):
            self.store.get_room(room_id, rooms.HUMAN)


class RoomAppTests(unittest.TestCase):
    def setUp(self):
        self.tmux = FakeTmux()
        self.tmux.transcript = lambda pid, *a, **kw: {
            "session_id": "native-" + pid, "messages": [], "waiting": False}
        self.tmux.panes[0].update(pane_pid="111")
        self.tmux.panes.append({
            "id": "%5", "target": "claude:0.0", "session": "claude",
            "window": "0", "window_name": "editor", "index": "0",
            "command": "claude", "title": "Claude", "path": "/work/repo",
            "active": True, "pane_pid": "222"})
        self.tmux.panes.append({
            "id": "%6", "target": "kimi:0.0", "session": "kimi",
            "window": "0", "window_name": "editor", "index": "0",
            "command": "kimi", "title": "Kimi", "path": "/work/repo",
            "active": True, "pane_pid": "333"})
        self.remote_store = FakeRemoteStore()
        self.app = create_app(
            self.tmux, password="unit-test-admin-password",
            session_secret="unit-test-session-secret",
            share_db=":memory:", queue_db=":memory:",
            needs_you_inbox_db=":memory:", calls_db=":memory:",
            rooms_db=":memory:", home_db=":memory:",
            remote_store=self.remote_store,
            remote_runner_factory=FakeSSHRunner)
        self.client = TestClient(self.app)
        self.client.__enter__()
        self.addCleanup(self.client.__exit__, None, None, None)
        response = self.client.post(
            "/login", data={"password": "unit-test-admin-password"},
            follow_redirects=False)
        self.assertEqual(response.status_code, 303)

    def wait_sent(self, pane_id, needle, timeout=12.0):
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

    def grant_mcp(self, token, name, arguments):
        return self.mcp(name, arguments,
                        {"Authorization": "Bearer " + token})

    def make_room(self, members=("%4", "%5"), **extra):
        made = self.client.post("/api/rooms", json={
            "name": extra.pop("name", "brainstorm"), "members": list(members),
            **extra})
        self.assertEqual(made.status_code, 200, made.text)
        return made.json()["room"]["id"]

    def issue(self, room_id, member_ref, ops=None):
        payload = {"member_ref": member_ref}
        if ops is not None:
            payload["ops"] = ops
        response = self.client.post(f"/api/rooms/{room_id}/grants", json=payload)
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()["grant"]

    def test_rest_shape_note_and_mention_wake(self):
        anonymous = TestClient(self.app)
        self.assertEqual(anonymous.get("/api/rooms").status_code, 401)
        room_id = self.make_room(members=["%5"], topic="design",
                                 project_name="tmuxweb")
        detail = self.client.get(f"/api/rooms/{room_id}").json()
        room = detail["room"]
        for field in ("id", "name", "topic", "owner_ref", "project_name",
                      "roster_version", "created_at", "member_count",
                      "last_seq", "last_message_at", "agent_paused", "settings"):
            self.assertIn(field, room)
        self.assertIn("harness_limits", room["settings"])
        members = {m["member_ref"]: m for m in detail["members"]}
        self.assertEqual(members["%5"]["state"], "joined")
        self.assertNotIn("binding", members["%5"])
        # Silent note: stored, no delivery, nobody woken.
        note = self.client.post(f"/api/rooms/{room_id}/messages",
                                json={"text": "quiet note"}).json()["message"]
        self.assertFalse(note["wake"])
        self.assertEqual(note["deliveries"], [])
        sent = self.client.post(f"/api/rooms/{room_id}/messages", json={
            "text": "please review", "mentions": ["%5"],
            "client_msg_id": "web-1"})
        message = sent.json()["message"]
        self.assertTrue(message["wake"])
        envelope = self.wait_sent("%5", f"seq={message['seq']} ")
        self.assertIn("[TMUXWEB_ROOM room=" + room_id, envelope)
        self.assertIn("sender_ref=human:owner", envelope)
        self.assertFalse(any("quiet note" in text
                             for _pane, text, _s in self.tmux.sent))
        read = self.client.get(f"/api/rooms/{room_id}/messages").json()
        last = read["messages"][-1]
        self.assertEqual(last["deliveries"][0]["member_ref"], "%5")
        self.assertIn(last["deliveries"][0]["state"],
                      ("pending", "dispatching", "submitted"))
        removed = self.client.post(f"/api/rooms/{room_id}/members/remove",
                                   json={"target": "%5"})
        self.assertEqual(removed.json(), {"ok": True})
        self.assertEqual(self.client.delete(f"/api/rooms/{room_id}").json(),
                         {"ok": True})

    def test_shared_token_and_caller_cannot_use_rooms(self):
        room_id = self.make_room()
        # Logged-in (shared/owner cookie) MCP: room tools denied, unlisted.
        is_error, denied = self.mcp("room_send", {
            "caller": "%4", "room": room_id, "text": "impersonate"})
        self.assertTrue(is_error)
        self.assertIn("twroom_", denied["error"])
        listing = self.client.post("/mcp", json={
            "jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}})
        served = {t["name"] for t in listing.json()["result"]["tools"]}
        self.assertFalse(EIGHT & served)
        self.assertNotIn("room_create_harness", served)
        relay = self.client.post("/api/relay/rooms", json={
            "tool": "room_send", "caller": "%4",
            "arguments": {"room": room_id, "text": "impersonate"}})
        self.assertEqual(relay.status_code, 403, relay.text)

    def test_grant_mcp_flow_impersonation_and_revocation(self):
        room_id = self.make_room(members=["%4"])
        self.client.post(f"/api/rooms/{room_id}/members/role",
                         json={"target": "%4", "role": "coordinator"})
        coord = self.issue(room_id, "%4")
        self.assertIn("invite", coord["ops"])
        # tools/list under a grant is the eight room tools plus the
        # existing create_session (joined owner/coordinator with
        # create_harness only, enforced at call time).
        listing = self.client.post(
            "/mcp", headers={"Authorization": "Bearer " + coord["token"]},
            json={"jsonrpc": "2.0", "id": 2, "method": "tools/list",
                  "params": {}})
        self.assertEqual({t["name"] for t in listing.json()["result"]["tools"]},
                         EIGHT | {"create_session"})
        is_error, listing = self.grant_mcp(coord["token"], "list_rooms", {})
        self.assertFalse(is_error, listing)
        self.assertEqual([r["id"] for r in listing["rooms"]], [room_id])
        # Coordinator invites %5; invite envelope reaches the pane.
        is_error, invited = self.grant_mcp(coord["token"], "room_invite", {
            "room": room_id, "target": "%5"})
        self.assertFalse(is_error, invited)
        self.assertEqual(invited["member"]["state"], "invited")
        self.wait_sent("%5", "join_room")
        peer = self.issue(room_id, "%5")
        is_error, joined = self.grant_mcp(peer["token"], "join_room",
                                          {"room": room_id})
        self.assertFalse(is_error, joined)
        is_error, sent = self.grant_mcp(peer["token"], "room_send", {
            "room": room_id, "text": "claude reporting", "mentions": ["%4"],
            "client_msg_id": "p1"})
        self.assertFalse(is_error, sent)
        self.wait_sent("%4", f"seq={sent['message']['seq']} ")
        # Duplicate client_msg_id returns the same seq.
        is_error, dup = self.grant_mcp(peer["token"], "room_send", {
            "room": room_id, "text": "claude reporting", "mentions": ["%4"],
            "client_msg_id": "p1"})
        self.assertTrue(dup["duplicate"])
        self.assertEqual(dup["message"]["seq"], sent["message"]["seq"])
        # Impersonation: caller naming another member is refused.
        is_error, denied = self.grant_mcp(peer["token"], "room_send", {
            "caller": "%4", "room": room_id, "text": "as owner",
            "mentions": ["%4"]})
        self.assertTrue(is_error)
        self.assertIn("caller does not match", denied["error"])
        # Grant bound to another room is refused there.
        other_room = self.make_room(name="other")
        is_error, denied = self.grant_mcp(peer["token"], "room_read",
                                          {"room": other_room})
        self.assertTrue(is_error)
        self.assertIn("bound to another room", denied["error"])
        # Grant bound to a pane that has been replaced (pid changed).
        self.tmux.panes[1]["pane_pid"] = "999"
        try:
            is_error, denied = self.grant_mcp(peer["token"], "room_read",
                                              {"room": room_id})
            self.assertTrue(is_error)
            self.assertIn("binding", denied["error"])
        finally:
            self.tmux.panes[1]["pane_pid"] = "222"
        # Listing grants never echoes tokens; revocation bites at once.
        listed = self.client.get(f"/api/rooms/{room_id}/grants").json()
        self.assertNotIn(peer["token"], json.dumps(listed))
        revoked = self.client.delete(
            f"/api/rooms/{room_id}/grants/{peer['grant_id']}")
        self.assertEqual(revoked.status_code, 200, revoked.text)
        self.assertFalse(revoked.json()["grant"]["active"])
        response = self.client.post(
            "/mcp", headers={"Authorization": "Bearer " + peer["token"]},
            json={"jsonrpc": "2.0", "id": 3, "method": "tools/call",
                  "params": {"name": "room_read",
                             "arguments": {"room": room_id}}})
        self.assertEqual(response.status_code, 401, response.text)

    def test_ext_bot_and_native_members_deferred(self):
        room_id = self.make_room()
        for target in ("ext:demo", "muse:s1", "dsh:s1"):
            added = self.client.post(f"/api/rooms/{room_id}/members",
                                     json={"target": target})
            self.assertEqual(added.status_code, 403, added.text)
            self.assertIn("deferred", added.json()["detail"])
        registered = self.client.post("/api/ext-bots", json={"name": "demo"})
        self.assertEqual(registered.status_code, 201, registered.text)
        auth = {"Authorization": "Bearer " + registered.json()["token"]}
        listing = self.client.post("/mcp", headers=auth, json={
            "jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}})
        served = {t["name"] for t in listing.json()["result"]["tools"]}
        self.assertFalse(EIGHT & served)
        is_error, denied = self.mcp("room_send", {
            "room": room_id, "text": "bot here"}, headers=auth)
        self.assertTrue(is_error)
        self.assertIn("deferred", denied["error"])
        relay = self.client.post("/bot/demo/api/relay/room_send",
                                 headers=auth,
                                 json={"room": room_id, "text": "bot here"})
        self.assertEqual(relay.status_code, 403, relay.text)
        self.assertIn("deferred", relay.json()["detail"])

    def test_create_session_extension_and_idempotency(self):
        installed = [{"name": "codex", "label": "Codex", "path": "/bin/codex"}]
        with tempfile.TemporaryDirectory() as directory, \
                mock.patch.object(tmux_web.agent_catalog, "probe_local",
                                  return_value=installed):
            args = {"name": "idem-dev", "path": directory, "agent": "codex",
                    "interface_mode": "native", "idempotency_key": "key-1"}
            is_error, first = self.mcp("create_session", args)
            self.assertFalse(is_error, first)
            is_error, second = self.mcp("create_session", args)
            self.assertFalse(is_error, second)
            self.assertEqual(first["pane"], second["pane"])
            self.assertTrue(second["duplicate"])
            self.assertEqual(len(self.tmux.created), 1)
            is_error, conflict = self.mcp(
                "create_session", {**args, "name": "other-dev"})
            self.assertTrue(is_error)
            self.assertIn("409", conflict["error"])
            is_error, denied = self.mcp("create_session", {
                "name": "evil", "agent": "codex", "full_access": True})
            self.assertTrue(is_error)

    def test_coordinator_create_harness_via_grant_then_invite(self):
        with tempfile.TemporaryDirectory() as directory:
            room_id = self.make_room(members=["%4"], settings={
                "harness_limits": {"hosts": ["localhost"],
                                   "workspaces": [directory],
                                   "agents": ["codex"],
                                   "max_creations": 1}})
            self.client.post(f"/api/rooms/{room_id}/members/role",
                             json={"target": "%4", "role": "coordinator"})
            grant = self.issue(room_id, "%4", ops=[
                "read", "send", "join", "leave", "invite", "create_harness"])
            headers = {"X-Tmuxweb-Room-Grant": grant["token"]}
            installed = [{"name": "codex", "label": "Codex",
                          "path": "/bin/codex"}]
            with mock.patch.object(tmux_web.agent_catalog, "probe_local",
                                   return_value=installed):
                # Arbitrary args are refused on the grant path.
                bad = self.client.post("/api/sessions", headers=headers, json={
                    "name": "coord-bad", "path": directory, "agent": "codex",
                    "agent_args": "--yolo"})
                self.assertEqual(bad.status_code, 403, bad.text)
                made = self.client.post("/api/sessions", headers=headers, json={
                    "name": "coord-codex", "path": directory, "agent": "codex",
                    "idempotency_key": "coord-1"})
                self.assertEqual(made.status_code, 201, made.text)
                pane_id = made.json()["panes"][0]["id"]
                again = self.client.post("/api/sessions", headers=headers, json={
                    "name": "coord-codex", "path": directory, "agent": "codex",
                    "idempotency_key": "coord-1"})
                self.assertTrue(again.json()["duplicate"])
                self.assertEqual(again.json()["panes"][0]["id"], pane_id)
                self.assertEqual(len(self.tmux.created), 1)
                # Count limit: a second, distinct creation is refused.
                over = self.client.post("/api/sessions", headers=headers, json={
                    "name": "coord-two", "path": directory, "agent": "codex",
                    "idempotency_key": "coord-2"})
                self.assertEqual(over.status_code, 429, over.text)
            # Invite is a separate step, through the grant.
            is_error, invited = self.grant_mcp(grant["token"], "room_invite", {
                "room": room_id, "target": pane_id})
            self.assertFalse(is_error, invited)
            self.assertEqual(invited["member"]["state"], "invited")

    def test_created_harness_reports_join_failure_without_recreating(self):
        with tempfile.TemporaryDirectory() as directory:
            room_id = self.make_room(members=[], settings={
                "harness_limits": {"workspaces": [directory], "agents": ["codex"],
                                   "max_creations": 1}})
            url = f"/api/rooms/{room_id}/create-harness"
            data = {"agent": "codex", "path": directory, "idempotency_key": "join-retry"}
            installed = [{"name": "codex", "label": "Codex", "path": "/bin/codex"}]
            with mock.patch.object(tmux_web.agent_catalog, "probe_local", return_value=installed):
                with mock.patch.object(self.app.state.rooms, "add_member",
                                       side_effect=rooms.RoomError(409, "room full")):
                    failed = self.client.post(url, json=data)
                self.assertEqual(failed.status_code, 409, failed.text)
                self.assertIn("created but could not join", failed.json()["detail"])
                self.assertIn("room full", failed.json()["detail"])
                retried = self.client.post(url, json=data)
                self.assertEqual(retried.status_code, 200, retried.text)
                self.assertTrue(retried.json()["duplicate"])
                self.assertEqual(len(self.tmux.created), 1)

    def test_rest_create_harness_human_limits(self):
        with tempfile.TemporaryDirectory() as directory:
            room_id = self.make_room(members=[], settings={
                "harness_limits": {"workspaces": [directory],
                                   "agents": ["codex"], "max_creations": 4}})
            installed = [{"name": "codex", "label": "Codex",
                          "path": "/bin/codex"}]
            with mock.patch.object(tmux_web.agent_catalog, "probe_local",
                                   return_value=installed):
                outside = self.client.post(
                    f"/api/rooms/{room_id}/create-harness",
                    json={"agent": "codex", "name": "outside", "path": "/etc"})
                self.assertEqual(outside.status_code, 403, outside.text)
                extra = self.client.post(
                    f"/api/rooms/{room_id}/create-harness",
                    json={"agent": "codex", "name": "x", "path": directory,
                          "agent_args": "--yolo"})
                self.assertEqual(extra.status_code, 422, extra.text)
                made = self.client.post(
                    f"/api/rooms/{room_id}/create-harness",
                    json={"agent": "codex", "name": "room-codex",
                          "path": directory, "idempotency_key": "human-1"})
                self.assertEqual(made.status_code, 200, made.text)
                self.assertEqual(made.json()["member"]["state"], "joined")
                again = self.client.post(
                    f"/api/rooms/{room_id}/create-harness",
                    json={"agent": "codex", "name": "room-codex",
                          "path": directory, "idempotency_key": "human-1"})
                self.assertTrue(again.json()["duplicate"])
                self.assertEqual(len(self.tmux.created), 1)

    def test_pause_resume_and_delivery_resolve_rest(self):
        room_id = self.make_room()
        peer = self.issue(room_id, "%5")
        paused = self.client.post(f"/api/rooms/{room_id}/pause",
                                  json={"paused": True})
        self.assertTrue(paused.json()["room"]["agent_paused"])
        agent_pause = self.client.post(
            f"/api/rooms/{room_id}/pause",
            headers={"X-Tmuxweb-Room-Grant": peer["token"]},
            json={"paused": False})
        self.assertEqual(agent_pause.status_code, 403, agent_pause.text)
        sent = self.client.post(f"/api/rooms/{room_id}/messages", json={
            "text": "human while paused", "mentions": ["%5"]})
        self.assertEqual(sent.status_code, 200, sent.text)
        # Human speaking resumes; the envelope lands.
        self.wait_sent("%5", f"seq={sent.json()['message']['seq']} ")
        self.assertFalse(self.client.get(
            f"/api/rooms/{room_id}").json()["room"]["agent_paused"])
        # Manufacture an uncertain delivery and resolve it manually.
        store = self.app.state.rooms
        message = self.client.post(f"/api/rooms/{room_id}/messages", json={
            "text": "uncertain one", "mentions": ["%5"]}).json()["message"]
        self.wait_sent("%5", f"seq={message['seq']} ")
        with store._lock, store._db:
            store._db.execute(
                "UPDATE room_deliveries SET state='uncertain'"
                " WHERE room_id=? AND seq=?", (room_id, message["seq"]))
        url = (f"/api/rooms/{room_id}/deliveries/{message['seq']}"
               f"/%255/resolve")
        denied = self.client.post(
            url, headers={"X-Tmuxweb-Room-Grant": peer["token"]},
            json={"action": "skip"})
        self.assertEqual(denied.status_code, 403, denied.text)
        resolved = self.client.post(url, json={"action": "skip"})
        self.assertEqual(resolved.status_code, 200, resolved.text)
        self.assertEqual(resolved.json()["delivery"]["state"], "skipped")

    def test_shell_pane_never_pasted_defer_then_fail(self):
        self.tmux.panes[2].update(command="zsh", session="shellbox")
        room_id = self.make_room(members=["%6"])
        self.client.post(f"/api/rooms/{room_id}/messages", json={
            "text": "into the shell?", "mentions": ["%6"]})
        store = self.app.state.rooms
        deadline = time.time() + 12
        delivery = None
        while time.time() < deadline:
            rows = [d for d in store.deliveries(room_id)
                    if d["member_ref"] == "%6" and d["attempts"] >= 1]
            if rows:
                delivery = rows[-1]
                break
            time.sleep(0.05)
        self.assertIsNotNone(delivery)
        self.assertEqual(delivery["state"], "pending")  # not-ready defer
        self.assertIn("not ready", delivery["error"])
        self.assertFalse(any(pane == "%6" for pane, _t, _s in self.tmux.sent))
        # Age the member/message past the grace: explicit failure, no paste.
        with store._lock, store._db:
            store._db.execute(
                "UPDATE room_members SET joined_at=joined_at-1000"
                " WHERE room_id=?", (room_id,))
            store._db.execute(
                "UPDATE room_messages SET created_at=created_at-1000"
                " WHERE room_id=?", (room_id,))
            store._db.execute(
                "UPDATE room_deliveries SET next_at=0 WHERE room_id=?",
                (room_id,))
        deadline = time.time() + 12
        while time.time() < deadline:
            rows = [d for d in store.deliveries(room_id)
                    if d["member_ref"] == "%6"]
            if rows and rows[-1]["state"] == "failed":
                break
            time.sleep(0.05)
        self.assertEqual(rows[-1]["state"], "failed")
        self.assertIn("not pasting into a shell", rows[-1]["error"])
        self.assertFalse(any(pane == "%6" for pane, _t, _s in self.tmux.sent))

    def test_schema_surfaces(self):
        shared = {t["name"] for t in mcp_relay.tool_schemas(shared=True)}
        self.assertFalse(EIGHT & shared)
        granted = {t["name"] for t in mcp_relay.tool_schemas(room_grant=True)}
        self.assertTrue(EIGHT <= granted)
        self.assertNotIn("room_create_harness", granted)
        bot = {t["name"] for t in bot_relay.schemas()}
        self.assertFalse(EIGHT & bot)
        from tmuxweb import host_relay
        scoped = {t["name"] for t in host_relay.schemas("#1")}
        self.assertFalse(EIGHT & scoped)

    def test_stdio_dispatch_grant_header(self):
        calls = []
        original = mcp_relay.request
        mcp_relay.request = lambda path, payload=None, **kw: calls.append(
            (path, payload, kw)) or {"ok": True}
        try:
            with mock.patch.dict(os.environ, {}, clear=False):
                os.environ.pop("TMUXWEB_ROOM_GRANT", None)
                with self.assertRaises(ValueError):
                    mcp_relay.RelayTools().dispatch(
                        "room_send", {"room": "room_x", "text": "hi"})
            with mock.patch.dict(os.environ,
                                 {"TMUXWEB_ROOM_GRANT": "twroom_" + "a" * 64}):
                result = mcp_relay.RelayTools().dispatch(
                    "room_send", {"caller": "#1", "room": "room_x",
                                  "text": "hi"})
                with self.assertRaises(ValueError):
                    mcp_relay.RelayTools().create_session(
                        {"name": "x", "agent": "codex",
                         "agent_args": "--yolo"})
        finally:
            mcp_relay.request = original
        self.assertEqual(result, {"ok": True})
        path, payload, kwargs = calls[0]
        self.assertEqual(path, "/api/relay/rooms")
        self.assertEqual(payload["caller"], "#1")
        self.assertEqual(kwargs["headers"]["X-Tmuxweb-Room-Grant"],
                         "twroom_" + "a" * 64)
        self.assertNotIn("twroom_", json.dumps(payload))

    def test_stdio_create_session_fields(self):
        calls = []
        original = mcp_relay.request
        def fake(path, payload=None, **kw):
            calls.append((path, payload, kw))
            if path == "/api/hosts":
                return {"hosts": []}
            return {"host": "localhost",
                    "session": {"session": "bot-chat", "path": ""},
                    "panes": [{"id": "%12", "handle": "#9", "number": 9}],
                    "duplicate": True}
        mcp_relay.request = fake
        try:
            with mock.patch.dict(os.environ,
                                 {"TMUXWEB_ROOM_GRANT": "twroom_" + "b" * 64}):
                result = mcp_relay.RelayTools().create_session({
                    "name": "bot-chat", "bot_id": "bot123",
                    "interface_mode": "structured",
                    "idempotency_key": "k-1"})
        finally:
            mcp_relay.request = original
        path, payload, kwargs = calls[-1]
        self.assertEqual(path, "/api/sessions")
        self.assertEqual(payload["bot_id"], "bot123")
        self.assertEqual(payload["interface_mode"], "structured")
        self.assertEqual(payload["idempotency_key"], "k-1")
        self.assertNotIn("agent_args", payload)
        self.assertIn("X-Tmuxweb-Room-Grant", kwargs["headers"])
        self.assertTrue(result["duplicate"])
        self.assertEqual(result["pane"], "%12")


if __name__ == "__main__":
    unittest.main()


class Room413StoreTests(unittest.TestCase):
    """#413 blockers at store level: machine identity, paging,
    capabilities, scoped reservation/quota."""

    def setUp(self):
        self.store = rooms.RoomStore(":memory:")

    def test_same_pid_different_machines_are_two_members(self):
        a = pane("host-a~%4", "#1", "codex", machine="host-a",
                 pane_pid="1102")
        b = pane("host-b~%4", "#2", "codex", machine="host-b",
                 pane_pid="1102")
        made = self.store.create_room(OWNER, "machines", "", [a, b])
        refs = {m["member_ref"] for m in made["members"]}
        self.assertEqual(refs, {"%4", "host-a~%4", "host-b~%4"})
        # Same machine, same pid, different ref spelling: one member.
        alias = pane("host-a~%9", "#9", "codex", machine="host-a",
                     pane_pid="1102")
        room_id = made["room"]["id"]
        self.store.join_room(room_id, a)
        added = self.store.add_member(room_id, OWNER, alias)
        self.assertEqual(added["member"]["member_ref"], "host-a~%4")
        # bot_chat identity is machine-scoped too.
        c = pane("host-a~%7", "#7", "claude", machine="host-a",
                 pane_pid="7", bot_chat="chat-1")
        d = pane("host-b~%7", "#8", "claude", machine="host-b",
                 pane_pid="8", bot_chat="chat-1")
        other = self.store.create_room(OWNER, "bots", "", [c, d])
        self.assertEqual({m["member_ref"] for m in other["members"]},
                         {"%4", "host-a~%7", "host-b~%7"})

    def test_latest_before_and_seqs_paging(self):
        made = self.store.create_room(OWNER, "paging", "", [PEER])
        room_id = made["room"]["id"]
        self.store.join_room(room_id, PEER)
        for index in range(620):
            self.store.send(room_id, rooms.HUMAN, f"note {index}",
                            client_msg_id=f"n{index}")
        latest = self.store.read(room_id, rooms.HUMAN, latest=True,
                                 limit=100)
        seqs = [m["seq"] for m in latest["messages"]]
        self.assertEqual(len(seqs), 100)
        self.assertEqual(seqs[-1], latest["last_seq"])
        self.assertEqual(seqs, list(range(seqs[0], seqs[0] + 100)))
        self.assertTrue(latest["has_more"])
        self.assertEqual(latest["next_before"], seqs[0])
        before = self.store.read(room_id, rooms.HUMAN,
                                 before_seq=latest["next_before"], limit=50)
        self.assertEqual([m["seq"] for m in before["messages"]],
                         list(range(seqs[0] - 50, seqs[0])))
        picked = self.store.read(room_id, rooms.HUMAN, seqs=[3, 1, 3, 9999])
        self.assertEqual([m["seq"] for m in picked["messages"]], [1, 3])
        tail = self.store.read(room_id, rooms.HUMAN,
                               after_seq=latest["last_seq"] - 2, limit=100)
        self.assertEqual(len(tail["messages"]), 2)
        self.assertFalse(tail["has_more"])

    def test_capabilities_agent_created_room_human_owner(self):
        made = self.store.create_room(OWNER, "agent room", "", [PEER])
        room = made["room"]
        human_caps = self.store.get_room(room["id"], rooms.HUMAN)["room"]["capabilities"]
        self.assertTrue(human_caps["human_owner"])
        self.assertTrue(human_caps["can_issue_grants"])
        self.assertTrue(human_caps["can_pause"])
        self.assertTrue(human_caps["mention_only_enforced"])
        self.assertIn("create_room", human_caps["grant_ops"])
        self.assertIn("create_harness", human_caps["grant_ops"])
        # The human can issue the creator's grant with explicit ops.
        grant = self.store.issue_grant(
            room["id"], "%4", ops=["read", "send", "join", "create_room",
                                   "create_harness"])["grant"]
        self.assertIn("create_room", grant["ops"])
        listed = self.store.list_grants(room["id"])["grants"]
        self.assertEqual(listed[0]["state"], "active")
        self.store.revoke_grant(room["id"], grant["grant_id"])
        listed = self.store.list_grants(room["id"])["grants"]
        self.assertEqual(listed[0]["state"], "revoked")
        self.assertFalse(listed[0]["active"])

    def test_scoped_reservation_states_and_quota(self):
        made = self.store.create_room(OWNER, "quota", "", [PEER])
        room_id = made["room"]["id"]
        harness = {"room_id": room_id, "grant_id": "g1",
                   "member_ref": "%5", "host": "localhost",
                   "workspace": "/work", "harness": "codex"}
        first = self.store.reserve_session_creation(
            "grant:g1", "k1", "fp1", name="room-codex-abc",
            grant_id="g1", room_id=room_id, harness=harness)
        self.assertEqual(first["state"], "reserved")
        self.assertEqual(self.store.harness_creations(room_id, grant_id="g1"), 1)
        # Same key under another scope is independent.
        second = self.store.reserve_session_creation(
            "grant:g2", "k1", "fp1", name="room-codex-def",
            grant_id="g2", room_id=room_id,
            harness={**harness, "grant_id": "g2"})
        self.assertEqual(second["name"], "room-codex-def")
        self.assertEqual(self.store.harness_creations(
            room_id, grant_id="g2"), 1)
        # Excluding own reservation for replay revalidation.
        self.assertEqual(self.store.harness_creations(
            room_id, grant_id="g1",
            exclude_scope_key="grant:g1\x1fk1"), 0)
        # Definite failure releases quota; retry may reserve again.
        self.store.settle_session_creation("grant:g1", "k1", "failed")
        self.assertEqual(self.store.harness_creations(
            room_id, grant_id="g1"), 0)
        retry = self.store.reserve_session_creation(
            "grant:g1", "k1", "fp1", name="room-codex-abc",
            grant_id="g1", room_id=room_id, harness=harness)
        self.assertEqual(retry["state"], "reserved")
        self.assertEqual(self.store.harness_creations(
            room_id, grant_id="g1"), 1)
        # Uncertain keeps quota; created settles with result.
        self.store.settle_session_creation("grant:g1", "k1", "uncertain")
        self.assertEqual(self.store.harness_creations(
            room_id, grant_id="g1"), 1)
        self.store.settle_session_creation(
            "grant:g1", "k1", "created",
            result={"session": {"session": "room-codex-abc"},
                    "host": "localhost", "panes": [{"id": "%9"}]},
            pane_ref="%9")
        row = self.store.session_creation("grant:g1", "k1")
        self.assertEqual(row["state"], "created")
        self.assertEqual(row["result"]["panes"][0]["id"], "%9")


class Room413AppTests(unittest.TestCase):
    """#413 release blockers against the real FastAPI routes."""

    setUp = RoomAppTests.setUp
    wait_sent = RoomAppTests.wait_sent
    mcp = RoomAppTests.mcp
    grant_mcp = RoomAppTests.grant_mcp
    make_room = RoomAppTests.make_room
    issue = RoomAppTests.issue

    def make_api_token_client(self):
        env = mock.patch.dict(os.environ,
                              {"TMUX_WEB_API_TOKEN": "relay-token-value"})
        env.start()
        self.addCleanup(env.stop)
        app = create_app(
            self.tmux, password="unit-test-admin-password",
            session_secret="unit-test-session-secret",
            share_db=":memory:", queue_db=":memory:",
            needs_you_inbox_db=":memory:", calls_db=":memory:",
            rooms_db=":memory:", home_db=":memory:",
            remote_store=FakeRemoteStore(),
            remote_runner_factory=FakeSSHRunner)
        client = TestClient(app)
        client.__enter__()
        self.addCleanup(client.__exit__, None, None, None)
        return app, client

    def test_generic_token_and_transport_cookie_are_not_owner(self):
        app, client = self.make_api_token_client()
        auth = {"Authorization": "Bearer relay-token-value"}
        # Owner cookie path (password login) works and reports owner.
        login = client.post("/login",
                            data={"password": "unit-test-admin-password"},
                            follow_redirects=False)
        self.assertEqual(login.status_code, 303)
        made = client.post("/api/rooms", json={"name": "owned",
                                               "members": ["%5"]})
        self.assertEqual(made.status_code, 200, made.text)
        room_id = made.json()["room"]["id"]
        session = client.post("/api/session", headers=auth)
        self.assertTrue(session.json()["owner"])
        # Generic relay token: every human room route is 403.
        # No second lifespan on the same app: entering two
        # TestClients races shutdown (event loop closed on
        # robo/py3.11). Plain requests still carry cookies.
        token_client = TestClient(app)
        grant_id = "grant_x"
        routes = [
            ("GET", "/api/rooms", None),
            ("POST", "/api/rooms", {"name": "nope", "members": []}),
            ("GET", f"/api/rooms/{room_id}", None),
            ("PATCH", f"/api/rooms/{room_id}", {"name": "nope"}),
            ("DELETE", f"/api/rooms/{room_id}", None),
            ("POST", f"/api/rooms/{room_id}/members", {"target": "%6"}),
            ("POST", f"/api/rooms/{room_id}/members/role",
             {"target": "%5", "role": "coordinator"}),
            ("POST", f"/api/rooms/{room_id}/messages", {"text": "hi"}),
            ("GET", f"/api/rooms/{room_id}/messages", None),
            ("POST", f"/api/rooms/{room_id}/pause", {"paused": True}),
            ("GET", f"/api/rooms/{room_id}/deliveries", None),
            ("GET", f"/api/rooms/{room_id}/grants", None),
            ("POST", f"/api/rooms/{room_id}/grants",
             {"member_ref": "%5", "ops": ["read"]}),
            ("DELETE", f"/api/rooms/{room_id}/grants/{grant_id}", None),
            ("POST", f"/api/rooms/{room_id}/create-harness",
             {"agent": "codex"}),
        ]
        for method, path, payload in routes:
            response = token_client.request(method, path, headers=auth,
                                            json=payload)
            self.assertEqual(response.status_code, 403,
                             f"{method} {path}: {response.text}")
        # Token exchange mints a transport cookie, never owner: general
        # API works, room owner routes still 403, owner=false.
        exchanged = token_client.post("/api/session", headers=auth)
        self.assertEqual(exchanged.status_code, 200, exchanged.text)
        self.assertFalse(exchanged.json()["owner"])
        self.assertEqual(token_client.get("/api/panes").status_code, 200)
        self.assertEqual(token_client.get("/api/rooms").status_code, 403)
        self.assertEqual(
            token_client.post(f"/api/rooms/{room_id}/pause",
                              json={"paused": True}).status_code, 403)
        # Anonymous is 401, distinct from authenticated-but-not-owner.
        anonymous = TestClient(app)
        self.assertEqual(anonymous.get("/api/rooms").status_code, 401)

    def test_pure_twroom_mcp_create_session_roles(self):
        with tempfile.TemporaryDirectory() as directory:
            room_id = self.make_room(members=["%4", "%5"], settings={
                "harness_limits": {"hosts": ["localhost"],
                                   "workspaces": [directory],
                                   "agents": ["codex"],
                                   "max_creations": 4}})
            self.client.post(f"/api/rooms/{room_id}/members/role",
                             json={"target": "%4", "role": "coordinator"})
            coord = self.issue(room_id, "%4", ops=[
                "read", "send", "join", "leave", "invite",
                "create_harness"])
            # Privileged ops cannot even be issued to a member.
            refused = self.client.post(
                f"/api/rooms/{room_id}/grants",
                json={"member_ref": "%5",
                      "ops": ["read", "create_harness"]})
            self.assertEqual(refused.status_code, 422, refused.text)
            member = self.issue(room_id, "%5", ops=[
                "read", "send", "join", "leave"])
            installed = [{"name": "codex", "label": "Codex",
                          "path": "/bin/codex"}]
            args = {"name": "coord-mcp", "path": directory,
                    "agent": "codex", "idempotency_key": "mcp-1"}
            with mock.patch.object(tmux_web.agent_catalog, "probe_local",
                                   return_value=installed):
                # Member without the op cannot create.
                is_error, denied = self.grant_mcp(
                    member["token"], "create_session", args)
                self.assertTrue(is_error, denied)
                self.assertIn("create_harness", denied["error"])
                bad, why = self.grant_mcp(coord["token"], "create_session",
                                           dict(args, idempotency_key=""))
                self.assertTrue(bad)
                self.assertIn("idempotency_key", why["error"])
                self.assertFalse(self.tmux.created)
                # Joined coordinator with create_harness can, via pure
                # twroom_ MCP (no shared token anywhere).
                is_error, made = self.grant_mcp(
                    coord["token"], "create_session", args)
                self.assertFalse(is_error, made)
                self.assertTrue(made["pane"])
                is_error, again = self.grant_mcp(
                    coord["token"], "create_session", args)
                self.assertFalse(is_error, again)
                self.assertTrue(again["duplicate"])
                self.assertEqual(again["pane"], made["pane"])
                self.assertEqual(len(self.tmux.created), 1)
                # Escalation fields refused; other tools still denied.
                is_error, denied = self.grant_mcp(
                    coord["token"], "create_session",
                    {**args, "name": "evil", "agent_args": "--yolo"})
                self.assertTrue(is_error, denied)
                is_error, denied = self.grant_mcp(
                    coord["token"], "kill_session", {"session": "x"})
                self.assertTrue(is_error, denied)
                # Replay after revocation is denied, not cached.
                self.client.delete(
                    f"/api/rooms/{room_id}/grants/{coord['grant_id']}")
                response = self.client.post(
                    "/mcp",
                    headers={"Authorization": "Bearer " + coord["token"]},
                    json={"jsonrpc": "2.0", "id": 9, "method": "tools/call",
                          "params": {"name": "create_session",
                                     "arguments": args}})
                self.assertEqual(response.status_code, 401, response.text)
            # Invited (not joined) coordinator cannot create.
            other = self.make_room(name="invited-room", members=["%6"],
                                   settings={"harness_limits": {
                                       "hosts": ["localhost"],
                                       "workspaces": [directory],
                                       "agents": ["codex"],
                                       "max_creations": 4}})
            self.client.post(f"/api/rooms/{other}/members/remove",
                             json={"target": "%6"})
            self.client.post(f"/api/rooms/{other}/members",
                             json={"target": "%6", "role": "coordinator"})
            store = self.app.state.rooms
            with store._lock, store._db:
                store._db.execute(
                    "UPDATE room_members SET state='invited'"
                    " WHERE room_id=? AND member_ref='%6'", (other,))
            invited = self.issue(other, "%6", ops=[
                "read", "send", "join", "leave", "invite",
                "create_harness"])
            with mock.patch.object(tmux_web.agent_catalog, "probe_local",
                                   return_value=installed):
                is_error, denied = self.grant_mcp(
                    invited["token"], "create_session",
                    {"name": "invited-mcp", "path": directory,
                     "agent": "codex", "idempotency_key": "mcp-2"})
                self.assertTrue(is_error, denied)
                self.assertIn("joined", denied["error"])

    def test_agent_create_room_project_refused(self):
        room_id = self.make_room(members=["%4"])
        self.client.post(f"/api/rooms/{room_id}/members/role",
                         json={"target": "%4", "role": "coordinator"})
        coord = self.issue(room_id, "%4", ops=[
            "read", "send", "join", "leave", "invite", "create_room"])
        is_error, denied = self.grant_mcp(coord["token"], "create_room", {
            "name": "agent-proj", "members": ["%5"],
            "project_name": "tmuxweb"})
        self.assertTrue(is_error, denied)
        self.assertIn("project", denied["error"])
        projects = self.client.get("/api/pane-projects").json()
        self.assertNotIn("tmuxweb",
                         json.dumps(projects.get("projects", projects)))
        # Without project_name the agent room works, and the human can
        # issue the creator's grant there (capabilities say so).
        is_error, made = self.grant_mcp(coord["token"], "create_room", {
            "name": "agent-room", "members": ["%5"]})
        self.assertFalse(is_error, made)
        agent_room = made["room"]["id"]
        detail = self.client.get(f"/api/rooms/{agent_room}").json()
        caps = detail["room"]["capabilities"]
        self.assertTrue(caps["human_owner"])
        self.assertTrue(caps["can_issue_grants"])
        creator_grant = self.issue(agent_room, "%4", ops=[
            "read", "send", "join", "leave", "invite", "create_room",
            "create_harness"])
        self.assertIn("create_harness", creator_grant["ops"])

    def wait_delivery(self, room_id, member_ref, states, timeout=12.0):
        store = self.app.state.rooms
        deadline = time.time() + timeout
        rows = []
        while time.time() < deadline:
            rows = [d for d in store.deliveries(room_id)
                    if d["member_ref"] == member_ref]
            if rows and rows[-1]["state"] in states \
                    and rows[-1]["attempts"] >= 1:
                return rows[-1]
            time.sleep(0.05)
        self.fail(f"no delivery {states} for {member_ref}: {rows}")

    def legacy_bot_room(self, members=("%4", "%5")):
        # Imported membership from before room-specific chats. Exercise the
        # existing dispatch paths without asking the new API to bind a DM.
        descriptors = [
            pane(p["id"], "#" + p["id"][1:], p["command"], machine="localhost",
                 pane_pid=p["pane_pid"], bot_chat=p.get("bot_chat", ""),
                 host="localhost", path=p["path"])
            for p in self.tmux.panes if p["id"] in members]
        for d in descriptors:
            d["binding"]["session"] = next(
                p["session"] for p in self.tmux.panes if p["id"] == d["member_ref"])
        return self.app.state.rooms.create_room(
            rooms.HUMAN, "legacy", "", descriptors, member_state="joined")["room"]["id"]

    def bot_fixture(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        env = mock.patch.dict(os.environ, {"HOME": tmp.name, "TMUXWEB_BOTS_DIR": tmp.name + "/bots"})
        env.start()
        self.addCleanup(env.stop)
        bot = tmux_web.bot_home.create("Analyst", "kimi")
        private = tmux_web.bot_home.reserve_chat(bot)
        src = self.tmux.panes[2]
        src.update(bot_chat=bot["id"] + "/" + private.name, path=str(private))
        probe = mock.patch.object(tmux_web.agent_catalog, "probe_local",
                                  return_value=[{"name":"kimi","label":"Kimi","path":"/bin/kimi"}])
        probe.start()
        self.addCleanup(probe.stop)

        def start(name, path, command, create_dir, keep_open, *, in_session, bot, chat_title):
            pid = f"%{7 + len(self.tmux.created)}"
            self.tmux.created.append((pid, path))
            self.tmux.panes.append(dict(
                src, id=pid, pane_id=pid, session=in_session or name, target=pid,
                pane_pid=str(700 + len(self.tmux.created)), path=path,
                bot_chat=bot["id"] + "/" + Path(path).name))
            return dict(session=in_session or name, pane_id=pid, path=path)
        self.tmux.create_session = start
        return bot

    def test_room_bot_isolation_and_replay(self):
        bot = self.bot_fixture()
        self.tmux.transcript = mock.Mock(wraps=self.tmux.transcript)
        first = self.make_room(members=["%6", "%6"])
        second = self.make_room(members=[])
        path = "/api/rooms/" + second
        added = self.client.post(path + "/members", json={"target":"%7", "expected_bot_id":bot["id"]})
        self.assertEqual(added.status_code, 200, added.text)
        self.assertEqual(added.json()["member"]["member_ref"], "%8")
        for rid, ref in ((first, "%7"), (second, "%8")):
            route = "/api/rooms/" + rid
            members = self.client.get(route).json()["members"]
            dedicated = [m for m in members if m.get("dedicated_chat")]
            self.assertEqual([m["member_ref"] for m in dedicated], [ref], members)
            self.assertEqual(dedicated[0]["bot_id"], bot["id"])
            repeated = self.client.post(route + "/create-harness", json={
                "bot_id":bot["id"], "idempotency_key":"another-key"})
            self.assertEqual(repeated.status_code, 200, repeated.text)
            self.assertTrue(repeated.json()["duplicate"])
            self.assertEqual(repeated.json()["pane"]["id"], ref)
            self.assertEqual(self.app.state.rooms.harness_creations(
                rid, member_ref=rooms.HUMAN["member_ref"]), 1)
        self.assertEqual(len(self.tmux.created), 2)
        self.assertEqual(len({p["bot_chat"] for p in self.tmux.panes[2:]}), 3)
        self.assertEqual(len({p["session"] for p in self.tmux.panes[2:]}), 1)
        self.assertFalse(any(c.args[0] == "%6" for c in self.tmux.transcript.call_args_list))
        self.tmux.panes[-1]["bot_chat"] = self.tmux.panes[2]["bot_chat"]
        self.assertEqual(self.client.post(path + "/members", json={"target":"%6"}).status_code, 409)
        self.assertEqual(self.client.post(path + "/members", json={
            "target":"%4", "expected_bot_id":bot["id"]}).status_code, 409)
        self.assertFalse(self.tmux.sent)

    def test_bot_chat_lost_creation_response_reconciles_across_clients(self):
        bot = self.bot_fixture()
        rid = self.make_room(members=[], settings={"harness_limits":{"max_creations":1}})
        path = "/api/rooms/" + rid
        launch = self.tmux.create_session

        def lost_response(*args, **kwargs):
            launch(*args, **kwargs)
            raise RuntimeError("response lost")

        self.tmux.create_session = lost_response
        failed = self.client.post(path + "/members", json={"target":"%6"})
        self.assertEqual(failed.status_code, 503, failed.text)
        self.tmux.create_session = launch
        retry = self.client.post(path + "/create-harness", json={
            "bot_id":bot["id"], "idempotency_key":"different-client"})
        self.assertEqual(retry.status_code, 200, retry.text)
        self.assertTrue(retry.json()["duplicate"])
        self.assertIn("Analyst", retry.json()["member"]["display_name"])
        self.assertEqual(self.app.state.rooms.harness_creations(
            rid, member_ref=rooms.HUMAN["member_ref"]), 1)
        self.assertEqual(len(self.tmux.created), 1)
        self.assertFalse(self.tmux.sent)

    def test_room_coordinator_cannot_invite_private_or_other_room_bot(self):
        self.bot_fixture()
        self.make_room(members=["%6"])
        rid = self.make_room(members=["%4"])
        self.client.post(f"/api/rooms/{rid}/members/role", json={
            "target": "%4", "role": "coordinator"}).raise_for_status()
        token = self.issue(rid, "%4")["token"]
        for ref in ("%6", "%7"):
            error, detail = self.grant_mcp(token, "room_invite", {"room": rid, "target": ref})
            self.assertTrue(error, detail)
            self.assertIn("403", str(detail))
        self.assertFalse(any(p in ("%6", "%7") for p, _, _ in self.tmux.sent))
        members = self.client.get(f"/api/rooms/{rid}").json()["members"]
        self.assertFalse(any(m.get("bot_id") for m in members))

    def test_room_grant_survives_verified_restart_for_same_session(self):
        rid = self.make_room(members=["%5"])
        token = self.issue(rid, "%5", ["read"])["token"]
        self.tmux.restart_resume = mock.Mock()

        def resume(*args, **kwargs):
            self.assertIs(kwargs["full_access"], True)
            self.tmux.panes[1]["pane_pid"] = "901"
            return dict(status="resumed", provider="claude", session_id="native-%5",
                        verified=True, previous_pid="222", pane_pid="901")

        with mock.patch.object(tmux_web.pane_restart, "restart_and_resume", side_effect=resume):
            result = self.client.post("/api/panes/%255/restart-resume", json={"full_access": True})
        self.assertEqual(result.status_code, 200, result.text)
        self.assertEqual(result.json().get("rooms_resumed"), 1, result.text)
        self.assertEqual(self.app.state.rooms.lookup_grant(token)["binding"]["pane_pid"], "901")

    def test_owner_creates_direct_child_harness_with_no_bot(self):
        fed = tmux_web.federation
        host = "abcde56789ff1234"
        node = {"id":host, "enabled":True, "prefix":"child", "base_url":"http://node"}
        rid = self.make_room(members=[])
        path = "/api/rooms/" + rid
        url = path + "/create-harness"
        payload = {"agent":"codex", "host":host, "name":"project", "full_access":True,
                   "idempotency_key":"room-child-1"}
        pane = dict(self.tmux.panes[0], id="%89", pane_pid="890", provider="codex", session="project")
        inventory = []
        catalog = {"agents":[{"name":"codex"}], "launch_permissions":["codex"]}
        def create(args, anchor):
            self.assertFalse(anchor)
            self.assertTrue(args["full_access"])
            self.assertEqual(args["agent"], "codex")
            self.assertFalse(args["bot_id"])
            inventory.append(pane)
            return {"session":{"session":"project"}, "panes":[pane]}
        self.addCleanup(fed.FedTransport._panes_shared.pop, host, None)
        with mock.patch.object(fed.FederationStore, "get_node", return_value=node), \
             mock.patch.object(fed.FedClient, "panes", side_effect=lambda: list(inventory)), \
             mock.patch.object(fed.FedClient, "bot_catalog", return_value=catalog), \
             mock.patch.object(fed.FedClient, "harness_session", side_effect=create) as launch, \
             mock.patch.object(fed.FedClient, "transcript", return_value={"session_id":"new"}):
            self.assertEqual(fed.FedTransport(node).list_panes(), [])
            self.assertEqual(self.client.post(url, json=payload).status_code, 403)
            payload["child_once"] = True
            self.assertEqual(self.client.post(url, json=dict(payload, agent="kimi")).status_code, 422)
            self.assertEqual(self.client.post(url, json=dict(payload, path="/etc")).status_code, 403)
            self.assertFalse(launch.called)
            for _ in range(2):
                response = self.client.post(url, json=payload)
                self.assertEqual(response.status_code, 200, response.text)
                self.assertEqual(response.json()["member"]["member_ref"], host+"~%89")
            self.assertEqual(launch.call_count, 1)
            row = self.app.state.rooms.find_member(rid, host+"~%89")
            self.assertEqual(row["binding"]["pane_pid"], "890")
            self.assertEqual(row["binding"]["conversation_id"], "new")
            self.assertNotIn(host, self.client.get(path).json()["room"]["settings"]["harness_limits"]["hosts"])
            self.assertEqual(self.client.post(url, json=dict(payload, full_access=False)).status_code,409)
            self.assertFalse(self.tmux.created)

    def test_child_room_bot_replaces_cached_inventory_and_reuses_only_exact_chat(self):
        fed = tmux_web.federation
        ident, host = "a" * 24, "ab0123456789ff12"
        node = {"id": host, "enabled": True, "prefix": "child", "base_url": "http://node"}
        private = dict(self.tmux.panes[2], bot_chat=ident + "/" + "b"*24)
        inventory = [private]
        self.addCleanup(fed.FedTransport._panes_shared.pop, host, None)
        def create(payload, anchor):
            new = dict(private, id="%7", pane_pid="704",
                       bot_chat=ident + "/" + payload["chat_id"])
            inventory.append(new)
            return {"session":{"session":"kimi"}, "panes":[new]}
        with mock.patch.object(fed.FederationStore, "get_node", return_value=node), \
             mock.patch.object(fed.FedClient, "panes", side_effect=lambda: list(inventory)), \
             mock.patch.object(fed.FedClient, "bot_catalog", return_value={
                 "bots":[{"id":ident, "agent":"kimi"}]}), \
             mock.patch.object(fed.FedClient, "bot_chat", side_effect=create) as start, \
             mock.patch.object(fed.FedClient, "transcript", return_value={"session_id":"new"}) as read:
            rid = self.make_room(members=[], settings={"harness_limits":{"hosts":[host]}})
            path = "/api/rooms/" + rid
            for _ in range(2):
                joined = self.client.post(path + "/members", json={"target":host + "~%6"})
                self.assertEqual(joined.status_code, 200, joined.text)
                self.assertEqual(joined.json()["member"]["member_ref"], host + "~%7")
            self.assertEqual(start.call_count, 1)
            self.assertTrue(all(call.args[0] == "%7" for call in read.call_args_list))
            self.assertNotEqual(inventory[0]["bot_chat"], inventory[1]["bot_chat"])

    def test_room_bot_identity_survives_store_reopen(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = tmp + "/rooms.db"
            store = rooms.RoomStore(path)
            rid = store.create_room(rooms.HUMAN, "one")["room"]["id"]
            seat = store.bot_chat(rid, "local", "bot", reserve=("first", "a"))
            store._db.close()
            store = rooms.RoomStore(path)
            self.addCleanup(store._db.close)
            self.assertEqual(store.bot_chat(rid, "local", "bot", reserve=("other", "b")), seat)
            remote = store.bot_chat(rid, "child", "bot", reserve=("first", "a"))
            self.assertNotEqual(remote["chat_id"], seat["chat_id"])

    def test_join_starts_empty_kimi_once_with_scoped_prompt_and_roster(self):
        self.bot_fixture()
        self.tmux.output = "╭────────────╮\n│ >          │\n╰────────────╯\nNever Ask\ncontext: 0%"
        original = self.tmux.transcript
        def fresh(pid,*a,**kw):
            if pid == "%7":
                raise RuntimeError("this session has no messages yet")
            return original(pid,*a,**kw)
        self.tmux.transcript = fresh
        rid = self.make_room(members=["%4"])
        path = "/api/rooms/"+rid
        join = {"target":"%6","role_prompt":"项目统筹\n检查名册"}
        with mock.patch.object(tmux_web.room_access,"configure") as configure:
            result = self.client.post(path+"/members", json=join)
            self.assertEqual(result.status_code,200,result.text)
            seq = result.json()["setup"]["message"]["seq"]
            duplicate = self.client.post(path+"/members",json=join)
            self.assertTrue(duplicate.json()["setup"]["duplicate"])
            self.assertEqual(configure.call_count,1)
        self.assertEqual(self.wait_delivery(rid,"%7",{"submitted"})["mode"],"setup")
        text = self.wait_sent("%7",f"seq={seq} setup")
        self.assertIn("项目统筹\\n检查名册",text)
        self.assertIn('"ref":"%4"',text)
        self.assertIn('"ref":"%7"',text)
        self.assertIn("client.py room_send", text)
        self.assertNotIn("twroom_",text)
        self.assertNotIn("项目统筹",self.client.get(path+"/messages?latest=1&limit=8").text)
        self.assertEqual(sum(" setup]" in t for _,t,_ in self.tmux.sent),1)
        self.assertFalse(any(p == "%6" for p, _, _ in self.tmux.sent))
        grants = self.client.get(path+"/grants").json()["grants"]
        self.assertEqual(sorted(grants[0]["ops"]), ["read","send"])
        mid = self.client.post(path+"/messages",json={"text":"start now","mentions":["%7"]}).json()["message"]["seq"]
        self.assertIn("native conversation",self.wait_delivery(rid,"%7",{"pending"})["error"])
        self.tmux.transcript=original
        self.client.post(path+f"/deliveries/{mid}/%257/resolve",json={"action":"recheck"}).raise_for_status()
        self.assertIn("start now",self.wait_sent("%7",f"seq={mid} "))

    def test_explicit_setup_can_unblock_pristine_member_without_bypassing_uncertainty(self):
        self.tmux.panes[2].update(bot_chat="k/1")
        self.tmux.output = "╭──────╮\n│ > abc│\n╰──────╯"
        self.tmux.transcript = mock.Mock(side_effect=RuntimeError("this session has no messages yet"))
        rid=self.legacy_bot_room(members=["%6"])
        path="/api/rooms/"+rid
        payload={"member_ref":"%6","prompt":"review","client_msg_id":"one"}
        self.assertEqual(self.client.post(path+"/members/brief",json=payload).status_code,409)
        self.issue(rid,"%6")
        self.client.post(path+"/messages",json={"text":"first","mentions":["%6"]}).raise_for_status()
        self.wait_delivery(rid,"%6",{"pending"})
        self.client.post(path+"/members/brief",json=payload).raise_for_status()
        row=self.wait_delivery(rid,"%6",{"pending"})
        self.assertIn("empty harness",row["error"])
        self.assertFalse(self.tmux.sent)
        self.assertEqual(self.client.post(path+"/members/brief",json=dict(payload,prompt="other")).status_code,409)
        self.tmux.output="╭──────╮\n│ >    │\n╰──────╯"
        self.client.post(path+f"/deliveries/{row['seq']}/%256/resolve",json={"action":"recheck"}).raise_for_status()
        self.wait_sent("%6"," setup]")
        self.assertEqual(len(self.tmux.sent),1)

    def test_setup_never_bypasses_uncertain_or_replaces_grant(self):
        rid=self.make_room(members=["%5"])
        self.issue(rid,"%5",["read"])
        self.wait_delivery(rid,"%5",{"submitted"})
        self.tmux.sent.clear()
        path="/api/rooms/"+rid
        with mock.patch.object(self.tmux,"send",side_effect=RuntimeError("unknown")):
            self.client.post(path+"/messages",json={"text":"first","mentions":["%5"]}).raise_for_status()
            self.wait_delivery(rid,"%5",{"uncertain"})
        payload={"member_ref":"%5","prompt":"review","client_msg_id":"two","authorize":True}
        with mock.patch.object(tmux_web.room_access,"configure") as configure:
            self.client.post(path+"/members/brief",json=payload).raise_for_status()
            configure.assert_not_called()
        self.assertFalse(self.app.state.rooms.pending_batches())
        self.assertFalse(self.tmux.sent)
        self.assertEqual(TestClient(self.app).post(path+"/members/brief",json=payload).status_code,401)

    def test_bot_to_bot_direct_text_context_and_correlated_receipt(self):
        self.tmux.panes[0]["bot_chat"] = "a/main"
        self.tmux.panes[1]["bot_chat"] = "b/main"
        rid = self.legacy_bot_room()
        sender = self.issue(rid, "%4")["token"]
        reader = self.issue(rid, "%5")["token"]
        path = f"/api/rooms/{rid}/messages"
        self.client.post(path, json={"text": "background one"}).raise_for_status()
        body = "中文 'Enter'\nC-c \x1b[201~\u009b\u2028 test"
        args = {"room": rid, "text": body, "mentions": ["%5"], "client_msg_id": "a1"}
        for _ in range(2):
            err, result = self.grant_mcp(sender, "room_send", args)
            self.assertFalse(err, result)
        seq = result["message"]["seq"]
        row = self.wait_delivery(rid, "%5", {"submitted"})
        self.assertNotIn("started_at", row)
        self.assertEqual(row.get("mode"), "direct")
        text = self.wait_sent("%5", f"seq={seq} ")
        self.assertNotIn("room_read", text)
        self.assertNotIn(reader, text)
        self.assertTrue(all(c not in text for c in "\n\x1b\u009b\u2028"))
        data = json.loads(text.split("Data: ", 1)[1])
        self.assertEqual(data["messages"][0]["body"], body)
        self.assertEqual([x["body"] for x in data["context"]["items"]], ["background one"])
        self.assertEqual(sum(f"seq={seq} " in t for _, t, _ in self.tmux.sent), 1)
        self.client.post(path, json={"text": "background two"}).raise_for_status()
        second = self.client.post(path, json={"text": "next", "mentions": ["%5"]}).json()["message"]
        wake = self.wait_sent("%5", f"seq={second['seq']} ")
        self.assertIn("background two", wake)
        self.assertNotIn("background one", wake)
        err, result = self.grant_mcp(reader, "room_send", {
            "room": rid, "text": "done", "reply_to": seq})
        self.assertFalse(err, result)
        rows = {r["seq"]: r for r in self.app.state.rooms.deliveries(rid) if r["member_ref"] == "%5"}
        self.assertGreater(rows[seq]["started_at"], 0)
        self.assertNotIn("started_at", rows[second["seq"]])

    def test_bot_direct_falls_back_without_partial_body(self):
        self.tmux.panes[1]["bot_chat"] = "b/main"
        rid = self.legacy_bot_room(members=["%5"])
        reader = self.issue(rid, "%5")["token"]
        for body in ("private "+"文"*5000, "private "+reader):
            msg = self.client.post(f"/api/rooms/{rid}/messages", json={
                "text": body, "mentions": ["%5"]}).json()["message"]
            wake = self.wait_sent("%5", f"seq={msg['seq']} ")
            self.assertIn("room_read", wake)
            self.assertNotIn("private", wake)
            self.assertNotIn(reader, wake)

    def test_pointer_and_explicit_start_receipt(self):
        rid = self.make_room()
        reader = self.issue(rid, "%5")
        other = self.issue(rid, "%4")
        r = self.client.post(f"/api/rooms/{rid}/messages", json={
            "text": "never paste this", "mentions": ["%5"]})
        seq = r.json()["message"]["seq"]
        self.wait_delivery(rid, "%5", {"submitted"})
        wake = self.wait_sent("%5", f"seq={seq} ")
        self.assertNotIn("never paste this", wake)
        self.assertIn(f"seqs=[{seq}]", wake)
        args = {"room": rid, "seqs": [seq]}
        error, data = self.grant_mcp(reader["token"], "room_read", args)
        self.assertFalse(error, data)
        self.assertNotIn("started_at", data["messages"][0]["deliveries"][0])
        args["start"] = True
        self.assertTrue(self.grant_mcp(other["token"], "room_read", args)[0])
        for invalid in ([], [False], [seq, seq+1]):
            self.assertTrue(self.grant_mcp(reader["token"], "room_read",
                                           dict(args, seqs=invalid))[0])
        stamps = []
        for _ in range(2):
            error, data = self.grant_mcp(reader["token"], "room_read", args)
            self.assertFalse(error, data)
            message = data["messages"][0]
            self.assertEqual(message["body"], "never paste this")
            stamps.append(message["deliveries"][0]["started_at"])
        self.assertEqual(stamps[0], stamps[1])
        self.assertGreater(stamps[0], 0)

    def test_codex_room_wake_above_wrapped_bot_path(self):
        meta = "%4 111 80 6 2 1 1 0 codex 999"
        bar = "─"*80
        screen = "\n".join((bar, "› Ask Codex to do anything", bar,
                            "  GPT-6 high · ~/bots/long-path/", "  chats/long-path",
                            "  ← for agents · ? for shortcuts"))
        frame = "\n".join([meta, screen, meta, ""])
        self.assertEqual(tmux_web.relay.classify(screen), "unknown")
        def ready(raw):
            return tmux_web.relay.codex_empty_composer(raw, "%4", "111")
        self.assertTrue(ready(frame))
        for bad in (frame.replace(" 2 1 ", " 3 1 "), frame.replace("111", "222"),
                    frame.replace("111", "222", 1), frame.replace("1 0 codex", "1 1 codex"),
                    frame.replace("1 0 codex", "0 0 codex"), frame.replace("codex", "bash"),
                    frame.replace("Ask Codex to do anything", "my draft"),
                    frame.replace("GPT-6", "esc to interrupt"), frame.replace(bar, "answer"),
                    frame.replace("? for shortcuts", "permission requested")):
            self.assertFalse(ready(bad))
        self.tmux.output = screen
        self.tmux.cursor_frame = lambda pane_id: frame
        rid = self.make_room(members=["%4"])
        msg = self.client.post(f"/api/rooms/{rid}/messages", json={
            "text": "hello", "mentions": ["%4"]}).json()["message"]
        self.wait_delivery(rid, "%4", {"submitted"})
        # The roster notice may be batched with the wake or sent separately.
        self.assertEqual(sum(f"[seq={msg['seq']} " in text for _, text, _ in self.tmux.sent), 1)

    def test_busy_native_signal_vetoes_idle_screen(self):
        self.tmux.panes[1]["turn_status"] = tmux_web.agent_status.BUSY
        rid = self.make_room(members=["%5"])
        self.client.post(f"/api/rooms/{rid}/messages", json={
            "text": "busy", "mentions": ["%5"]})
        delivery = self.wait_delivery(rid, "%5", {"pending"})
        self.assertIn("native turn is busy", delivery["error"])
        self.assertFalse(self.tmux.sent)

    def test_room_file_paths_local_shared_and_verified_relay(self):
        from pathlib import Path
        import hashlib
        import shlex
        from types import SimpleNamespace
        host = self.remote_store.add_host(name="remote", credential="test", hostname="fake",
                                          username="test", port=22, auth_type="password")
        remote = host["id"]+"~%9"
        listing = FakeSSHRunner.list_panes
        def panes(runner, *a, **kw):
            return [dict(p, pane_pid="880") for p in listing(runner,*a,**kw)]
        writes, copies = [], {}
        def upload(runner, part, data, offset):
            writes.append(part)
            copies[part] = copies.get(part,b"")[:offset] + data
            return len(copies[part])
        def finish(runner, part, path):
            copies[path] = copies.pop(part)
        def run(runner, command, **kwargs):
            if not command.startswith("p="):
                return SimpleNamespace(returncode=0,stdout=b"",stderr=b"")
            path = shlex.split(command.split(";",1)[0])[0][2:]
            data = copies.get(path)
            return SimpleNamespace(returncode=int(data is None),
                stdout=hashlib.sha256(data or b"").hexdigest().encode())
        with mock.patch.object(FakeSSHRunner,"list_panes",panes), \
             mock.patch.object(FakeSSHRunner,"transcript",return_value={"provider":"claude","session_id":"remote-session-1","messages":[]}), \
             mock.patch.object(FakeSSHRunner,"upload_chunk",upload,create=True), \
             mock.patch.object(FakeSSHRunner,"finish_upload",finish,create=True), \
             mock.patch.object(FakeSSHRunner,"run",run):
            rid = self.make_room(members=["%5",remote])
            path = "/api/rooms/"+rid
            root = Path(self.client.get(path).json()["room"]["directory"])
            self.assertTrue(root.is_absolute() and root.is_dir())
            readers = {ref:self.issue(rid,ref)["token"] for ref in ("%5",remote)}
            url = path+"/uploads/"+"f"*24+"?name=note.md&total=5&offset=0"
            receipt = self.client.put(url, content=b"hello").json()["receipt"]
            msg = self.client.post(path+"/messages",json={"text":"check", "mentions":["all"],
                "client_msg_id":"abs-1", "file_ids":[receipt["id"]]}).json()["message"]
            def accept(ref, start=True):
                error, data = self.grant_mcp(readers[ref], "room_read", {
                    "room":rid,"seqs":[msg["seq"]],"start":start})
                self.assertFalse(error, data)
                return data["messages"][0]
            for ref in readers:
                self.wait_delivery(rid,ref,{"submitted"})
            self.assertNotIn("attachment_prompt",accept(remote,False))
            local = accept("%5")
            src = local["attachments"][0]["path"]
            self.assertTrue(Path(src).is_relative_to(root))
            self.assertEqual(Path(src).read_bytes(), b"hello")
            self.assertIn(src, local["attachment_prompt"])
            with mock.patch.object(tmux_web.room_mod, "remote_matches", return_value=False):
                error, failure = self.grant_mcp(readers[remote], "room_read", {
                    "room":rid, "seqs":[msg["seq"]], "start":True})
                self.assertTrue(error, failure)
                status = accept(remote, False)
                peer = next(d for d in status["deliveries"] if d["member_ref"] == remote)
                self.assertNotIn("started_at", peer)
            copies.clear()
            writes.clear()
            copies[src] = b"hello"
            self.assertEqual(accept(remote)["attachments"][0]["path"], src)
            self.assertFalse(writes)
            copies[src] = b"stale"
            remote_msg = accept(remote)
            dest = remote_msg["attachments"][0]["path"]
            self.assertTrue(dest.startswith("/srv/work/upload_files/"+rid+"/"))
            self.assertEqual(copies[dest], b"hello")
            self.assertIn(dest, remote_msg["attachment_prompt"])
            self.assertEqual(accept(remote)["attachments"][0]["path"],dest)
            self.assertEqual(len(writes),1)

    def test_managed_grants_isolate_rotate_revoke(self):
        from pathlib import Path
        from tmuxweb import room_access
        with tempfile.TemporaryDirectory() as folder, mock.patch.dict(os.environ, {"HOME":folder}):
            from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
            import subprocess
            import sys
            import threading
            client = self.client

            class Bridge(BaseHTTPRequestHandler):
                def do_POST(self):
                    response = client.post(self.path, content=self.rfile.read(int(self.headers["Content-Length"])),
                        headers={"Content-Type":"application/json", "Authorization":self.headers["Authorization"]})
                    self.send_response(response.status_code)
                    self.end_headers()
                    self.wfile.write(response.content)

                def log_message(self, *args):
                    pass

            server = ThreadingHTTPServer(("127.0.0.1", 0), Bridge)
            self.addCleanup(server.server_close)
            threading.Thread(target=server.serve_forever, daemon=True).start()
            self.addCleanup(server.shutdown)
            os.environ["TMUX_WEB_PORT"] = str(server.server_port)

            def rejected(value):
                response = client.post("/mcp", headers={"Authorization":"Bearer "+value},
                    json={"jsonrpc":"2.0","id":1,"method":"tools/list"})
                self.assertEqual(response.status_code,401)

            rid = self.make_room()
            other = self.make_room(name="another")
            path = "/api/rooms/"+rid
            basic = {"member_ref":"%5","ops":["read","send","join","leave"]}
            root = Path(folder)/room_access.ROOT
            self.assertEqual(TestClient(self.app).post(path+"/access",json=basic).status_code,401)
            old = self.issue(rid,"%5")
            self.assertEqual(self.client.post(path+"/access",json=basic).status_code,409)
            replace = dict(basic, replace=[old["grant_id"]])
            with mock.patch.object(room_access, "configure",side_effect=OSError("offline")):
                self.assertEqual(self.client.post(path+"/access",json=replace).status_code,503)
            self.assertFalse(self.grant_mcp(old["token"],"room_members",{"room":rid})[0])
            response = self.client.post(path+"/access",json=replace)
            self.assertEqual(response.status_code,200,response.text)
            self.assertNotIn("twroom_",response.text)
            grant = response.json()["grant"]
            self.assertTrue(grant["managed"])
            rejected(old["token"])
            active = self.client.get(path+"/grants?active_only=true").json()["grants"]
            self.assertEqual([g["grant_id"] for g in active], [grant["grant_id"]])
            directory = root/grant["grant_id"]
            secret = directory/"access.json"
            self.assertEqual(directory.stat().st_mode & 0o777,0o700)
            self.assertEqual(secret.stat().st_mode & 0o777,0o600)
            token = json.loads(secret.read_text())["token"]
            self.assertNotIn(token,(directory/"client.py").read_text())
            self.assertFalse(self.grant_mcp(token,"room_members",{"room":rid})[0])
            self.assertTrue(self.grant_mcp(token,"room_members",{"room":other})[0])
            self.assertTrue(self.grant_mcp(token,"room_send",{"room":rid,"caller":"%4","text":"no"})[0])
            self.assertTrue(self.grant_mcp(token,"create_session",{"agent":"kimi"})[0])
            second = self.client.post("/api/rooms/"+other+"/access",json=basic).json()["grant"]
            self.assertNotEqual(second["grant_id"], grant["grant_id"])
            msg = self.client.post(path+"/messages", json={"text":"test", "mentions":["%5"]})
            seq = msg.json()["message"]["seq"]
            wake = self.wait_sent("%5", f"seq={seq} ")
            self.assertIn(grant["grant_id"]+"/client.py room_read",wake)
            self.assertNotIn(token,wake)
            self.assertNotIn(second["grant_id"],wake)
            self.wait_delivery(rid, "%5", {"submitted"})
            result = subprocess.run([sys.executable, "-I", str(directory/"client.py"),
                    "room_read", json.dumps({"seqs":[seq],"start":True})],
                    capture_output=True,env=dict(os.environ,TMUX_PANE="%5"),timeout=8)
            self.assertEqual(result.returncode,0,result.stderr)
            received = json.loads(result.stdout)["messages"][0]
            self.assertEqual(received["seq"],seq)
            self.assertGreater(received["deliveries"][0]["started_at"],0)
            self.assertNotIn(token.encode(),result.stderr+result.stdout)
            self.assertEqual(self.client.delete(path+"/grants/"+grant["grant_id"]).status_code,200)
            self.assertFalse(directory.exists())
            self.assertTrue((root/second["grant_id"]).exists())
            rejected(token)
            self.tmux.panes[1]["pane_pid"] = "444"
            self.assertEqual(self.client.post(path+"/access",json=basic).status_code,409)

    def test_managed_remote_installer_and_denied_scope(self):
        from tmuxweb import room_access
        from pathlib import Path
        import subprocess
        import shlex
        import sys
        ident = "grant_"+"a"*16
        config = dict(token="twroom_"+"a"*64,room="room_"+"b"*12,pane="%4",url="https://example.com")
        with tempfile.TemporaryDirectory() as tmp:
            def run(command, input_bytes, **kwargs):
                self.assertNotIn(config["token"],command)
                return subprocess.run([sys.executable,*shlex.split(command)[1:]],input=input_bytes,
                                      env=dict(os.environ,HOME=tmp),capture_output=True)
            transport = mock.Mock(spec=["run"])
            transport.run.side_effect=run
            room_access.configure(transport,ident,config)
            private = Path(tmp)/room_access.ROOT/ident
            self.assertEqual(json.loads((private/"access.json").read_text()),config)
            result = subprocess.run([sys.executable,"-I",str(private/"client.py"),"room_read"],
                       env=dict(os.environ,TMUX_PANE="%99"),capture_output=True)
            self.assertNotEqual(result.returncode,0)
            self.assertNotIn(config["token"].encode(),result.stderr+result.stdout)
            room_access.configure(transport,ident)
            self.assertFalse(private.exists())
            self.assertFalse(room_access.valid_remote(dict(config,url="http://external")))
            self.assertFalse(room_access.valid_remote(dict(config,path="/tmp")))
            self.assertNotEqual(self.client.post("/api/fed/room-access",json={"id":ident,"config":config}).status_code,200)

    def test_private_files_and_avatars(self):
        import hashlib
        rid = self.make_room(members=["%5"])
        path = f"/api/rooms/{rid}"
        other = "/api/rooms/" + self.make_room(name="elsewhere", members=["%4"])
        icon = {"member_ref": "%5", "avatar": "owl"}
        self.assertEqual(self.client.post(path+"/avatar", json=icon).status_code, 200)
        self.assertEqual(self.client.post(path+"/avatar", json={**icon, "avatar": "https://x"}).status_code, 422)
        peers = self.client.get(path).json()["members"]
        self.assertEqual(next(m for m in peers if m["member_ref"] == "%5")["avatar"], "owl")
        url = path+"/uploads/"+"a"*24+"?name=test.md&total=6&offset="
        self.assertEqual(TestClient(self.app).put(url+"0", content=b"foo").status_code, 401)
        self.assertEqual(self.client.put(url+"0", content=b"foo").json(), {"offset": 3})
        result = self.client.put(url+"3", content=b"bar").json()["receipt"]
        self.assertEqual(result["sha256"], hashlib.sha256(b"foobar").hexdigest())
        self.assertEqual(self.client.put(url+"3", content=b"bar").json()["receipt"], result)
        suffix = "/files/"+result["id"]
        self.assertEqual(self.client.get(path+suffix).status_code, 404)
        data = {"client_msg_id": "test-private-file", "text": "test", "file_ids":[result["id"]]}
        self.assertEqual(self.client.post(other+"/messages", json=data).status_code, 409)
        msg = self.client.post(path+"/messages", json=data).json()["message"]
        self.assertEqual(msg["attachments"], [result])
        self.assertEqual(self.client.post(path+"/messages", json=data).json()["message"]["seq"], msg["seq"])
        self.assertEqual(self.client.post(path+"/messages", json={**data,"file_ids":[]}).status_code, 409)
        self.assertEqual(self.client.get(other+suffix).status_code, 404)
        self.assertEqual(self.client.get(path+suffix+"?download=1").content, b"foobar")
        grant = self.issue(rid,"%5",["read"])
        headers = {"X-Tmuxweb-Room-Grant": grant["token"]}
        self.assertEqual(self.client.get(path+suffix, headers=headers).content, b"foobar")
        self.assertEqual(self.client.get(other+suffix, headers=headers).status_code, 403)
        self.assertEqual(self.client.delete(path+"/grants/"+grant["grant_id"]).status_code, 200)
        self.assertEqual(self.client.get(path+suffix, headers=headers).status_code, 401)

    def test_archiving_bot_revokes_room_access_only_on_success(self):
        from tmux_web import bot_home
        ident = "a"*24
        self.tmux.panes[1]["bot_chat"] = ident+"/chat1"
        rid = self.legacy_bot_room(members=["%5"])
        url = "/api/hosts/localhost/bots/"+ident
        path = "/api/rooms/"+rid
        self.issue(rid, "%5", ["read"])
        with mock.patch.object(bot_home, "archive", side_effect=bot_home.BotInUse("busy")):
            self.assertEqual(self.client.delete(url).status_code, 409)
        self.assertEqual(len(self.client.get(path).json()["members"]),2)
        with mock.patch.object(bot_home, "archive",return_value={"removed":True}):
            self.assertEqual(self.client.delete(url).status_code,200)
        self.assertEqual(len(self.client.get(path).json()["members"]),1)
        self.assertFalse(self.client.get(path+"/grants").json()["grants"][0]["active"])

    def test_bot_icon_inheritance_and_room_override(self):
        from unittest.mock import patch
        from tmux_web import agent_catalog, bot_home
        ident = 'a' * 24
        self.tmux.panes[1]["bot_chat"] = ident+"/chat1"
        rid = self.legacy_bot_room(members=["%5"])
        path = "/api/rooms/"+rid
        def peer():
            return next(m for m in self.client.get(path).json()["members"] if m["member_ref"]=="%5")
        with patch.object(bot_home, "listing", return_value=[{"id":ident}]), \
             patch.object(agent_catalog, "probe_local", return_value=[]):
            url = "/api/hosts/localhost/bots/"+ident+"/avatar"
            self.assertEqual(self.client.put(url, json={"avatar":"fox"}).status_code, 200)
            self.assertEqual(self.client.get("/api/hosts/localhost/agents").json()["bots"][0]["avatar"], "fox")
        self.assertEqual(peer()["avatar"], "fox")
        for icon, expected in (("owl","owl"), ("","fox")):
            self.client.post(path+"/avatar",json={"avatar":icon, "member_ref":"%5"})
            self.assertEqual(peer()["avatar"], expected)

    def test_fresh_room_recipient_rechecks_original_wake_once(self):
        original = self.tmux.transcript
        def fresh(*args, **kwargs):
            raise RuntimeError("this session has no messages yet")
        self.tmux.transcript = fresh
        self.tmux.panes[1]["bot_chat"] = "team/new"
        rid = self.legacy_bot_room(members=["%5"])
        path = f"/api/rooms/{rid}"
        def peer():
            members = self.client.get(path).json()["members"]
            return next(m for m in members if m["member_ref"] == "%5")
        self.assertFalse(peer()["has_read_grant"])
        self.assertNotIn("binding", peer())
        self.assertTrue(peer()["provider"])
        msg = self.client.post(path+"/messages", json={
            "text": "MakeMoney", "mentions": ["all"]}).json()["message"]
        seq = msg["seq"]
        delivery = self.wait_delivery(rid, "%5", {"pending"})
        self.assertIn("waiting for native conversation id", delivery["error"])
        self.assertFalse(self.tmux.sent)
        self.tmux.transcript = original
        url = path+f"/deliveries/{seq}/%255/resolve"
        self.issue(rid, "%5", ["send"])
        self.assertFalse(peer()["has_read_grant"])
        self.assertEqual(self.client.post(url, json={"action":"recheck"}).status_code, 200)
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            row = self.wait_delivery(rid, "%5", {"pending"})
            if "room read grant" in row["error"]:
                break
            time.sleep(.03)
        self.assertIn("room read grant", row["error"])
        self.assertFalse(self.tmux.sent)
        self.issue(rid, "%5")
        self.assertTrue(peer()["has_read_grant"])
        self.assertEqual(self.client.post(url, json={"action":"recheck"}).status_code, 200)
        self.wait_delivery(rid, "%5", {"submitted"})
        self.assertEqual(self.client.post(url, json={"action":"recheck"}).status_code, 409)
        self.assertEqual(sum(f"seq={seq} " in str(sent) for sent in self.tmux.sent), 1)

    def test_existing_ssh_member_learns_bot_identity_without_bypassing_access(self):
        rid = self.make_room(members=["%5"])
        self.tmux.panes[1]["bot_chat"] = "team/new"
        path = f"/api/rooms/{rid}"
        msg = self.client.post(path+"/messages", json={
            "text": "hello", "mentions": ["%5"]}).json()["message"]
        row = self.wait_delivery(rid, "%5", {"pending"})
        self.assertIn("room read grant", row["error"])
        self.assertFalse(self.tmux.sent)
        self.issue(rid, "%5")
        url = path+f"/deliveries/{msg['seq']}/%255/resolve"
        self.assertEqual(self.client.post(url, json={"action":"recheck"}).status_code, 200)
        self.wait_delivery(rid, "%5", {"submitted"})
        self.assertEqual(len(self.tmux.sent), 1)

    def test_aged_native_agy_room_requires_lock_grant_and_empty_composer(self):
        from tmuxweb import agy_room
        self.tmux.panes[1].update(command="zsh", provider="")
        self.tmux.cursor_frame = lambda pid: agy_frame()
        with mock.patch.object(agy_room, "native_session", return_value="agy-conversation") as locked, \
                mock.patch.object(agy_room, "send", return_value=True) as submit:
            rid = self.make_room(members=["%5"])
            member = self.app.state.rooms.find_member(rid, "%5")
            self.assertEqual(member["binding"]["provider"], "agy")
            self.assertEqual(member["binding"]["conversation_id"], "agy-conversation")
            path = f"/api/rooms/{rid}"
            msg = self.client.post(path+"/messages", json={
                "text": "room question", "mentions": ["%5"]}).json()["message"]
            url = path+f"/deliveries/{msg['seq']}/%255/resolve"
            row = self.wait_delivery(rid, "%5", {"pending"})
            self.assertIn("read grant", row["error"])
            submit.assert_not_called()
            self.issue(rid, "%5")
            self.assertEqual(self.client.post(url, json={"action":"recheck"}).status_code, 200)
            self.wait_delivery(rid, "%5", {"submitted"})
            def questions():
                return [c for c in submit.call_args_list if f"seq={msg['seq']} " in c.args[4]]
            self.assertEqual(len(questions()), 1)
            self.assertEqual(submit.call_args.args[1:4], ("%5", "222", "agy-conversation"))
            self.assertNotIn("room question", submit.call_args.args[4])
            locked.return_value = "different"
            self.client.post(path+"/messages", json={"text": "blocked", "mentions":["%5"]})
            row = self.wait_delivery(rid, "%5", {"failed"})
            self.assertIn("conversation changed", row["error"])
            self.assertEqual(len(questions()), 1)
            self.assertFalse(self.tmux.sent)

    def test_agy_acp_room_uses_bound_idle_owner_even_without_tui_prompt(self):
        self.tmux.panes[1].update(command="python3", provider="agy")
        self.tmux.capture = lambda *a, **kw: "prior response without a terminal prompt"
        writes = []
        def ipc(pid, pane, action=None, provider="kimi"):
            if provider == "agy" and action and "mode_status" in action:
                return {"session":"acp1","status":"idle"}
            if action and "prompt" in action:
                writes.append(action)
                return {"status":"submitted"}
            return {"status":"closed"}
        with mock.patch("chat_ipc.available", side_effect=lambda p,k="kimi": k=="agy" and p=="222"), \
                mock.patch("chat_ipc.query", side_effect=ipc):
            rid = self.make_room(members=["%5"])
            self.issue(rid, "%5")
            msg = self.client.post(f"/api/rooms/{rid}/messages", json={
                "text":"hello","mentions":["%5"]}).json()["message"]
            self.wait_delivery(rid, "%5", {"submitted"})
            self.assertEqual([w["room_session"] for w in writes if f"seq={msg['seq']} " in w["prompt"]], ["acp1"])
            self.assertIn("room_read", writes[0]["prompt"])
            self.assertFalse(self.tmux.sent)

    def test_room_new_agy_prefers_structured_only_when_unspecified(self):
        with tempfile.TemporaryDirectory() as directory:
            rid = self.make_room(members=[], settings={"harness_limits":{
                "workspaces":[directory],"agents":["agy"],"max_creations":3}})
            installed = [{"name":"agy","label":"Antigravity","path":"/bin/agy"}]
            with mock.patch.object(tmux_web.agent_catalog, "probe_local", return_value=installed):
                for mode in ("", "native"):
                    response = self.client.post(f"/api/rooms/{rid}/create-harness", json={
                        "agent":"agy", "path":directory, "interface_mode":mode,
                        "idempotency_key":"new-agy-"+(mode or "default")})
                    self.assertEqual(response.status_code, 200, response.text)
                    command = self.tmux.created_commands[-1][1]
                    self.assertEqual(tmux_web.agy_acp.__file__ in command, not mode)

    def test_unbound_harness_without_native_session_never_pastes(self):
        self.tmux.transcript = lambda *a, **kw: {"messages": []}
        rid = self.make_room(members=["%5"])
        self.client.post(f"/api/rooms/{rid}/messages", json={
            "text": "keep this", "mentions": ["%5"]})
        delivery = self.wait_delivery(rid, "%5", {"pending"})
        self.assertIn("native conversation id", delivery["error"])
        self.assertFalse(self.tmux.sent)
        self.assertEqual(self.app.state.rooms.read(rid, rooms.HUMAN)["messages"][-1]["body"],
                         "keep this")

    def test_delivery_never_injects_into_unknown_destination(self):
        room_id = self.make_room(members=["%5"])
        store = self.app.state.rooms
        scenarios = []
        # Capture failure.
        original_capture = self.tmux.capture
        def broken_capture(*args, **kwargs):
            raise RuntimeError("capture exploded")
        scenarios.append(("capture", broken_capture, None, "capture"))
        for label, capture, output, needle in scenarios:
            self.tmux.capture = capture
            try:
                self.client.post(f"/api/rooms/{room_id}/messages", json={
                    "text": f"blind {label}?", "mentions": ["%5"],
                    "client_msg_id": f"blind-{label}"})
                delivery = self.wait_delivery(room_id, "%5", {"pending"})
                self.assertIn(needle, delivery["error"])
            finally:
                self.tmux.capture = original_capture
            with store._lock, store._db:
                store._db.execute(
                    "UPDATE room_deliveries SET state='skipped'"
                    " WHERE room_id=? AND state='pending'", (room_id,))
        # Busy, ambiguous and permission-prompt screens all defer.
        for label, output in (
                ("busy", "working\nesc to interrupt\n"),
                ("unknown", "random text\nnothing recognizable\n"),
                ("prompt", "Would you like to run the following command?\n"
                           "$ python3 check.py\n"
                           "› 1. Yes, proceed (y)\n"
                           "  2. No, and tell Codex what to do differently"
                           " (esc)\n"
                           "Press enter to confirm or esc to cancel")):
            self.tmux.output = output
            self.client.post(f"/api/rooms/{room_id}/messages", json={
                "text": f"blind {label}?", "mentions": ["%5"],
                "client_msg_id": f"blind-{label}"})
            delivery = self.wait_delivery(room_id, "%5", {"pending"})
            self.assertTrue(delivery["error"], label)
            with store._lock, store._db:
                store._db.execute(
                    "UPDATE room_deliveries SET state='skipped'"
                    " WHERE room_id=? AND state='pending'", (room_id,))
        self.tmux.output = "hello\n› Ask Codex to do anything\n"
        self.assertFalse(any("blind" in text
                             for _pane, text, _s in self.tmux.sent),
                         self.tmux.sent)

    def test_delivery_conversation_identity_and_waiting(self):
        room_id = self.make_room(members=["%5"])
        store = self.app.state.rooms
        # Bind a conversation identity on the member.
        with store._lock, store._db:
            row = store._db.execute(
                "SELECT binding FROM room_members WHERE room_id=?"
                " AND member_ref='%5'", (room_id,)).fetchone()
            binding = json.loads(row[0])
            binding["conversation_id"] = "conv-original"
            store._db.execute(
                "UPDATE room_members SET binding=? WHERE room_id=?"
                " AND member_ref='%5'", (json.dumps(binding), room_id))
        original_transcript = self.tmux.transcript
        try:
            # Same pane, different conversation: explicit failure.
            self.tmux.transcript = lambda *a, **kw: {
                "session_id": "conv-other", "provider": "claude",
                "messages": [], "waiting": False}
            self.client.post(f"/api/rooms/{room_id}/messages", json={
                "text": "wrong conversation?", "mentions": ["%5"],
                "client_msg_id": "conv-1"})
            delivery = self.wait_delivery(room_id, "%5", {"failed"})
            self.assertIn("conversation changed", delivery["error"])
            # Bound conversation unverifiable: defer, never inject.
            def broken_transcript(*args, **kwargs):
                raise RuntimeError("transcript gone")
            self.tmux.transcript = broken_transcript
            self.client.post(f"/api/rooms/{room_id}/messages", json={
                "text": "unverifiable?", "mentions": ["%5"],
                "client_msg_id": "conv-2"})
            delivery = self.wait_delivery(room_id, "%5", {"pending"})
            self.assertIn("cannot verify", delivery["error"])
            with store._lock, store._db:
                store._db.execute(
                    "UPDATE room_deliveries SET state='skipped'"
                    " WHERE room_id=? AND state='pending'", (room_id,))
            # Transcript waiting on a human decision: defer.
            self.tmux.transcript = lambda *a, **kw: {
                "session_id": "conv-original", "provider": "claude",
                "messages": [], "waiting": True}
            self.client.post(f"/api/rooms/{room_id}/messages", json={
                "text": "waiting?", "mentions": ["%5"],
                "client_msg_id": "conv-3"})
            delivery = self.wait_delivery(room_id, "%5", {"pending"})
            self.assertIn("waiting", delivery["error"])
            with store._lock, store._db:
                store._db.execute(
                    "UPDATE room_deliveries SET state='skipped'"
                    " WHERE room_id=? AND state='pending'", (room_id,))
            # Session changed under the same pid: explicit failure.
            self.tmux.transcript = lambda *a, **kw: {
                "session_id": "conv-original", "provider": "claude",
                "messages": [], "waiting": False}
            self.tmux.panes[1]["session"] = "claude-other"
            self.client.post(f"/api/rooms/{room_id}/messages", json={
                "text": "session changed?", "mentions": ["%5"],
                "client_msg_id": "conv-4"})
            delivery = self.wait_delivery(room_id, "%5", {"failed"})
            self.assertIn("session changed", delivery["error"])
        finally:
            self.tmux.transcript = original_transcript
            self.tmux.panes[1]["session"] = "claude"
        self.assertFalse(any(needle in text for _pane, text, _s
                             in self.tmux.sent
                             for needle in ("wrong conversation",
                                            "unverifiable", "waiting?",
                                            "session changed")),
                         self.tmux.sent)

    def test_human_create_harness_generated_name_retry_and_reconcile(self):
        with tempfile.TemporaryDirectory() as directory:
            room_id = self.make_room(members=[], settings={
                "harness_limits": {"workspaces": [directory],
                                   "agents": ["codex"],
                                   "max_creations": 4}})
            installed = [{"name": "codex", "label": "Codex",
                          "path": "/bin/codex"}]
            with mock.patch.object(tmux_web.agent_catalog, "probe_local",
                                   return_value=installed):
                payload = {"agent": "codex", "path": directory,
                           "idempotency_key": "gen-1"}
                made = self.client.post(
                    f"/api/rooms/{room_id}/create-harness", json=payload)
                self.assertEqual(made.status_code, 200, made.text)
                again = self.client.post(
                    f"/api/rooms/{room_id}/create-harness", json=payload)
                self.assertEqual(again.status_code, 200, again.text)
                self.assertTrue(again.json()["duplicate"])
                self.assertEqual(again.json()["pane"]["id"],
                                 made.json()["pane"]["id"])
                self.assertEqual(len(self.tmux.created), 1)
                # Uncertain creation whose session did land reconciles
                # to the same pane instead of creating a second one.
                store = self.app.state.rooms
                store.settle_session_creation(
                    f"room:{room_id}:human", "gen-1", "uncertain")
                reconciled = self.client.post(
                    f"/api/rooms/{room_id}/create-harness", json=payload)
                self.assertEqual(reconciled.status_code, 200,
                                 reconciled.text)
                self.assertTrue(reconciled.json()["duplicate"])
                self.assertEqual(len(self.tmux.created), 1)
                # Same key, different intent: 409.
                conflict = self.client.post(
                    f"/api/rooms/{room_id}/create-harness",
                    json={**payload, "name": "different"})
                self.assertEqual(conflict.status_code, 409, conflict.text)
                # Workspace outside authorized roots on the execution
                # host is refused before any creation.
                outside = self.client.post(
                    f"/api/rooms/{room_id}/create-harness",
                    json={"agent": "codex", "path": "/etc",
                          "idempotency_key": "gen-2"})
                self.assertEqual(outside.status_code, 403, outside.text)
                self.assertEqual(len(self.tmux.created), 1)

    def test_stdio_grant_only_surface(self):
        grant_only = {"TMUXWEB_ROOM_GRANT": "twroom_" + "c" * 64,
                      "TMUXWEB_TOKEN": "", "TMUX_WEB_API_TOKEN": ""}
        with mock.patch.dict(os.environ, grant_only):
            names = {t["name"] for t in mcp_relay.MCPServer(
                mcp_relay.RelayTools())._tools()}
            self.assertEqual(names, EIGHT | {"create_session"})
            with self.assertRaises(ValueError):
                mcp_relay.RelayTools().dispatch("list_agents", {})
            with self.assertRaises(ValueError):
                mcp_relay.RelayTools().dispatch(
                    "kill_session", {"session": "x"})
        with mock.patch.dict(os.environ,
                             {**grant_only, "TMUXWEB_TOKEN": "tok"}):
            names = {t["name"] for t in mcp_relay.MCPServer(
                mcp_relay.RelayTools())._tools()}
            self.assertTrue(EIGHT <= names)
            self.assertIn("list_agents", names)
        # relay_client omits Authorization for grant-only requests and
        # still requires the token otherwise.
        from scripts import relay_client
        captured = {}
        class FakeResponse:
            def read(self):
                return b'{"ok": true}'
            def __enter__(self):
                return self
            def __exit__(self, *args):
                return False
        def fake_urlopen(request, timeout=None):
            captured["headers"] = dict(request.header_items())
            return FakeResponse()
        with mock.patch.dict(os.environ, grant_only), \
                mock.patch.object(relay_client.urllib.request, "urlopen",
                                  fake_urlopen):
            relay_client.request(
                "/api/relay/rooms", {"tool": "list_rooms"},
                headers={"X-Tmuxweb-Room-Grant": "twroom_" + "c" * 64})
            self.assertNotIn("Authorization", captured["headers"])
            with self.assertRaises(relay_client.RelayError):
                relay_client.request("/api/panes")

def agy_frame(draft="", mode=0):
    meta = f"%5 222 80 6 {2+len(draft)} 2 1 {mode} zsh 111"
    return "\n".join([meta, "Hello!", "─"*80, ("> "+draft).rstrip(), "─"*80,
                     "? for shortcuts       auto · Gemini", "", meta, ""])


class NativeAgyRoomTests(unittest.TestCase):
    def test_wrapped_agy_requires_exclusive_foreground_presence(self):
        from tmuxweb import agy_room
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            shell, child, presence = root/"222", root/"333", root/"presence"
            session = "11111111-1111-1111-1111-111111111111"
            for folder in (shell/"task/222", child/"fd", child/"fdinfo", presence):
                folder.mkdir(parents=True)
            (shell/"task/222/children").write_text("333 ")
            (shell/"exe").symlink_to("/bin/zsh")
            (child/"exe").symlink_to("/bin/agy.123.old")
            (shell/"stat").write_text("222 (zsh) S 1 222 222 100 222"+" 0"*16)
            (child/"stat").write_text("333 (agy) S 222 222 222 100 222"+" 0"*16)
            lock = presence/(session+".lock")
            lock.touch()
            (child/"fd/4").symlink_to(lock)
            def probe():
                return agy_room.native_session("222", proc_root=root, presence=presence)
            info = child/"fdinfo/4"
            info.write_text("")
            self.assertEqual(probe(), "")
            info.write_text(f"lock: 1: FLOCK ADVISORY WRITE 333 fc:00:{lock.stat().st_ino} 0 EOF")
            self.assertEqual(probe(), session)
            (child/"stat").write_text("333 (agy) S 222 333 222 100 222"+" 0"*16)
            self.assertEqual(probe(), "")

    def test_native_guard_and_single_submission(self):
        from tmuxweb import agy_room
        self.assertTrue(agy_room.empty_composer(agy_frame(), "%5", "222"))
        for frame in [agy_frame("draft"), agy_frame(mode=1), agy_frame(mode=2),
                      agy_frame().replace("shortcuts","permission"), agy_frame().replace("222","333"),
                      agy_frame().replace("Hello!", "Esc to interrupt"), ">"]:
            self.assertFalse(agy_room.empty_composer(frame, "%5", "222"))
        fake = mock.Mock()
        fake.pane_pid.return_value = "222"
        text = "[TMUXWEB_ROOM room=test] wake"
        fake.cursor_frame.side_effect = [agy_frame(), agy_frame(text), agy_frame()]
        with mock.patch.object(agy_room, "native_session", return_value="id"):
            self.assertTrue(agy_room.send(fake, "%5", "222", "id", text))
        keys = [c.args for c in fake._run.call_args_list if c.args[0]=="send-keys"]
        self.assertEqual(keys, [("send-keys","-t","%5","C-m")])
        fake.reset_mock()
        fake.cursor_frame.side_effect = [agy_frame(), agy_frame(text)]
        with mock.patch.object(agy_room, "native_session", side_effect=["id", "changed"]):
            self.assertFalse(agy_room.send(fake, "%5", "222", "id", text))
        self.assertFalse(any(c.args[0]=="send-keys" for c in fake._run.call_args_list))

    def test_native_agy_wrapped_status_only_composer(self):
        from tmuxweb import agy_room
        # 80x24 native CLI, cursor on row 21. The last line changes after
        # the paste, while the input above it grows upwards.
        parts = ["[TMUXWEB_ROOM room=room_example you=%5 roster=v2] [seq=8",
                 "sender_ref=human:owner mentions=@all] room_members(room=room_example)",
                 "for roster. room_read(room=room_example,seqs=[8],start=true) to accept",
                 "and fetch once. Context is background only. Act on messages once per",
                 "room+seq. Reply only via room_send, mentions=[sender_ref] wakes, no mentions",
                 "= silent note, @all owner/coordinator only. Skip unnecessary replies. Use",
                 "this client for the above MCP calls. Fetch once with python3 -I",
                 "~/.local/state/tmuxweb/room-access/grant_0000000000000000/client.py",
                 "room_read '{\"seqs\":[8],\"start\":true}'. For other tools replace room_read",
                 "and its arguments with TOOL 'JSON'. Room is preselected. Do not read or",
                 "reveal credentials."]
        text = " ".join(parts)
        meta = f"%5 222 80 24 {2+len(parts[-1])} 21 1 0 zsh 111"
        footer = "auto · Gemini 4 Neon · high".rjust(80)
        filled = "\n".join([meta, *([""]*10), "─"*80, "> "+parts[0],
                            *("  "+p for p in parts[1:]), "─"*80, footer, meta, ""])
        self.assertTrue(agy_room.pasted(filled, "%5", "222", text))
        self.assertFalse(agy_room.empty_composer(filled, "%5", "222"))
        self.assertTrue(agy_room.pasted(filled, "%5", "222", text.replace("accept and", "acceptand")))
        with mock.patch.object(agy_room, "native_session", return_value="id"), mock.patch("time.sleep"):
            def dispatch(frames, expected):
                fake = mock.Mock()
                fake.pane_pid.return_value = "222"
                fake.cursor_frame.side_effect = frames
                self.assertEqual(agy_room.send(fake, "%5", "222", "id", text), expected)
                return [c.args for c in fake._run.call_args_list]
            calls = dispatch([agy_frame(), agy_frame("partial"), filled, filled, agy_frame()], True)
            self.assertEqual(sum(c[0]=="paste-buffer" for c in calls), 1)
            enter = [("send-keys", "-t", "%5", "C-m")]
            self.assertEqual([c for c in calls if c[0]=="send-keys"], enter)
            calls = dispatch([agy_frame()]+[filled]*4, False)
            self.assertEqual([c for c in calls if c[0]=="send-keys"], enter)
            calls = dispatch([filled], False)
            self.assertFalse(any(c[0] in ("paste-buffer","send-keys") for c in calls))
            for bad in [filled.replace("room_read '", "room_read'"),
                        filled.replace("seq=8", "seq=9"), filled.replace("222", "223"),
                        filled.replace(footer, "Confirm permission?"),
                        filled.replace(footer, "     Esc to interrupt · Gemini"),
                        filled.replace("  and fetch", "> and fetch")]:
                calls = dispatch([agy_frame()]+[bad]*10, False)
                self.assertFalse(any(c[0]=="send-keys" for c in calls))
