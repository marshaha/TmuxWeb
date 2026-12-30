"""Chat rooms: server-held roster, message log and delivery outbox.

The room is the truth; a main bot only orchestrates.  Members never learn
about each other by scanning panes -- the server pushes a typed envelope
(``[TMUXWEB_ROOM ...]``) to each joined member and the only way back in is
an explicit ``room_send``.  Nothing here parses markers out of a reply, so
a member that stays silent simply stays silent.

Trust model: the MCP ``caller`` is self-reported, exactly like
``send_agent`` -- anyone holding the server token can claim a pane handle.
The external-bot surface is different: identity comes from the bot
credential, and an ext bot is invite-only (it cannot invite others, create
harnesses, or pull members into a room it creates).

Delivery is an outbox: ``room_send`` writes the message and one delivery
row per recipient in a single transaction and returns the seq immediately.
A dispatcher drains per-member FIFO heads, merges a backlog into one
digest envelope, defers busy members, and never blindly resends an
``uncertain`` delivery (the paste may already have landed).
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import os
import secrets
import sqlite3
import threading
import time

MAX_BODY = 20000
MAX_MEMBERS = 32
DEDUPE_WINDOW = 30.0
DIGEST_LIMIT = 20

DEFAULT_SETTINGS = {
    "hop_limit": 8,
    "rate_per_min": 10,
    "mention_only": False,
    "max_members": MAX_MEMBERS,
    "agent_streak_limit": 12,
}

HUMAN = {"member_ref": "human:owner", "kind": "human",
         "display_name": "human:owner", "binding": {}}
SYSTEM = {"member_ref": "system", "kind": "system",
          "display_name": "system", "binding": {}}

SCHEMA = """
CREATE TABLE IF NOT EXISTS rooms(
 id TEXT PRIMARY KEY, name TEXT NOT NULL, topic TEXT NOT NULL DEFAULT '',
 owner_ref TEXT NOT NULL, project_name TEXT NOT NULL DEFAULT '',
 roster_version INTEGER NOT NULL DEFAULT 1, settings TEXT NOT NULL DEFAULT '{}',
 archived INTEGER NOT NULL DEFAULT 0, agent_paused INTEGER NOT NULL DEFAULT 0,
 agent_streak INTEGER NOT NULL DEFAULT 0,
 last_seq INTEGER NOT NULL DEFAULT 0, last_message_at REAL,
 created_at REAL NOT NULL);
CREATE TABLE IF NOT EXISTS room_members(
 room_id TEXT NOT NULL, member_ref TEXT NOT NULL, kind TEXT NOT NULL,
 display_name TEXT NOT NULL, role TEXT NOT NULL DEFAULT 'member',
 state TEXT NOT NULL DEFAULT 'invited', binding TEXT NOT NULL DEFAULT '{}',
 last_read_seq INTEGER NOT NULL DEFAULT 0, roster_seen INTEGER NOT NULL DEFAULT 0,
 muted INTEGER NOT NULL DEFAULT 0, observer INTEGER NOT NULL DEFAULT 0,
 joined_at REAL, PRIMARY KEY(room_id, member_ref));
CREATE TABLE IF NOT EXISTS room_messages(
 room_id TEXT NOT NULL, seq INTEGER NOT NULL, sender_ref TEXT NOT NULL,
 sender_name TEXT NOT NULL, kind TEXT NOT NULL, body TEXT NOT NULL,
 mentions TEXT NOT NULL DEFAULT '[]', reply_to INTEGER, hop INTEGER NOT NULL DEFAULT 0,
 client_msg_id TEXT NOT NULL DEFAULT '', body_hash TEXT NOT NULL DEFAULT '',
 created_at REAL NOT NULL, PRIMARY KEY(room_id, seq));
CREATE UNIQUE INDEX IF NOT EXISTS room_messages_client
 ON room_messages(room_id, sender_ref, client_msg_id) WHERE client_msg_id <> '';
CREATE TABLE IF NOT EXISTS room_deliveries(
 id INTEGER PRIMARY KEY AUTOINCREMENT, room_id TEXT NOT NULL, seq INTEGER NOT NULL,
 member_ref TEXT NOT NULL, state TEXT NOT NULL DEFAULT 'pending',
 attempts INTEGER NOT NULL DEFAULT 0, next_at REAL NOT NULL DEFAULT 0,
 error TEXT NOT NULL DEFAULT '', created_at REAL NOT NULL, updated_at REAL NOT NULL,
 UNIQUE(room_id, seq, member_ref));
CREATE INDEX IF NOT EXISTS room_deliveries_due
 ON room_deliveries(state, next_at, room_id, member_ref, seq);
"""


class RoomError(Exception):
    def __init__(self, status: int, detail: str):
        super().__init__(detail)
        self.status = status
        self.detail = detail


class DeliveryDefer(Exception):
    """Recipient busy/unreachable right now; retry after ``delay`` seconds."""

    def __init__(self, delay: float = 5.0, detail: str = "busy"):
        super().__init__(detail)
        self.delay = delay


class DeliveryUncertain(Exception):
    """The paste may have landed; never resend blindly."""


class DeliveryFailed(Exception):
    """Binding changed or recipient gone; retrying cannot help."""


def checked_settings(values, base=None) -> dict:
    settings = dict(DEFAULT_SETTINGS if base is None else base)
    if values is None:
        return settings
    if not isinstance(values, dict):
        raise RoomError(422, "settings must be an object")
    ranges = {"hop_limit": (1, 64), "rate_per_min": (1, 600),
              "max_members": (2, MAX_MEMBERS), "agent_streak_limit": (2, 200)}
    for key, value in values.items():
        if key == "mention_only":
            if type(value) is not bool:
                raise RoomError(422, "settings.mention_only must be a boolean")
            settings[key] = value
        elif key in ranges:
            low, high = ranges[key]
            if type(value) is not int or not low <= value <= high:
                raise RoomError(422, f"settings.{key} must be an integer {low}-{high}")
            settings[key] = value
        else:
            raise RoomError(422, f"unknown room setting: {key}")
    return settings


def _descriptor(value) -> dict:
    if not isinstance(value, dict) or not str(value.get("member_ref") or "").strip():
        raise RoomError(422, "member target is required")
    ref = str(value["member_ref"]).strip()
    return {"member_ref": ref,
            "kind": str(value.get("kind") or "pane"),
            "display_name": str(value.get("display_name") or ref)[:120],
            "binding": dict(value.get("binding") or {})}


class RoomStore:
    """One SQLite file, WAL, one connection behind one lock (house style)."""

    def __init__(self, path: str = ""):
        self.path = path or os.environ.get("TMUX_WEB_ROOMS_DB") or "rooms.db"
        self._lock = threading.RLock()
        self._db = sqlite3.connect(self.path, check_same_thread=False)
        self._db.row_factory = sqlite3.Row
        with self._lock, self._db:
            if self.path != ":memory:":
                self._db.execute("PRAGMA journal_mode=WAL")
            self._db.executescript(SCHEMA)
            # A dispatch interrupted by a restart may already have pasted:
            # mark it uncertain rather than delivering twice.
            self._db.execute(
                "UPDATE room_deliveries SET state='uncertain',"
                " error='interrupted by restart' WHERE state='dispatching'")

    # ------------------------------------------------------------------ rows
    def _room_row(self, room_id: str):
        row = self._db.execute(
            "SELECT * FROM rooms WHERE id=? AND archived=0", (room_id,)).fetchone()
        if row is None:
            raise RoomError(404, "no such room")
        return row

    def resolve_room(self, value) -> str:
        """Accept a room id, or an exact room name when it is unambiguous."""
        text = str(value or "").strip()
        if not text:
            raise RoomError(422, "room is required")
        with self._lock:
            row = self._db.execute(
                "SELECT id FROM rooms WHERE id=? AND archived=0", (text,)).fetchone()
            if row:
                return row["id"]
            rows = self._db.execute(
                "SELECT id FROM rooms WHERE name=? AND archived=0", (text,)).fetchall()
            if len(rows) == 1:
                return rows[0]["id"]
            if len(rows) > 1:
                raise RoomError(409, "room name is ambiguous; use the room id")
            raise RoomError(404, "no such room")

    def _room_dict(self, row) -> dict:
        count = self._db.execute(
            "SELECT COUNT(*) FROM room_members WHERE room_id=?"
            " AND state IN ('joined','invited')", (row["id"],)).fetchone()[0]
        return {"id": row["id"], "name": row["name"], "topic": row["topic"],
                "owner_ref": row["owner_ref"], "project_name": row["project_name"],
                "roster_version": row["roster_version"], "created_at": row["created_at"],
                "member_count": count, "last_seq": row["last_seq"],
                "last_message_at": row["last_message_at"],
                "agent_paused": bool(row["agent_paused"]),
                "settings": checked_settings(json.loads(row["settings"] or "{}"))}

    @staticmethod
    def _member_dict(row) -> dict:
        return {"member_ref": row["member_ref"], "kind": row["kind"],
                "display_name": row["display_name"], "role": row["role"],
                "state": row["state"], "joined_at": row["joined_at"],
                "last_read_seq": row["last_read_seq"],
                "roster_seen": row["roster_seen"],
                "muted": bool(row["muted"]), "observer": bool(row["observer"]),
                "binding": json.loads(row["binding"] or "{}")}

    @staticmethod
    def _message_dict(row) -> dict:
        return {"seq": row["seq"], "room_id": row["room_id"],
                "sender_ref": row["sender_ref"], "sender_name": row["sender_name"],
                "kind": row["kind"], "body": row["body"],
                "mentions": json.loads(row["mentions"] or "[]"),
                "reply_to": row["reply_to"], "hop": row["hop"],
                "client_msg_id": row["client_msg_id"],
                "created_at": row["created_at"]}

    def _member_row(self, room_id: str, member_ref: str):
        return self._db.execute(
            "SELECT * FROM room_members WHERE room_id=? AND member_ref=?",
            (room_id, member_ref)).fetchone()

    def _members(self, room_id: str) -> list[dict]:
        rows = self._db.execute(
            "SELECT * FROM room_members WHERE room_id=?"
            " ORDER BY CASE state WHEN 'joined' THEN 0 WHEN 'invited' THEN 1 ELSE 2 END,"
            " joined_at IS NULL, joined_at, member_ref", (room_id,)).fetchall()
        return [self._member_dict(row) for row in rows]

    @staticmethod
    def _is_owner(room, actor: dict) -> bool:
        return actor["member_ref"] in (room["owner_ref"], HUMAN["member_ref"])

    def _require_member(self, room, actor: dict, *, joined: bool = False):
        if actor["member_ref"] == HUMAN["member_ref"]:
            return None  # the human owner acts on any room through REST
        row = self._member_row(room["id"], actor["member_ref"])
        if row is None or row["state"] in ("left", "removed"):
            raise RoomError(403, "not a member of this room")
        if joined and row["state"] != "joined":
            raise RoomError(403, "join the room before sending")
        return row

    # -------------------------------------------------------------- messages
    def _insert_message(self, room, sender: dict, kind: str, body: str, *,
                        mentions=(), reply_to=None, hop=0, client_msg_id="",
                        recipients=None, now=None) -> dict:
        """Insert one message plus its delivery rows. Caller holds the lock
        and a transaction; ``room`` is the pre-insert row."""
        now = time.time() if now is None else now
        seq = room["last_seq"] + 1
        settings = checked_settings(json.loads(room["settings"] or "{}"))
        self._db.execute(
            "INSERT INTO room_messages(room_id,seq,sender_ref,sender_name,kind,body,"
            "mentions,reply_to,hop,client_msg_id,body_hash,created_at)"
            " VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
            (room["id"], seq, sender["member_ref"], sender["display_name"], kind, body,
             json.dumps(list(mentions)), reply_to, hop, client_msg_id,
             hashlib.sha256(body.encode()).hexdigest(), now))
        self._db.execute(
            "UPDATE rooms SET last_seq=?, last_message_at=? WHERE id=?",
            (seq, now, room["id"]))
        if recipients is None:
            recipients = [m for m in self._members(room["id"])
                          if m["state"] == "joined"
                          and m["member_ref"] != sender["member_ref"]
                          and m["kind"] != "human"]
        for member in recipients:
            if member["member_ref"] == sender["member_ref"] or member["kind"] == "human":
                continue
            state = "pending"
            if member.get("muted"):
                state = "skipped"
            elif (settings["mention_only"] and kind == "agent"
                    and member["member_ref"] not in mentions
                    and member["role"] != "owner"):
                state = "skipped"
            self._db.execute(
                "INSERT OR IGNORE INTO room_deliveries(room_id,seq,member_ref,state,"
                "created_at,updated_at) VALUES(?,?,?,?,?,?)",
                (room["id"], seq, member["member_ref"], state, now, now))
        row = self._db.execute(
            "SELECT * FROM room_messages WHERE room_id=? AND seq=?",
            (room["id"], seq)).fetchone()
        return self._message_dict(row)

    def _system(self, room, body: str, *, recipients=None, now=None) -> dict:
        fresh = self._room_row(room["id"])
        return self._insert_message(fresh, SYSTEM, "system", body,
                                    recipients=recipients, now=now)

    def _bump_roster(self, room_id: str) -> None:
        self._db.execute(
            "UPDATE rooms SET roster_version=roster_version+1 WHERE id=?", (room_id,))

    # ----------------------------------------------------------------- rooms
    def create_room(self, actor: dict, name: str, topic: str = "",
                    members=(), project_name: str = "", settings=None,
                    member_state: str = "invited") -> dict:
        actor = _descriptor(actor)
        name = str(name or "").strip()
        if not name or len(name) > 120:
            raise RoomError(422, "room name must be 1-120 characters")
        topic = str(topic or "").strip()[:500]
        project_name = str(project_name or "").strip()[:120]
        invited = []
        seen = {actor["member_ref"]}
        for value in members or ():
            member = _descriptor(value)
            if member["member_ref"] not in seen:
                seen.add(member["member_ref"])
                invited.append(member)
        if actor["kind"] == "ext" and invited:
            raise RoomError(403, "external bots cannot invite others; "
                                 "ask the room owner to add members")
        clean = checked_settings(settings)
        if len(invited) + 1 > clean["max_members"]:
            raise RoomError(409, "room member limit reached")
        room_id = "room_" + secrets.token_hex(6)
        now = time.time()
        with self._lock, self._db:
            self._db.execute(
                "INSERT INTO rooms(id,name,topic,owner_ref,project_name,settings,"
                "created_at) VALUES(?,?,?,?,?,?,?)",
                (room_id, name, topic, actor["member_ref"], project_name,
                 json.dumps(clean), now))
            self._add_member_row(room_id, actor, role="owner", state="joined", now=now)
            for member in invited:
                self._add_member_row(room_id, member, role="member",
                                     state=member_state, now=now)
            if invited:
                self._bump_roster(room_id)
            room = self._room_row(room_id)
            roster = self._members(room_id)
            if invited and member_state == "invited":
                targets = [m for m in roster if m["state"] == "invited"]
                self._system(room, f"{actor['display_name']} 创建了聊天室「{name}」"
                                   f"{('：' + topic) if topic else ''}，邀请你加入。"
                                   f"用 join_room(room={room_id}) 加入，"
                                   f"room_members(room={room_id}) 看名册。",
                             recipients=targets, now=now)
            return {"room": self._room_dict(self._room_row(room_id)),
                    "members": self._members(room_id)}

    def _add_member_row(self, room_id, member, *, role, state, now):
        self._db.execute(
            "INSERT INTO room_members(room_id,member_ref,kind,display_name,role,state,"
            "binding,joined_at) VALUES(?,?,?,?,?,?,?,?)"
            " ON CONFLICT(room_id,member_ref) DO UPDATE SET kind=excluded.kind,"
            " display_name=excluded.display_name, role=excluded.role,"
            " state=excluded.state, binding=excluded.binding,"
            " joined_at=CASE WHEN excluded.state='joined' THEN excluded.joined_at"
            " ELSE room_members.joined_at END",
            (room_id, member["member_ref"], member["kind"], member["display_name"],
             role, state, json.dumps(member["binding"]),
             now if state == "joined" else None))

    def list_rooms(self, actor: dict | None = None) -> dict:
        with self._lock:
            rows = self._db.execute(
                "SELECT * FROM rooms WHERE archived=0 ORDER BY created_at").fetchall()
            if actor is not None and actor["member_ref"] != HUMAN["member_ref"]:
                mine = {row[0] for row in self._db.execute(
                    "SELECT room_id FROM room_members WHERE member_ref=?"
                    " AND state IN ('joined','invited')", (actor["member_ref"],))}
                rows = [row for row in rows if row["id"] in mine]
            return {"rooms": [self._room_dict(row) for row in rows]}

    def get_room(self, room_id: str, actor: dict | None = None) -> dict:
        with self._lock:
            room = self._room_row(room_id)
            if actor is not None:
                self._require_member(room, _descriptor(actor))
            return {"room": self._room_dict(room), "members": self._members(room_id)}

    def patch_room(self, room_id: str, *, name=None, topic=None, settings=None) -> dict:
        with self._lock, self._db:
            room = self._room_row(room_id)
            updates, values = [], []
            if name is not None:
                name = str(name).strip()
                if not name or len(name) > 120:
                    raise RoomError(422, "room name must be 1-120 characters")
                updates.append("name=?")
                values.append(name)
            if topic is not None:
                updates.append("topic=?")
                values.append(str(topic).strip()[:500])
            if settings is not None:
                merged = checked_settings(
                    settings, checked_settings(json.loads(room["settings"] or "{}")))
                updates.append("settings=?")
                values.append(json.dumps(merged))
            if updates:
                self._db.execute(
                    f"UPDATE rooms SET {', '.join(updates)} WHERE id=?",
                    (*values, room_id))
            return {"room": self._room_dict(self._room_row(room_id))}

    def archive_room(self, room_id: str) -> dict:
        now = time.time()
        with self._lock, self._db:
            self._room_row(room_id)
            self._db.execute("UPDATE rooms SET archived=1 WHERE id=?", (room_id,))
            self._db.execute(
                "UPDATE room_deliveries SET state='skipped', updated_at=?"
                " WHERE room_id=? AND state IN ('pending','dispatching')",
                (now, room_id))
            return {"ok": True}

    # --------------------------------------------------------------- members
    def assert_can_add(self, room_id: str, actor: dict) -> None:
        """Pre-check before side effects (creating a harness session)."""
        actor = _descriptor(actor)
        with self._lock:
            room = self._room_row(room_id)
            if actor["kind"] == "ext":
                raise RoomError(403, "external bots cannot invite others")
            if not self._is_owner(room, actor):
                raise RoomError(403, "only the room owner can add members")
            settings = checked_settings(json.loads(room["settings"] or "{}"))
            count = self._db.execute(
                "SELECT COUNT(*) FROM room_members WHERE room_id=?"
                " AND state IN ('joined','invited')", (room_id,)).fetchone()[0]
            if count >= settings["max_members"]:
                raise RoomError(409, "room member limit reached")

    def add_member(self, room_id: str, actor: dict, target: dict, *,
                   state: str = "invited") -> dict:
        actor, target = _descriptor(actor), _descriptor(target)
        now = time.time()
        with self._lock, self._db:
            room = self._room_row(room_id)
            if actor["kind"] == "ext":
                raise RoomError(403, "external bots cannot invite others")
            if not self._is_owner(room, actor):
                raise RoomError(403, "only the room owner can invite members")
            existing = self._member_row(room_id, target["member_ref"])
            if existing and existing["state"] in ("joined", "invited") \
                    and (existing["state"] == "joined" or state == "invited"):
                return {"member": self._member_dict(existing)}
            settings = checked_settings(json.loads(room["settings"] or "{}"))
            count = self._db.execute(
                "SELECT COUNT(*) FROM room_members WHERE room_id=?"
                " AND state IN ('joined','invited')", (room_id,)).fetchone()[0]
            if (not existing or existing["state"] in ("left", "removed")) \
                    and count >= settings["max_members"]:
                raise RoomError(409, "room member limit reached")
            role = "owner" if target["member_ref"] == room["owner_ref"] else "member"
            self._add_member_row(room_id, target, role=role, state=state, now=now)
            self._bump_roster(room_id)
            member = self._member_dict(self._member_row(room_id, target["member_ref"]))
            if state == "invited":
                self._system(
                    self._room_row(room_id),
                    f"{actor['display_name']} 邀请你加入聊天室「{room['name']}」"
                    f"{('：' + room['topic']) if room['topic'] else ''}。"
                    f"用 join_room(room={room_id}) 加入，"
                    f"room_members(room={room_id}) 看名册。",
                    recipients=[member], now=now)
            else:
                self._system(self._room_row(room_id),
                             f"{target['display_name']} 加入了聊天室。",
                             recipients=[m for m in self._members(room_id)
                                         if m["state"] == "joined"
                                         and m["member_ref"] != target["member_ref"]],
                             now=now)
            return {"member": member}

    def join_room(self, room_id: str, actor: dict) -> dict:
        actor = _descriptor(actor)
        now = time.time()
        with self._lock, self._db:
            room = self._room_row(room_id)
            row = self._member_row(room_id, actor["member_ref"])
            if row is None or row["state"] in ("left", "removed"):
                raise RoomError(403, "join is invite-only; ask the owner to invite you")
            if row["state"] == "joined":
                return {"room": self._room_dict(room),
                        "member": self._member_dict(row),
                        "members": self._members(room_id)}
            # Refresh the binding snapshot: the pane may have restarted
            # between invite and join, and delivery must pin the live one.
            self._add_member_row(room_id, actor, role=row["role"],
                                 state="joined", now=now)
            self._bump_roster(room_id)
            self._system(self._room_row(room_id),
                         f"{actor['display_name']} 加入了聊天室。",
                         recipients=[m for m in self._members(room_id)
                                     if m["state"] == "joined"
                                     and m["member_ref"] != actor["member_ref"]],
                         now=now)
            return {"room": self._room_dict(self._room_row(room_id)),
                    "member": self._member_dict(
                        self._member_row(room_id, actor["member_ref"])),
                    "members": self._members(room_id)}

    def leave_room(self, room_id: str, actor: dict) -> dict:
        actor = _descriptor(actor)
        now = time.time()
        with self._lock, self._db:
            room = self._room_row(room_id)
            if actor["member_ref"] == room["owner_ref"]:
                raise RoomError(409, "the owner cannot leave; archive the room instead")
            row = self._member_row(room_id, actor["member_ref"])
            if row is None or row["state"] in ("left", "removed"):
                raise RoomError(403, "not a member of this room")
            self._db.execute(
                "UPDATE room_members SET state='left' WHERE room_id=? AND member_ref=?",
                (room_id, actor["member_ref"]))
            self._skip_pending(room_id, actor["member_ref"], now)
            self._bump_roster(room_id)
            self._system(self._room_row(room_id),
                         f"{row['display_name']} 离开了聊天室。", now=now)
            return {"ok": True}

    def remove_member(self, room_id: str, actor: dict, member_ref: str) -> dict:
        actor = _descriptor(actor)
        now = time.time()
        with self._lock, self._db:
            room = self._room_row(room_id)
            if not self._is_owner(room, actor):
                raise RoomError(403, "only the room owner can remove members")
            if member_ref == room["owner_ref"]:
                raise RoomError(409, "the room owner cannot be removed")
            row = self._member_row(room_id, member_ref)
            if row is None or row["state"] in ("left", "removed"):
                raise RoomError(404, "no such member")
            self._db.execute(
                "UPDATE room_members SET state='removed'"
                " WHERE room_id=? AND member_ref=?", (room_id, member_ref))
            self._skip_pending(room_id, member_ref, now)
            self._bump_roster(room_id)
            self._system(self._room_row(room_id),
                         f"{row['display_name']} 被移出聊天室。", now=now)
            return {"ok": True}

    def _skip_pending(self, room_id, member_ref, now):
        self._db.execute(
            "UPDATE room_deliveries SET state='skipped', updated_at=?"
            " WHERE room_id=? AND member_ref=? AND state='pending'",
            (now, room_id, member_ref))

    def members(self, room_id: str, actor: dict) -> dict:
        with self._lock:
            room = self._room_row(room_id)
            self._require_member(room, _descriptor(actor))
            return {"room": self._room_dict(room), "members": self._members(room_id)}

    def find_member(self, room_id: str, text: str) -> dict | None:
        """Match a member by ref, display name or binding handle -- works
        even when the pane itself is gone (removal, mentions)."""
        text = str(text or "").strip()
        with self._lock:
            self._room_row(room_id)
            for member in self._members(room_id):
                handle = str(member["binding"].get("handle") or "")
                if text in (member["member_ref"], member["display_name"], handle):
                    return member
            return None

    # -------------------------------------------------------------- sending
    def send(self, room_id: str, actor: dict, text: str, *,
             mentions=(), reply_to=None, client_msg_id="") -> dict:
        actor = _descriptor(actor)
        body = str(text or "").strip()
        if not body:
            raise RoomError(422, "text must not be empty")
        if len(body) > MAX_BODY:
            raise RoomError(422, f"text is longer than {MAX_BODY} characters")
        client_msg_id = str(client_msg_id or "").strip()[:128]
        if reply_to is not None and (type(reply_to) is not int or reply_to < 1):
            raise RoomError(422, "reply_to must be a positive message seq")
        mention_refs = []
        for value in mentions or ():
            ref = str(value or "").strip()
            if ref and ref not in mention_refs:
                mention_refs.append(ref)
        now = time.time()
        with self._lock, self._db:
            room = self._room_row(room_id)
            settings = checked_settings(json.loads(room["settings"] or "{}"))
            if actor["member_ref"] == HUMAN["member_ref"]:
                # The human joining the conversation becomes a roster member
                # so agents can see who else is in the room.
                existing = self._member_row(room_id, HUMAN["member_ref"])
                if existing is None or existing["state"] in ("left", "removed"):
                    self._add_member_row(room_id, HUMAN, role="owner",
                                         state="joined", now=now)
                    self._bump_roster(room_id)
                    room = self._room_row(room_id)
                kind = "human"
            else:
                row = self._require_member(room, actor, joined=True)
                if row["observer"]:
                    raise RoomError(403, "observers cannot send")
                kind = "agent"
                # Keep the roster display/binding fresh from the live caller.
                if row["display_name"] != actor["display_name"] or actor["binding"]:
                    self._db.execute(
                        "UPDATE room_members SET display_name=?, binding=?"
                        " WHERE room_id=? AND member_ref=?",
                        (actor["display_name"], json.dumps(actor["binding"]),
                         room_id, actor["member_ref"]))
            if client_msg_id:
                prior = self._db.execute(
                    "SELECT * FROM room_messages WHERE room_id=? AND sender_ref=?"
                    " AND client_msg_id=?",
                    (room_id, actor["member_ref"], client_msg_id)).fetchone()
                if prior:
                    return {"message": self._message_dict(prior), "duplicate": True}
            members = {m["member_ref"]: m for m in self._members(room_id)}
            for ref in mention_refs:
                if ref == HUMAN["member_ref"]:
                    continue  # mentioning the human never needs a roster row
                if ref not in members or members[ref]["state"] != "joined":
                    raise RoomError(422, f"mentioned target is not a joined member: {ref}")
            parent = None
            if reply_to is not None:
                parent = self._db.execute(
                    "SELECT * FROM room_messages WHERE room_id=? AND seq=?",
                    (room_id, reply_to)).fetchone()
                if parent is None:
                    raise RoomError(422, "reply_to does not exist in this room")
            if kind == "agent":
                recent = self._db.execute(
                    "SELECT COUNT(*) FROM room_messages WHERE room_id=?"
                    " AND sender_ref=? AND kind='agent' AND created_at>?",
                    (room_id, actor["member_ref"], now - 60)).fetchone()[0]
                if recent >= settings["rate_per_min"]:
                    raise RoomError(429, "room rate limit reached; wait a minute")
                digest = hashlib.sha256(body.encode()).hexdigest()
                twin = self._db.execute(
                    "SELECT * FROM room_messages WHERE room_id=? AND sender_ref=?"
                    " AND body_hash=? AND created_at>? ORDER BY seq DESC LIMIT 1",
                    (room_id, actor["member_ref"], digest, now - DEDUPE_WINDOW)).fetchone()
                if twin:
                    return {"message": self._message_dict(twin), "duplicate": True}
                if parent is not None:
                    hop = parent["hop"] + 1
                else:
                    last = self._db.execute(
                        "SELECT * FROM room_messages WHERE room_id=? AND kind!='system'"
                        " ORDER BY seq DESC LIMIT 1", (room_id,)).fetchone()
                    if last is None or last["sender_ref"] == actor["member_ref"]:
                        hop = last["hop"] if last else 1
                    else:
                        hop = last["hop"] + 1
                if hop > settings["hop_limit"]:
                    raise RoomError(
                        429, f"hop limit {settings['hop_limit']} reached; "
                             "a human message or a fresh thread resets the chain")
            else:
                hop = 0
            message = self._insert_message(
                room, actor, kind, body, mentions=mention_refs,
                reply_to=reply_to, hop=hop, client_msg_id=client_msg_id, now=now)
            if kind == "human":
                self._db.execute(
                    "UPDATE rooms SET agent_streak=0, agent_paused=0 WHERE id=?",
                    (room_id,))
            elif kind == "agent":
                streak = room["agent_streak"] + 1
                paused = bool(room["agent_paused"])
                trip = streak > settings["agent_streak_limit"] and not paused
                self._db.execute(
                    "UPDATE rooms SET agent_streak=?, agent_paused=? WHERE id=?",
                    (streak, 1 if paused or trip else 0, room_id))
                if trip:
                    self._system(
                        self._room_row(room_id),
                        f"已连续 {settings['agent_streak_limit']} 条 agent 消息没有人类参与，"
                        "暂停 agent 之间的投递（消息仍记录，可用 room_read 查看）。"
                        "人类在聊天室发言后恢复。", now=now)
            self._db.execute(
                "UPDATE room_members SET last_read_seq=MAX(last_read_seq,?)"
                " WHERE room_id=? AND member_ref=?",
                (message["seq"], room_id, actor["member_ref"]))
            return {"message": message}

    def read(self, room_id: str, actor: dict, *, after_seq: int = 0,
             limit: int = 100) -> dict:
        actor = _descriptor(actor)
        after_seq = max(0, int(after_seq or 0))
        limit = max(1, min(int(limit or 100), 500))
        with self._lock, self._db:
            room = self._room_row(room_id)
            self._require_member(room, actor)
            rows = self._db.execute(
                "SELECT * FROM room_messages WHERE room_id=? AND seq>?"
                " ORDER BY seq LIMIT ?", (room_id, after_seq, limit)).fetchall()
            messages = [self._message_dict(row) for row in rows]
            if messages and actor["member_ref"] != HUMAN["member_ref"]:
                self._db.execute(
                    "UPDATE room_members SET last_read_seq=MAX(last_read_seq,?)"
                    " WHERE room_id=? AND member_ref=?",
                    (messages[-1]["seq"], room_id, actor["member_ref"]))
            return {"messages": messages, "last_seq": room["last_seq"]}

    # ------------------------------------------------------------- delivery
    def pending_batches(self, now: float | None = None) -> list[dict]:
        """Per-(room, member) FIFO heads that are due, backlog merged.

        While a room's agent circuit is tripped, agent-origin deliveries
        stay pending; human/system notices still go out (they may jump the
        queue -- the pause notice itself must arrive).
        """
        now = time.time() if now is None else now
        with self._lock:
            rows = self._db.execute(
                "SELECT d.id AS delivery_id, d.room_id, d.seq, d.member_ref,"
                " m.kind AS message_kind FROM room_deliveries d"
                " JOIN room_messages m ON m.room_id=d.room_id AND m.seq=d.seq"
                " JOIN rooms r ON r.id=d.room_id AND r.archived=0"
                " WHERE d.state='pending' AND d.next_at<=?"
                " ORDER BY d.room_id, d.member_ref, d.seq", (now,)).fetchall()
            groups: dict[tuple, list] = {}
            for row in rows:
                groups.setdefault((row["room_id"], row["member_ref"]), []).append(row)
            batches = []
            for (room_id, member_ref), items in groups.items():
                room = self._room_row(room_id)
                if room["agent_paused"]:
                    items = [item for item in items
                             if item["message_kind"] != "agent"]
                    if not items:
                        continue
                head = items[:DIGEST_LIMIT]
                member_row = self._member_row(room_id, member_ref)
                if member_row is None:
                    continue
                member = self._member_dict(member_row)
                if member["state"] not in ("joined", "invited"):
                    continue
                messages = []
                for item in head:
                    row = self._db.execute(
                        "SELECT * FROM room_messages WHERE room_id=? AND seq=?",
                        (room_id, item["seq"])).fetchone()
                    messages.append(self._message_dict(row))
                batches.append({
                    "room": self._room_dict(room), "member": member,
                    "members": self._members(room_id), "messages": messages,
                    "delivery_ids": [item["delivery_id"] for item in head]})
            return batches

    def claim(self, delivery_ids) -> bool:
        now = time.time()
        with self._lock, self._db:
            marks = ",".join("?" * len(delivery_ids))
            pending = self._db.execute(
                f"SELECT COUNT(*) FROM room_deliveries"
                f" WHERE id IN ({marks}) AND state='pending'",
                delivery_ids).fetchone()[0]
            if pending != len(delivery_ids):
                return False  # another dispatcher took (part of) this batch
            self._db.execute(
                f"UPDATE room_deliveries SET state='dispatching', attempts=attempts+1,"
                f" updated_at=? WHERE id IN ({marks}) AND state='pending'",
                (now, *delivery_ids))
            return True

    def settle(self, batch: dict, state: str, *, error: str = "",
               delay: float = 0.0) -> None:
        now = time.time()
        with self._lock, self._db:
            marks = ",".join("?" * len(batch["delivery_ids"]))
            self._db.execute(
                f"UPDATE room_deliveries SET state=?, error=?, next_at=?, updated_at=?"
                f" WHERE id IN ({marks})",
                (state, error[:300], now + delay, now, *batch["delivery_ids"]))
            if state == "submitted":
                self._db.execute(
                    "UPDATE room_members SET roster_seen=?,"
                    " last_read_seq=MAX(last_read_seq,?)"
                    " WHERE room_id=? AND member_ref=?",
                    (batch["room"]["roster_version"],
                     max(m["seq"] for m in batch["messages"]),
                     batch["room"]["id"], batch["member"]["member_ref"]))

    def deliveries(self, room_id: str) -> list[dict]:
        with self._lock:
            rows = self._db.execute(
                "SELECT * FROM room_deliveries WHERE room_id=? ORDER BY seq, member_ref",
                (room_id,)).fetchall()
            return [dict(row) for row in rows]


def _clean(value: str) -> str:
    return str(value or "").replace('"', "'").replace("\n", " ")[:120]


def envelope(room: dict, member: dict, members: list[dict],
             messages: list[dict]) -> str:
    """The typed wake-up a member receives. Explicit reply only: the footer
    tells the member to answer through room_send or not at all."""
    by_ref = {m["member_ref"]: m for m in members}
    lines = []
    if member.get("roster_seen", 0) < room["roster_version"]:
        roster = ", ".join(
            f"{m['display_name']}[{m['member_ref']}]"
            + ("(owner)" if m["role"] == "owner" else "")
            + ("(invited)" if m["state"] == "invited" else "")
            for m in members if m["state"] in ("joined", "invited"))
        lines.append(f"[成员名册 v{room['roster_version']}: {roster}]")
    for message in messages:
        mentions = ",".join(
            by_ref.get(ref, {}).get("display_name", ref)
            for ref in message["mentions"]) or "-"
        reply = message["reply_to"] if message["reply_to"] is not None else "-"
        lines.append(
            f"[TMUXWEB_ROOM room={room['id']} name=\"{_clean(room['name'])}\""
            f" seq={message['seq']} from={message['sender_name']}"
            f" mentions={mentions} reply_to={reply}]")
        lines.append(message["body"])
    if len(messages) > 1:
        lines.insert(1 if lines and lines[0].startswith("[成员名册") else 0,
                     f"[积压 {len(messages)} 条聊天室消息合并投递，按 seq 顺序]")
    lines.append(f"[回复请用 room_send(room={room['id']})，无补充不要回复]")
    return "\n".join(lines)


class RoomDispatcher:
    """Drains the outbox. ``deliver(room, member, messages, text)`` raises
    DeliveryDefer / DeliveryUncertain / DeliveryFailed, or returns."""

    def __init__(self, store: RoomStore, deliver, locks: dict, *,
                 audit=None, poll: float = 1.0):
        self.store = store
        self.deliver = deliver
        self.locks = locks
        self.audit = audit
        self.poll = poll
        self.wake = asyncio.Event()
        self._tasks: set = set()

    def notify(self) -> None:
        self.wake.set()

    async def _dispatch(self, batch: dict) -> str:
        member = batch["member"]
        # Share the relay lock with ask/send so a room envelope never lands
        # in the middle of another relay exchange with the same pane.
        lock = self.locks.setdefault(member["member_ref"], asyncio.Lock())
        if lock.locked():
            return "deferred"
        async with lock:
            if not await asyncio.to_thread(self.store.claim, batch["delivery_ids"]):
                return "skipped"
            text = envelope(batch["room"], member, batch["members"],
                            batch["messages"])
            state, error, delay = "submitted", "", 0.0
            try:
                await self.deliver(batch["room"], member, batch["messages"], text)
            except DeliveryDefer as exc:
                state, error, delay = "pending", str(exc), exc.delay
            except DeliveryUncertain as exc:
                state, error = "uncertain", str(exc)
            except DeliveryFailed as exc:
                state, error = "failed", str(exc)
            except Exception as exc:  # noqa: BLE001 - outcome unknown, do not resend
                state, error = "uncertain", f"{type(exc).__name__}: {exc}"
            await asyncio.to_thread(self.store.settle, batch, state,
                                    error=error, delay=delay)
            if self.audit is not None:
                try:
                    self.audit(batch, state, text)
                except Exception:  # noqa: BLE001 - audit must not break delivery
                    pass
            return state

    async def run_once(self) -> list[str]:
        batches = await asyncio.to_thread(self.store.pending_batches)
        return [await self._dispatch(batch) for batch in batches]

    async def loop(self) -> None:
        while True:
            try:
                batches = await asyncio.to_thread(self.store.pending_batches)
                for batch in batches:
                    key = (batch["room"]["id"], batch["member"]["member_ref"])
                    if any(getattr(task, "_room_key", None) == key
                           for task in self._tasks):
                        continue
                    task = asyncio.create_task(self._dispatch(batch))
                    task._room_key = key
                    self._tasks.add(task)
                    task.add_done_callback(self._tasks.discard)
            except Exception:  # noqa: BLE001 - the loop must survive a bad row
                pass
            try:
                await asyncio.wait_for(self.wake.wait(), self.poll)
            except asyncio.TimeoutError:
                pass
            self.wake.clear()
