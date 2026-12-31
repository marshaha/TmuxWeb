"""Durable pane asks. Only the executor owns the terminal transition."""
import asyncio
import hashlib
import json
import logging
import re
import secrets
import time

from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, Field, field_validator

import relay
from tmuxweb import agent_calls, relay_receipts

LOG = logging.getLogger(__name__)
FINAL = ("succeeded", "failed", "cancelled")
ID = r"^[A-Za-z0-9_-]{1,80}$"
STALE = 300


class Receipt(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    receipt: str = Field(pattern=r"^[a-f0-9]{24}$")


class Result(Receipt):
    status: str
    exit_code: int = Field(ge=-2147483648, le=4294967295)
    error: str = Field(default="", max_length=500000)
    reply: str | dict | list = ""
    status_file: str = Field(default="", max_length=4096)
    notes: str = Field(default="", max_length=8192)

    @field_validator("reply")
    @classmethod
    def canonical_reply(cls, value):
        # Existing CLI, calls and notification consumers expect a string.
        if not isinstance(value, str):
            try:
                value = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)
            except (ValueError, TypeError, RecursionError):
                raise ValueError("Invalid structured reply") from None
        if len(value) > 100000:
            raise ValueError("Reply too long")
        return value

    artifact: str = Field(default="", max_length=4096)
    sha256: str = Field(default="", max_length=64)

    def payload(self):
        if self.status not in FINAL:
            raise HTTPException(422, "Expected succeeded, failed or cancelled")
        if self.status == "succeeded":
            if self.exit_code or self.error or not (self.artifact.strip() or self.reply.strip()):
                raise HTTPException(422, "Success needs exit_code=0 and a reply or artifact")
        elif not self.error.strip():
            raise HTTPException(422, "Failure or cancellation requires the original error")
        if self.artifact or self.sha256:
            if not self.artifact.strip() or not re.fullmatch("[0-9a-fA-F]{64}", self.sha256):
                raise HTTPException(422, "Provide artifact and its SHA-256 together")
        result = dict(self.model_dump(exclude={"receipt"}), sha256=self.sha256.lower())
        for key in ("status_file", "notes"):
            if not result[key]:
                del result[key]
        if any(self.receipt in v for v in result.values() if isinstance(v, str)):
            raise HTTPException(422, "Remove the receipt from the result")
        return result


def envelope(question, rid, receipt, source):
    return (f"[TMUXWEB_RELAY · {source}]\n{question}\n\n"
            f"[Relay task request_id={rid} receipt={receipt}]\n{relay.marker(receipt)}\n")


class Store:
    def __init__(self, calls):
        self.lock, self.db = calls._lock, calls._connection
        with self.lock, self.db:
            self.db.executescript("""
                CREATE TABLE IF NOT EXISTS relay_jobs(
                  request_id TEXT PRIMARY KEY, digest TEXT NOT NULL, owner TEXT NOT NULL,
                  call TEXT UNIQUE NOT NULL, target TEXT NOT NULL, child TEXT NOT NULL,
                  binding TEXT NOT NULL, receipt TEXT NOT NULL, created REAL NOT NULL,
                  status TEXT DEFAULT 'queued', delivery TEXT DEFAULT 'pending',
                  heartbeat_at REAL, updated REAL NOT NULL, due REAL NOT NULL,
                  note TEXT DEFAULT '', result TEXT DEFAULT '{}', notified INTEGER DEFAULT 0);
                CREATE INDEX IF NOT EXISTS calls_home_time ON calls(created DESC);
                CREATE INDEX IF NOT EXISTS jobs_due ON relay_jobs(due) WHERE status IN ('queued','running');
                CREATE INDEX IF NOT EXISTS jobs_origin ON relay_jobs(owner,child,created) WHERE owner!='';
                CREATE INDEX IF NOT EXISTS jobs_fifo ON relay_jobs(child) WHERE status IN ('queued','running');
                CREATE INDEX IF NOT EXISTS jobs_notify ON relay_jobs(notified) WHERE owner!='' AND notified=0;
            """)

            columns = {col[1] for col in self.db.execute("PRAGMA table_info(relay_jobs)")}
            for column in ("dispatched", "started", "probed_at", "last_active_at"):
                if column not in columns:
                    self.db.execute(f"ALTER TABLE relay_jobs ADD COLUMN {column} REAL")

            if "probe_state" not in columns:
                self.db.execute("ALTER TABLE relay_jobs ADD COLUMN probe_state TEXT")

    def has_chat_task(self, owner, child, grant_id, cutoff):
        with self.lock:
            return self.db.execute("""SELECT 1 FROM relay_jobs WHERE owner!='' AND owner=? AND child=?
                AND created>=? AND json_extract(binding,'$.grant_id')=?
                AND json_extract(binding,'$.chat_id')!='' LIMIT 1""", (owner, child, cutoff, grant_id)).fetchone() is not None

    def lookup(self, rid, owner="", digest=None):
        with self.lock:
            r = self.db.execute("""SELECT j.*,c.question,c.source,c.return_state FROM relay_jobs j
                JOIN calls c ON j.call=c.id WHERE request_id=? AND owner=?""", (rid, owner)).fetchone()
            if r:
                r = dict(r)
                if r["status"] not in FINAL and r["delivery"] != "revoked":
                    head = self.db.execute("""SELECT status,delivery,heartbeat_at,last_active_at,updated,note,
                        count(*) OVER () AS ahead FROM relay_jobs
                        WHERE child=? AND status IN ('queued','running') AND delivery!='revoked'
                        AND rowid<(SELECT rowid FROM relay_jobs WHERE request_id=?)
                        ORDER BY rowid LIMIT 1""", (r["child"], rid)).fetchone()
                    r["queue_position"] = 1 + (head["ahead"] if head else 0)
                    if head:
                        # Never reveal the request ID, notes or owner of another caller.
                        r["blocking_reason"] = "earlier_task_stale" if stale(head) else "earlier_task"
        if r and digest and digest != r["digest"]:
            raise HTTPException(409, "request_id already bound to different arguments")
        return r

    def create(self, rid, owner, digest, target, child, binding, parent, session, question, source):
        with self.lock, self.db:
            self.db.execute("BEGIN IMMEDIATE")
            row = self.lookup(rid, owner, digest)
            if row:
                return row
            if self.db.execute("SELECT 1 FROM relay_jobs WHERE request_id=?", (rid,)).fetchone():
                raise HTTPException(409, "request_id unavailable")
            if owner and self.db.execute("""SELECT count(*) FROM relay_jobs WHERE owner=?
                    AND status IN ('queued','running')""", (owner,)).fetchone()[0] >= 16:
                raise HTTPException(429, "Too many pending requests")
            call, key, now = secrets.token_hex(6), secrets.token_hex(12), time.time()
            wire = envelope(question, rid, key, source)
            self.db.execute("""INSERT INTO calls(id,parent,child,question,source,created,wire_hash,
                return_session,return_state) VALUES(?,?,?,?,?,?,?,?,?)""",
                (call, parent, child, question, source, now, agent_calls.wire_hash(wire),
                 session, "waiting" if session else ""))
            self.db.execute("""INSERT INTO relay_jobs(request_id,owner,digest,call,target,child,binding,
                    receipt,created,updated,due) VALUES(?,?,?,?,?,?,?,?,?,?,?)""",
                (rid, owner, digest, call, target, child, json.dumps(binding), key, now, now, now))
            return self.lookup(rid, owner)

    def schedule(self, rid=None, *, limit=6):
        # Lease inspection separately from the irreversible paste. Non-heads never consume slots.
        now = time.time()
        with self.lock, self.db:
            self.db.execute("BEGIN IMMEDIATE")
            rows = self.db.execute("""SELECT j.request_id,j.owner FROM relay_jobs j
                WHERE j.status IN ('queued','running') AND due<=? AND (? IS NULL OR request_id=?)
                AND NOT EXISTS(SELECT 1 FROM relay_jobs x WHERE x.child=j.child AND x.rowid<j.rowid
                    AND x.status IN ('queued','running') AND x.delivery!='revoked')
                AND j.delivery!='revoked' ORDER BY j.due LIMIT ?""", (now, rid, rid, limit)).fetchall()
            self.db.executemany("UPDATE relay_jobs SET due=? WHERE request_id=?",
                                [(now+90, r[0]) for r in rows])
            return [self.lookup(*r) for r in rows]

    def claim(self, row):
        with self.lock, self.db:
            return self.db.execute("""UPDATE relay_jobs SET delivery='dispatching',updated=?1,dispatched=?1,note=''
                WHERE call=? AND delivery='pending' AND status='queued'""",
                (time.time(), row["call"])).rowcount

    def probe(self, row, state):
        # Probe evidence is separate from executor receipts. Never advance
        # an unrelated turn or reopen a task which finished during inspection.
        now = time.time()
        with self.lock, self.db:
            self.db.execute("""UPDATE relay_jobs SET probed_at=?1,probe_state=?2,
                last_active_at=CASE WHEN ?2='active' THEN ?1 ELSE last_active_at END,
                status=CASE WHEN ?2='active' THEN 'running' ELSE status END,
                started=CASE WHEN ?2='active' THEN coalesce(started,?1) ELSE started END
                WHERE call=?3 AND status IN ('queued','running') AND delivery NOT IN ('pending','revoked')""",
                (now, state, row["call"]))

    def defer(self, row, note="", delay=4, delivery=None):
        with self.lock, self.db:
            self.db.execute("""UPDATE relay_jobs SET note=?,due=?,delivery=coalesce(?,delivery)
                WHERE call=? AND status IN ('queued','running')""",
                (note, time.time()+delay, delivery, row["call"]))
            if delivery == "submitted":
                self.db.execute("UPDATE calls SET progress='submitted' WHERE id=?", (row["call"],))

    def write(self, rid, payload):
        now = time.time()
        with self.lock, self.db:
            self.db.execute("BEGIN IMMEDIATE")
            r = self.db.execute("SELECT * FROM relay_jobs WHERE request_id=?", (rid,)).fetchone()
            if not r or not secrets.compare_digest(r["receipt"], payload.receipt):
                raise HTTPException(403, "Invalid task receipt")
            if r["delivery"] in ("pending", "revoked"):
                raise HTTPException(409, "Task not dispatched")
            result = payload.payload() if isinstance(payload, Result) else None
            if r["status"] in FINAL:
                if result == json.loads(r["result"]):
                    return self.lookup(rid, r["owner"])
                raise HTTPException(409, "Terminal result is immutable")
            status = result["status"] if result else "running"
            encoded = json.dumps(result or {}, ensure_ascii=False)
            self.db.execute("""UPDATE relay_jobs SET status=?,delivery='submitted',heartbeat_at=?2,
                started=CASE WHEN ?1='running' THEN coalesce(started,?2) ELSE started END,
                updated=?,note='',result=? WHERE request_id=?""", (status, now, now, encoded, rid))
            if result:
                ok = status == "succeeded"
                summary = dict(request_id=rid, **result)
                for k in ("status_file", "notes"):
                    summary.pop(k, None)
                for k in ("error", "reply"):
                    if len(summary[k]) > 5000:
                        summary[k] = summary[k][:5000]
                        summary["truncated"] = True
                self.db.execute("""UPDATE calls SET status=?,reply=?,error=?,finished=?,progress='submitted',
                    task_result=?,task_stage=?,return_state=CASE WHEN return_session!='' THEN 'ready' ELSE '' END
                    WHERE id=?""", ("ok" if ok else "error", result["reply"][:20000],
                    result["error"][:20000], now, json.dumps(summary, ensure_ascii=False),
                    "delivered" if ok else "failed", r["call"]))
            return self.lookup(rid, r["owner"])

    def notices(self):
        with self.lock:
            return self.db.execute("""SELECT * FROM relay_jobs WHERE owner!='' AND notified=0
                AND status IN ('succeeded','failed','cancelled') LIMIT 24""").fetchall()

    def status_of(self, rid):
        with self.lock:
            row = self.db.execute(
                "SELECT status FROM relay_jobs WHERE request_id=?", (rid,)).fetchone()
            return row[0] if row else None

    def notified(self, row):
        # Acknowledge only after the mailbox commits its deterministic notice ID.
        with self.lock, self.db:
            return self.db.execute(
                "UPDATE relay_jobs SET notified=1 WHERE call=? AND notified=0",
                (row["call"],)).rowcount


def stale(row):
    return (row["status"] not in FINAL and row["delivery"] not in ("pending", "revoked")
            and time.time() - max(row["heartbeat_at"] or row["updated"], row["last_active_at"] or 0) > STALE)


def blocking_reason(row):
    if row["status"] in FINAL:
        return ""
    if row.get("blocking_reason"):
        return row["blocking_reason"]
    if row["note"]:
        return row["note"]
    if row["delivery"] == "pending":
        return "awaiting_dispatch"
    if row["delivery"] != "submitted":
        return row["delivery"]
    if stale(row):
        return "stale_heartbeat" if row["heartbeat_at"] else "stale_receipt"
    return "" if row["heartbeat_at"] or row["last_active_at"] else "awaiting_receipt"


def public(row):
    if not row:
        raise HTTPException(404, "Unknown request_id")
    binding = json.loads(row["binding"])
    status = row["status"]
    out = {k: row[k] for k in ("request_id","target","status","delivery","created","heartbeat_at","updated","note")}
    out.update(probed_at=row.get("probed_at"), probe_state=row.get("probe_state"),
               last_active_at=row.get("last_active_at"))
    out.update(stale=stale(row), still_running=status not in FINAL, **json.loads(row["result"]),
               queue_position=row.get("queue_position", 0), blocking_reason=blocking_reason(row))
    if binding.get("chat_id"):
        out["chat_id"] = binding["chat_id"]
    if not row["owner"]:
        out.update(call=row["call"], source=row["source"], pane=row["child"], host=binding["host"],
                   provider=binding["provider"], return_state=row["return_state"])
    return out


def digest(*fields):
    return hashlib.sha256(json.dumps(fields).encode()).hexdigest()


def history_limit(row):
    # Small fresh reads while active, wider recovery after a service interruption.
    age = time.time() - (row.get("probed_at") or row.get("dispatched") or row["updated"])
    if row.get("note") == "invalid_receipt":
        return 500
    return 500 if age >= STALE else 64 if age >= 30 else 16


def marked_result(row, raw):
    """Plain replies are Q&A only. Never infer a build result from terminal prose."""
    try:
        value = json.loads(raw)
    except (ValueError, RecursionError):
        value = None
    if isinstance(value, dict) and {"exit_code", "status", "receipt", "request_id"}.intersection(value):
        if value.pop("request_id", row["request_id"]) != row["request_id"]:
            raise ValueError("Wrong request_id")
        if value.pop("receipt", row["receipt"]) != row["receipt"]:
            raise ValueError("Wrong task receipt")
        if value.get("status") not in FINAL:
            raise ValueError("Nonterminal marker")
        return Result(**dict(value, receipt=row["receipt"]))
    return Result(receipt=row["receipt"], status="succeeded", exit_code=0, reply=raw)


class Jobs:
    def __init__(self, calls, resolve, provider, transcript, locks, log, blocked):
        self.store = Store(calls)
        self.resolve, self.provider, self.transcript = resolve, provider, transcript
        self.locks, self.log, self.blocked = locks, log, blocked
        self.external = None
        self.wake = asyncio.Event()
        self.notice_wake = asyncio.Event()

    async def submit(self, rid, target, question, source, parent, session, fingerprint, wait,
                     *, force=False, grant=None, resolved=None):
        owner = grant["bot"] if grant else ""
        row = self.store.lookup(rid, owner, fingerprint)
        if not row:
            if grant:
                child = grant["target"]
                binding = {"grant_id": grant["grant_id"], "session": grant["session"],
                           "chat_id": grant["chat_id"]}
            else:
                transport, actual, pane, host = resolved
                child = pane["id"]
                provider = self.provider(pane)
                if not provider:
                    raise HTTPException(409, "Target must be an agent pane")
                binding = dict(host=host, provider=provider, pid=pane.get("pane_pid"), force=force)
                try:
                    data = await self.transcript(child, pane, 1, False, target=(transport, actual))
                    binding["session"] = data.get("session_id")
                except (OSError, RuntimeError, ValueError, HTTPException):
                    pass  # A newly started pane may have no transcript yet.
            row = self.store.create(rid, owner, fingerprint, target, child, binding, parent, session, question, source)
            self.wake.set()
        if wait and row["delivery"] == "pending":
            for scheduled in self.store.schedule(rid):
                await self.process(scheduled)
        return await self.wait(rid, owner, wait)

    async def wait(self, rid, owner, seconds):
        until = time.monotonic() + min(seconds, 15)
        while True:
            row = self.store.lookup(rid, owner)
            left = until - time.monotonic()
            if not row or row["status"] in FINAL or row["delivery"] == "pending" or left <= 0:
                if owner and row:
                    self.external.check(row)
                return public(row)
            await asyncio.sleep(min(0.5, left))

    async def notify_worker(self):
        # Separate the durable outbox from pane I/O. A slow SSH probe must
        # never delay another target's completion or restart recovery.
        while True:
            self.notice_wake.clear()
            try:
                for row in await asyncio.to_thread(self.store.notices):
                    try:
                        self.external.notify(row)
                        self.store.notified(row)
                    except Exception as exc:
                        LOG.warning("Relay notice %s deferred (%s)", row["call"], type(exc).__name__)
            except Exception:
                LOG.exception("Relay outbox scan failed")
            try:
                async with asyncio.timeout(2):
                    await self.notice_wake.wait()
            except asyncio.TimeoutError:
                pass

    async def worker(self):
        sender = asyncio.create_task(self.notify_worker())
        active = set()

        def completed(task):
            active.discard(task)
            if not task.cancelled() and (error := task.exception()):
                LOG.warning("Relay worker failed (%s)", type(error).__name__)

        try:
            while True:
                self.wake.clear()
                if len(active) < 6:
                    try:
                        rows = await asyncio.to_thread(self.store.schedule, limit=6-len(active))
                        for row in rows:
                            task = asyncio.create_task(self.process(row))
                            active.add(task)
                            task.add_done_callback(completed)
                    except Exception:
                        LOG.exception("Relay scheduler failed")
                try:
                    async with asyncio.timeout(1):
                        await self.wake.wait()
                except asyncio.TimeoutError:
                    pass
        finally:
            pending = [sender, *active]
            for task in pending:
                task.cancel()
            await asyncio.gather(*pending, return_exceptions=True)

    async def process(self, row):
        try:
            if row["delivery"] == "pending":
                lock = self.locks.setdefault(row["child"], asyncio.Lock())
                if lock.locked():
                    self.store.defer(row, "busy")
                    return
                async with lock:
                    await self.dispatch(row)
                if row["delivery"] == "pending":
                    return
            await asyncio.wait_for(self.observe(row), timeout=30)
        except Exception as exc:
            if row["delivery"] != "pending":
                self.store.probe(row, "unavailable")
            if row["owner"] and isinstance(exc, HTTPException) and exc.status_code in (401, 403):
                self.store.defer(row, "grant revoked", delivery="revoked")
                return
            if row["owner"] and isinstance(exc, HTTPException) and exc.status_code == 409:
                self.store.defer(row, "busy or binding unavailable", 5)
                return
            LOG.warning("Relay %s deferred (%s)", row["call"], type(exc).__name__)
            self.store.defer(row, "verification unavailable", 15,
                             "uncertain" if row["delivery"] == "dispatching" else None)

    async def checked(self, row):
        b = json.loads(row["binding"])
        target = await asyncio.to_thread(self.resolve, row["child"])
        pane = target[2]
        if (pane["id"] != row["child"] or pane.get("pane_pid") != b["pid"]
                or self.provider(pane) != b["provider"] or pane.get("sleep_session")):
            raise HTTPException(409, "Target changed")
        return target

    async def dispatch(self, row):
        b = json.loads(row["binding"])
        if row["owner"]:
            transport, actual, pane = await self.external.prepare(row)
        else:
            transport, actual, pane, _ = await self.checked(row)
            screen = await asyncio.to_thread(transport.capture, actual, 80, pane=pane)
            if (self.blocked(row["child"], screen) or not screen.strip()
                    or relay.at_shell_prompt(pane.get("command"), screen)
                    or (not b["force"] and relay.classify(screen) == "busy")):
                self.store.defer(row, "busy")
                return
            if b.get("session"):
                data = await self.transcript(row["child"], pane, 1, True, target=(transport, actual))
                if data.get("session_id") != b["session"] or data.get("waiting"):
                    self.store.defer(row, "session changed or waiting", 15)
                    return
        wire = envelope(row["question"], row["request_id"], row["receipt"], row["source"])
        if not self.store.claim(row):
            return
        row["delivery"] = "dispatching"
        sent = await asyncio.to_thread(transport.send, actual, wire, True, pane=pane)
        row["delivery"] = "uncertain" if sent is False else "submitted"
        self.store.defer(row, delivery=row["delivery"])

    async def observe(self, row):
        b = json.loads(row["binding"])
        age = time.time() - row["created"]
        raw = None
        data = None
        if row["owner"]:
            self.external.check(row)
            data = await self.external.history(row)
            self.external.check(row)
        else:
            transport, actual, pane, _ = await self.checked(row)
            if b.get("session"):
                data = await self.transcript(row["child"], pane, history_limit(row), True,
                                             target=(transport, actual))
        if data is not None:
            if not b.get("session") or data.get("session_id") != b["session"]:
                self.store.probe(row, "session_changed")
                self.store.defer(row, "session changed", 30)
                return
            messages = data.get("messages") or []
            user = next((i for i in range(len(messages)-1, -1, -1)
                         if messages[i].get("role") == "user"), None)
            tag = f'[Relay task request_id={row["request_id"]} receipt={row["receipt"]}]'
            # Some readers default waiting=True for a trailing user prompt.
            # Require an actual executor turn after this exact envelope too.
            state = "unverified"
            if user is not None and tag in str(messages[user].get("text") or ""):
                if not data.get("waiting"):
                    state = "idle"
                elif any(m.get("role") in ("assistant", "tool") for m in messages[user+1:]):
                    state = "active"
            self.store.probe(row, state)
            match = relay_receipts.match_reply(dict(marker=row["receipt"], target_session=b["session"]),
                                                data, limit=650000, newest=True)
            if match and match[0] == "ready":
                raw = match[1]
            elif match:
                self.store.defer(row, "invalid_receipt", 30)
                return
        else:
            self.store.probe(row, "unverified")
        fresh = row["heartbeat_at"] and time.time() - row["heartbeat_at"] < STALE
        if not raw and not row["owner"] and not fresh:
            text = await asyncio.to_thread(transport.capture, actual, 120, pane=pane)
            # Prefer an intact structured result, even if it also contains a reply field.
            prefix = relay.marker(row["receipt"])
            for line in reversed(relay.strip_ansi(text).splitlines()):
                if prefix in line:
                    body = line.partition(prefix)[2].strip().strip("`*_ ")
                    if body.startswith("{") and body.endswith("}"):
                        try:
                            json.loads(body)
                            raw = body
                            break
                        except (ValueError, RecursionError):
                            continue
            raw = raw or relay.extract_reply(text, row["receipt"])
        if raw:
            try:
                self.finish(row["request_id"], marked_result(row, raw))
            except (ValueError, RecursionError, HTTPException) as exc:
                if isinstance(exc, HTTPException) and exc.status_code != 422:
                    raise
                self.store.defer(row, "invalid_receipt", 30)
        else:
            self.store.defer(row, delay=30 if fresh else 2 if age < 30 else 10 if age < 600 else 60,
                             delivery="uncertain" if row["delivery"] == "dispatching" else None)

    def finish(self, rid, payload):
        before = self.store.status_of(rid)
        row = self.store.write(rid, payload)
        result = public(row)
        # Dedup: an identical terminal replay returns the stored
        # result without logging/notifying a second transition.
        if result["status"] in FINAL and before not in FINAL:
            self.wake.set()
            if row["owner"]:
                self.notice_wake.set()
            self.log.appendleft(dict(at=time.time(), target=row["target"], source=row["source"],
                status="ok" if row["status"] == "succeeded" else "error", question=rid,
                elapsed=round(row["updated"] - row["created"], 2)))
        return result
