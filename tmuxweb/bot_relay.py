"""Restricted external relay. Bot tokens never acquire a general MCP caller identity."""
import asyncio
import hashlib
import logging
from tmuxweb import bot_files, relay_jobs
import json
import os
import re
import secrets
import time
from typing import Annotated, Literal

from fastapi import HTTPException, Request, WebSocket, WebSocketDisconnect
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field, ValidationError

import relay
from tmuxweb import bot_mailbox, mcp_file_grants, relay_receipts, hibernation

LOG = logging.getLogger(__name__)

SCHEMA = """
CREATE TABLE IF NOT EXISTS ext_routes(
 bot TEXT NOT NULL, handle TEXT NOT NULL, grant_id TEXT UNIQUE NOT NULL,
 target TEXT NOT NULL, pid TEXT NOT NULL, cwd TEXT NOT NULL,
 provider TEXT NOT NULL, session TEXT NOT NULL, tools TEXT NOT NULL,
 PRIMARY KEY(bot, handle));
CREATE TABLE IF NOT EXISTS ext_tasks(
 bot TEXT NOT NULL, request_id TEXT NOT NULL, grant_id TEXT NOT NULL, digest TEXT NOT NULL,
 child TEXT NOT NULL, target_session TEXT NOT NULL, marker TEXT UNIQUE NOT NULL,
 state TEXT NOT NULL, result TEXT NOT NULL DEFAULT '', created REAL NOT NULL, due REAL NOT NULL,
 PRIMARY KEY(bot,request_id));
CREATE INDEX IF NOT EXISTS ext_task_created ON ext_tasks(created DESC);
CREATE INDEX IF NOT EXISTS ext_task_due ON ext_tasks(due)
 WHERE state IN ('waiting','uncertain','dispatching');
CREATE TRIGGER IF NOT EXISTS ext_bot_cleanup AFTER DELETE ON ext_bots BEGIN
 DELETE FROM ext_routes WHERE bot=OLD.name;
 DELETE FROM ext_tasks WHERE bot=OLD.name;
END;
CREATE TRIGGER IF NOT EXISTS ext_route_cleanup AFTER DELETE ON ext_routes BEGIN
 UPDATE ext_tasks SET state='revoked',result='' WHERE grant_id=OLD.grant_id;
END;
CREATE TRIGGER IF NOT EXISTS ext_notice_cleanup AFTER DELETE ON ext_routes BEGIN
 DELETE FROM ext_requests WHERE notice_grant!='' AND notice_grant=OLD.grant_id;
END;
CREATE UNIQUE INDEX IF NOT EXISTS ext_token_index ON ext_bots(token_hash);
"""


class Params(BaseModel, extra="forbid", strict=True):
    pass


class RotateToken(Params):
    revision: str = Field(pattern=r"^[0-9a-f]{24}$")


class Target(Params):
    target: str = Field(pattern=r"^#[1-9][0-9]{0,4}$")


class Access(Target):
    tools: list[Literal["send_agent", "ask_agent", "send_file"]] = Field(max_length=3)


CHAT_HELP = ("Stable originating sidechat/session ID. Use the same exact ID on retries, status and mailbox "
             "calls. Never use the shared bot handle or guess the active chat.")


class Inbox(Params):
    chat_id: str = Field(default_factory=str, pattern=bot_mailbox.CHAT_PATTERN,
                         description=CHAT_HELP + " Omit only for the unscoped inbox.")


class Status(Inbox):
    request_id: str = Field(pattern=r"^[a-zA-Z0-9_-]{8,80}$")


class Send(Status, Target):
    chat_id: str = Field(pattern=bot_mailbox.CHAT_PATTERN, description=CHAT_HELP)
    text: str = Field(min_length=1, max_length=20000)
    return_result: bool = False


class Create(Status, Target):
    chat_id: str = Field(pattern=bot_mailbox.CHAT_PATTERN, description=CHAT_HELP)
    question: str = Field(min_length=1, max_length=20000)


class Ask(Create):
    timeout: int = Field(default=45, ge=1, le=240)


class Receive(Inbox):
    model_config = ConfigDict(json_schema_extra={"dependentRequired": {"request_id": ["chat_id"]}})
    chat_ids: list[Annotated[str, Field(pattern=bot_mailbox.CHAT_PATTERN)]] = Field(
        default_factory=list, min_length=1, max_length=32,
        description="One dispatcher may watch these exact sidechat IDs together. Omit chat_id and request_id.")
    wait: int = Field(default=0, ge=0, le=50)
    limit: int = Field(default=20, ge=1, le=50)
    after: str = Field(default="0", pattern=r"^(?:older:)?[0-9]{1,18}$",
                       description="Opaque next cursor, scoped to the same chat and request filter.")
    request_id: str = Field(default_factory=str, pattern=r"^[a-zA-Z0-9_-]{8,80}$",
                            description="Optional exact originating request. Requires chat_id.")


class Claim(Inbox):
    claim_key: str = Field(default_factory=str, pattern=r"^[a-f0-9]{32}$",
                           description="Persist a random 128-bit hex key per claim. Reuse after network failure.")
    id: str = Field(pattern=r"^[0-9a-f]{16}$")
    lease: int = Field(default=1800, ge=60, le=86400)


class Reply(Inbox):
    id: str = Field(pattern=r"^[0-9a-f]{16}$")
    claim_token: str = Field(pattern=r"^[0-9a-f]{32}$")
    text: str = Field(min_length=1, max_length=100000)


class File(Target):
    name: str = Field(min_length=1, max_length=255)
    content: str


# Chat rooms are deferred for external bots in phase 1: no room tools are
# listed on this surface, and calling one is an explicit 403, not a
# half-open path.  Only the authenticated human owner and live harness
# panes holding a twroom_ grant may use rooms (docs/chat-rooms.md).
ROOM_TOOLS = {}
DEFERRED_ROOM_TOOLS = frozenset({
    "list_rooms", "create_room", "join_room", "leave_room", "room_invite",
    "room_members", "room_send", "room_read", "room_create_harness",
})
DEFERRED_ROOM_DETAIL = ("chat rooms are deferred for external bots in "
                        "phase 1; only the human owner and harness panes "
                        "with a twroom_ grant may use rooms")

BOT_INSTRUCTIONS = (
    "Bind each request to its originating chat_id and stable request_id. "
    "receive(chat_id) returns newest sidechat reports first. Follow next as after until null, "
    "or use receive(chat_id, request_id). Restart at 0 for fresh mail. Persist before claim_request. "
    "A dispatcher can long-poll receive(chat_ids=[...], wait=45) for up to 32 explicit chats. "
    "Persist a random claim_key before claiming. Reuse it if the response is lost. Retry interrupted polls. "
    "Forward reply/error and files to that chat only. Use task_status and get_file with the same IDs "
    "even after a claim. Verify file size and SHA-256. Only main polls without chat_id."
)

TOOLS = {
    "list_agents": (Params, "List only the agent handles and tools authorized for this bot."),
    "receive": (Receive, "Watch chat_id or multiple explicit chat_ids, newest first. Main FIFO. Follow next as after until null. Filter by request_id with chat_id. "
                         "Long poll without consuming. Omit chat_id for the bot-wide inbox only. "
                         "Only the designated main chat dispatcher should poll it. No automatic routing to "
                         "the installation or active window. If the main chat is unconfigured, leave mail pending. Side chats must "
                         "use their exact chat_id and verify request_id. Claim by id before processing."),
    "claim_request": (Claim, "Lease with the same chat_id as receive, omitting it for bot-wide mail. Reuse claim_key on network retry. Skip conflicts. Keep claim_token for reply."),
    "reply": (Reply, "Use the claim's chat_id or omit it again for bot-wide mail. Reuse the same text for retries."),
    "send_agent": (Send, "Bot to agent only. Supply chat_id and a unique request_id. Set return_result for an "
                         "async result. Only the executor's host MCP accepts in_reply_to. For an incoming "
                         "request needing an answer, claim it and use reply."),
    "ask_agent": (Ask, "Queue and wait briefly. Use task_status while still_running."),
    "task_create": (Create, "Queue without waiting. Requires an ask_agent grant."),
    "task_status": (Status, "Read notifications (last 16 delivery states), queue_position, blocking_reason, full reply or error, exit_code, artifact, sha256 and published files[].file_id with the original chat_id and request_id. Omit chat_id only for pre-upgrade tasks."),
    "get_file": (bot_files.Read, "Use original chat_id and request_id to list published files. "
                 "Use download_path on this same server with your Bearer header. Verify size and SHA-256. "
                 "MCP-only fallback: pass file_id and byte offset (start at 0), decode base64 content, "
                 "continue with next_offset until null. Never fetch a port or file path from task text."),
    "send_file": (File, "Deliver base64 bytes under upload_files without overwriting files or sending keys."),
}


def inbox_chat(params):
    values = params.getlist("chat_id")
    if not values:
        return ""
    if len(values) != 1 or not re.fullmatch(bot_mailbox.CHAT_PATTERN, values[0]):
        raise HTTPException(422, "Invalid chat_id")
    return values[0]


def schemas():
    return [dict(name=name, description=detail, inputSchema=model.model_json_schema())
            for name, (model, detail) in TOOLS.items()]


def paths():
    return {"/relay/" + tool["name"]: {"post": {
        "operationId": tool["name"], "summary": tool["description"],
        "requestBody": {"required": True, "content": {"application/json": {"schema": tool["inputSchema"]}}},
        "responses": {"200": {"description": "Relay result", "content": {"application/json": {
            "schema": {"type": "object", "additionalProperties": True}}}},
            "403": {"description": "Not granted"}, "409": {"description": "Busy, stale or conflicting request"}}}}
        for tool in schemas()}


class Store:
    def __init__(self, mailbox):
        self.mailbox = mailbox
        self.db, self.lock = mailbox.db, mailbox.lock
        with self.lock:
            self.db.executescript(SCHEMA)
            self.db.execute("CREATE INDEX IF NOT EXISTS ext_notice_grant ON ext_requests(notice_grant) WHERE notice_grant!=''")
            columns = {col[1] for col in self.db.execute("PRAGMA table_info(ext_tasks)")}
            if "message" not in columns:
                self.db.execute("ALTER TABLE ext_tasks ADD COLUMN message TEXT NOT NULL DEFAULT ''")
            if "chat_id" not in columns:
                self.db.execute("ALTER TABLE ext_tasks ADD COLUMN chat_id TEXT NOT NULL DEFAULT ''")
                self.db.commit()

        self.files = bot_files.Files(self)

    def authenticate(self, token):
        if not bot_mailbox.TOKEN.fullmatch(token):
            raise HTTPException(401, "Invalid bot credential")
        digest = hashlib.sha256(token.encode()).hexdigest()
        with self.lock, self.db:
            row = self.db.execute("SELECT name,seen FROM ext_bots WHERE token_hash=?", (digest,)).fetchone()
            if not row:
                raise HTTPException(401, "Invalid bot credential")
            if time.time() - row["seen"] > 30:
                self.db.execute("UPDATE ext_bots SET seen=? WHERE token_hash=?", (time.time(), digest))
        return dict(name=row["name"], digest=digest)

    def check(self, bot):
        # Caller holds the shared SQLite lock.
        if not self.db.execute("SELECT 1 FROM ext_bots WHERE name=? AND token_hash=?",
                               (bot["name"], bot["digest"])).fetchone():
            raise HTTPException(401, "Bot credential revoked")

    def validate(self, bot):
        with self.lock:
            self.check(bot)

    def routes(self, bot):
        with self.lock:
            self.check(bot)
            return [dict(target=r["handle"], handle=r["handle"], provider=r["provider"], tools=json.loads(r["tools"]))
                    for r in self.db.execute("SELECT handle,provider,tools FROM ext_routes WHERE bot=? ORDER BY handle",
                                             (bot["name"],))]

    def update(self, bot, access, binding):
        with self.lock, self.db:
            self.check(bot)
            previous = self.db.execute("SELECT target,pid,cwd,provider,session,tools FROM ext_routes WHERE bot=? AND handle=?",
                                       (bot["name"], access.target)).fetchone()
            tools = json.dumps(sorted(set(access.tools)))
            if binding and previous and tuple(previous) == (*binding, tools):
                return
            self.db.execute("DELETE FROM ext_routes WHERE bot=? AND handle=?", (bot["name"], access.target))
            if binding:
                self.db.execute("""INSERT INTO ext_routes(bot,handle,grant_id,target,pid,cwd,provider,session,tools)
                    VALUES(?,?,?,?,?,?,?,?,?)""", (bot["name"], access.target, secrets.token_hex(16),
                    *binding, tools))

    def route(self, bot, handle, tool):
        with self.lock:
            self.check(bot)
            row = self.db.execute("SELECT * FROM ext_routes WHERE bot=? AND handle=?",
                                  (bot["name"], handle)).fetchone()
            if not row or tool not in json.loads(row["tools"]):
                raise HTTPException(403, "Target or tool not granted")
            return dict(row)

    def task(self, bot, rid, chat_id, digest=None):
        with self.lock:
            self.check(bot)
            row = self.db.execute("""SELECT t.*,r.handle FROM ext_tasks t LEFT JOIN ext_routes r
                ON t.grant_id=r.grant_id WHERE t.bot=? AND t.request_id=? AND t.created>=?""",
                (bot["name"], rid, time.time()-bot_mailbox.KEEP)).fetchone()
        if not row:
            return None
        if row["chat_id"] != chat_id:
            raise HTTPException(409 if digest else 404, "Request unavailable for this chat_id")
        if not row["handle"] or (digest and row["digest"] != digest):
            raise HTTPException(409, "Request ID belongs to a different or revoked request")
        return dict(request_id=rid, chat_id=chat_id, target=row["handle"], status=row["state"],
                    **({"reply":row["result"]} if row["state"] == "ready" else {}))

    def reserve(self, bot, route, rid, chat_id, digest, wants_reply, message=""):
        now = time.time()
        with self.lock, self.db:
            self.db.execute("BEGIN IMMEDIATE")
            self.check(bot)
            if not self.db.execute("SELECT 1 FROM ext_routes WHERE grant_id=?", (route["grant_id"],)).fetchone():
                raise HTTPException(403, "Route revoked")
            self.db.execute("DELETE FROM ext_tasks WHERE created<?", (now-bot_mailbox.KEEP,))
            if self.db.execute("SELECT 1 FROM ext_tasks WHERE bot=? AND request_id=?",
                               (bot["name"], rid)).fetchone():
                raise HTTPException(409, "Already reserved, check task_status")
            count, pending = self.db.execute("""SELECT COUNT(*), COUNT(CASE WHEN state IN
                ('dispatching','waiting','uncertain') THEN 1 END) FROM ext_tasks WHERE bot=?""",
                (bot["name"],)).fetchone()
            if count >= 4096 or pending >= relay_receipts.MAX_PENDING:
                raise HTTPException(429, "Too many bot tasks")
            marker = secrets.token_hex(12)
            self.db.execute("""INSERT INTO ext_tasks(bot,request_id,chat_id,grant_id,digest,child,target_session,
                marker,state,created,due,message) VALUES(?,?,?,?,?,?,?,?,'dispatching',?,?,?)""",
                (bot["name"], rid, chat_id, route["grant_id"], digest, route["target"], route["session"], marker, now, now+(1 if wants_reply else bot_mailbox.KEEP), message))
            return marker

    def dispatched(self, marker, state):
        with self.lock, self.db:
            self.db.execute("UPDATE ext_tasks SET state=? WHERE marker=? AND state='dispatching'", (state, marker))

    def purge(self):
        self.files.purge()
        with self.lock, self.db:
            cutoff = time.time()-bot_mailbox.KEEP
            self.db.execute("DELETE FROM ext_tasks WHERE created<?", (cutoff,))
            self.db.execute("DELETE FROM ext_requests WHERE created<?", (cutoff,))

    def due(self):
        now = time.time()
        with self.lock, self.db:
            rows = self.db.execute("""SELECT * FROM ext_tasks WHERE due<=?
                AND state IN ('dispatching','waiting','uncertain') ORDER BY due LIMIT 16""", (now,)).fetchall()
            for r in rows:
                if now-r["created"] >= bot_mailbox.KEEP:
                    self.db.execute("DELETE FROM ext_tasks WHERE marker=?", (r["marker"],))
                else:
                    self.db.execute("UPDATE ext_tasks SET due=? WHERE marker=?",
                                    (now+min(30, 2+(now-r["created"])/20), r["marker"]))
            return [dict(r) for r in rows if now-r["created"] < bot_mailbox.KEEP]

    def notice(self, ident, bot, rid, chat_id, state, grant_id, *, result=None, task=None):
        # Caller holds the mailbox transaction. Never infer the destination from reply text.
        event = dict(event="task_status", request_id=rid, chat_id=chat_id, status=state)
        if result:
            for key in ("reply", "error", "exit_code", "artifact", "sha256"):
                if key in result:
                    event[key] = result[key]
        if task and chat_id:
            scope = bot_files.Scope(chat_id=chat_id, request_id=rid)
            rows = self.files.rows(bot, grant_id, task)
            bot_files.attach(event, [bot_files.metadata(bot, scope, r) for r in rows])
        inserted = self.db.execute("""INSERT OR IGNORE INTO ext_requests
            (id,bot,request_id,chat_id,text,needs_reply,created,notice_grant)
            SELECT ?,bot,?,?,?,0,?,grant_id FROM ext_routes WHERE bot=? AND grant_id=?""",
            (ident, rid, chat_id, json.dumps(event, ensure_ascii=False), time.time(), bot, grant_id))
        if inserted.rowcount and self.mailbox.link_offer:
            self.mailbox.link_offer(ident, bot, chat_id)

    def observe(self, row, transcript):
        match = relay_receipts.match_reply(row, transcript)
        if not match:
            return False
        state, result = match
        with self.lock, self.db:
            if not self.db.execute("""UPDATE ext_tasks SET state=?,result=? WHERE marker=?
                    AND state IN ('dispatching','waiting','uncertain')""", (state,result,row["marker"])).rowcount:
                return False
            self.notice(secrets.token_hex(8), row["bot"], row["request_id"], row["chat_id"], state,
                        row["grant_id"], result={"reply": result} if state == "ready" else None,
                        task=row["marker"])
        return True


class PollDrain:
    """Handle Uvicorn shutdown at the ASGI boundary, outside BaseHTTPMiddleware.

    Only a validated, non-consuming receive can opt in. Never acknowledge a
    mutation, cancelled client request or partial response as successful.
    """
    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http" or not scope["path"].startswith(("/bot/", "/mcp")):
            return await self.app(scope, receive, send)
        started = False

        async def forward(message):
            nonlocal started
            if message["type"] == "http.response.start":
                started = True
            await send(message)

        try:
            await self.app(scope, receive, forward)
        except asyncio.CancelledError as exc:
            if (started or "tmuxweb.poll" not in scope
                    or "timeout graceful shutdown exceeded" not in str(exc)):
                raise
            result = {"requests": [], "next": None, "interrupted": True, "retry_after_ms": 1000}
            if scope["tmuxweb.poll"] is not None:
                result = {"jsonrpc": "2.0", "id": scope["tmuxweb.poll"], "result": {
                    "content": [{"type": "text", "text": json.dumps(result)}], "isError": False}}
            await JSONResponse(result, headers={"Cache-Control": "no-store"})(scope, receive, send)


def install(app, *, store, mailbox, news, require_auth, caller, reply, resolve, federated, identify, capture,
            transcript, locks, local, limit, log, rooms=None):
    """Install the bot-only HTTP surface and return the same dispatcher for MCP."""
    def owner(request, name):
        require_auth(request)
        if request.scope.get("tmuxweb.share") or request.headers.get("sec-fetch-site") == "cross-site":
            raise HTTPException(403, "仅管理员可以管理外部机器人")
        row = mailbox.get(name)
        if not row:
            raise HTTPException(404, "没有这个外部机器人")
        return dict(name=name, digest=row["token_hash"])

    def identity(handle, pane, session):
        ref = resolve(handle)
        pid = str(pane.get("pane_pid") or "")
        cwd = pane.get("path") or ""
        provider = identify(pane)
        if (pane.get("id") != ref or not re.fullmatch(r"(?:[a-f0-9]+~)?%[0-9]+", ref)
                or not pid.isdigit() or not os.path.isabs(cwd) or not session
                or provider not in ("codex", "claude", "kimi", "hermes")
                or pane.get("command") in ("sudo", "docker", "podman", "bash", "sh", "zsh", "fish")):
            raise HTTPException(409, "需要正在运行、已建立对话的直属 Agent 窗格")
        return ref, pid, cwd, provider, session

    async def inspect(handle, *, sending, history=None):
        try:
            ref = resolve(handle)
            if (not re.fullmatch(r"(?:[a-f0-9]+~)?%[0-9]+", ref)
                    or ("~" in ref and federated(ref.split("~", 1)[0]) is not None)):
                raise HTTPException(409, "目标必须是直属主机上的 Agent")
            prompt, screen, pane, transport, actual = await capture(ref)
            data = await transcript(ref, pane, history or 1, True, target=(transport, actual))
            binding = identity(handle, pane, data.get("session_id"))
            if sending and (data.get("waiting") or prompt or not screen.strip()
                            or relay.classify(screen) == "busy"
                            or hibernation.visible_draft(binding[3], screen) is True
                            or relay.at_shell_prompt(pane.get("command"), screen)):
                raise HTTPException(409, "目标忙碌、等待输入或状态不明")
            return (binding, data) if history else (binding, pane, transport, actual)
        except (OSError, RuntimeError, ValueError, KeyError):
            raise HTTPException(409, "无法验证目标 Agent 身份") from None

    @app.post("/api/ext-bots/{name}/rotate-token")
    async def rotate_token(request: Request, name: str, payload: RotateToken):
        owner(request, name)
        try:
            made = await asyncio.to_thread(mailbox.rotate_token, name, payload.revision)
        except KeyError:
            raise HTTPException(404, "没有这个外部机器人") from None
        except bot_mailbox.Stale:
            raise HTTPException(409, "密钥已变更，请重新打开设置") from None
        event = news.pop(name, None)
        if event:
            event.set()  # recheck credentials for long polls and WebSockets
        return JSONResponse(made, headers={"Cache-Control": "no-store"})

    @app.get("/api/ext-bots/{name}/relay")
    async def grants(request: Request, name: str):
        return {"agents": store.routes(owner(request, name))}

    @app.put("/api/ext-bots/{name}/relay")
    async def grant(request: Request, name: str, access: Access):
        bot = owner(request, name)
        binding = (await inspect(access.target, sending=False))[0] if access.tools else None
        store.update(bot, access, binding)
        log.appendleft(dict(at=time.time(), source="bot-access", target=access.target,
                            status="granted" if binding else "revoked", question=name, elapsed=0))
        return {"agents": store.routes(bot)}

    def credential(request, name):
        return caller(request, name)

    # Aggregate on the app loop. No chat IDs, request bodies, tokens or file names.
    counters = {}
    last_log = time.monotonic()

    async def receive(bot, args):
        nonlocal last_log
        if args.chat_ids and (args.chat_id or args.request_id or len(set(args.chat_ids)) != len(args.chat_ids)):
            raise HTTPException(422, "Supply unique chat_ids alone, or chat_id with optional request_id")
        if not (args.chat_id or args.chat_ids) and (args.request_id or args.after.startswith("older:")):
            raise HTTPException(422, "Supply chat_id for scoped mail")
        deadline = time.monotonic() + args.wait
        while True:
            event = news.setdefault(bot["name"], asyncio.Event())
            items, following = await asyncio.to_thread(mailbox.pending, bot["name"], args.after, args.limit, args.chat_ids or args.chat_id, args.request_id)
            store.validate(bot)  # Revalidate after a long wait, including deletion and re-registration.
            left = deadline-time.monotonic()
            if items or left <= 0:
                mode = "multi" if args.chat_ids else "single" if args.chat_id else "public"
                counts = counters.setdefault((bot["name"], mode), [0, 0, 0])
                counts[0] += 1
                counts[1] += len(items)
                counts[2] += int(following is not None)
                if time.monotonic() - last_log >= 300:
                    for (name, kind), values in counters.items():
                        LOG.info("mailbox bot=%s scope=%s polls=%d items=%d paged=%d", name, kind, *values)
                    counters.clear()
                    last_log = time.monotonic()
                return {"requests": items, "next": following}
            try:
                await asyncio.wait_for(event.wait(), left)
            except asyncio.TimeoutError:
                pass

    def origin(name, args):
        return (f"external {name} chat_id={args.chat_id} request_id={args.request_id} "
                f"target=ext:{name} caller={args.target} in_reply_to={args.request_id}")

    def task(bot, args):
        result = store.task(bot, args.request_id, args.chat_id)
        if not result:
            raise HTTPException(404, "Unknown request")
        return result

    async def submit(bot, tool, args):
        grant = store.route(bot, args.target, tool)
        asking = tool == "ask_agent"
        text = (args.question if asking else args.text).strip()
        wants = asking or args.return_result
        if not text or any(ord(c) < 32 and c not in "\n\t" or ord(c)==127 for c in text):
            raise HTTPException(422, "Invalid message")
        digest = hashlib.sha256(json.dumps([tool, args.target, text, wants]).encode()).hexdigest()
        rid = args.request_id
        result = store.task(bot, rid, args.chat_id, digest)
        if not result:
            lock = locks.setdefault(grant["target"], asyncio.Lock())
            if lock.locked():
                raise HTTPException(409, "Target in use, retry with the same request_id")
            async with lock:
                binding, pane, transport, actual = await inspect(args.target, sending=True)
                if binding != tuple(grant[k] for k in ("target","pid","cwd","provider","session")):
                    raise HTTPException(409, "Target changed, renew permission")
                # A queued task may have taken this ID while we inspected the pane.
                if app.state.relay_jobs.store.lookup(rid, bot["name"]):
                    raise HTTPException(409, "Request ID already used")
                marker = store.reserve(bot, grant, rid, args.chat_id, digest, wants, text)
                source = origin(bot["name"], args)
                message = f"[TMUXWEB_RELAY · {source}]\n{text}"
                if wants:
                    message += f"\n\n{relay.marker(marker)}\n"
                state = "uncertain"
                try:
                    sent = await asyncio.to_thread(transport.send, actual, message, True, pane=pane)
                    if sent is not False:
                        state = "waiting" if wants else "submitted"
                except (RuntimeError, ValueError, OSError):
                    pass  # The transport may already have pasted this request.
                finally:
                    store.dispatched(marker, state)
                    log.appendleft(dict(at=time.time(), target=grant["target"], source=source, status=state,
                                        question=rid, elapsed=0))
                result = task(bot, args)
        if asking:
            deadline = time.monotonic()+args.timeout
            while result["status"] in ("dispatching","waiting","uncertain"):
                event = news.setdefault(bot["name"], asyncio.Event())
                result = task(bot, args)
                left = deadline-time.monotonic()
                if left <= 0 or result["status"] not in ("dispatching","waiting","uncertain"):
                    break
                try:
                    await asyncio.wait_for(event.wait(), left)
                except asyncio.TimeoutError:
                    result = task(bot, args)
                    break
        return result

    async def upload(bot, args):
        grant = store.route(bot, args.target, "send_file")
        try:
            name, data = await asyncio.to_thread(mcp_file_grants.arguments, grant, args.model_dump(), limit)
            binding, pane, transport, _ = await inspect(args.target, sending=False)
            if (binding != tuple(grant[k] for k in ("target","pid","cwd","provider","session"))
                    or store.route(bot, args.target, "send_file")["grant_id"] != grant["grant_id"]):
                raise HTTPException(409, "Target changed, renew permission")
            if transport is not local and not hasattr(transport, "run"):
                raise HTTPException(403, "Unsupported receiver")
            out = await asyncio.to_thread(mcp_file_grants.deliver, grant, pane,
                                          None if transport is local else transport, name, data)
            return dict(target=args.target, name=name, size=out["size"], sha256=out["sha256"])
        except (OSError, ValueError, RuntimeError):
            raise HTTPException(409, "Invalid file, unavailable receiver or duplicate name") from None

    class ExternalJobs:
        def check(self, row):
            name = row["owner"]
            entry = mailbox.get(name)
            if not entry:
                raise HTTPException(403, "Bot revoked")
            route = store.route(dict(name=name, digest=entry["token_hash"]), row["target"], "ask_agent")
            if route["grant_id"] != json.loads(row["binding"])["grant_id"]:
                raise HTTPException(403, "Grant changed")
            return route

        def has_chat_task(self, name, parent):
            # A report missing both IDs must not fall through to an old bot-wide poller.
            with store.lock:
                grant = store.db.execute("SELECT grant_id FROM ext_routes WHERE bot=? AND target=?",
                                         (name, parent)).fetchone()
                if not grant:
                    return False
                cutoff = time.time() - bot_mailbox.KEEP
                if store.db.execute("""SELECT 1 FROM ext_tasks WHERE bot=? AND grant_id=? AND chat_id!=''
                        AND created>=? LIMIT 1""", (name, grant[0], cutoff)).fetchone():
                    return True
            return app.state.relay_jobs.store.has_chat_task(name, parent, grant[0], cutoff)

        async def return_grant(self, name, parent, rid, chat_id):
            # A separate builder message must refer to a real task on the same live grant.
            job = app.state.relay_jobs.store.lookup(rid, name)
            if job:
                binding = json.loads(job["binding"])
                grant_id, expected = binding["grant_id"], binding.get("chat_id")
            else:
                with store.lock:
                    task = store.db.execute("""SELECT grant_id,chat_id FROM ext_tasks
                        WHERE bot=? AND request_id=? AND created>=?""",
                        (name, rid, time.time()-bot_mailbox.KEEP)).fetchone()
                grant_id, expected = (task["grant_id"], task["chat_id"]) if task else (None, None)
            with store.lock:
                route = store.db.execute("SELECT * FROM ext_routes WHERE bot=? AND grant_id=? AND target=?",
                                         (name, grant_id, parent)).fetchone()
            if not route or not chat_id or expected != chat_id:
                raise HTTPException(409, "Unknown or mismatched originating task, chat_id or caller")
            current, *_ = await inspect(route["handle"], sending=False)
            if current != tuple(route[k] for k in ("target","pid","cwd","provider","session")):
                raise HTTPException(409, "Original agent session changed")
            return grant_id

        async def prepare(self, row):
            self.check(row)
            binding, pane, transport, actual = await inspect(row["target"], sending=True)
            grant = self.check(row)
            if binding != tuple(grant[k] for k in ("target","pid","cwd","provider","session")):
                raise HTTPException(409, "Target changed")
            return transport, actual, pane

        async def history(self, row):
            binding, data = await inspect(row["target"], sending=False, history=relay_jobs.history_limit(row))
            grant = self.check(row)
            if binding != tuple(grant[k] for k in ("target","pid","cwd","provider","session")):
                raise HTTPException(409, "Target changed")
            return data

        def notify(self, row):
            binding = json.loads(row["binding"])
            ident = hashlib.sha256(row["receipt"].encode()).hexdigest()[:16]
            with store.lock, store.db:
                store.notice(ident, row["owner"], row["request_id"], binding.get("chat_id", ""),
                             row["status"], binding["grant_id"], result=json.loads(row["result"]),
                             task=row["call"])
            signal = news.pop(row["owner"], None)
            if signal:
                signal.set()

    app.state.external_jobs = ExternalJobs()
    read_file = bot_files.install(app, store, news, caller, require_auth, resolve, limit)

    async def with_files(bot, args, result, job=None):
        if args.chat_id:
            files = await asyncio.to_thread(read_file, bot, bot_files.Read(
                chat_id=args.chat_id, request_id=args.request_id), job)
            bot_files.attach(result, files["files"])
            result["notifications"] = mailbox.delivery(bot["name"], args.chat_id, args.request_id)
            store.validate(bot)
        return result

    async def dispatch(bot, tool, values, *, scope=None, rpc_id=None):
        if isinstance(tool, str) and tool in DEFERRED_ROOM_TOOLS:
            raise HTTPException(403, DEFERRED_ROOM_DETAIL)
        if not isinstance(tool, str) or tool not in TOOLS:
            raise HTTPException(403, "Tool not available to external bots")
        if tool == "send_agent" and isinstance(values, dict) and "in_reply_to" in values:
            raise HTTPException(422, "in_reply_to is for executor host MCP only. Use chat_id and request_id "
                                "to start work, or claim_request and reply to answer an incoming request.")
        try:
            args = TOOLS[tool][0].model_validate(values)
        except ValidationError as exc:
            if any(e["loc"] == ("chat_id",) for e in exc.errors()):
                raise HTTPException(422, "Supply the originating chat_id (1-128 letters, digits, _ . : -)") from None
            raise HTTPException(422, "Invalid tool arguments") from None
        name = bot["name"]
        store.validate(bot)
        if tool == "list_agents":
            return {"agents": store.routes(bot)}
        if tool == "get_file":
            return await asyncio.to_thread(read_file, bot, args)
        if tool == "receive":
            if args.wait and scope is not None:
                scope["tmuxweb.poll"] = rpc_id
            return await receive(bot, args)
        create_only = tool == "task_create"
        if create_only:
            tool = "ask_agent"
        if tool in ("task_status", "ask_agent", "send_agent"):
            jobs = app.state.relay_jobs
            row = jobs.store.lookup(args.request_id, name)
            if row:
                if json.loads(row["binding"]).get("chat_id", "") != args.chat_id:
                    raise HTTPException(404 if tool == "task_status" else 409, "Request unavailable for this chat_id")
                jobs.external.check(row)
                if tool == "send_agent":
                    raise HTTPException(409, "Request ID already used")
                if tool == "task_status":
                    return await with_files(bot, args, relay_jobs.public(row), row)
            elif tool == "task_status":
                return await with_files(bot, args, task(bot, args))
            if tool == "ask_agent" and not store.task(bot, args.request_id, args.chat_id):
                grant = store.route(bot, args.target, tool)
                question = args.question.strip()
                if not question or any(ord(c)<32 and c not in "\n\t" or ord(c)==127 for c in question):
                    raise HTTPException(422, "Invalid message")
                result = await jobs.submit(args.request_id, args.target, question, origin(name, args),
                    "", "", relay_jobs.digest(grant["grant_id"], args.chat_id, question),
                    0 if create_only else args.timeout, grant=dict(grant, chat_id=args.chat_id))
                store.validate(bot)
                return result
        if create_only:
            raise HTTPException(409, "Request ID belongs to a legacy task")
        if tool == "send_file":
            return await upload(bot, args)
        if tool in ("send_agent", "ask_agent"):
            try:
                return await submit(bot, tool, args)
            except HTTPException as exc:
                if exc.status_code in (404,503):
                    raise HTTPException(409, "Target unavailable") from None
                raise
        try:
            if tool == "claim_request":
                return mailbox.claim(name, args.id, args.lease, args.chat_id, args.claim_key)
            if not args.text.strip():
                raise HTTPException(422, "Empty reply")
            duplicate, how = await reply(name, args.id, args.text.strip(), args.claim_token, args.chat_id)
            return dict(status="recorded", handoff=how, duplicate=duplicate)
        except KeyError:
            raise HTTPException(404, "Unknown request") from None
        except (bot_mailbox.Taken, bot_mailbox.Stale, ValueError):
            raise HTTPException(409, "Claim or reply conflict") from None

    @app.post("/bot/{name}/api/relay/{tool}")
    async def call(request: Request, name: str, tool: str):
        bot = credential(request, name)
        maximum = 4*((limit+2)//3)+16384 if tool=="send_file" else 512*1024
        body = bytearray()
        async for chunk in request.stream():
            if len(body)+len(chunk)>maximum:
                raise HTTPException(413, "Payload too large")
            body.extend(chunk)
        try:
            values = json.loads(body)
        except (ValueError, RecursionError):
            raise HTTPException(422, "Invalid JSON") from None
        result = await dispatch(bot, tool, values, scope=request.scope)
        return JSONResponse(result, headers={"Cache-Control":"no-store"})

    @app.websocket("/bot/{name}/api/ws")
    async def stream(socket: WebSocket, name: str):
        # No URL tokens, no terminal stream. One reader can never consume another's work.
        try:
            bot = credential(socket, name)
        except HTTPException:
            await socket.close(code=4401)
            return
        try:
            chat_id = inbox_chat(socket.query_params)
        except HTTPException:
            await socket.close(code=4400)
            return
        await socket.accept()
        closed = asyncio.create_task(socket.receive())
        try:
            while True:
                event = news.setdefault(name, asyncio.Event())
                store.validate(bot)
                items, _ = mailbox.pending(name, 0, 1, chat_id)
                await socket.send_json({"event":"mailbox", "pending":bool(items)})
                tick = asyncio.create_task(event.wait())
                try:
                    await asyncio.wait((closed,tick),timeout=30,return_when=asyncio.FIRST_COMPLETED)
                finally:
                    tick.cancel()
                if closed.done():
                    if closed.result().get("type") != "websocket.disconnect":
                        await socket.close(code=1008)
                    return
        except HTTPException:
            await socket.close(code=4401)
        except (WebSocketDisconnect, OSError):
            pass
        finally:
            closed.cancel()

    return dispatch
