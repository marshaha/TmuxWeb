"""Durable, grant-scoped receipts for signed host relay calls."""
import hashlib
import json
import secrets
import time

MAX_PENDING = 16
MAX_REPLY = 20000


def match_reply(row, transcript, *, limit=MAX_REPLY, newest=False):
    session = transcript.get("session_id")
    if not session:
        return
    result = ""
    if session != row["target_session"]:
        state = "target_changed"
    else:
        prefix = "TMUXWEB_REPLY_" + row["marker"] + ":"
        messages = transcript.get("messages") or []
        for msg in reversed(messages) if newest else messages:
            body = msg.get("text")
            if msg.get("role") != "assistant" or not isinstance(body, str) or not body.strip().startswith(prefix):
                continue
            raw = body.strip()[len(prefix):].strip()
            try:
                parsed = json.loads(raw)
            except (ValueError, RecursionError):
                continue
            if not isinstance(parsed, (str, dict, list)):
                continue
            result = parsed.strip() if isinstance(parsed, str) else raw
            if not result:
                continue
            if len(result) > limit or any(ord(c)<32 and c not in "\n\t" or ord(c)==127 for c in result):
                state, result = "invalid_reply", ""
            else:
                state = "ready"
            break
        else:
            return
    return state, result


class RelayReceipts:
    def __init__(self, nodes):
        self.nodes = nodes
        self.db = nodes.connection
        self.lock = nodes.lock
        with self.lock, self.db:
            self.db.execute("""CREATE TABLE IF NOT EXISTS host_receipts(
                grant_id TEXT NOT NULL, request_id TEXT NOT NULL, call TEXT UNIQUE NOT NULL,
                digest TEXT NOT NULL, parent TEXT NOT NULL, origin_session TEXT NOT NULL,
                child TEXT NOT NULL, target_session TEXT NOT NULL, marker TEXT NOT NULL,
                state TEXT NOT NULL, result TEXT NOT NULL DEFAULT '', delivery TEXT NOT NULL DEFAULT '',
                created REAL NOT NULL, due REAL NOT NULL, PRIMARY KEY(grant_id,request_id))""")
            self.db.execute("""CREATE INDEX IF NOT EXISTS host_receipts_due ON host_receipts(due)
                WHERE state IN ('dispatching','waiting','uncertain')""")

    def lookup(self, grant_id, request_id, text=None):
        with self.lock:
            row = self.db.execute("SELECT * FROM host_receipts WHERE grant_id=? AND request_id=?",
                                  (grant_id, request_id)).fetchone()
        if row and text is not None and row["digest"] != hashlib.sha256(text.encode()).hexdigest():
            raise ValueError("409: request_id already used for different text")
        return dict(row) if row else None

    def reserve(self, grant, request_id, text, parent, origin_session, child, target_session):
        with self.lock, self.db:
            self.db.execute("BEGIN IMMEDIATE")
            existing = self.db.execute("SELECT * FROM host_receipts WHERE grant_id=? AND request_id=?",
                                       (grant["id"], request_id)).fetchone()
            digest = hashlib.sha256(text.encode()).hexdigest()
            if existing:
                if existing["digest"] != digest:
                    raise ValueError("409: request_id already used for different text")
                return dict(existing), False
            if not self.nodes.active_relay_locked(grant["id"]):
                raise ValueError("403: relay grant expired or revoked")
            count, pending = self.db.execute("""SELECT count(*),count(CASE WHEN state != 'closed' AND delivery NOT IN
                ('received','session_changed','closed') THEN 1 END) FROM host_receipts WHERE grant_id=?""",
                (grant["id"],)).fetchone()
            if count >= 4096 or pending >= MAX_PENDING:
                raise ValueError("429: route receipt capacity reached")
            now = time.time()
            self.db.execute("""INSERT INTO host_receipts(grant_id,request_id,call,digest,parent,origin_session,
                child,target_session,marker,state,created,due) VALUES(?,?,?,?,?,?,?,?,?,'dispatching',?,?)""",
                (grant["id"], request_id, secrets.token_hex(12), digest, parent, origin_session, child,
                 target_session, secrets.token_hex(12), now, now))
            row = self.db.execute("SELECT * FROM host_receipts WHERE grant_id=? AND request_id=?",
                                  (grant["id"], request_id)).fetchone()
            return dict(row), True

    def dispatched(self, call, submitted):
        with self.lock, self.db:
            self.db.execute("UPDATE host_receipts SET state=? WHERE call=? AND state='dispatching'",
                            ("waiting" if submitted else "uncertain", call))

    def denied(self, call):
        with self.lock, self.db:
            self.db.execute("UPDATE host_receipts SET state='denied' WHERE call=? AND state='dispatching'", (call,))

    def due(self):
        now = time.time()
        with self.lock, self.db:
            self.db.execute("BEGIN IMMEDIATE")
            rows = self.db.execute("""SELECT * FROM host_receipts WHERE due<=? AND
                state IN ('dispatching','waiting','uncertain') ORDER BY due LIMIT 16""", (now,)).fetchall()
            for row in rows:
                delay = min(90, 5 + (now-row["created"])/10)
                self.db.execute("UPDATE host_receipts SET due=? WHERE call=?", (now+delay, row["call"]))
            return [dict(r) for r in rows if self.nodes.active_relay_locked(r["grant_id"])]

    def purge(self):
        with self.lock, self.db:
            self.db.execute("""DELETE FROM host_receipts WHERE NOT EXISTS
                (SELECT 1 FROM host_relay_grants g WHERE g.id=grant_id AND g.expires_at>?)""", (time.time(),))

    def observe(self, row, transcript):
        match = match_reply(row, transcript)
        if not match:
            return
        state, result = match
        with self.lock, self.db:
            self.db.execute("""UPDATE host_receipts SET state=?,result=? WHERE call=? AND
                state IN ('dispatching','waiting','uncertain')""", (state, result, row["call"]))

    def inbox(self, grant):
        with self.lock:
            rows = self.db.execute("""SELECT * FROM host_receipts WHERE grant_id=? AND state IN
                ('ready','target_changed','invalid_reply','denied') AND delivery NOT IN ('received','session_changed','closed')
                ORDER BY created LIMIT ?""", (grant, MAX_PENDING)).fetchall()
            return [dict(row) for row in rows]

    def close(self, grant, request_id):
        # Terminal states are immutable: closing tracking only marks
        # delivery closed (leaves the inbox); it must not overwrite a
        # ready/denied/etc. result or drop its reply. Idempotent.
        with self.lock, self.db:
            return self.db.execute(
                "UPDATE host_receipts SET delivery='closed' WHERE grant_id=? AND request_id=? "
                "AND delivery!='closed'",
                (grant, request_id)).rowcount

    def ack(self, grant, request_id, delivery):
        with self.lock, self.db:
            self.db.execute("""UPDATE host_receipts SET delivery=? WHERE grant_id=? AND request_id=?
                AND state IN ('ready','target_changed','invalid_reply','denied') AND delivery NOT IN ('received','session_changed','closed')
                AND (delivery='' OR ? IN ('received','session_changed','uncertain'))""",
                (delivery, grant, request_id, delivery))


def public(row, target):
    state = row["state"]
    return {"request_id": row["request_id"], "call": row["call"], "target": target,
            "return_result": True, "return_state": "uncertain" if state=="dispatching" else state,
            "delivery": row["delivery"] or "pending",
            **({"reply": row["result"]} if state=="ready" else {})}
