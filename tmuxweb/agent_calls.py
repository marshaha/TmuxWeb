"""Who asked whom, for how long, and what came back.

An agent asking another agent (relay `ask`) is a two-pane conversation: the
parent pane runs a CLI that called the MCP tool, the child pane is the agent that
answers. Nothing recorded that edge before, so "which agent is this result from,
and is it still waiting?" was answerable only by watching screens.

Rows are edges, not a single flat log:

    parent   pane id of the caller (empty when the caller is a human / curl)
    child    pane id that was asked
    status   running | ok | timeout | error
    question / reply   full text, so a result can be read without the transcript

The tree endpoint walks parent → child, so a chain A→B→C renders as a tree. A
cycle (A asks B, B asks A) is cut by the visited set — that happens for real when
two agents decide to consult each other.
"""
from __future__ import annotations

import json
import hashlib
import math
import os
import sqlite3
import threading
import time
import uuid
from collections import OrderedDict, defaultdict
from dataclasses import dataclass
from datetime import datetime

STATUSES = ("running", "ok", "timeout", "error")
MAX_TEXT = 20_000
RECEIPT_WINDOW = 600


def message_time(value):
    try:
        seconds = float(value)
        if seconds > 1e12:
            seconds /= 1000
    except (ValueError, TypeError, OverflowError):
        try:
            stamp = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
            if stamp.tzinfo is None:
                return None
            seconds = stamp.timestamp()
        except (ValueError, OverflowError, OSError):
            return None
    return seconds if math.isfinite(seconds) and seconds > 0 else None


def wire_hash(text):
    return hashlib.sha256(text.strip().replace("\r\n", "\n").encode()).hexdigest()


def matches_call(call, text):
    if call.wire_hash:
        return wire_hash(text) == call.wire_hash
    return text.strip().replace("\r\n", "\n") == call.question.strip().replace("\r\n", "\n")


def receipt_updates(rows, turns):
    """A call and a recorded user turn must each have exactly one candidate."""
    by_text = defaultdict(list)
    for row in rows:
        key = ("ask", row["wire_hash"]) if row["wire_hash"] else ("message", row["question"].strip().replace("\r\n", "\n"))
        by_text[key].append(row)
    candidates = defaultdict(list)
    for mid, (text, ts) in turns.items():
        matches = []
        rows_for_turn = by_text.get(("message", text), [])
        if text.startswith("[TMUXWEB_RELAY"):
            # Turn text arrives stripped with CRLF normalized, so this is
            # wire_hash(text) without re-stripping a long envelope.
            rows_for_turn = rows_for_turn + by_text.get(
                ("ask", hashlib.sha256(text.encode()).hexdigest()), [])
        for row in rows_for_turn:
            # Some harnesses record only whole seconds.
            earliest = int(row["created"]) if ts.is_integer() else row["created"]
            if earliest <= ts <= row["created"] + RECEIPT_WINDOW:
                matches.append(row)
        for row in matches:
            candidates[row["id"]].append((mid, ts, len(matches)))
    for call_id, matches in candidates.items():
        mid, ts, count = matches[0]
        if len(matches) == 1 and count == 1:
            yield mid, ts, call_id


@dataclass
class Call:
    id: str
    parent: str
    child: str
    question: str
    reply: str
    status: str
    source: str
    created: float
    finished: float
    error: str
    progress: str = ""
    deadline: float = 0
    received_at: float = 0
    receipt_session: str = ""
    receipt_message: str = ""
    wire_hash: str = ""

    task_stage: str = ""
    task_result: str = ""
    return_state: str = ""
    return_session: str = ""
    reply_message: str = ""
    reply_digest: str = ""

    def return_text(self):
        return "[TmuxWeb 委派结果 "+self.id+"]\n"+self.task_result


    @property
    def duration(self) -> float:
        end = self.finished or time.time()
        return round(max(0.0, end - self.created), 2)

    def as_dict(self, full: bool = False) -> dict:
        data = {
            "id": self.id, "parent": self.parent, "child": self.child,
            "status": self.status, "source": self.source,
            "created": self.created, "finished": self.finished,
            "duration": self.duration, "error": self.error, "progress": self.progress,
            "question": self.question if full or self.source in ("file_read", "file_write") else self.question[:280],
        }
        if full:
            data["reply"] = self.reply
        else:
            data["reply_preview"] = self.reply[:280]
        if self.source == "message" and self.task_stage:
            data["return_result"] = bool(self.return_session)
        if self.return_state:
            data["return_state"] = self.return_state
            if self.return_state == "waiting" and self.status == "error":
                data["return_state"] = "unsubmitted" if self.progress == "unsubmitted" else "send_failed"
        if self.wire_hash and not self.task_stage:
            data["relay_ask"] = True
        if self.task_stage:
            data["task_stage"] = self.task_stage
            data["task_result"] = self.task_result if full else self.task_result[:280]
        if self.received_at:
            data["received_at"] = self.received_at
        return data


def context_start(call, side, transcript):
    """Return the first following turn. Require the recorded receiver identity."""
    messages = transcript.get("messages") or []
    if side == "sent":
        # The receipt is the sender's actual record. Its surrounding turns have
        # timestamps, but harnesses do not expose a common sending tool-event ID.
        times = [message_time(m.get("timestamp")) for m in messages]
        if not any(ts is not None and ts <= call.created for ts in times):
            return None
        return next((i for i, ts in enumerate(times) if ts is not None and ts > call.created), len(messages))
    if not call.received_at or transcript.get("session_id") != call.receipt_session:
        return None
    for i, m in enumerate(messages):
        if (m.get("role") == "user" and str(m.get("id")) == call.receipt_message
                and message_time(m.get("timestamp")) == call.received_at
                and matches_call(call, m.get("text") or "")):
            return i + 1
    return None


class AgentCallStore:
    def __init__(self, path: str = ""):
        self.path = path or os.environ.get("TMUX_WEB_CALLS_DB") or "agent_calls.db"
        self._lock = threading.RLock()
        # Receipt turns already verified against their call row, keyed by
        # (child, session, message id): only new or changed tail turns pay
        # for a wire_hash. Values keep the exact verified text, so a reused
        # ordinal id with different text never hits. Bounded by entry count
        # and total cached characters; eviction only costs a re-verify.
        self._receipt_verified: OrderedDict = OrderedDict()
        self._receipt_verified_chars = 0
        self._connection = sqlite3.connect(self.path, check_same_thread=False)
        self._connection.row_factory = sqlite3.Row
        with self._lock:
            self._connection.execute("PRAGMA journal_mode=WAL")
            self._connection.execute(
                """CREATE TABLE IF NOT EXISTS calls (
                       id TEXT PRIMARY KEY,
                       parent TEXT NOT NULL DEFAULT '',
                       child TEXT NOT NULL DEFAULT '',
                       question TEXT NOT NULL DEFAULT '',
                       reply TEXT NOT NULL DEFAULT '',
                       status TEXT NOT NULL DEFAULT 'running',
                       source TEXT NOT NULL DEFAULT '',
                       created REAL NOT NULL,
                       finished REAL NOT NULL DEFAULT 0,
                       error TEXT NOT NULL DEFAULT ''
                   )"""
            )
            # Serialize migrations across workers opening a pre-receipt database.
            self._connection.execute("BEGIN IMMEDIATE")
            columns = {r[1] for r in self._connection.execute("PRAGMA table_info(calls)")}
            if "progress" not in columns:
                self._connection.execute("ALTER TABLE calls ADD COLUMN progress TEXT NOT NULL DEFAULT ''")
            if "deadline" not in columns:
                self._connection.execute("ALTER TABLE calls ADD COLUMN deadline REAL NOT NULL DEFAULT 0")
            if "received_at" not in columns:
                self._connection.execute("ALTER TABLE calls ADD COLUMN received_at REAL NOT NULL DEFAULT 0")
                self._connection.execute("ALTER TABLE calls ADD COLUMN receipt_session TEXT")
                self._connection.execute("ALTER TABLE calls ADD COLUMN receipt_message TEXT")
            if "wire_hash" not in columns:
                self._connection.execute("ALTER TABLE calls ADD COLUMN wire_hash TEXT NOT NULL DEFAULT ''")
            if "task_stage" not in columns:
                self._connection.execute("ALTER TABLE calls ADD COLUMN task_stage TEXT NOT NULL DEFAULT ''")
                self._connection.execute("ALTER TABLE calls ADD COLUMN task_result TEXT NOT NULL DEFAULT ''")
            for field in ("return_state", "return_session", "reply_message", "reply_digest"):
                if field not in columns:
                    self._connection.execute(f"ALTER TABLE calls ADD COLUMN {field} TEXT NOT NULL DEFAULT ''")
            if "receipt_changed" not in columns:
                self._connection.execute("ALTER TABLE calls ADD COLUMN receipt_changed REAL NOT NULL DEFAULT 0")
            self._connection.execute("""CREATE TRIGGER IF NOT EXISTS receipt_changed_at
                AFTER UPDATE OF task_stage,task_result,return_session,return_state,received_at,
                                receipt_session,receipt_message,progress ON calls
                WHEN NEW.task_stage!=OLD.task_stage OR NEW.task_result!=OLD.task_result OR
                     NEW.return_session!=OLD.return_session OR NEW.return_state!=OLD.return_state OR
                     NEW.receipt_session IS NOT OLD.receipt_session OR NEW.receipt_message IS NOT OLD.receipt_message OR
                     NEW.received_at!=OLD.received_at OR NEW.progress!=OLD.progress
                BEGIN UPDATE calls SET receipt_changed=CAST(strftime('%s','now') AS REAL) WHERE id=NEW.id; END""")
            # Incremental sender-history revision: every update of a field
            # the history payload or receipt matching can observe bumps the
            # row's own history_version. A trigger (not call-site
            # bookkeeping) so direct-SQL writers such as relay_jobs bump
            # too, in the same transaction. The inner UPDATE touches only
            # history_version, which no trigger watches, so it cannot
            # recurse. Inserts need no bump: the revision's row count and
            # ordered id list already move when a row enters the window.
            if "history_version" not in columns:
                self._connection.execute(
                    "ALTER TABLE calls ADD COLUMN history_version INTEGER NOT NULL DEFAULT 0")
            watched = ("parent", "child", "question", "source", "created", "status",
                       "progress", "received_at", "task_stage", "return_state",
                       "return_session", "wire_hash")
            changed = " OR ".join(f"NEW.{field} IS NOT OLD.{field}" for field in watched)
            self._connection.execute(
                f"CREATE TRIGGER IF NOT EXISTS calls_history_update "
                f"AFTER UPDATE OF {','.join(watched)} ON calls WHEN {changed} "
                f"BEGIN UPDATE calls SET history_version=history_version+1 "
                f"WHERE id=NEW.id; END")
            # Covering index for the history window scan (filter, order and
            # revision aggregates without touching wide call rows) and for
            # outbound's return_state filter.
            self._connection.execute(
                "CREATE INDEX IF NOT EXISTS calls_history ON calls(parent, created DESC, "
                "id DESC, return_session, source, (wire_hash!=''), return_state, history_version)")
            self._connection.execute("CREATE INDEX IF NOT EXISTS calls_returns ON calls(return_state, created) WHERE return_state!=''")
            self._connection.execute("CREATE INDEX IF NOT EXISTS calls_tasks ON calls(created DESC) WHERE task_stage!=''")
            self._connection.execute("CREATE INDEX IF NOT EXISTS calls_reviews ON calls(task_stage) WHERE task_stage='review'")
            self._connection.execute("""CREATE INDEX IF NOT EXISTS calls_pending_tasks ON calls(created DESC)
                WHERE task_stage IN ('assigned','working','review') AND status NOT IN ('error','timeout')""")
            self._connection.execute("""CREATE TABLE IF NOT EXISTS relay_results (
                seq INTEGER PRIMARY KEY AUTOINCREMENT, call_id TEXT NOT NULL UNIQUE)""")
            self._connection.execute("""CREATE TRIGGER IF NOT EXISTS record_relay_result
                AFTER UPDATE OF status, task_stage ON calls
                WHEN NEW.parent!='' AND (NEW.status IN ('error','timeout')
                    OR NEW.task_stage IN ('delivered','failed') OR (NEW.source!='message' AND NEW.status='ok'))
                BEGIN INSERT OR IGNORE INTO relay_results(call_id) VALUES(NEW.id); END""")
            self._connection.execute("CREATE UNIQUE INDEX IF NOT EXISTS calls_receipt ON "
                                     "calls(child, receipt_session, receipt_message) WHERE received_at>0")
            self._connection.execute("CREATE INDEX IF NOT EXISTS calls_unreceived ON calls(created, child) "
                                     "WHERE source='message' AND parent!='' AND received_at=0 AND progress='submitted'")
            self._connection.execute("CREATE INDEX IF NOT EXISTS calls_parent ON calls (parent, created)")
            self._connection.execute("CREATE INDEX IF NOT EXISTS calls_child ON calls (child, created)")
            self._connection.commit()

    def claim_handoff(self, revision: str) -> bool:
        """Claim a terminal delivery before the paste, including across workers and restarts."""
        now = time.time()
        with self._lock, self._connection:
            self._connection.execute("CREATE TABLE IF NOT EXISTS handoff_deliveries (revision TEXT PRIMARY KEY, created REAL NOT NULL)")
            self._connection.execute("DELETE FROM handoff_deliveries WHERE created < ?", (now-86400,))
            return bool(self._connection.execute(
                "INSERT OR IGNORE INTO handoff_deliveries VALUES (?,?)", (revision, now)).rowcount)

    def import_host_receipt(self, key, pane, session, target, result):
        # Redelivery after losing the acknowledgement finds the same local outbox row.
        ident = key[:12]
        now = time.time()
        with self._lock, self._connection:
            self._connection.execute("""INSERT OR IGNORE INTO calls
                (id,parent,child,source,created,finished,status,progress,task_stage,reply,task_result,
                 return_session,return_state,reply_digest) VALUES (?,?,?,'host_receipt',?,?,'ok',
                 'submitted','delivered',?,?,?,'ready',?)""",
                (ident, pane, target, now, now, result, result, session, key))
            row = self.get(ident)
            if row.source != "host_receipt" or row.reply_digest != key or row.parent != pane or row.return_session != session:
                raise ValueError("conflicting local receipt")
            return row

    def start(self, parent: str, child: str, question: str, source: str = "", timeout: float = 0, *, delegate=False, wire_hash="", return_session="") -> Call:
        call = Call(id=uuid.uuid4().hex[:12], parent=parent or "", child=child or "",
                    question=(question or "")[:MAX_TEXT], reply="", status="running",
                    source=source or "", created=time.time(), finished=0.0, error="")
        call.return_session = return_session
        call.return_state = "waiting" if return_session else ""
        call.wire_hash = wire_hash
        call.task_stage = "assigned" if delegate else ""
        call.deadline = call.created + timeout if timeout else 0
        with self._lock:
            self._connection.execute(
                "INSERT INTO calls (id,parent,child,question,reply,status,source,created,finished,error,deadline,task_stage,wire_hash,return_session,return_state)"
                " VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (call.id, call.parent, call.child, call.question, "", "running",
                 call.source, call.created, 0.0, "", call.deadline, call.task_stage, wire_hash, return_session, call.return_state))
            self._connection.commit()
        return call

    def progress(self, call_id, stage):
        with self._lock, self._connection:
            self._connection.execute("UPDATE calls SET progress=? WHERE id=? AND progress!=?",
                                     (stage, call_id, stage))

    def outbound(self, parent, limit=8):
        # Only the columns as_dict() reads, with the wide text fields cut to
        # the preview length in SQL (substr counts characters, like the
        # Python slices in as_dict) instead of hauling full question, reply
        # and task_result bodies out of the row on every status poll.
        # return_session / wire_hash are only tested for truthiness there.
        with self._lock:
            rows = self._connection.execute(
                "SELECT id, parent, child, status, source, created, finished, error, "
                "progress, deadline, received_at, task_stage, return_state, "
                "CASE WHEN source IN ('file_read','file_write') THEN question "
                "ELSE substr(question,1,280) END AS question, "
                "substr(reply,1,280) AS reply, substr(task_result,1,280) AS task_result, "
                "(return_session!='') AS return_session, (wire_hash!='') AS wire_hash, "
                "'' AS receipt_session, '' AS receipt_message, "
                "'' AS reply_message, '' AS reply_digest "
                "FROM calls WHERE parent=? AND created>=? AND return_state != 'received' "
                "ORDER BY created DESC LIMIT ?",
                (parent, time.time()-86400, limit)).fetchall()
        return [self._call(row).as_dict() for row in rows]

    def sender_history(self, parent, session, first, has_more, revision=""):
        """Recover sent chat turns independently of the short-lived delivery tracker."""
        # Unbound legacy calls require a timestamp in the visible conversation.
        # Explicitly bound calls may precede its first native message.
        lower = first if first else float("inf")
        window = ("SELECT id, created, history_version FROM calls "
                  "WHERE parent=? AND (source='message' OR wire_hash!='') "
                  "AND ((return_session=? AND created>=?) OR (return_session='' AND created>=?)) "
                  "ORDER BY created DESC, id DESC LIMIT 500")
        args = (parent, session, lower if has_more else 0, lower)
        with self._lock:
            # Revision from the incrementally maintained history_version,
            # aggregated over the same 500-row window the payload uses, in
            # one index-only scan. No missed bump: the ordered id list
            # moves whenever window membership or order changes (insert,
            # delete, a row entering or leaving a full window), and a
            # watched update to a row that stays in the window increments
            # its version, so the version sum moves even for a middle row
            # (a max would miss it). A change outside the window that does
            # not enter it cannot alter the payload. The 9s poll therefore
            # never materializes or hashes 500 payload rows when nothing
            # changed; only the id list crosses into Python.
            count, version, ids_key = self._connection.execute(
                f"SELECT COUNT(*), COALESCE(SUM(history_version),0), "
                f"COALESCE(group_concat(id,'|'),'') FROM ({window})",
                args).fetchone()
            digest = hashlib.sha256(
                f"{parent}|{session}|{first}|{bool(has_more)}|{count}|{version}|".encode()
                + ids_key.encode()).hexdigest()[:24]
            if digest == revision:
                return {"revision": digest}
            calls = []
            if count:
                ids = [row[0] for row in self._connection.execute(
                    f"SELECT id FROM ({window})", args)]
                marks = ",".join("?" for _ in ids)
                calls = [dict(row) for row in self._connection.execute(f"""
                    SELECT id, parent, child, created, question, status, progress, received_at,
                           task_stage, return_state, source, (wire_hash!='' AND task_stage='') AS relay_ask
                    FROM calls WHERE id IN ({marks}) ORDER BY created,id""", ids)]
            return {"revision": digest, "calls": calls}

    def unsettled_for(self, pane: str) -> bool:
        """Only sleep eligibility expires. Never mark a task completed or acknowledge it.
        A recorded delivery to a child with no requested return, or a delivered
        result already submitted back, can stop holding an idle pane after a week.
        A missing delivery, required answer, uncertain send or active task cannot.
        """
        now = time.time()
        with self._lock:
            return self._connection.execute("""
                SELECT 1 FROM calls WHERE (parent=? OR child=?) AND
                NOT (source='message' AND status='ok' AND progress='submitted'
                     AND received_at>0 AND finished>0 AND created>0
                     AND COALESCE(receipt_session,'')!='' AND COALESCE(receipt_message,'')!=''
                     AND max(created,finished,received_at,receipt_changed) < ?
                     AND ((task_stage='assigned' AND return_state='' AND return_session='' AND task_result='')
                          OR (task_stage='delivered' AND return_state='submitted' AND task_result!='')))
                AND (status NOT IN ('ok','error','timeout') OR
                 (status='ok' AND (task_stage NOT IN ('','delivered','failed')
                      OR return_state NOT IN ('','received','inline')
                      OR (source='message' AND progress='submitted' AND received_at=0
                          AND created>=?))))
                 LIMIT 1""", (pane, pane, now-7*86400, now-86400)).fetchone() is not None

    def pending_recipients(self):
        with self._lock:
            return dict(self._connection.execute(
                "SELECT child, MAX(created) FROM ("
                "SELECT child, created FROM calls WHERE source='message' AND parent!='' "
                "AND progress='submitted' AND received_at=0 AND created>=? UNION ALL "
                "SELECT child, MAX(created,receipt_changed,received_at,finished) FROM calls WHERE return_state='waiting' AND status='ok' "
                "AND progress='submitted' AND MAX(created,receipt_changed,received_at,finished)>=? UNION ALL "
                "SELECT parent, MAX(created,receipt_changed,finished) FROM calls "
                "WHERE return_state IN ('sending','submitted','uncertain') "
                "AND MAX(created,receipt_changed,finished)>=?) GROUP BY child",
                (time.time()-86400,time.time()-7*86400,time.time()-7*86400)))

    def match_receipts(self, child, transcript, known_only=False):
        """Correlate whole user turns, then return verified routes for this transcript page."""
        session = transcript.get("session_id")
        if not session:
            return {}
        with self._lock:
            if not self._connection.execute(
                    "SELECT 1 FROM calls WHERE child=? AND ((source='message' AND parent!='') OR wire_hash!='') LIMIT 1",
                    (child,)).fetchone():
                return {}
        # Keep turn text raw here: already-verified turns are recognized by
        # exact text comparison, so only new or changed tail turns are
        # stripped and hashed below.
        turns = {}
        for message in transcript.get("messages") or ():
            if message.get("role") != "user" or message.get("id") is None:
                continue
            ts = message_time(message.get("timestamp"))
            if ts is not None:
                turns[str(message["id"])] = (str(message.get("text") or ""), ts)
        if not turns:
            return {}
        slots = ",".join("?" for _ in turns)
        # question is only compared for rows without a wire_hash; do not
        # haul the full envelope text out for relay asks.
        lookup = ("SELECT receipt_message, CASE WHEN wire_hash!='' THEN '' ELSE question END AS question, wire_hash, source, status, progress, deadline, received_at, parent, child, id, task_stage, substr(task_result,1,280) AS task_result FROM calls "
                  f"WHERE child=? AND receipt_session=? AND received_at>0 AND receipt_message IN ({slots})")
        keys = (child, session, *turns)

        def verified(row, mid, raw):
            """True when this turn still matches its recorded receipt.

            A cache hit requires the identical raw text and the identical
            row binding (call id, wire_hash, question) that verified
            before, so it proves the same equality the hash would; route
            fields are still read fresh from the row by the caller.
            """
            key = (child, session, mid)
            cached = self._receipt_verified.get(key)
            if cached is not None and cached == (row["id"], row["wire_hash"], row["question"], raw):
                self._receipt_verified.move_to_end(key)
                return True
            text = raw.strip().replace("\r\n", "\n")
            same = (hashlib.sha256(text.encode()).hexdigest() == row["wire_hash"]
                    if row["wire_hash"]
                    else text == row["question"].strip().replace("\r\n", "\n"))
            if cached is not None:
                self._receipt_verified_chars -= len(cached[2]) + len(cached[3])
                del self._receipt_verified[key]
            if same:
                entry = (row["id"], row["wire_hash"], row["question"], raw)
                self._receipt_verified[key] = entry
                self._receipt_verified_chars += len(entry[2]) + len(entry[3])
                while (len(self._receipt_verified) > 4096
                       or self._receipt_verified_chars > 4_000_000):
                    _, evicted = self._receipt_verified.popitem(last=False)
                    self._receipt_verified_chars -= len(evicted[2]) + len(evicted[3])
            return same

        def linked():
            result = {}
            for row in self._connection.execute(lookup, keys):
                mid = row["receipt_message"]
                # Some legacy adapters generate IDs from a row's position in the page.
                raw, ts = turns[mid]
                if ts == row["received_at"] and verified(row, mid, raw):
                    result[mid] = {"parent": row["parent"], "child": row["child"], "id": row["id"]}
                    if row["wire_hash"] and not row["task_stage"]:
                        status = row["status"]
                        if status == "running" and 0 < row["deadline"] < time.time()-15:
                            status = "timeout"
                        result[mid].update(relay_ask=True, source=row["source"], status=status, progress=row["progress"])
                    if row["task_stage"]:
                        result[mid].update(task_stage=row["task_stage"], task_result=row["task_result"])
            return result

        with self._lock, self._connection:
            existing = linked()
            if known_only:
                return existing
            fresh = {mid: (raw.strip().replace("\r\n", "\n"), ts)
                     for mid, (raw, ts) in turns.items() if mid not in existing}
            if not fresh:
                return existing
            times = [ts for _, ts in fresh.values()]
            rows = self._connection.execute(
                "SELECT id, CASE WHEN wire_hash!='' THEN '' ELSE question END AS question, "
                "created, wire_hash FROM calls WHERE child=? AND "
                "((source='message' AND parent!='' AND progress='submitted') OR wire_hash!='') AND received_at=0 AND created BETWEEN ? AND ? LIMIT 513",
                (child, min(times)-RECEIPT_WINDOW, max(times)+1)).fetchall()
            if not rows or len(rows) > 512:
                return existing
            changes = [(session, mid, ts, call_id) for mid, ts, call_id in receipt_updates(rows, fresh)]
            if not changes:
                return existing
            self._connection.executemany(
                "UPDATE OR IGNORE calls SET receipt_session=?, receipt_message=?, received_at=? "
                "WHERE id=? AND received_at=0", changes)
            return linked()

    def enable_return(self, ident, parent, session):
        with self._lock, self._connection:
            self._connection.execute("""UPDATE calls SET return_state=CASE WHEN task_stage IN ('delivered','failed')
                THEN 'ready' ELSE 'waiting' END,return_session=? WHERE id=? AND parent=? AND task_stage!=''
                AND source='message' AND status='ok' AND progress='submitted' AND return_state=''""",(session,ident,parent))

    def observe_answers(self, child, transcript, routes):
        """Only the verified user anchor owns following assistant messages in this turn."""
        active = None
        for msg in transcript.get("messages", []):
            mid = str(msg.get("id") or "")
            if msg.get("role") == "user":
                route = routes.get(mid) or {}
                active = self.get(route["id"]) if route.get("task_stage") in ("assigned","working") else None
                if active and (active.return_state!="waiting" or active.receipt_session!=transcript.get("session_id")):
                    active = None
                anchor = msg.get("text") or ""
                continue
            if not active or msg.get("role")!="assistant" or not mid:
                continue
            text = msg.get("text")
            if not isinstance(text,str) or not text.strip():
                continue
            final = msg.get("turn_final") is True
            if active.wire_hash:
                marker = anchor.rstrip().rsplit("\n",1)[-1]
                if marker.startswith("TMUXWEB_REPLY_") and text.strip().startswith(marker):
                    try:
                        raw = text.strip()[len(marker):].strip()
                        parsed = json.loads(raw)
                    except (ValueError, RecursionError):
                        continue
                    if isinstance(parsed,(dict,list,str)):
                        text = parsed if isinstance(parsed,str) else raw
                        final = True
            if final and text.strip():
                with self._lock, self._connection:
                    self._connection.execute("""UPDATE calls SET task_stage='delivered',task_result=?,reply=?,
                        reply_message=?,reply_digest=?,return_state='ready' WHERE id=? AND return_state='waiting'
                        AND status='ok' AND progress='submitted' AND task_stage IN ('assigned','working')""",
                        (text[:MAX_TEXT],text[:MAX_TEXT],mid,wire_hash(msg["text"]),active.id))
                active=None

    def ready_return_ids(self):
        with self._lock, self._connection:
            self._connection.execute("UPDATE calls SET return_state='uncertain' WHERE return_state='sending' "
                                     "AND receipt_changed<?", (time.time()-300,))
            return [row[0] for row in self._connection.execute(
                "SELECT id FROM calls WHERE return_state='ready' ORDER BY created")]

    def return_transition(self, ident, before, after):
        with self._lock, self._connection:
            return self._connection.execute("UPDATE calls SET return_state=? WHERE id=? AND return_state=?",
                                            (after,ident,before)).rowcount==1

    def return_routes(self, pane, data):
        """Authenticate both the original assistant reply and the returned user turn."""
        session=data.get("session_id")
        if not session:
            return {}
        found={}
        with self._lock, self._connection:
            if not self._connection.execute("SELECT 1 FROM calls WHERE (child=? OR parent=?) AND return_state!='' LIMIT 1",
                                            (pane,pane)).fetchone():
                return {}
            msgs=data.get("messages") or []
            ids=[str(m["id"]) for m in msgs if m.get("role")=="assistant" and m.get("id") is not None]
            by_id={}
            if ids:
                slots=",".join("?" for _ in ids)
                by_id={row["reply_message"]: self._call(row) for row in self._connection.execute(
                    f"SELECT * FROM calls WHERE child=? AND receipt_session=? AND reply_message IN ({slots})",
                    (pane,session,*ids))}
            for msg in msgs:
                mid=str(msg.get("id"))
                body=msg.get("text") or ""
                if msg.get("role")=="user" and body.startswith("[TmuxWeb 委派结果 "):
                    ident=body.split("]",1)[0][len("[TmuxWeb 委派结果 "):]
                    call=self.get(ident) if len(ident)==12 else None
                    if not (call and call.parent==pane and call.return_session==session and
                            call.return_state in ("sending","submitted","uncertain","received") and body==call.return_text()):
                        continue
                    self._connection.execute("UPDATE calls SET return_state='received' WHERE id=? AND return_state!='received'",(ident,))
                else:
                    call=by_id.get(mid) if msg.get("role")=="assistant" else None
                    if not call or call.reply_digest!=wire_hash(body): continue
                found[mid]={"id":call.id,"parent":call.parent,"child":call.child,"body":call.task_result}
        return found

    def finish(self, call_id: str, reply: str = "", status: str = "ok",
               error: str = "") -> Call | None:
        if status not in STATUSES or status == "running":
            raise ValueError(f"bad terminal status: {status}")
        with self._lock:
            self._connection.execute(
                "UPDATE calls SET reply=?, status=?, error=?, finished=? WHERE id=?",
                ((reply or "")[:MAX_TEXT], status, error or "", time.time(), call_id))
            self._connection.commit()
        return self.get(call_id)

    def update_task(self, call_id, child, stage, result=""):
        if stage == "working" and result:
            raise ValueError("开始执行时无需提交结果")
        if stage not in ("working", "delivered", "failed") or (stage != "working" and not result.strip()):
            raise ValueError("交付或失败时请填写结果")
        with self._lock, self._connection:
            # A guarded update also serializes independent server processes.
            self._connection.execute("""UPDATE calls SET task_stage=?, task_result=?,
                return_state=CASE WHEN return_state='waiting' AND ? IN ('failed','delivered') THEN 'ready' ELSE return_state END
                WHERE id=? AND child=? AND status='ok' AND progress='submitted' AND
                (task_stage='assigned' AND ?='working' OR task_stage='working' AND ? IN ('delivered','failed'))""",
                (stage, result, stage, call_id, child, stage, stage))
            call = self.get(call_id)
            if not call or call.child != child or not call.task_stage:
                raise KeyError(call_id)
            if call.task_stage != stage or call.task_result != result:
                raise ValueError("任务状态已变化，请刷新")
            return call.as_dict(full=True)

    def tasks(self, pane):
        with self._lock:
            rows = self._connection.execute("""SELECT * FROM calls WHERE task_stage!=''
                AND (parent=? OR child=?) ORDER BY created DESC LIMIT 100""", (pane, pane)).fetchall()
        return [self._call(row).as_dict() for row in rows]

    def file_review(self, child, requester, operation, path):
        ident = uuid.uuid4().hex[:12]
        with self._lock, self._connection:
            self._connection.execute("""INSERT INTO calls(id,parent,child,question,status,source,created,task_stage)
                VALUES(?,?,?,?,?,?,?,'review')""",
                (ident, requester, child, path, "ok", "file_" + operation, time.time()))
        return self.get(ident).as_dict(full=True)

    def decide_file_review(self, ident, stage):
        if stage not in ("acknowledged", "declined"):
            raise ValueError("无效的审阅结果")
        with self._lock, self._connection:
            self._connection.execute("""UPDATE calls SET task_stage=?, finished=? WHERE id=? AND
                source IN ('file_read','file_write') AND task_stage='review'""", (stage,time.time(),ident))
            call = self.get(ident)
            if not call or call.source not in ("file_read","file_write"):
                raise KeyError(ident)
            if call.task_stage != stage:
                raise ValueError("此申请已处理")
            return call.as_dict(full=True)

    def review_count(self):
        with self._lock:
            return self._connection.execute("SELECT count(*) FROM calls WHERE task_stage='review'").fetchone()[0]

    def pending_tasks(self):
        with self._lock:
            rows = self._connection.execute("""SELECT * FROM calls WHERE task_stage!=''
                AND task_stage IN ('assigned','working','review') AND status NOT IN ('error','timeout')
                ORDER BY created DESC LIMIT 100""").fetchall()
        return [self._call(row).as_dict() for row in rows]

    def results(self, after=None):
        with self._lock:
            if after is None:
                query = "SELECT seq,c.* FROM relay_results r JOIN calls c ON c.id=r.call_id ORDER BY seq DESC LIMIT 50"
                rows = self._connection.execute(query).fetchall()[::-1]
            else:
                rows = self._connection.execute("""SELECT seq,c.* FROM relay_results r JOIN calls c ON c.id=r.call_id
                    WHERE seq>? ORDER BY seq LIMIT 50""", (after,)).fetchall()
        return {"items": [dict(self._call(row).as_dict(), seq=row["seq"]) for row in rows],
                "cursor": rows[-1]["seq"] if rows else after or 0}

    def get(self, call_id: str) -> Call | None:
        with self._lock:
            row = self._connection.execute("SELECT * FROM calls WHERE id=?", (call_id,)).fetchone()
        return self._call(row) if row else None

    def recent(self, pane: str = "", limit: int = 50) -> list[Call]:
        """Calls that touched this pane (either side), newest first."""
        limit = max(1, min(int(limit), 500))
        with self._lock:
            if pane:
                rows = self._connection.execute(
                    "SELECT * FROM calls WHERE parent=? OR child=? ORDER BY created DESC LIMIT ?",
                    (pane, pane, limit)).fetchall()
            else:
                rows = self._connection.execute(
                    "SELECT * FROM calls ORDER BY created DESC LIMIT ?", (limit,)).fetchall()
        return [self._call(row) for row in rows]

    def relationships(self, aliases: set[str], limit: int) -> list[dict]:
        """One active or most recent assignment per peer and direction."""
        refs = sorted(aliases)
        slots = ",".join("?" for _ in refs)
        query = f"""WITH edges AS (
            SELECT id, child AS peer, 'child' AS relation, status, created
            FROM calls WHERE parent IN ({slots}) AND child != '' AND source NOT IN ('file_read','file_write')
            UNION ALL
            SELECT id, parent AS peer, 'parent' AS relation, status, created
            FROM calls WHERE child IN ({slots}) AND parent != '' AND source NOT IN ('file_read','file_write')
        ), ranked AS (
            SELECT *, row_number() OVER (PARTITION BY peer, relation
                ORDER BY (status='running') DESC, created DESC, id DESC) AS rank FROM edges
        )
        SELECT calls.*, ranked.peer, ranked.relation FROM ranked JOIN calls USING(id)
        WHERE rank=1 ORDER BY (calls.status='running') DESC, calls.created DESC, calls.id DESC LIMIT ?"""
        with self._lock:
            rows = self._connection.execute(query, (*refs, *refs, max(1, min(200, limit)))).fetchall()
        return [dict(self._call(row).as_dict(), peer=row["peer"], relation=row["relation"]) for row in rows]

    def tree(self, pane: str, depth: int = 3, limit: int = 50) -> dict:
        """Children of `pane`, recursively, with cycles cut."""
        seen = {pane}
        def walk(node: str, level: int) -> list[dict]:
            if level > max(1, depth):
                return []
            children = []
            with self._lock:
                rows = self._connection.execute(
                    "SELECT * FROM calls WHERE parent=? ORDER BY created ASC LIMIT ?",
                    (node, max(1, min(int(limit), 200)))).fetchall()
            for row in rows:
                call = self._call(row)
                entry = call.as_dict()
                if call.child and call.child not in seen:
                    seen.add(call.child)
                    entry["children"] = walk(call.child, level + 1)
                else:
                    entry["children"] = []
                children.append(entry)
            return children
        return {"pane": pane, "children": walk(pane, 1)}

    def open_calls(self) -> list[Call]:
        with self._lock:
            rows = self._connection.execute(
                "SELECT * FROM calls WHERE status='running' ORDER BY created ASC").fetchall()
        return [self._call(row) for row in rows]

    def close(self) -> None:
        with self._lock:
            self._connection.close()

    @staticmethod
    def _call(row: sqlite3.Row) -> Call:
        return Call(id=row["id"], parent=row["parent"], child=row["child"],
                    question=row["question"], reply=row["reply"], status=("timeout" if row["status"] == "running" and 0 < row["deadline"] < time.time()-15 else row["status"]),
                    source=row["source"], created=row["created"], finished=row["finished"],
                    wire_hash=row["wire_hash"], error=row["error"], progress=row["progress"], deadline=row["deadline"], received_at=row["received_at"],
                    receipt_session=row["receipt_session"] or "", receipt_message=row["receipt_message"] or "", task_stage=row["task_stage"], task_result=row["task_result"], return_state=row["return_state"],
                    return_session=row["return_session"], reply_message=row["reply_message"], reply_digest=row["reply_digest"])
