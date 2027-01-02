"""Chat rooms: server-held roster, message log and delivery outbox.

Phase 1 trust model (PR1, target 0.226.0 after tabs):

* The authenticated human owner acts through REST.
* A live harness pane (including a Bot chat bound to one specific pane)
  acts only with a revocable, server-bound ``twroom_`` grant.  The grant
  binds one room, one canonical member (pane pid / session / bot_chat
  snapshot) and a set of permitted ops; only its SHA-256 hash is stored.
  A ``caller`` string merely names a target -- it is never identity, and
  the shared server token / anonymous / unrelated credentials (external
  bot, Muse/DSH sender, child-relay) cannot call room tools.  Those
  member kinds are deferred and refused explicitly, with no half-open
  path.
* Invitations are required.  Roles owner/coordinator/member/observer are
  enforced here, server-side, on every read and write: coordinators may
  invite/remove (member/observer only), use ``@all`` and -- when the
  owner-issued grant carries the ``create_harness`` op and the room's
  harness limits allow it -- create harness sessions; members send and
  read; observers only read.

Wake is explicit-mention only: ``room_send`` without mentions is a silent
note (stored, ``wake=false``, no delivery rows); mentions wake only the
mentioned joined members; ``@all`` is owner/coordinator/human only.
Sender and observers are never woken.

Delivery is an outbox: ``room_send`` writes the message and one delivery
row per woken recipient in a single transaction and returns the seq
immediately.  A dispatcher drains per-recipient FIFO heads, merges a
backlog into one digest envelope, defers busy/not-ready members with
bounded backoff, re-checks the binding before dispatch, and never
blindly resends an ``uncertain`` delivery -- that stops the recipient's
queue until an owner/coordinator resolves it manually (retry/skip).
Every message is preserved in the log whatever its delivery state.
"""
from __future__ import annotations

import asyncio
import hashlib
import shlex
import json
import os
import re
import secrets
import sqlite3
import tempfile
from pathlib import Path
import threading
import time

MAX_BODY = 20000
MAX_MEMBERS = 32
DEDUPE_WINDOW = 30.0
DIGEST_LIMIT = 8
CONTEXT_WINDOW = 32
CONTEXT_ROWS = 12
CONTEXT_CHARS = 4096
DIRECT_BYTES = 12 * 1024
MAX_DELIVERY_ATTEMPTS = 60
HARNESS_READY_GRACE = 120.0

GRANT_PREFIX = "twroom_"
GRANT_OPS = frozenset({
    "read", "send", "join", "leave", "invite", "remove", "resolve",
    "create_room", "create_harness",
})
# MCP room tool -> grant op it requires.  Exactly eight room tools exist;
# there is no room_create_harness tool (create_session + room_invite).
TOOL_OPS = {
    "list_rooms": "read",
    "create_room": "create_room",
    "join_room": "join",
    "leave_room": "leave",
    "room_invite": "invite",
    "room_members": "read",
    "room_send": "send",
    "room_read": "read",
}
ROOM_TOOLS = tuple(TOOL_OPS)
ROLES = ("owner", "coordinator", "member", "observer")
DEFERRED_KINDS = frozenset({"ext", "muse", "dsh"})
SHELL_PROVIDERS = frozenset({"", "pane", "shell", "zsh", "bash", "sh", "fish",
                             "dash", "ksh", "tcsh", "csh", "nu", "pwsh"})
DEFERRED_DETAIL = ("external bots, Muse/DSH senders and child-relay "
                   "credentials are deferred in chat-room phase 1; only the "
                   "authenticated human owner and live harness panes with a "
                   "twroom_ grant may use rooms")
_BINDING_KEYS = ("handle", "host", "machine", "pane_pid", "session",
                 "provider", "command", "path", "bot_chat",
                 "conversation_id")


def _env_list(name: str, fallback: list[str]) -> list[str]:
    raw = os.environ.get(name)
    if raw is None:
        return list(fallback)
    return [item.strip() for item in raw.split(",") if item.strip()]


def default_harness_limits() -> dict:
    """Conservative defaults; the human owner widens them per room via
    settings.harness_limits or server-wide via env.  An empty workspace
    list means only the server default workspace / a Bot chat home."""
    try:
        max_creations = int(os.environ.get(
            "TMUX_WEB_ROOM_HARNESS_MAX_CREATIONS") or 4)
    except ValueError:
        max_creations = 4
    return {
        "hosts": _env_list("TMUX_WEB_ROOM_HARNESS_HOSTS", ["localhost"]),
        "workspaces": _env_list("TMUX_WEB_ROOM_HARNESS_WORKSPACES", []),
        "agents": [a.lower() for a in _env_list(
            "TMUX_WEB_ROOM_HARNESS_AGENTS",
            ["codex", "claude", "kimi", "hermes", "agy"])],
        "max_creations": max(1, min(max_creations, 100)),
    }


def default_settings() -> dict:
    return {
        "hop_limit": 8,
        "rate_per_min": 6,
        # Wake is always explicit-mention in phase 1; the key is kept so
        # stored settings and older clients round-trip, normalized to True.
        "mention_only": True,
        "max_members": MAX_MEMBERS,
        "agent_streak_limit": 12,
        "harness_limits": default_harness_limits(),
    }


DEFAULT_SETTINGS = default_settings()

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
CREATE TABLE IF NOT EXISTS room_bot_chats(
 room_id TEXT NOT NULL, host TEXT NOT NULL, bot_id TEXT NOT NULL,
 chat_id TEXT NOT NULL UNIQUE, scope TEXT NOT NULL, request_key TEXT NOT NULL,
 PRIMARY KEY(room_id,host,bot_id));
CREATE TABLE IF NOT EXISTS room_avatars(
 scope TEXT NOT NULL, subject TEXT NOT NULL, avatar TEXT NOT NULL,
 PRIMARY KEY(scope,subject));
CREATE TABLE IF NOT EXISTS room_files(
 id TEXT PRIMARY KEY, room_id TEXT NOT NULL, name TEXT NOT NULL, size INTEGER NOT NULL,
 sha256 TEXT NOT NULL, created REAL NOT NULL, seq INTEGER);
CREATE INDEX IF NOT EXISTS room_file_page ON room_files(room_id,seq);
CREATE INDEX IF NOT EXISTS room_file_expiry ON room_files(created) WHERE seq IS NULL;
CREATE TABLE IF NOT EXISTS room_messages(
 room_id TEXT NOT NULL, seq INTEGER NOT NULL, sender_ref TEXT NOT NULL,
 sender_name TEXT NOT NULL, kind TEXT NOT NULL, body TEXT NOT NULL,
 mentions TEXT NOT NULL DEFAULT '[]', reply_to INTEGER, hop INTEGER NOT NULL DEFAULT 0,
 client_msg_id TEXT NOT NULL DEFAULT '', body_hash TEXT NOT NULL DEFAULT '',
 wake INTEGER NOT NULL DEFAULT 1,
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
CREATE TABLE IF NOT EXISTS room_grants(
 id TEXT PRIMARY KEY, room_id TEXT NOT NULL, member_ref TEXT NOT NULL,
 token_hash TEXT NOT NULL UNIQUE, ops TEXT NOT NULL DEFAULT '[]',
 binding TEXT NOT NULL DEFAULT '{}', created_at REAL NOT NULL,
 revoked_at REAL, last_used_at REAL);
CREATE INDEX IF NOT EXISTS room_grants_room ON room_grants(room_id, member_ref);
CREATE TABLE IF NOT EXISTS room_harness_creations(
 id INTEGER PRIMARY KEY AUTOINCREMENT, room_id TEXT NOT NULL,
 grant_id TEXT NOT NULL DEFAULT '', member_ref TEXT NOT NULL,
 pane_ref TEXT NOT NULL DEFAULT '', host TEXT NOT NULL DEFAULT '',
 workspace TEXT NOT NULL DEFAULT '', harness TEXT NOT NULL DEFAULT '',
 idempotency_key TEXT NOT NULL DEFAULT '', scope TEXT NOT NULL DEFAULT '',
 state TEXT NOT NULL DEFAULT 'created', created_at REAL NOT NULL,
 updated_at REAL NOT NULL DEFAULT 0);
CREATE TABLE IF NOT EXISTS session_idempotency(
 key TEXT NOT NULL, fingerprint TEXT NOT NULL, result TEXT NOT NULL,
 grant_id TEXT NOT NULL DEFAULT '', room_id TEXT NOT NULL DEFAULT '',
 scope TEXT NOT NULL DEFAULT '', state TEXT NOT NULL DEFAULT 'created',
 name TEXT NOT NULL DEFAULT '', created_at REAL NOT NULL,
 updated_at REAL NOT NULL DEFAULT 0, PRIMARY KEY(scope, key));
"""


class RoomError(Exception):
    def __init__(self, status: int, detail: str):
        super().__init__(detail)
        self.status = status
        self.detail = detail


class DeliveryDefer(Exception):
    """Recipient busy/not ready right now; retry after ``delay`` seconds."""

    def __init__(self, delay: float = 5.0, detail: str = "busy"):
        super().__init__(detail)
        self.delay = delay


class DeliveryUncertain(Exception):
    """The paste may have landed; never resend blindly."""


class DeliveryFailed(Exception):
    """Binding changed or recipient gone; retrying cannot help."""


def _checked_harness_limits(values, base: dict) -> dict:
    limits = {key: (list(value) if isinstance(value, list) else value)
              for key, value in base.items()}
    if values is None:
        return limits
    if not isinstance(values, dict):
        raise RoomError(422, "settings.harness_limits must be an object")
    for key, value in values.items():
        if key in ("hosts", "agents"):
            if not isinstance(value, list) or len(value) > 16 or any(
                    not isinstance(item, str) or not item.strip()
                    or len(item) > 64 for item in value):
                raise RoomError(422, f"settings.harness_limits.{key} must be "
                                     "a list of up to 16 names")
            limits[key] = [item.strip().lower() if key == "agents"
                           else item.strip() for item in value]
        elif key == "workspaces":
            if not isinstance(value, list) or len(value) > 16 or any(
                    not isinstance(item, str) or not os.path.isabs(item)
                    or len(item) > 4096 for item in value):
                raise RoomError(422, "settings.harness_limits.workspaces must "
                                     "be a list of up to 16 absolute paths")
            limits[key] = [os.path.normpath(item) for item in value]
        elif key == "max_creations":
            if type(value) is not int or not 1 <= value <= 100:
                raise RoomError(422, "settings.harness_limits.max_creations "
                                     "must be an integer 1-100")
            limits[key] = value
        else:
            raise RoomError(422, f"unknown harness limit: {key}")
    return limits


def checked_settings(values, base=None) -> dict:
    settings = default_settings() if base is None else {
        **default_settings(), **base}
    settings["harness_limits"] = _checked_harness_limits(
        settings.get("harness_limits"), default_harness_limits()) \
        if isinstance(settings.get("harness_limits"), dict) \
        else default_harness_limits()
    if values is None:
        settings["mention_only"] = True
        return settings
    if not isinstance(values, dict):
        raise RoomError(422, "settings must be an object")
    ranges = {"hop_limit": (1, 8), "rate_per_min": (1, 6),
              "max_members": (2, MAX_MEMBERS), "agent_streak_limit": (2, 12)}
    for key, value in values.items():
        if key == "mention_only":
            if type(value) is not bool:
                raise RoomError(422, "settings.mention_only must be a boolean")
            settings[key] = True  # explicit-mention wake is not optional
        elif key == "harness_limits":
            settings[key] = _checked_harness_limits(
                value, settings["harness_limits"])
        elif key in ranges:
            low, high = ranges[key]
            if type(value) is not int or not low <= value <= high:
                raise RoomError(422, f"settings.{key} must be an integer {low}-{high}")
            settings[key] = value
        else:
            raise RoomError(422, f"unknown room setting: {key}")
    settings["mention_only"] = True
    return settings


def check_harness_limits(settings: dict, *, hosts, workspace: str,
                         agent: str, creations: int,
                         workspace_lexical: bool = False) -> None:
    """Owner-configured bounds for coordinator/human harness creation.

    ``hosts`` carries the single canonical execution host (the caller
    resolves aliases first, and canonicalizes the configured list the
    same way): an alias that merely *names* an authorized host while
    executing elsewhere must not pass.  ``workspace_lexical`` is for a
    workspace on a remote execution host, where local realpath would
    resolve the wrong machine's symlinks; the path is then checked
    lexically against the authorized roots (which are paths on that
    host)."""
    limits = settings["harness_limits"]
    candidates = {str(host or "").strip() for host in hosts if str(host or "").strip()}
    if not candidates & set(limits["hosts"]):
        raise RoomError(403, "harness host is outside the room's authorized "
                             f"hosts {limits['hosts']}")
    if agent.strip().lower() not in limits["agents"]:
        raise RoomError(403, "harness is outside the room's authorized "
                             f"agents {limits['agents']}")
    workspace = str(workspace or "").strip()
    if workspace:
        if not os.path.isabs(workspace):
            raise RoomError(422, "harness workspace must be an absolute path")
        if workspace_lexical:
            real = os.path.normpath(workspace)
            roots = [os.path.normpath(root) for root in limits["workspaces"]]
        else:
            real = os.path.realpath(workspace)
            roots = [os.path.realpath(root) for root in limits["workspaces"]]
        allowed = any(
            os.path.commonpath([real, root]) == root for root in roots)
        if not allowed:
            raise RoomError(403, "harness workspace is outside the room's "
                                 "authorized workspaces; the owner must add "
                                 "it to settings.harness_limits.workspaces")
    if creations >= limits["max_creations"]:
        raise RoomError(429, "room harness creation limit reached "
                             f"({limits['max_creations']}); the owner must "
                             "raise settings.harness_limits.max_creations")


def _descriptor(value) -> dict:
    if not isinstance(value, dict) or not str(value.get("member_ref") or "").strip():
        raise RoomError(422, "member target is required")
    ref = str(value["member_ref"]).strip()
    kind = str(value.get("kind") or "pane")
    if kind in DEFERRED_KINDS or ref.startswith(("ext:", "muse:", "dsh:")):
        raise RoomError(403, DEFERRED_DETAIL)
    if kind not in ("pane", "human", "system"):
        raise RoomError(422, f"unknown member kind: {kind}")
    raw_binding = value.get("binding") or {}
    if not isinstance(raw_binding, dict):
        raise RoomError(422, "member binding must be an object")
    binding = {key: str(raw_binding[key])[:512] for key in _BINDING_KEYS
               if raw_binding.get(key) not in (None, "")}
    result = {"member_ref": ref, "kind": kind,
              "display_name": str(value.get("display_name") or ref)[:120],
              "binding": binding}
    if value.get("role") is not None:
        if value["role"] not in ROLES:
            raise RoomError(422, f"role must be one of {', '.join(ROLES)}")
        result["role"] = value["role"]
    return result


class RoomStore:
    """One SQLite file, WAL, one connection behind one lock (house style)."""

    def __init__(self, path: str = ""):
        self.path = path or os.environ.get("TMUX_WEB_ROOMS_DB") or "rooms.db"
        self._temporary = tempfile.TemporaryDirectory() if self.path == ":memory:" else None
        self.files_dir = Path(self._temporary.name if self._temporary else
                              os.getenv("TMUXWEB_ROOM_FILES_DIR") or str(self.path)+".files").expanduser().resolve()
        self._lock = threading.RLock()
        self._db = sqlite3.connect(self.path, check_same_thread=False)
        self._db.row_factory = sqlite3.Row
        with self._lock, self._db:
            if self.path != ":memory:":
                self._db.execute("PRAGMA journal_mode=WAL")
            self._db.executescript(SCHEMA)
            columns = {row[1] for row in
                       self._db.execute("PRAGMA table_info(room_messages)")}
            if "wake" not in columns:
                self._db.execute("ALTER TABLE room_messages ADD COLUMN "
                                 "wake INTEGER NOT NULL DEFAULT 1")
            # Idempotency reservations (#413): scoped keys with a durable
            # reserved/uncertain/created/failed state, reserved before the
            # session exists so a retry reconciles instead of duplicating.
            for table, additions in (
                    ("room_grants", {"managed": "INTEGER NOT NULL DEFAULT 0"}),
                    ("room_messages", {"attachments": "TEXT NOT NULL DEFAULT '[]'",
                                       "brief": "TEXT NOT NULL DEFAULT ''"}),
                    ("room_deliveries", {"started_at": "REAL", "claim_id": "TEXT",
                                         "direct": "INTEGER NOT NULL DEFAULT 0"}),
                    ("session_idempotency",
                     {"scope": "TEXT NOT NULL DEFAULT ''",
                      "state": "TEXT NOT NULL DEFAULT 'created'",
                      "name": "TEXT NOT NULL DEFAULT ''",
                      "updated_at": "REAL NOT NULL DEFAULT 0"}),
                    ("room_harness_creations",
                     {"scope": "TEXT NOT NULL DEFAULT ''",
                      "state": "TEXT NOT NULL DEFAULT 'created'",
                      "updated_at": "REAL NOT NULL DEFAULT 0"})):
                have = {row[1] for row in
                        self._db.execute(f"PRAGMA table_info({table})")}
                for column, kind in additions.items():
                    if column not in have:
                        self._db.execute(
                            f"ALTER TABLE {table} ADD COLUMN {column} {kind}")
            pk = [row[1] for row in self._db.execute(
                "PRAGMA table_info(session_idempotency)") if row[5]]
            if pk == ["key"]:
                self._db.execute(
                    "CREATE TABLE session_idempotency_scoped("
                    " key TEXT NOT NULL, fingerprint TEXT NOT NULL,"
                    " result TEXT NOT NULL,"
                    " grant_id TEXT NOT NULL DEFAULT '',"
                    " room_id TEXT NOT NULL DEFAULT '',"
                    " scope TEXT NOT NULL DEFAULT '',"
                    " state TEXT NOT NULL DEFAULT 'created',"
                    " name TEXT NOT NULL DEFAULT '',"
                    " created_at REAL NOT NULL,"
                    " updated_at REAL NOT NULL DEFAULT 0,"
                    " PRIMARY KEY(scope, key))")
                self._db.execute(
                    "INSERT OR IGNORE INTO session_idempotency_scoped"
                    " SELECT key,fingerprint,result,grant_id,room_id,scope,"
                    " state,name,created_at,updated_at"
                    " FROM session_idempotency")
                self._db.execute("DROP TABLE session_idempotency")
                self._db.execute(
                    "ALTER TABLE session_idempotency_scoped"
                    " RENAME TO session_idempotency")
            self._db.execute(
                "UPDATE session_idempotency SET scope=CASE"
                " WHEN grant_id<>'' THEN 'grant:'||grant_id"
                " WHEN room_id<>'' THEN 'room:'||room_id||':human'"
                " ELSE 'owner' END WHERE scope=''")
            self._db.execute(
                "UPDATE room_members SET role='observer' WHERE observer=1"
                " AND role='member'")
            self._db.execute(
                "CREATE INDEX IF NOT EXISTS room_started_tail ON room_deliveries"
                "(room_id,member_ref,seq) WHERE started_at IS NOT NULL")
            self._db.execute(
                "CREATE INDEX IF NOT EXISTS room_direct_tail ON room_deliveries"
                "(room_id,member_ref,seq) WHERE direct=1 AND state='submitted'")
            self._db.execute(
                "CREATE INDEX IF NOT EXISTS room_uncertain_head ON room_deliveries"
                "(room_id,member_ref,seq) WHERE state='uncertain'")
            # Checking identity/readiness cannot send anything. Release just
            # these claims. An old worker cannot pass the final claim check.
            self._db.execute(
                "UPDATE room_deliveries SET state='pending',claim_id=NULL,"
                " updated_at=? WHERE state='checking'", (time.time(),))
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

    def _room_dict(self, row, actor: dict | None = None) -> dict:
        count = self._db.execute(
            "SELECT COUNT(*) FROM room_members WHERE room_id=?"
            " AND state IN ('joined','invited')", (row["id"],)).fetchone()[0]
        # Server capabilities: clients gate owner controls on these, not
        # on guessing from owner_ref (an agent-created room's creator is
        # a pane, yet the human owner still issues its grant, pauses and
        # sets coordinator roles through owner-authenticated REST).
        human = actor is not None and self._is_human(actor)
        role = None
        if actor is not None and not human:
            member = self._member_row(row["id"], actor["member_ref"])
            if member is not None:
                role = self._role(row, actor, member)
        capabilities = {
            "human_owner": human,
            "role": "owner" if human else role,
            "can_pause": human,
            "can_issue_grants": human,
            "can_revoke_grants": human,
            "can_set_roles": human,
            "can_create_harness": human or role in ("owner", "coordinator"),
            "can_invite": human or role in ("owner", "coordinator"),
            "mention_only_enforced": True,
            "grant_ops": sorted(GRANT_OPS),
            "roles": [r for r in ROLES if r != "owner"],
        }
        return {"id": row["id"], "name": row["name"], "topic": row["topic"],
                "owner_ref": row["owner_ref"], "project_name": row["project_name"],
                "roster_version": row["roster_version"], "created_at": row["created_at"],
                "member_count": count, "last_seq": row["last_seq"],
                "last_message_at": row["last_message_at"],
                "agent_paused": bool(row["agent_paused"]),
                "capabilities": capabilities,
                "settings": checked_settings(json.loads(row["settings"] or "{}"))}

    @staticmethod
    def _member_dict(row) -> dict:
        return {"member_ref": row["member_ref"], "kind": row["kind"],
                "display_name": row["display_name"], "role": row["role"],
                "state": row["state"], "joined_at": row["joined_at"],
                "last_read_seq": row["last_read_seq"],
                "roster_seen": row["roster_seen"],
                "muted": bool(row["muted"]),
                "observer": row["role"] == "observer" or bool(row["observer"]),
                "binding": json.loads(row["binding"] or "{}")}

    @staticmethod
    def _delivery_dict(row) -> dict:
        # Keep the wire contract stable while a read-only check is in flight.
        state = "dispatching" if row["state"] == "checking" else row["state"]
        return {**({"mode": "setup" if row["direct"] == 2 else "direct"} if row["direct"] else {}),
                **({"started_at": row["started_at"]} if row["started_at"] else {}),
                "member_ref": row["member_ref"], "state": state,
                "attempts": row["attempts"], "error": row["error"],
                "next_at": row["next_at"], "updated_at": row["updated_at"]}

    def _message_dict(self, row, *, deliveries: bool = True) -> dict:
        wake = bool(row["wake"]) if "wake" in row.keys() else True
        result = {"seq": row["seq"], "room_id": row["room_id"],
                  "sender_ref": row["sender_ref"], "sender_name": row["sender_name"],
                  "kind": row["kind"], "body": row["body"],
                  "mentions": json.loads(row["mentions"] or "[]"),
                  "reply_to": row["reply_to"], "hop": row["hop"],
                  "client_msg_id": row["client_msg_id"],
                  "wake": wake, "note": not wake,
                  "created_at": row["created_at"]}
        if row["brief"]:
            result["setup"] = True
        if row["attachments"] != "[]":
            result["attachments"] = json.loads(row["attachments"])
        if deliveries:
            rows = self._db.execute(
                "SELECT * FROM room_deliveries WHERE room_id=? AND seq=?"
                " ORDER BY member_ref", (row["room_id"], row["seq"])).fetchall()
            result["deliveries"] = [self._delivery_dict(item) for item in rows]
            for delivery in result["deliveries"]:
                if delivery["state"] != "pending":
                    continue
                head = self._db.execute(
                    "SELECT seq FROM room_deliveries WHERE room_id=? AND member_ref=?"
                    " AND state='uncertain' AND seq<? ORDER BY seq LIMIT 1",
                    (row["room_id"], delivery["member_ref"], row["seq"])).fetchone()
                if head:
                    delivery["blocked_by_seq"] = head["seq"]
        return result

    def _member_row(self, room_id: str, member_ref: str):
        return self._db.execute(
            "SELECT * FROM room_members WHERE room_id=? AND member_ref=?",
            (room_id, member_ref)).fetchone()

    def _members(self, room_id: str, *, include_inactive=False) -> list[dict]:
        # Keep historical bindings for alias reconciliation on re-invite only.
        rows = self._db.execute(
            "SELECT * FROM room_members WHERE room_id=?" +
            ("" if include_inactive else " AND state IN ('joined','invited')") +
            " ORDER BY CASE state WHEN 'joined' THEN 0 WHEN 'invited' THEN 1 ELSE 2 END,"
            " joined_at IS NULL, joined_at, member_ref", (room_id,)).fetchall()
        return [self._member_dict(row) for row in rows]

    @staticmethod
    def _is_human(actor: dict) -> bool:
        return actor["member_ref"] == HUMAN["member_ref"]

    def _role(self, room, actor: dict, row=None) -> str:
        if self._is_human(actor):
            return "owner"
        if actor["member_ref"] == room["owner_ref"]:
            return "owner"
        return row["role"] if row is not None else "member"

    def _require_member(self, room, actor: dict, *, joined: bool = False):
        if self._is_human(actor):
            return None  # the authenticated human owner acts through REST
        row = self._member_row(room["id"], actor["member_ref"])
        if row is None or row["state"] in ("left", "removed"):
            raise RoomError(403, "not a member of this room")
        if row["kind"] in DEFERRED_KINDS:
            raise RoomError(403, DEFERRED_DETAIL)
        if joined and row["state"] != "joined":
            raise RoomError(403, "join the room before sending")
        return row

    def _require_role(self, room, actor: dict, roles) -> str:
        row = self._require_member(room, actor, joined=True)
        role = self._role(room, actor, row)
        if role not in roles:
            raise RoomError(403, f"role {role} cannot do this; requires "
                                 f"{' or '.join(roles)}")
        return role

    # -------------------------------------------------------------- messages
    def _insert_message(self, room, sender: dict, kind: str, body: str, *,
                        mentions=(), reply_to=None, hop=0, client_msg_id="",
                        recipients=None, wake: bool = True, now=None) -> dict:
        """Insert one message plus its delivery rows. Caller holds the lock
        and a transaction; ``room`` is the pre-insert row."""
        now = time.time() if now is None else now
        seq = room["last_seq"] + 1
        self._db.execute(
            "INSERT INTO room_messages(room_id,seq,sender_ref,sender_name,kind,body,"
            "mentions,reply_to,hop,client_msg_id,body_hash,wake,created_at)"
            " VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (room["id"], seq, sender["member_ref"], sender["display_name"], kind, body,
             json.dumps(list(mentions)), reply_to, hop, client_msg_id,
             hashlib.sha256(body.encode()).hexdigest(), 1 if wake else 0, now))
        self._db.execute(
            "UPDATE rooms SET last_seq=?, last_message_at=? WHERE id=?",
            (seq, now, room["id"]))
        if recipients is None:
            recipients = []
        for member in recipients:
            if (not wake or member["member_ref"] == sender["member_ref"]
                    or member["kind"] == "human"
                    # Observers are never woken by agent/human messages;
                    # system notices (invite/roster/pause) still reach them.
                    or (kind != "system"
                        and (member.get("role") == "observer"
                             or member.get("observer")))):
                continue
            state = "skipped" if member.get("muted") else "pending"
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
        if recipients is None:
            recipients = [m for m in self._members(room["id"])
                          if m["state"] == "joined" and m["kind"] != "human"]
        return self._insert_message(fresh, SYSTEM, "system", body,
                                    recipients=recipients, wake=True, now=now)

    def _bump_roster(self, room_id: str) -> None:
        self._db.execute(
            "UPDATE rooms SET roster_version=roster_version+1 WHERE id=?", (room_id,))

    @staticmethod
    def _machine_of(member: dict) -> str:
        """Canonical machine identity for pid/chat scoping.

        The binding's ``machine`` (host id from the pane ref) wins;
        otherwise the ref's host prefix, then the binding host name.
        Local aliases collapse to ``localhost`` so a real alias (#N vs
        %N on this machine) still dedupes, while PID 1102 on two
        different hosts stays two members (#413)."""
        binding = member.get("binding") or {}
        machine = str(binding.get("machine") or "").strip()
        if not machine:
            ref = str(member.get("member_ref") or "")
            if "~" in ref:
                machine = ref.split("~", 1)[0]
        if not machine:
            machine = str(binding.get("host") or "").strip()
        if machine.lower() in ("", "localhost", "127.0.0.1", "::1", "local"):
            return "localhost"
        return machine

    @classmethod
    def _same_session(cls, member: dict, target: dict) -> bool:
        """One harness session, one canonical member: aliases (#N / %N /
        host~%N) resolve to the same pane, and a Bot chat / pane pid match
        *on the same canonical machine* is the same member even under a
        different ref spelling.  PIDs and chat ids are only unique per
        machine, so they never match across hosts."""
        if member["member_ref"] == target["member_ref"]:
            return True
        if cls._machine_of(member) != cls._machine_of(target):
            return False
        left, right = member.get("binding") or {}, target.get("binding") or {}
        for key in ("bot_chat", "pane_pid"):
            if left.get(key) and right.get(key) and left[key] == right[key]:
                return True
        return False

    # ----------------------------------------------------------------- rooms
    def create_room(self, actor: dict, name: str, topic: str = "",
                    members=(), project_name: str = "", settings=None,
                    member_state: str = "invited") -> dict:
        actor = _descriptor(actor)
        if actor["kind"] == "system":
            raise RoomError(403, "system cannot create rooms")
        name = str(name or "").strip()
        if not name or len(name) > 120:
            raise RoomError(422, "room name must be 1-120 characters")
        topic = str(topic or "").strip()[:500]
        project_name = str(project_name or "").strip()[:120]
        invited: list[dict] = []
        for value in members or ():
            member = _descriptor(value)
            if member["kind"] != "pane":
                raise RoomError(422, "room members must be live harness panes "
                                     "(human owner is implicit)")
            if member.get("role") == "owner":
                raise RoomError(422, "invited members cannot be given the "
                                     "owner role")
            if self._same_session(actor, member):
                continue
            if any(self._same_session(existing, member) for existing in invited):
                continue
            invited.append(member)
        clean = checked_settings(settings)
        if len(invited) + 1 > clean["max_members"]:
            raise RoomError(409, "room member limit reached")
        room_id = "room_" + secrets.token_hex(6)
        self.directory(room_id)
        now = time.time()
        with self._lock, self._db:
            self._db.execute(
                "INSERT INTO rooms(id,name,topic,owner_ref,project_name,settings,"
                "created_at) VALUES(?,?,?,?,?,?,?)",
                (room_id, name, topic, actor["member_ref"], project_name,
                 json.dumps(clean), now))
            self._add_member_row(room_id, actor, role="owner", state="joined", now=now)
            for member in invited:
                self._add_member_row(room_id, member,
                                     role=member.get("role") or "member",
                                     state=member_state, now=now)
            if invited:
                self._bump_roster(room_id)
            room = self._room_row(room_id)
            roster = self._members(room_id)
            if invited and member_state == "invited":
                targets = [m for m in roster if m["state"] == "invited"]
                self._system(room, f"{actor['display_name']} 创建了聊天室「{name}」"
                                   f"{('：' + topic) if topic else ''}，邀请你加入。"
                                   "房主在成员页授权后，"
                                   f"用 join_room(room={room_id}) 加入，"
                                   f"room_members(room={room_id}) 看名册。",
                             recipients=targets, now=now)
            elif invited:
                self._system(room, f"{actor['display_name']} 创建了聊天室「{name}」"
                                   f"{('：' + topic) if topic else ''}。",
                             recipients=[m for m in roster
                                         if m["state"] == "joined"
                                         and m["member_ref"] != actor["member_ref"]],
                             now=now)
            return {"room": self._room_dict(self._room_row(room_id), actor),
                    "members": self._members(room_id)}

    def _add_member_row(self, room_id, member, *, role, state, now):
        self._db.execute(
            "INSERT INTO room_members(room_id,member_ref,kind,display_name,role,state,"
            "binding,observer,joined_at) VALUES(?,?,?,?,?,?,?,?,?)"
            " ON CONFLICT(room_id,member_ref) DO UPDATE SET kind=excluded.kind,"
            " display_name=excluded.display_name, role=excluded.role,"
            " state=excluded.state, binding=excluded.binding,"
            " observer=excluded.observer,"
            " joined_at=CASE WHEN excluded.state='joined' THEN excluded.joined_at"
            " ELSE room_members.joined_at END",
            (room_id, member["member_ref"], member["kind"], member["display_name"],
             role, state, json.dumps(member["binding"]),
             1 if role == "observer" else 0,
             now if state == "joined" else None))

    def list_rooms(self, actor: dict | None = None) -> dict:
        with self._lock:
            rows = self._db.execute(
                "SELECT * FROM rooms WHERE archived=0 ORDER BY created_at").fetchall()
            if actor is not None and not self._is_human(_descriptor(actor)):
                actor = _descriptor(actor)
                mine = {row[0] for row in self._db.execute(
                    "SELECT room_id FROM room_members WHERE member_ref=?"
                    " AND state IN ('joined','invited')", (actor["member_ref"],))}
                rows = [row for row in rows if row["id"] in mine]
            actor = _descriptor(actor) if actor is not None else None
            return {"rooms": [self._room_dict(row, actor) for row in rows]}

    def get_room(self, room_id: str, actor: dict | None = None) -> dict:
        with self._lock:
            room = self._room_row(room_id)
            if actor is not None:
                self._require_member(room, _descriptor(actor))
            return {"room": self._room_dict(
                        room, _descriptor(actor) if actor else None),
                    "members": self._members(room_id)}

    def bot_chat(self, room_id, host, bot_id, *, reserve=None):
        """One durable chat per room and node-local Bot, independent of pane IDs."""
        with self._lock, self._db:
            self._room_row(room_id)
            if reserve:
                self._db.execute(
                    "INSERT OR IGNORE INTO room_bot_chats VALUES(?,?,?,?,?,?)",
                    (room_id, host, bot_id, secrets.token_hex(12), *reserve))
            row = self._db.execute(
                "SELECT * FROM room_bot_chats WHERE room_id=? AND host=? AND bot_id=?",
                (room_id, host, bot_id)).fetchone()
            return dict(row) if row else None

    def bot_icons(self, host, bots):
        with self._lock:
            icons = dict(self._db.execute(
                "SELECT subject,avatar FROM room_avatars WHERE scope=?", ("bot:"+host,)))
        return [dict(bot, avatar=icons[bot["id"]]) if bot["id"] in icons else bot
                for bot in bots]

    def set_icon(self, scope, subject, avatar):
        if avatar and avatar not in ("fox","owl","panda","orca","cat","dog","frog","bee",
                                     "octopus","lion","robot","alien","rocket","moon","sun","tree"):
            raise RoomError(422, "unknown avatar")
        with self._lock, self._db:
            if not scope.startswith("bot:"):
                self._room_row(scope)
                member = self._member_row(scope, subject)
                if not member or member["state"] not in ("joined", "invited"):
                    raise RoomError(404, "unknown member")
            if avatar:
                self._db.execute("INSERT OR REPLACE INTO room_avatars VALUES(?,?,?)",
                                 (scope, subject, avatar))
            else:
                self._db.execute("DELETE FROM room_avatars WHERE scope=? AND subject=?",
                                 (scope, subject))
            return {"avatar": avatar}

    def directory(self, room_id):
        if not re.fullmatch(r"room_[a-f0-9]{12}", room_id):
            raise RoomError(404, "no such room")
        root = self.files_dir / room_id
        root.mkdir(mode=0o700, parents=True, exist_ok=True)
        if root.is_symlink():
            raise RoomError(409, "invalid room directory")
        return root

    def check_files_room(self, room_id):
        with self._lock:
            self._room_row(room_id)

    def store_file(self, room_id, name, total, stream):
        self.check_files_room(room_id)
        ident = secrets.token_hex(16)
        folder = self.directory(room_id) / ident
        folder.mkdir(mode=0o700)
        path = folder / disk_name(name)
        digest = hashlib.sha256()
        try:
            with path.open("xb") as dest:
                while block := stream.read(256 * 1024):
                    digest.update(block)
                    dest.write(block)
                if dest.tell() != total:
                    raise RoomError(422, "upload size mismatch")
            now = time.time()
            with self._lock, self._db:
                self._room_row(room_id)
                expired = self._db.execute(
                    "SELECT id,room_id,name FROM room_files WHERE seq IS NULL AND created<? LIMIT 64",
                    (now-86400,)).fetchall()
                for old in expired:
                    parent = self.files_dir / old["room_id"] / old["id"]
                    if not parent.is_symlink() and not parent.parent.is_symlink():
                        (parent / disk_name(old["name"])).unlink(missing_ok=True)
                        try:
                            parent.rmdir()
                        except OSError:
                            pass
                    self._db.execute("DELETE FROM room_files WHERE id=?", (old["id"],))
                count, size = self._db.execute(
                    "SELECT count(*),coalesce(sum(size),0) FROM room_files WHERE seq IS NULL").fetchone()
                if count >= 512 or size + total > 512*1024*1024:
                    raise RoomError(429, "too many unsent attachments")
                self._db.execute("INSERT INTO room_files VALUES(?,?,?,?,?,?,NULL)",
                                 (ident, room_id, name, total, digest.hexdigest(), now))
        except Exception:
            path.unlink(missing_ok=True)
            raise
        return {"receipt": {"id": ident, "name": name, "size": total, "sha256": digest.hexdigest()}}

    def attached_file(self, room_id, ident, actor):
        with self._lock:
            room = self._room_row(room_id)
            self._require_member(room, actor, joined=True)
            row = self._db.execute(
                "SELECT name FROM room_files WHERE room_id=? AND id=? AND seq IS NOT NULL",
                (room_id, ident)).fetchone()
            if not row:
                raise RoomError(404, "no such room file")
            path = self.files_dir / room_id / ident / disk_name(row["name"])
            if path.resolve() != path or not path.is_file():
                raise RoomError(404, "room attachment missing")
            return path, row["name"]

    def owner_detail(self, room_id: str) -> dict:
        """Expose readiness to the owner without returning grants or private bindings."""
        with self._lock:
            result = self.get_room(room_id, HUMAN)
            readers = {row["member_ref"] for row in self._db.execute(
                "SELECT member_ref, ops FROM room_grants WHERE room_id=? AND revoked_at IS NULL",
                (room_id,)) if "read" in json.loads(row["ops"])}
            icons = dict(self._db.execute(
                "SELECT subject,avatar FROM room_avatars WHERE scope=?", (room_id,)))
            seats = {(r[0], r[1]):r[2] for r in self._db.execute(
                "SELECT host,bot_id,chat_id FROM room_bot_chats WHERE room_id=?", (room_id,))}
            for member in result["members"]:
                ref = member["member_ref"]
                token = member["binding"].get("bot_chat", "")
                if re.fullmatch(r"[0-9a-f]{24}/[0-9a-f]{24}", token):
                    host = self._machine_of(member)
                    bot_id, chat_id = token.split("/")
                    member.update(bot_id=bot_id, bot_host=host,
                                  dedicated_chat=seats.get((host, bot_id)) == chat_id)
                if ref in icons:
                    member["avatar"] = icons[ref]
                elif bot := member["binding"].get("bot_chat"):
                    host = ref.split("~",1)[0] if "~" in ref else "localhost"
                    row = self._db.execute("SELECT avatar FROM room_avatars WHERE scope=? AND subject=?",
                                           ("bot:"+host, bot.split("/",1)[0])).fetchone()
                    if row:
                        member["avatar"] = row[0]
                if member["kind"] == "pane":
                    member["provider"] = member["binding"].get("provider", "")
                    member["has_read_grant"] = member["member_ref"] in readers
            return result

    def patch_room(self, room_id: str, *, name=None, topic=None, settings=None) -> dict:
        """Human-owner REST only (enforced by the route)."""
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
            return {"room": self._room_dict(self._room_row(room_id), HUMAN)}

    def archive_room(self, room_id: str) -> dict:
        now = time.time()
        with self._lock, self._db:
            self._room_row(room_id)
            self._db.execute("UPDATE rooms SET archived=1 WHERE id=?", (room_id,))
            self._db.execute(
                "UPDATE room_deliveries SET state='skipped', updated_at=?"
                " WHERE room_id=? AND state IN ('pending','checking','dispatching')",
                (now, room_id))
            self._db.execute(
                "UPDATE room_grants SET revoked_at=? WHERE room_id=?"
                " AND revoked_at IS NULL", (now, room_id))
            return {"ok": True}

    def set_paused(self, room_id: str, actor: dict, paused: bool) -> dict:
        """Human owner only: an agent can never pause/resume itself."""
        actor = _descriptor(actor)
        if not self._is_human(actor):
            raise RoomError(403, "only the human owner can pause or resume "
                                 "agent delivery")
        if type(paused) is not bool:
            raise RoomError(422, "paused must be a boolean")
        now = time.time()
        with self._lock, self._db:
            room = self._room_row(room_id)
            if bool(room["agent_paused"]) == paused:
                return {"room": self._room_dict(room, actor)}
            self._db.execute(
                "UPDATE rooms SET agent_paused=?, agent_streak=? WHERE id=?",
                (1 if paused else 0, room["agent_streak"] if paused else 0,
                 room_id))
            self._system(self._room_row(room_id),
                         "人类暂停了 agent 之间的投递（消息仍记录，可用 "
                         "room_read 查看）。" if paused else
                         "人类恢复了 agent 之间的投递。", now=now)
            return {"room": self._room_dict(self._room_row(room_id), actor)}

    # --------------------------------------------------------------- members
    def assert_can_add(self, room_id: str, actor: dict) -> None:
        """Pre-check before side effects (creating a harness session)."""
        actor = _descriptor(actor)
        with self._lock:
            room = self._room_row(room_id)
            self._require_role(room, actor, ("owner", "coordinator"))
            settings = checked_settings(json.loads(room["settings"] or "{}"))
            count = self._db.execute(
                "SELECT COUNT(*) FROM room_members WHERE room_id=?"
                " AND state IN ('joined','invited')", (room_id,)).fetchone()[0]
            if count >= settings["max_members"]:
                raise RoomError(409, "room member limit reached")

    def add_member(self, room_id: str, actor: dict, target: dict, *,
                   state: str = "invited", role: str | None = None) -> dict:
        actor, target = _descriptor(actor), _descriptor(target)
        if target["kind"] != "pane":
            raise RoomError(422, "room members must be live harness panes "
                                 "(human owner is implicit)")
        role = role or target.get("role") or "member"
        if role not in ROLES or role == "owner":
            raise RoomError(422, "invited role must be coordinator, member "
                                 "or observer")
        now = time.time()
        with self._lock, self._db:
            room = self._room_row(room_id)
            actor_role = self._require_role(room, actor, ("owner", "coordinator"))
            if actor_role == "coordinator" and role == "coordinator":
                raise RoomError(403, "coordinators cannot appoint coordinators; "
                                     "ask the owner")
            members = self._members(room_id, include_inactive=True)
            existing = next((m for m in members
                             if self._same_session(m, target)), None)
            if existing and existing["state"] in ("joined", "invited"):
                # Alias reuse: #N and %N of one pane are one member.
                if (existing["state"] == "joined" or state == "invited"):
                    if role != existing["role"] and actor_role == "owner" \
                            and existing["member_ref"] != room["owner_ref"]:
                        return self._set_role_locked(
                            room, existing["member_ref"], role, now)
                    return {"member": existing}
                # invited -> joined (human manual add): fall through.
                target = {**target, "member_ref": existing["member_ref"],
                          "role": existing["role"]}
                role = existing["role"]
            settings = checked_settings(json.loads(room["settings"] or "{}"))
            count = sum(1 for m in members if m["state"] in ("joined", "invited"))
            if (not existing or existing["state"] in ("left", "removed")) \
                    and count >= settings["max_members"]:
                raise RoomError(409, "room member limit reached")
            if existing and existing["state"] in ("left", "removed") \
                    and existing["member_ref"] != target["member_ref"]:
                # Same session returning under a new ref: one canonical row.
                self._db.execute(
                    "DELETE FROM room_members WHERE room_id=? AND member_ref=?",
                    (room_id, existing["member_ref"]))
            self._add_member_row(room_id, target, role=role, state=state, now=now)
            self._bump_roster(room_id)
            member = self._member_dict(self._member_row(room_id, target["member_ref"]))
            if state == "invited":
                self._system(
                    self._room_row(room_id),
                    f"{actor['display_name']} 邀请你加入聊天室「{room['name']}」"
                    f"{('：' + room['topic']) if room['topic'] else ''}。"
                    "房主在成员页授权后，"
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

    def _set_role_locked(self, room, member_ref: str, role: str, now) -> dict:
        self._db.execute(
            "UPDATE room_members SET role=?, observer=? WHERE room_id=?"
            " AND member_ref=?",
            (role, 1 if role == "observer" else 0, room["id"], member_ref))
        self._bump_roster(room["id"])
        member = self._member_dict(self._member_row(room["id"], member_ref))
        self._system(self._room_row(room["id"]),
                     f"{member['display_name']} 的角色变更为 {role}。", now=now)
        return {"member": member}

    def set_role(self, room_id: str, actor: dict, member_ref: str,
                 role: str) -> dict:
        actor = _descriptor(actor)
        if role not in ROLES or role == "owner":
            raise RoomError(422, "role must be coordinator, member or observer")
        now = time.time()
        with self._lock, self._db:
            room = self._room_row(room_id)
            self._require_role(room, actor, ("owner",))
            if member_ref == room["owner_ref"]:
                raise RoomError(409, "the room owner's role cannot change")
            row = self._member_row(room_id, member_ref)
            if row is None or row["state"] in ("left", "removed"):
                raise RoomError(404, "no such member")
            return self._set_role_locked(room, member_ref, role, now)

    def join_room(self, room_id: str, actor: dict) -> dict:
        actor = _descriptor(actor)
        now = time.time()
        with self._lock, self._db:
            room = self._room_row(room_id)
            row = self._member_row(room_id, actor["member_ref"])
            if row is None or row["state"] in ("left", "removed"):
                raise RoomError(403, "join is invite-only; ask the owner to invite you")
            if row["kind"] in DEFERRED_KINDS:
                raise RoomError(403, DEFERRED_DETAIL)
            if row["state"] == "joined":
                return {"room": self._room_dict(room, actor),
                        "member": self._member_dict(row),
                        "members": self._members(room_id)}
            # The pane that joins must be the pane that was invited: a
            # rebound %N (new pid / bot_chat) cannot take the seat.
            invited = json.loads(row["binding"] or "{}")
            for key in ("pane_pid", "bot_chat"):
                if invited.get(key) and actor["binding"].get(key) \
                        and invited[key] != actor["binding"][key]:
                    raise RoomError(403, "pane binding changed since invite; "
                                         "ask the owner to re-invite")
            self._add_member_row(room_id, actor, role=row["role"],
                                 state="joined", now=now)
            self._bump_roster(room_id)
            self._system(self._room_row(room_id),
                         f"{actor['display_name']} 加入了聊天室。",
                         recipients=[m for m in self._members(room_id)
                                     if m["state"] == "joined"
                                     and m["member_ref"] != actor["member_ref"]],
                         now=now)
            return {"room": self._room_dict(self._room_row(room_id), actor),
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
            self._revoke_member_grants(room_id, actor["member_ref"], now)
            self._bump_roster(room_id)
            self._system(self._room_row(room_id),
                         f"{row['display_name']} 离开了聊天室。", now=now)
            return {"ok": True}

    def remove_member(self, room_id: str, actor: dict, member_ref: str) -> dict:
        actor = _descriptor(actor)
        now = time.time()
        with self._lock, self._db:
            room = self._room_row(room_id)
            actor_role = self._require_role(room, actor, ("owner", "coordinator"))
            if member_ref == room["owner_ref"]:
                raise RoomError(409, "the room owner cannot be removed")
            row = self._member_row(room_id, member_ref)
            if row is None or row["state"] in ("left", "removed"):
                raise RoomError(404, "no such member")
            if actor_role == "coordinator" and row["role"] in ("owner", "coordinator"):
                raise RoomError(403, "coordinators can only remove members "
                                     "and observers")
            self._db.execute(
                "UPDATE room_members SET state='removed'"
                " WHERE room_id=? AND member_ref=?", (room_id, member_ref))
            self._skip_pending(room_id, member_ref, now)
            self._revoke_member_grants(room_id, member_ref, now)
            self._bump_roster(room_id)
            self._system(self._room_row(room_id),
                         f"{row['display_name']} 被移出聊天室。", now=now)
            return {"ok": True}

    def detach_archived_bot(self, host: str, ident: str):
        """Retire deleted Bot chats on this host only. Preserve the transcript."""
        with self._lock, self._db:
            rows = self._db.execute(
                "SELECT m.* FROM room_members m JOIN rooms r ON r.id=m.room_id"
                " WHERE r.archived=0 AND m.kind='pane' AND m.state IN ('joined','invited')"
                " AND m.member_ref<>r.owner_ref AND m.binding LIKE ?",
                ("%" + ident + "/%",)).fetchall()
            for row in rows:
                binding = json.loads(row["binding"])
                if (binding.get("machine") != host or
                        not str(binding.get("bot_chat", "")).startswith(ident + "/")):
                    continue
                self.remove_member(row["room_id"], HUMAN, row["member_ref"])
            self._db.execute("DELETE FROM room_bot_chats WHERE host=? AND bot_id=?", (host,ident))
            self._db.execute("DELETE FROM room_avatars WHERE scope=? AND subject=?",
                             ("bot:" + host, ident))

    def _skip_pending(self, room_id, member_ref, now):
        self._db.execute(
            "UPDATE room_deliveries SET state='skipped', updated_at=?"
            " WHERE room_id=? AND member_ref=? AND state IN ('pending','checking')",
            (now, room_id, member_ref))

    def _revoke_member_grants(self, room_id, member_ref, now):
        self._db.execute(
            "UPDATE room_grants SET revoked_at=? WHERE room_id=?"
            " AND member_ref=? AND revoked_at IS NULL",
            (now, room_id, member_ref))

    def members(self, room_id: str, actor: dict) -> dict:
        with self._lock:
            room = self._room_row(room_id)
            self._require_member(room, _descriptor(actor))
            return {"room": self._room_dict(room, _descriptor(actor)),
                    "members": self._members(room_id)}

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
             mentions=(), reply_to=None, client_msg_id="", file_ids=()) -> dict:
        actor = _descriptor(actor)
        if file_ids and (not self._is_human(actor) or not client_msg_id.strip()
                         or len(file_ids) > 8 or len(set(file_ids)) != len(file_ids)
                         or any(not re.fullmatch("[a-f0-9]{32}", key) for key in file_ids)):
            raise RoomError(422, "attachments require a client message id and up to 8 distinct files")
        body = str(text or "").strip()
        if not body:
            raise RoomError(422, "text must not be empty")
        if len(body) > MAX_BODY:
            raise RoomError(422, f"text is longer than {MAX_BODY} characters")
        client_msg_id = str(client_msg_id or "").strip()
        if len(client_msg_id) > 128:
            raise RoomError(422, "client_msg_id exceeds 128 characters")
        if reply_to is not None and (type(reply_to) is not int or reply_to < 1):
            raise RoomError(422, "reply_to must be a positive message seq")
        raw_mentions = []
        for value in mentions or ():
            ref = str(value or "").strip()
            if ref == "all":
                ref = "@all"
            if ref and ref not in raw_mentions:
                raw_mentions.append(ref)
        now = time.time()
        with self._lock, self._db:
            room = self._room_row(room_id)
            settings = checked_settings(json.loads(room["settings"] or "{}"))
            if self._is_human(actor):
                # The human joining the conversation becomes a roster member
                # so agents can see who else is in the room.
                existing = self._member_row(room_id, HUMAN["member_ref"])
                if existing is None or existing["state"] in ("left", "removed"):
                    self._add_member_row(room_id, HUMAN, role="owner",
                                         state="joined", now=now)
                    self._bump_roster(room_id)
                    room = self._room_row(room_id)
                kind, actor_role = "human", "owner"
            else:
                row = self._require_member(room, actor, joined=True)
                actor_role = self._role(room, actor, row)
                if actor_role == "observer":
                    raise RoomError(403, "observers are read-only and cannot send")
                kind = "agent"
                if row["display_name"] != actor["display_name"] or actor["binding"]:
                    merged = {**json.loads(row["binding"] or "{}"),
                              **actor["binding"]}
                    self._db.execute(
                        "UPDATE room_members SET display_name=?, binding=?"
                        " WHERE room_id=? AND member_ref=?",
                        (actor["display_name"], json.dumps(merged),
                         room_id, actor["member_ref"]))
            if client_msg_id:
                prior = self._db.execute(
                    "SELECT * FROM room_messages WHERE room_id=? AND sender_ref=?"
                    " AND client_msg_id=?",
                    (room_id, actor["member_ref"], client_msg_id)).fetchone()
                if prior:
                    if (prior["body"] != body or prior["reply_to"] != reply_to or
                            [f["id"] for f in json.loads(prior["attachments"])] != list(file_ids) or
                            set(json.loads(prior["mentions"])) != set(raw_mentions)):
                        raise RoomError(409, "idempotency_conflict: client_msg_id already used "
                                             "with different text, mentions or reply_to")
                    return {"message": self._message_dict(prior), "duplicate": True}
            members = {m["member_ref"]: m for m in self._members(room_id)}
            mention_all = any(ref in ("@all", "all") for ref in raw_mentions)
            mention_refs = [ref for ref in raw_mentions
                            if ref not in ("@all", "all")]
            if mention_all and actor_role not in ("owner", "coordinator"):
                raise RoomError(403, "@all is owner/coordinator only")
            for ref in mention_refs:
                if ref == HUMAN["member_ref"]:
                    continue
                if ref not in members or members[ref]["state"] != "joined":
                    raise RoomError(422, f"mentioned target is not a joined member: {ref}")
            if mention_all:
                mention_refs = ["@all"] + [
                    ref for ref in mention_refs if ref != "@all"]
            wake = bool(mention_all or mention_refs)
            if mention_all:
                recipients = [m for m in members.values()
                              if m["state"] == "joined"]
            else:
                recipients = [members[ref] for ref in mention_refs
                              if ref in members]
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
                if (not client_msg_id and twin and twin["reply_to"] == reply_to and
                        set(json.loads(twin["mentions"])) == set(mention_refs)):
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
            attachments = []
            for ident in file_ids:
                row = self._db.execute(
                    "SELECT id,name,size,sha256 FROM room_files WHERE id=? AND room_id=?"
                    " AND seq IS NULL AND created>=?", (ident, room_id, now-86400)).fetchone()
                if not row:
                    raise RoomError(409, "attachment unavailable, upload again")
                attachments.append(dict(row))
            message = self._insert_message(
                room, actor, kind, body, mentions=mention_refs,
                reply_to=reply_to, hop=hop, client_msg_id=client_msg_id,
                recipients=recipients, wake=wake, now=now)
            if attachments:
                for item in attachments:
                    updated = self._db.execute("UPDATE room_files SET seq=? WHERE id=? AND seq IS NULL",
                                               (message["seq"], item["id"]))
                    if updated.rowcount != 1:
                        raise RoomError(409, "attachment already sent")
                self._db.execute("UPDATE room_messages SET attachments=? WHERE room_id=? AND seq=?",
                                 (json.dumps(attachments), room_id, message["seq"]))
                message["attachments"] = attachments
            if kind == "human":
                self._db.execute(
                    "UPDATE rooms SET agent_streak=0, agent_paused=0 WHERE id=?",
                    (room_id,))
            elif kind == "agent":
                # A correlated reply confirms the sender's own direct delivery.
                # A successful paste by itself never counts as acceptance.
                if reply_to is not None:
                    self._db.execute(
                        "UPDATE room_deliveries SET started_at=?,updated_at=?"
                        " WHERE room_id=? AND member_ref=? AND seq=? AND direct=1"
                        " AND state='submitted' AND started_at IS NULL",
                        (now, now, room_id, actor["member_ref"], reply_to))
                # Cross-thread: every agent message counts, note or wake.
                streak = room["agent_streak"] + 1
                paused = bool(room["agent_paused"])
                trip = streak >= settings["agent_streak_limit"] and not paused
                self._db.execute(
                    "UPDATE rooms SET agent_streak=?, agent_paused=? WHERE id=?",
                    (streak, 1 if paused or trip else 0, room_id))
                if trip:
                    self._system(
                        self._room_row(room_id),
                        f"已连续 {settings['agent_streak_limit']} 条 agent 消息没有人类参与，"
                        "暂停 agent 之间的投递（消息仍记录，可用 room_read 查看）。"
                        "人类在聊天室发言或恢复投递后继续。", now=now)
            self._db.execute(
                "UPDATE room_members SET last_read_seq=MAX(last_read_seq,?)"
                " WHERE room_id=? AND member_ref=?",
                (message["seq"], room_id, actor["member_ref"]))
            return {"message": message}

    def _wake_context(self, room_id, member, seqs):
        """Only background since this member last accepted work, bounded even
        on first contact. Never turn an earlier delivery into another task."""
        ref = member["member_ref"]
        prior = self._db.execute(
            "SELECT seq FROM room_deliveries WHERE room_id=? AND member_ref=?"
            " AND started_at IS NOT NULL AND direct!=2 AND seq<? ORDER BY seq DESC LIMIT 1",
            (room_id, ref, min(seqs))).fetchone()
        # Direct submissions already contained the background. Keep their
        # high-water mark separate from the explicit acceptance receipt.
        delivered = self._db.execute(
            "SELECT seq FROM room_deliveries WHERE room_id=? AND member_ref=?"
            " AND direct=1 AND state='submitted' AND seq<? ORDER BY seq DESC LIMIT 1",
            (room_id, ref, min(seqs))).fetchone()
        after = max(prior["seq"] if prior else 0, delivered["seq"] if delivered else 0)
        end = max(seqs)
        lower = max(after, end - CONTEXT_WINDOW - 1)
        # The range itself is capped. A room full of system events or
        # skipped deliveries must never cause an unbounded reverse scan.
        rows = self._db.execute(
            "SELECT m.seq,m.sender_ref,m.kind,m.reply_to,m.created_at,"
            " substr(m.body,1,?) AS body FROM room_messages m"
            " WHERE m.room_id=? AND m.seq>? AND m.seq<? AND m.created_at>=?"
            " AND m.kind!='system' AND m.sender_ref<>?"
            " AND NOT EXISTS (SELECT 1 FROM room_deliveries d WHERE d.room_id=m.room_id"
            " AND d.seq=m.seq AND d.member_ref=?) ORDER BY m.seq DESC LIMIT ?",
            (CONTEXT_CHARS+1, room_id, lower, end, member["joined_at"], ref, ref,
             CONTEXT_ROWS+1))
        remaining = CONTEXT_CHARS
        items = []
        truncated = lower > after
        for row in rows:
            if len(items) == CONTEXT_ROWS or not remaining:
                truncated = True
                break
            item = dict(row)
            if len(item["body"]) > remaining:
                item["body"] = item["body"][:remaining]
                item["truncated"] = truncated = True
            remaining -= len(item["body"])
            items.append(item)
        return {"after_seq": after, "before_seq": end, "truncated": truncated,
                "items": items[::-1]}

    def read(self, room_id: str, actor: dict, *, after_seq: int = 0,
             limit: int = 100, before_seq: int | None = None,
             latest: bool = False, seqs=None, start=False, prepare=False, grant_id=None) -> dict:
        """Message pages for clients and agents.

        Default is the incremental tail (``seq > after_seq``).
        ``latest`` (or ``before_seq``) returns the bounded newest page
        ending at the tail / before a cursor, ascending, so opening a
        long room never walks from seq 0.  ``seqs`` re-reads specific
        rows (delivery-state refresh for old unsettled messages)
        without touching the caller's contiguous read cursor.
        ``has_more``/``next_before`` page further back."""
        actor = _descriptor(actor)
        after_seq = max(0, int(after_seq or 0))
        limit = max(1, min(int(limit or 100), 500))
        with self._lock, self._db:
            room = self._room_row(room_id)
            member = self._require_member(room, actor, joined=True)
            if grant_id is not None and not self._db.execute(
                    "SELECT 1 FROM room_grants WHERE room_id=? AND id=? AND member_ref=? AND revoked_at IS NULL",
                    (room_id, grant_id, actor["member_ref"])).fetchone():
                raise RoomError(403, "room grant revoked")
            if type(start) is not bool:
                raise RoomError(422, "start must be boolean")
            if seqs is not None and (not isinstance(seqs, list) or not 1 <= len(seqs) <= 500
                                     or any(type(n) is not int or not 0 < n < 2**63 for n in seqs)):
                raise RoomError(422, "seqs must contain 1 to 500 positive sequence numbers")
            if start:
                if not seqs or len(seqs) > DIGEST_LIMIT or self._is_human(actor):
                    raise RoomError(422, "start requires a member and the exact wake seqs")
                # Explicit member acknowledgement. Plain reads and terminal
                # submission never provide evidence of a started turn.
                marks = ",".join("?" for _ in seqs)
                params = (room_id, actor["member_ref"], *seqs)
                match = f"room_id=? AND member_ref=? AND seq IN ({marks}) AND state='submitted'"
                found = self._db.execute(
                    f"SELECT COUNT(*) FROM room_deliveries WHERE {match}", params).fetchone()[0]
                if found != len(set(seqs)):
                    raise RoomError(409, "start requires your own submitted deliveries")
                # A relay copy must be verified before the first start receipt.
                needs_files = prepare and self._db.execute(
                    f"SELECT 1 FROM room_messages WHERE room_id=? AND seq IN ({marks}) "
                    "AND attachments <> '[]' LIMIT 1", (room_id, *seqs)).fetchone()
                if not needs_files:
                    now = time.time()
                    self._db.execute(
                        f"UPDATE room_deliveries SET started_at=?, updated_at=? WHERE {match} "
                        "AND started_at IS NULL", (now, now, *params))
            if seqs:
                wanted = sorted({int(seq) for seq in seqs
                                 if int(seq) > 0})[:500]
                if not wanted:
                    rows = []
                else:
                    marks = ",".join("?" * len(wanted))
                    rows = self._db.execute(
                        f"SELECT * FROM room_messages WHERE room_id=?"
                        f" AND seq IN ({marks}) ORDER BY seq",
                        (room_id, *wanted)).fetchall()
                messages = [self._message_dict(row) for row in rows]
                result = {"room": self._room_dict(room, actor),
                          "messages": messages, "last_seq": room["last_seq"],
                          "has_more": False, "next_before": None}
                if start and not needs_files:
                    result["context"] = self._wake_context(room_id, member, wanted)
                return result
            if latest or before_seq is not None:
                bound = (room["last_seq"] + 1 if before_seq is None
                         else max(1, int(before_seq)))
                rows = self._db.execute(
                    "SELECT * FROM room_messages WHERE room_id=? AND seq<?"
                    " ORDER BY seq DESC LIMIT ?",
                    (room_id, bound, limit + 1)).fetchall()
                has_more = len(rows) > limit
                rows = list(reversed(rows[:limit]))
                messages = [self._message_dict(row) for row in rows]
                return {"room": self._room_dict(room, actor),
                        "messages": messages, "last_seq": room["last_seq"],
                        "has_more": has_more,
                        "next_before": messages[0]["seq"] if has_more
                        and messages else None}
            rows = self._db.execute(
                "SELECT * FROM room_messages WHERE room_id=? AND seq>?"
                " ORDER BY seq LIMIT ?", (room_id, after_seq, limit + 1)).fetchall()
            has_more = len(rows) > limit
            rows = rows[:limit]
            messages = [self._message_dict(row) for row in rows]
            if messages and not self._is_human(actor):
                self._db.execute(
                    "UPDATE room_members SET last_read_seq=MAX(last_read_seq,?)"
                    " WHERE room_id=? AND member_ref=?",
                    (messages[-1]["seq"], room_id, actor["member_ref"]))
            return {"room": self._room_dict(room, actor), "messages": messages,
                    "last_seq": room["last_seq"], "has_more": has_more,
                    "next_before": None}

    # ---------------------------------------------------------------- grants
    @staticmethod
    def _grant_dict(row, *, token: str | None = None) -> dict:
        binding = json.loads(row["binding"] or "{}")
        result = {"grant_id": row["id"], "room_id": row["room_id"],
                  "managed": bool(row["managed"]),
                  "member_ref": row["member_ref"],
                  "ops": json.loads(row["ops"] or "[]"),
                  "binding": {key: binding[key] for key in
                              ("handle", "host", "machine", "session",
                               "bot_chat", "provider")
                              if binding.get(key)},
                  "created_at": row["created_at"],
                  "revoked_at": row["revoked_at"],
                  "last_used_at": row["last_used_at"],
                  "state": "active" if row["revoked_at"] is None else "revoked",
                  "active": row["revoked_at"] is None}
        if token is not None:
            result["token"] = token  # returned exactly once, at issuance
        return result

    def refresh_member_binding(self, room_id: str, member_ref: str,
                               binding: dict) -> None:
        """Merge a live binding snapshot into the member row before
        grant issuance, so the grant binds the current pane pid /
        session / bot_chat / conversation even for an agent-created
        room's creator (whose join-time binding may be thin)."""
        clean = {key: str(binding[key])[:512] for key in _BINDING_KEYS
                 if isinstance(binding, dict)
                 and binding.get(key) not in (None, "")}
        if not clean:
            return
        with self._lock, self._db:
            row = self._member_row(room_id, member_ref)
            if row is None or row["state"] in ("left", "removed"):
                return
            merged = {**json.loads(row["binding"] or "{}"), **clean}
            self._db.execute(
                "UPDATE room_members SET binding=? WHERE room_id=?"
                " AND member_ref=?",
                (json.dumps(merged), room_id, member_ref))

    def issue_grant(self, room_id: str, member_ref: str, ops=None, *, provision=None) -> dict:
        """Owner issuance (route enforces human auth).  The member must
        already be invited/joined; the grant snapshots its binding."""
        now = time.time()
        with self._lock, self._db:
            room = self._room_row(room_id)
            row = self._member_row(room_id, member_ref)
            if row is None or row["state"] in ("left", "removed"):
                raise RoomError(404, "grant target is not an invited/joined member")
            if row["kind"] != "pane":
                raise RoomError(403, DEFERRED_DETAIL)
            binding = json.loads(row["binding"] or "{}")
            if not (binding.get("pane_pid") or binding.get("bot_chat")
                    or binding.get("session")):
                raise RoomError(422, "member binding has no pane pid/session/"
                                     "bot_chat to bind a grant to; re-invite "
                                     "the live pane first")
            role = self._role(room, {"member_ref": member_ref}, row)
            if ops is None:
                ops = ["read", "join", "leave"]
                if role != "observer":
                    ops.append("send")
                if role in ("owner", "coordinator"):
                    ops += ["invite", "remove", "resolve"]
            if not isinstance(ops, list) or not ops or any(
                    not isinstance(op, str) or op not in GRANT_OPS for op in ops):
                raise RoomError(422, "ops must be a non-empty list drawn from "
                                     + ", ".join(sorted(GRANT_OPS)))
            ops = sorted(set(ops))
            privileged = {"invite", "remove", "resolve", "create_harness"} & set(ops)
            if privileged and role not in ("owner", "coordinator"):
                raise RoomError(422, f"ops {sorted(privileged)} require the "
                                     "owner/coordinator role")
            if "create_room" in ops and row["state"] != "joined":
                raise RoomError(422, "create_room op requires a joined member")
            if provision:
                grant_id, token, live, previous = provision
                if "read" not in ops:
                    raise RoomError(422, "聊天室授权需要读取权限")
                if row["state"] == "invited" and "join" not in ops:
                    raise RoomError(422, "受邀成员需要加入权限")
                self.verify_live(binding, live)
                active = {item[0] for item in self._db.execute(
                    "SELECT id FROM room_grants WHERE room_id=? AND member_ref=? AND revoked_at IS NULL",
                    (room_id, member_ref))}
                if active != set(previous):
                    raise RoomError(409, "成员授权已变化，请刷新后重试")
                binding.update(live)
                self._revoke_member_grants(room_id, member_ref, now)
            else:
                token = GRANT_PREFIX + secrets.token_hex(32)
                grant_id = "grant_" + secrets.token_hex(8)
            self._db.execute(
                "INSERT INTO room_grants(id,room_id,member_ref,token_hash,ops,"
                "binding,created_at,managed) VALUES(?,?,?,?,?,?,?,?)",
                (grant_id, room_id, member_ref,
                 hashlib.sha256(token.encode()).hexdigest(),
                 json.dumps(ops), json.dumps(binding), now, int(bool(provision))))
            stored = self._db.execute(
                "SELECT * FROM room_grants WHERE id=?", (grant_id,)).fetchone()
            return {"grant": self._grant_dict(stored, token=None if provision else token)}

    @staticmethod
    def verify_live(binding, live):
        if not live.get("pane_pid") or not binding.get("pane_pid"):
            raise RoomError(409, "无法核对成员进程，请重新添加成员")
        for key in ("pane_pid", "session", "machine", "bot_chat", "provider", "conversation_id"):
            if binding.get(key) and binding[key] != live.get(key):
                raise RoomError(409, "会话已变化或暂时不可用，请核对成员")

    def list_grants(self, room_id: str, active_only=False) -> dict:
        with self._lock:
            self._room_row(room_id)
            rows = self._db.execute(
                "SELECT * FROM room_grants WHERE room_id=?" +
                (" AND revoked_at IS NULL" if active_only else "") + " ORDER BY created_at",
                (room_id,)).fetchall()
            return {"grants": [self._grant_dict(row) for row in rows]}

    def revoke_grant(self, room_id: str, grant_id: str) -> dict:
        now = time.time()
        with self._lock, self._db:
            self._room_row(room_id)
            row = self._db.execute(
                "SELECT * FROM room_grants WHERE id=? AND room_id=?",
                (grant_id, room_id)).fetchone()
            if row is None:
                raise RoomError(404, "no such grant")
            if row["revoked_at"] is None:
                self._db.execute(
                    "UPDATE room_grants SET revoked_at=? WHERE id=?",
                    (now, grant_id))
                row = self._db.execute(
                    "SELECT * FROM room_grants WHERE id=?", (grant_id,)).fetchone()
            return {"grant": self._grant_dict(row)}

    def lookup_grant(self, token: str) -> dict:
        """Resolve a twroom_ bearer to its bound identity, or raise."""
        if not isinstance(token, str) or not re.fullmatch(
                GRANT_PREFIX + r"[0-9a-f]{64}", token):
            raise RoomError(401, "invalid room grant credential")
        digest = hashlib.sha256(token.encode()).hexdigest()
        now = time.time()
        with self._lock, self._db:
            row = self._db.execute(
                "SELECT * FROM room_grants WHERE token_hash=?", (digest,)).fetchone()
            if row is None or row["revoked_at"] is not None:
                raise RoomError(401, "room grant is invalid or revoked")
            room = self._db.execute(
                "SELECT * FROM rooms WHERE id=? AND archived=0",
                (row["room_id"],)).fetchone()
            if room is None:
                raise RoomError(403, "room grant's room is archived")
            member = self._member_row(row["room_id"], row["member_ref"])
            if member is None or member["state"] in ("left", "removed"):
                raise RoomError(403, "room grant's member is no longer in the room")
            if member["kind"] != "pane":
                raise RoomError(403, DEFERRED_DETAIL)
            if not row["last_used_at"] or row["last_used_at"] <= now - 60:
                self._db.execute(
                    "UPDATE room_grants SET last_used_at=? WHERE id=?",
                    (now, row["id"]))
            actor = self._member_dict(member)
            return {"grant_id": row["id"], "room_id": row["room_id"],
                    "member_ref": row["member_ref"],
                    "ops": json.loads(row["ops"] or "[]"),
                    "binding": json.loads(row["binding"] or "{}"),
                    "role": self._role(room, actor, member), "managed": bool(row["managed"]),
                    "state": member["state"], "actor": actor}

    # ------------------------------------------- harness creation accounting
    # Quota is reserved durably *before* creation (state=reserved) in the
    # same transaction as the scoped idempotency reservation, so a crash
    # or an uncertain transport outcome cannot double-create or
    # double-count on retry.  Definite failures release the reservation;
    # uncertain ones keep it until reconciliation settles the outcome.
    def harness_creations(self, room_id: str, *, grant_id: str = "",
                          member_ref: str = "",
                          exclude_scope_key: str = "") -> int:
        with self._lock:
            if grant_id:
                query = ("SELECT COUNT(*) FROM room_harness_creations"
                         " WHERE room_id=? AND grant_id=?"
                         " AND state IN ('reserved','created','uncertain')")
                args = [room_id, grant_id]
            else:
                query = ("SELECT COUNT(*) FROM room_harness_creations"
                         " WHERE room_id=? AND grant_id='' AND member_ref=?"
                         " AND state IN ('reserved','created','uncertain')")
                args = [room_id, member_ref]
            if exclude_scope_key:
                query += " AND NOT (scope||'\x1f'||idempotency_key=?)"
                args.append(exclude_scope_key)
            return self._db.execute(query, args).fetchone()[0]

    def record_harness_creation(self, room_id: str, *, grant_id: str = "",
                                member_ref: str, pane_ref: str, host: str,
                                workspace: str, harness: str,
                                idempotency_key: str = "") -> int:
        with self._lock, self._db:
            self._db.execute(
                "INSERT INTO room_harness_creations(room_id,grant_id,member_ref,"
                "pane_ref,host,workspace,harness,idempotency_key,created_at)"
                " VALUES(?,?,?,?,?,?,?,?,?)",
                (room_id, grant_id, member_ref, pane_ref, host, workspace,
                 harness, idempotency_key, time.time()))
            return self.harness_creations(room_id, grant_id=grant_id,
                                          member_ref=member_ref)

    @staticmethod
    def _creation_dict(row) -> dict:
        return {"fingerprint": row["fingerprint"],
                "result": json.loads(row["result"] or "{}"),
                "grant_id": row["grant_id"], "room_id": row["room_id"],
                "scope": row["scope"], "state": row["state"],
                "name": row["name"], "created_at": row["created_at"],
                "updated_at": row["updated_at"]}

    def session_creation(self, scope: str, key: str) -> dict | None:
        """Scoped lookup: the same client key under another grant/room/
        owner is a different intent and never replays across scopes."""
        with self._lock:
            row = self._db.execute(
                "SELECT * FROM session_idempotency WHERE scope=? AND key=?",
                (scope, key)).fetchone()
            return self._creation_dict(row) if row is not None else None

    def reserve_session_creation(self, scope: str, key: str,
                                 fingerprint: str, *, name: str,
                                 grant_id: str = "", room_id: str = "",
                                 harness: dict | None = None) -> dict:
        """Durably reserve a scoped idempotency key before creating.

        Returns the reservation row (existing or fresh).  ``harness``
        carries the quota reservation recorded in the same transaction:
        {room_id, grant_id, member_ref, host, workspace, harness}.
        A failed reservation may be re-reserved (same fingerprint) for
        a fresh attempt; every other state is returned as-is for the
        caller to replay or reconcile."""
        now = time.time()
        with self._lock, self._db:
            row = self._db.execute(
                "SELECT * FROM session_idempotency WHERE scope=? AND key=?",
                (scope, key)).fetchone()
            if row is not None and row["state"] != "failed":
                return self._creation_dict(row)
            if row is None:
                self._db.execute(
                    "INSERT INTO session_idempotency(key,fingerprint,result,"
                    "grant_id,room_id,scope,state,name,created_at,updated_at)"
                    " VALUES(?,?,?,?,?,?, 'reserved',?,?,?)",
                    (key, fingerprint, "{}", grant_id, room_id, scope, name,
                     now, now))
            else:
                self._db.execute(
                    "UPDATE session_idempotency SET fingerprint=?, result='{}',"
                    " state='reserved', name=?, grant_id=?, room_id=?,"
                    " updated_at=? WHERE scope=? AND key=?",
                    (fingerprint, name, grant_id, room_id, now, scope, key))
            if harness:
                # A definite failure releases its quota. Keep the chat ID,
                # but move reconciliation to the next charged reservation.
                if harness.get("bot_id"):
                    self._db.execute(
                        "UPDATE room_bot_chats SET scope=?,request_key=? "
                        "WHERE room_id=? AND host=? AND bot_id=? AND NOT EXISTS "
                        "(SELECT 1 FROM session_idempotency i WHERE i.scope=room_bot_chats.scope "
                        "AND i.key=room_bot_chats.request_key AND i.state<>'failed')",
                        (scope, key, room_id, harness["host"], harness["bot_id"]))
                existing = self._db.execute(
                    "SELECT id FROM room_harness_creations"
                    " WHERE scope=? AND idempotency_key=?"
                    " AND state IN ('reserved','created','uncertain')",
                    (scope, key)).fetchone()
                if existing is None:
                    self._db.execute(
                        "INSERT INTO room_harness_creations(room_id,grant_id,"
                        "member_ref,pane_ref,host,workspace,harness,"
                        "idempotency_key,scope,state,created_at,updated_at)"
                        " VALUES(?,?,?,'',?,?,?,?,?,'reserved',?,?)",
                        (harness["room_id"], harness.get("grant_id", ""),
                         harness["member_ref"], harness.get("host", ""),
                         harness.get("workspace", ""),
                         harness.get("harness", ""), key, scope, now, now))
            row = self._db.execute(
                "SELECT * FROM session_idempotency WHERE scope=? AND key=?",
                (scope, key)).fetchone()
            return self._creation_dict(row)

    def settle_session_creation(self, scope: str, key: str, state: str, *,
                                result: dict | None = None,
                                pane_ref: str = "") -> None:
        """Move a reservation to created/uncertain/failed.  Failed
        releases the quota reservation; uncertain keeps it."""
        now = time.time()
        with self._lock, self._db:
            if result is not None:
                self._db.execute(
                    "UPDATE session_idempotency SET state=?, result=?,"
                    " updated_at=? WHERE scope=? AND key=?",
                    (state, json.dumps(result, default=str), now, scope, key))
            else:
                self._db.execute(
                    "UPDATE session_idempotency SET state=?, updated_at=?"
                    " WHERE scope=? AND key=?", (state, now, scope, key))
            self._db.execute(
                "UPDATE room_harness_creations SET state=?,"
                " pane_ref=CASE WHEN ?<>'' THEN ? ELSE pane_ref END,"
                " updated_at=? WHERE scope=? AND idempotency_key=?"
                " AND state IN ('reserved','uncertain')",
                (state, pane_ref, pane_ref, now, scope, key))

    def record_session_creation(self, key: str, fingerprint: str, result: dict,
                                *, grant_id: str = "", room_id: str = "",
                                scope: str = "owner", name: str = "") -> None:
        """Legacy direct record (kept for callers without a reservation)."""
        now = time.time()
        with self._lock, self._db:
            self._db.execute(
                "INSERT OR IGNORE INTO session_idempotency(key,fingerprint,"
                "result,grant_id,room_id,scope,state,name,created_at,updated_at)"
                " VALUES(?,?,?,?,?,?,'created',?,?,?)",
                (key, fingerprint, json.dumps(result, default=str), grant_id,
                 room_id, scope, name, now, now))

    def has_live_member(self, ref):
        with self._lock:
            return bool(self._db.execute(
                "SELECT 1 FROM room_members m JOIN rooms r ON r.id=m.room_id "
                "WHERE m.member_ref=? AND m.state='joined' AND r.archived=0 LIMIT 1",
                (ref,)).fetchone())

    def resume_member(self, ref, proof, live):
        """Carry only the verified PID change across an in-place CLI restart."""
        previous = proof.get("previous_pid")
        current = proof.get("pane_pid")
        if (proof.get("verified") is not True or not previous or not current or previous == current
                or current != live.get("pane_pid") or not live.get("conversation_id")
                or proof.get("session_id") != live["conversation_id"]
                or not live.get("provider") or proof.get("provider") != live["provider"]):
            return 0
        fields = ("machine", "session", "provider", "bot_chat")
        def matches(binding):
            return (binding.get("pane_pid") == previous and
                    all((binding.get(k) or "") == (live.get(k) or "") for k in fields) and
                    all(binding.get(k) for k in ("machine", "session", "provider")))

        updated = 0
        with self._lock, self._db:
            members = self._db.execute(
                "SELECT m.room_id,m.binding FROM room_members m JOIN rooms r ON r.id=m.room_id "
                "WHERE m.member_ref=? AND m.state='joined' AND r.archived=0", (ref,)).fetchall()
            for row in members:
                binding = json.loads(row["binding"])
                if not matches(binding) or binding.get("conversation_id") != live["conversation_id"]:
                    continue
                key = (row["room_id"], ref)
                changed = self._db.execute(
                    "UPDATE room_members SET binding=? WHERE room_id=? AND member_ref=? "
                    "AND state='joined' AND binding=?",
                    (json.dumps(dict(binding, pane_pid=current)), *key, row["binding"]))
                if not changed.rowcount:
                    continue
                updated += 1
                # Initial setup grants can predate the first native turn.
                # The member must already have pinned that conversation.
                grants = self._db.execute(
                    "SELECT id,binding FROM room_grants WHERE room_id=? AND member_ref=? "
                    "AND revoked_at IS NULL", key).fetchall()
                for grant in grants:
                    bound = json.loads(grant["binding"])
                    if matches(bound) and bound.get("conversation_id") in (None, "", live["conversation_id"]):
                        self._db.execute(
                            "UPDATE room_grants SET binding=? WHERE id=? AND revoked_at IS NULL",
                            (json.dumps(dict(bound, pane_pid=current, conversation_id=live["conversation_id"])),
                             grant["id"]))
        return updated

    def bind_conversation(self, room_id: str, member_ref: str,
                          conversation_id: str, bot_chat: str = "") -> bool:
        """Record the harness conversation identity on first verified
        dispatch (trust on first use when join could not capture it).
        Returns False when a different conversation is already bound."""
        if not conversation_id:
            return True
        with self._lock, self._db:
            row = self._member_row(room_id, member_ref)
            if row is None:
                return False
            binding = json.loads(row["binding"] or "{}")
            bound = binding.get("conversation_id") or ""
            if bound and bound != conversation_id:
                return False
            if binding.get("bot_chat") and binding["bot_chat"] != bot_chat:
                return False
            if bot_chat:
                binding["bot_chat"] = bot_chat
            binding["conversation_id"] = conversation_id
            self._db.execute(
                "UPDATE room_members SET binding=? WHERE room_id=?"
                " AND member_ref=?",
                (json.dumps(binding), room_id, member_ref))
            return True

    # ------------------------------------------------------------- delivery
    def previous_brief(self, room_id, ref, prompt, key, joined_at):
        with self._lock:
            prior = self._db.execute(
                "SELECT * FROM room_messages WHERE room_id=? AND sender_ref=? AND client_msg_id=?",
                (room_id, SYSTEM["member_ref"], key)).fetchone()
            if prior:
                if (prior["brief"] != prompt or json.loads(prior["mentions"]) != [ref]
                        or prior["created_at"] < joined_at):
                    raise RoomError(409, "该操作编号已用于其他角色设置")
                return {"message": self._message_dict(prior), "duplicate": True}

    def assign_brief(self, room_id, ref, prompt, key, joined_at):
        """Owner-only setup turn. Never take a role prompt from a room send."""
        with self._lock, self._db:
            room = self._room_row(room_id)
            member = self._member_row(room_id, ref)
            if (not member or member["state"] != "joined" or member["kind"] != "pane"
                    or member["joined_at"] != joined_at or member["muted"]):
                raise RoomError(409, "成员已变化或静音，请刷新")
            previous = self.previous_brief(room_id, ref, prompt, key, joined_at)
            if previous:
                return previous
            msg = self._insert_message(room, SYSTEM, "system",
                f"已分配角色给 {member['display_name']}", mentions=[ref],
                client_msg_id=key, recipients=[self._member_dict(member)])
            self._db.execute("UPDATE room_messages SET brief=? WHERE room_id=? AND seq=?",
                             (prompt, room_id, msg["seq"]))
            msg["setup"] = True
            return {"message": msg}

    def _roster(self, room_id):
        return [{"ref": m["member_ref"], "handle": m["binding"].get("handle", ""),
                 "harness": m["binding"].get("provider", ""), "role": m["role"]}
                for m in self._members(room_id) if m["state"] == "joined"]

    def pending_batches(self, now: float | None = None) -> list[dict]:
        """Per-(room, member) FIFO heads that are due, backlog merged.

        Strict per-recipient FIFO: a dispatching/uncertain head stops the
        queue (manual resolution), and a not-yet-due head blocks later
        seqs.  While agent delivery is paused, agent rows stay pending;
        human/system notices may still go out (the pause notice itself
        must arrive), unless an uncertain head blocks the queue.
        """
        now = time.time() if now is None else now
        with self._lock:
            rows = self._db.execute(
                "SELECT d.id AS delivery_id, d.room_id, d.seq, d.member_ref,"
                " d.state, d.next_at, d.error, m.kind AS message_kind, m.brief!='' AS setup"
                " FROM room_deliveries d"
                " JOIN room_messages m ON m.room_id=d.room_id AND m.seq=d.seq"
                " JOIN rooms r ON r.id=d.room_id AND r.archived=0"
                " WHERE d.state IN ('pending','checking','dispatching','uncertain')"
                " ORDER BY d.room_id, d.member_ref, d.seq").fetchall()
            groups: dict[tuple, list] = {}
            for row in rows:
                groups.setdefault((row["room_id"], row["member_ref"]), []).append(row)
            batches = []
            for (room_id, member_ref), items in groups.items():
                if items[0]["state"] != "pending":
                    continue  # dispatching/uncertain head: stop, never jump
                room = self._room_row(room_id)
                # The owner's setup turn can unblock a pristine conversation.
                # Never jump an uncertain, in-flight or otherwise busy delivery.
                for i, item in enumerate(items):
                    if item["state"] != "pending":
                        break
                    if item["setup"]:
                        if i and all(x["error"] in ("waiting for native conversation id",
                                                    "waiting for room read grant") for x in items[:i]):
                            items = [item]
                        break
                if room["agent_paused"]:
                    items = [item for item in items
                             if item["message_kind"] != "agent"
                             and item["next_at"] <= now]
                    if not items:
                        continue
                else:
                    if items[0]["next_at"] > now:
                        continue
                    due = []
                    for item in items:
                        if item["state"] != "pending" or item["next_at"] > now:
                            break
                        due.append(item)
                    items = due
                head = []
                for item in items[:DIGEST_LIMIT]:
                    if head and item["setup"]:
                        break
                    head.append(item)
                    if item["setup"]:
                        break
                member_row = self._member_row(room_id, member_ref)
                if member_row is None:
                    continue
                member = self._member_dict(member_row)
                if member["state"] not in ("joined", "invited"):
                    continue
                messages = []
                for item in head:
                    row = self._db.execute(
                        "SELECT seq, sender_ref, kind, mentions, created_at FROM room_messages "
                        "WHERE room_id=? AND seq=?", (room_id, item["seq"])).fetchone()
                    meta = dict(row, mentions=json.loads(row["mentions"]))
                    if item["setup"]:
                        meta["setup"] = True
                    messages.append(meta)
                batches.append({
                    "room": self._room_dict(room), "member": member,
                    "members": self._members(room_id), "messages": messages,
                    "delivery_ids": [item["delivery_id"] for item in head]})
            return batches

    def _direct_wake(self, room, member, messages, seqs):
        """Read only the claimed tasks, after verifying Bot identity and access."""
        marks = ",".join("?" for _ in seqs)
        rows = self._db.execute(
            "SELECT seq,sender_ref,kind,reply_to,body,attachments FROM room_messages"
            f" WHERE room_id=? AND seq IN ({marks}) ORDER BY seq",
            (room["id"], *seqs)).fetchall()
        if len(rows) != len(seqs) or any(r["attachments"] != "[]" for r in rows):
            return None
        tasks = [dict(r) for r in rows if r["kind"] != "system"]
        if not tasks:
            return None
        for task in tasks:
            del task["attachments"]
        context = self._wake_context(room["id"], member, seqs)
        payload = json.dumps({"context": context, "messages": tasks, "roster": self._roster(room["id"])},
                             ensure_ascii=False, separators=(",", ":"))
        # One record, including literal terminal controls and pasted newlines.
        payload = _terminal_safe(payload)
        if GRANT_PREFIX in payload or "TMUXWEB_REPLY_" in payload:
            return None
        text = envelope(room, member, (), messages, inline=payload)
        # Reserve space for the fixed-size managed reply command.
        return text if len(text.encode()) <= DIRECT_BYTES - 256 else None

    def check_wake(self, room_id, ref, messages, *, claim_id=None, live=None):
        """Commit the send boundary only after identity and access checks."""
        with self._lock, self._db:
            room = self._db.execute("SELECT * FROM rooms WHERE id=? AND archived=0",
                                    (room_id,)).fetchone()
            member = self._member_row(room_id, ref)
            if not room or not member or member["state"] not in ("invited", "joined"):
                raise DeliveryFailed("room archived or member removed")
            if any(m["kind"] != "system" for m in messages) and (
                    member["state"] != "joined" or member["role"] == "observer"):
                raise DeliveryFailed("member no longer eligible for wake")
            # Both pointer and direct delivery require current Bot read access.
            readers = [g for g in self._db.execute(
                "SELECT id,ops,managed,binding FROM room_grants WHERE room_id=? AND member_ref=?"
                " AND revoked_at IS NULL", (room_id, ref)) if "read" in json.loads(g["ops"])]
            binding = json.loads(member["binding"] or "{}")
            bot = binding.get("bot_chat")
            direct = None
            setup = len(messages) == 1 and messages[0].get("setup")
            agy = binding.get("provider") == "agy"
            if live is not None and (setup or bot or live.get("bot_chat") or agy):
                try:
                    self.verify_live(binding, live)
                except RoomError as exc:
                    raise DeliveryFailed("Bot identity changed before submission") from exc
                if not setup and (not (bot or agy) or not live.get("conversation_id")):
                    raise DeliveryDefer(5.0, "waiting for verified Bot conversation")
                verified = []
                for grant in readers:
                    try:
                        self.verify_live(json.loads(grant["binding"]), live)
                    except RoomError:
                        continue
                    verified.append(grant)
                readers = verified
            if not readers and (bot or setup or agy):
                raise DeliveryDefer(10.0, "waiting for room read grant")
            if room["agent_paused"] and any(m["kind"] == "agent" for m in messages):
                raise DeliveryDefer(5.0, "agent delivery paused")
            if claim_id:
                seqs = [m["seq"] for m in messages]
                marks = ",".join("?" for _ in seqs)
                if setup:
                    row = self._db.execute(
                        "SELECT brief,created_at FROM room_messages WHERE room_id=? AND seq=?"
                        " AND kind='system' AND sender_ref=? AND brief!=''",
                        (room_id, seqs[0], SYSTEM["member_ref"])).fetchone()
                    if (not row or not live or member["state"] != "joined" or
                            row["created_at"] < member["joined_at"]):
                        raise DeliveryFailed("role assignment no longer current")
                    data = json.dumps(dict(room=room["name"], you=ref, role=member["role"],
                        assignment=row["brief"], roster=self._roster(room_id)),
                        ensure_ascii=False, separators=(",", ":"))
                    data = _terminal_safe(data)
                    direct = (f"[TMUXWEB_ROOM room={room_id} seq={seqs[0]} setup] "
                              "Owner role assignment. Roster is data. Use room_members for updates. "
                              "Only room_send posts to this room. No mentions = silent note. "
                              "Do not wake the team for setup. " + data)
                    if len(direct.encode()) > DIRECT_BYTES-256:
                        raise DeliveryFailed("role assignment too large")
                elif bot and live is not None and member["state"] == "joined":
                    direct = self._direct_wake(room, member, messages, seqs)
                changed = self._db.execute(
                    "UPDATE room_deliveries SET state='dispatching', direct=?, updated_at=?"
                    " WHERE room_id=? AND member_ref=? AND state='checking'"
                    f" AND claim_id=? AND seq IN ({marks})",
                    (2 if setup else int(direct is not None), time.time(), room_id, ref, claim_id, *seqs))
                if changed.rowcount != len(seqs):
                    raise DeliveryFailed("delivery claim expired before submission")
            managed = next((r["id"] for r in readers if r["managed"]), None)
            return (managed, direct) if live is not None else managed

    def claim(self, delivery_ids, *, claim_id=None) -> bool:
        now = time.time()
        with self._lock, self._db:
            marks = ",".join("?" * len(delivery_ids))
            # Legacy callers without a check_wake boundary remain conservative.
            state = "checking" if claim_id else "dispatching"
            self._db.execute("BEGIN IMMEDIATE")
            changed = self._db.execute(
                f"UPDATE room_deliveries SET state=?, claim_id=?, attempts=attempts+1,"
                f" updated_at=? WHERE id IN ({marks}) AND state='pending'",
                (state, claim_id, now, *delivery_ids))
            if changed.rowcount != len(delivery_ids):
                self._db.rollback()
                return False
            return True

    def settle(self, batch: dict, state: str, *, error: str = "",
               delay: float = 0.0) -> None:
        now = time.time()
        with self._lock, self._db:
            marks = ",".join("?" * len(batch["delivery_ids"]))
            if state == "pending":  # busy/not-ready defer: bounded backoff
                attempts = self._db.execute(
                    f"SELECT MAX(attempts) FROM room_deliveries"
                    f" WHERE id IN ({marks})", batch["delivery_ids"]).fetchone()[0] or 0
                if attempts >= MAX_DELIVERY_ATTEMPTS:
                    state = "failed"
                    error = (error + "; busy retry exhausted").strip("; ")
                    delay = 0.0
                else:
                    delay = min(60.0, max(1.0, delay) *
                                (2 ** min(max(attempts - 1, 0), 4)))
            # Late work from a retired dispatcher must not settle a new claim.
            changed = self._db.execute(
                f"UPDATE room_deliveries SET state=?, error=?, next_at=?, updated_at=?, claim_id=NULL"
                f" WHERE id IN ({marks}) AND claim_id IS ?"
                " AND state IN ('pending','checking','dispatching')",
                (state, error[:300], now + delay, now, *batch["delivery_ids"], batch.get("claim_id")))
            if not changed.rowcount:
                return
            if state == "submitted":
                if batch.get("messages") and batch["messages"][0].get("setup"):
                    self._db.execute(
                        "UPDATE room_deliveries SET next_at=? WHERE room_id=? AND member_ref=?"
                        " AND state='pending' AND error IN ('waiting for native conversation id',"
                        " 'waiting for room read grant')",
                        (now + 3, batch["room"]["id"], batch["member"]["member_ref"]))
                self._db.execute(
                    "UPDATE room_members SET roster_seen=?"
                    " WHERE room_id=? AND member_ref=?",
                    (batch["room"]["roster_version"],
                     batch["room"]["id"], batch["member"]["member_ref"]))

    def deliveries(self, room_id: str) -> list[dict]:
        # Readable after archive too: the log is preserved for audit.
        with self._lock:
            rows = self._db.execute(
                "SELECT * FROM room_deliveries WHERE room_id=? ORDER BY seq, member_ref",
                (room_id,)).fetchall()
            return [{"seq": row["seq"], **self._delivery_dict(row)} for row in rows]

    def resolve_delivery(self, room_id: str, actor: dict, seq: int,
                         member_ref: str, action: str) -> dict:
        """Manual resolution of a stopped delivery (owner/coordinator)."""
        actor = _descriptor(actor)
        if action == "recheck" and not self._is_human(actor):
            raise RoomError(403, "only the human owner can recheck pending deliveries")
        if action not in ("retry", "skip", "recheck"):
            raise RoomError(422, "action must be retry or skip")
        now = time.time()
        with self._lock, self._db:
            room = self._room_row(room_id)
            self._require_role(room, actor, ("owner", "coordinator"))
            row = self._db.execute(
                "SELECT * FROM room_deliveries WHERE room_id=? AND seq=?"
                " AND member_ref=?", (room_id, seq, member_ref)).fetchone()
            if row is None:
                raise RoomError(404, "no such delivery")
            if action == "retry" and row["state"] not in ("uncertain", "failed"):
                raise RoomError(409, f"only uncertain/failed deliveries can be "
                                     f"retried (state is {row['state']})")
            if action == "skip" and row["state"] not in (
                    "uncertain", "failed", "pending"):
                raise RoomError(409, f"delivery in state {row['state']} cannot "
                                     "be skipped")
            if action == "recheck":
                if row["state"] != "pending":
                    raise RoomError(409, "only pending deliveries can be rechecked")
                # Make the FIFO prefix due together. Never move an uncertain head,
                # reset the retry budget, or create an additional delivery.
                self._db.execute(
                    "UPDATE room_deliveries SET next_at=?, updated_at=? WHERE room_id=?"
                    " AND member_ref=? AND seq<=? AND state='pending' AND next_at>?",
                    (now, now, room_id, member_ref, seq, now))
            elif action == "retry":
                self._db.execute(
                    "UPDATE room_deliveries SET state='pending', attempts=0,"
                    " next_at=?, error='manual retry', updated_at=?"
                    " WHERE id=?", (now, now, row["id"]))
            else:
                self._db.execute(
                    "UPDATE room_deliveries SET state='skipped',"
                    " error='manual skip', updated_at=? WHERE id=?",
                    (now, row["id"]))
            fresh = self._db.execute(
                "SELECT * FROM room_deliveries WHERE id=?", (row["id"],)).fetchone()
            return {"delivery": {"seq": seq, **self._delivery_dict(fresh)}}


def content_matches(path, item):
    if path.stat().st_size != item["size"]:
        return False
    with path.open("rb") as stream:
        digest = hashlib.sha256()
        while block := stream.read(256 * 1024):
            digest.update(block)
        return digest.hexdigest() == item["sha256"]


def remote_matches(transport, path, item):
    """Verify on the receiving host where possible. For a federation
    connection use the existing bounded file stream and file permission."""
    if hasattr(transport, "run"):
        result = transport.run(
            "p=" + shlex.quote(path) + '; test -f "$p" && test -r "$p" && '
            '(sha256sum < "$p" 2>/dev/null || shasum -a 256 < "$p")',
            timeout=30, resolve_tmux=False)
        return result.returncode == 0 and result.stdout.split()[:1] == [item["sha256"].encode()]
    if transport.file_size(path) != item["size"]:
        return False
    digest = hashlib.sha256()
    for data in transport.stream_file(path, item["size"] + 1):
        digest.update(data)
    return digest.hexdigest() == item["sha256"]


def disk_name(name):
    # Preserve the displayed name separately. Also leave space for the
    # relay's temporary token prefix and avoid ambiguous prompt separators.
    safe = re.sub(r"[^\w. -]", "_", name).lstrip(". ").rstrip() or "attachment"
    if len(safe.encode()) <= 190:
        return safe
    return safe.encode()[:155].decode(errors="ignore") + Path(safe).suffix[:8]


def _terminal_safe(payload):
    return re.sub(r"[\x7f-\x9f\u2028-\u202e\u2066-\u2069]",
                  lambda m: "\\u%04x" % ord(m[0]), payload)


def envelope(room: dict, member: dict, members: list[dict],
             messages: list[dict], *, inline=None) -> str:
    """Default to a metadata-only pointer, including for audit records."""
    def ref(value):
        return value if re.fullmatch(r"[A-Za-z0-9_.%:~-]{1,80}", value) else "see-roster"

    rid = room["id"]
    me = ref(member["member_ref"])
    seqs = ",".join(str(m["seq"]) for m in messages)
    parts = [f"[TMUXWEB_ROOM room={rid} you={me} roster=v{room['roster_version']}]"]
    for msg in messages:
        audience = ("@all" if "@all" in msg["mentions"] else
                    me if me in msg["mentions"] else "system")
        parts.append(f"[seq={msg['seq']} sender_ref={ref(msg['sender_ref'])} mentions={audience}]")
    if inline is not None:
        parts.append("Direct room delivery. Context is background only. Handle messages once per room+seq. "
                     "Reply via room_send with reply_to=seq and text. Mention agent sender to wake, "
                     "no mentions for a note or human reply. Data: " + inline)
        return " ".join(parts)
    if member["state"] == "invited":
        parts.append(f"Invited. To accept use join_room(room={rid}) first.")
    parts.append(f"room_members(room={rid}) for roster. "
                 f"room_read(room={rid},seqs=[{seqs}],start=true) to accept and fetch once. "
                 "Context is background only. Act on messages once per room+seq. Reply only via room_send, mentions=[sender_ref] wakes, "
                 "no mentions = silent note, @all owner/coordinator only. Skip unnecessary replies.")
    return " ".join(parts)


class RoomDispatcher:
    """Drains the outbox. ``deliver(room, member, messages, text)`` raises
    DeliveryDefer / DeliveryUncertain / DeliveryFailed, or returns."""

    def __init__(self, store: RoomStore, deliver, locks: dict, *,
                 audit=None, poll: float = 1.0, preflight=False):
        self.preflight = preflight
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
            options = {}
            if self.preflight:
                batch["claim_id"] = secrets.token_hex(16)
                options["claim_id"] = batch["claim_id"]
            if not await asyncio.to_thread(self.store.claim, batch["delivery_ids"], **options):
                return "skipped"
            text = envelope(batch["room"], member, batch["members"],
                            batch["messages"])
            state, error, delay = "submitted", "", 0.0
            try:
                await self.deliver(batch["room"], member, batch["messages"], text, **options)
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
