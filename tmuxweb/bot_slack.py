"""Optional Slack transport for an external bot's main inbox only."""
import asyncio
import hashlib
import hmac
import json
import re
import secrets
import time

from cryptography.fernet import InvalidToken
from fastapi import HTTPException, Request, Response

from tmuxweb import bot_mailbox, slack_setup

SCHEMA = """
CREATE TABLE IF NOT EXISTS ext_slack(
    bot TEXT PRIMARY KEY, revision TEXT NOT NULL, credentials TEXT NOT NULL,
    team TEXT NOT NULL, channel TEXT NOT NULL, peer TEXT NOT NULL, own TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS ext_slack_posts(
    id TEXT PRIMARY KEY, bot TEXT NOT NULL, revision TEXT NOT NULL,
    state TEXT NOT NULL, thread TEXT, due REAL NOT NULL DEFAULT 0,
    tries INTEGER NOT NULL DEFAULT 0, error TEXT NOT NULL DEFAULT '',
    UNIQUE(bot,revision,thread));
CREATE INDEX IF NOT EXISTS ext_slack_due ON ext_slack_posts(due) WHERE due>0;
CREATE INDEX IF NOT EXISTS ext_slack_recent ON ext_slack_posts(bot,revision);
CREATE TRIGGER IF NOT EXISTS ext_slack_remove AFTER DELETE ON ext_bots BEGIN
    DELETE FROM ext_slack WHERE bot=OLD.name;
END;
CREATE TRIGGER IF NOT EXISTS ext_slack_prune AFTER DELETE ON ext_requests BEGIN
    DELETE FROM ext_slack_posts WHERE id=OLD.id;
END;
"""
MAX_BYTES = 128 * 1024


class SlackError(Exception):
    def __init__(self, code, retry=0):
        super().__init__(code)
        self.retry = retry


async def call(method, token, data):
    """Never forward bearer credentials on redirects, or expose provider bodies."""
    try:
        import httpx
    except ImportError:
        raise SlackError("missing_httpx") from None
    try:
        async with httpx.AsyncClient(timeout=8, trust_env=False, follow_redirects=False) as client:
            res = await client.post("https://slack.com/api/" + method,
                                    headers={"Authorization": "Bearer " + token}, json=data)
        if res.status_code == 429:
            delay = res.headers.get("Retry-After", "")
            raise SlackError("rate_limited", int(delay) if re.fullmatch(r"\d{1,5}", delay) else 60)
        if res.status_code != 200:
            raise SlackError("http_" + str(res.status_code))
        result = res.json()
        if not isinstance(result, dict) or not isinstance(result.get("ok"), bool):
            raise SlackError("invalid_receipt")
        if not result["ok"]:
            code = result.get("error")
            raise SlackError(code if code in ("invalid_auth", "missing_scope", "channel_not_found",
                "not_in_channel", "is_archived", "token_revoked", "account_inactive",
                "restricted_action", "no_permission") else "slack_rejected")
        return result
    except (httpx.HTTPError, ValueError, RecursionError):
        raise SlackError("transport_uncertain") from None


async def body(request):
    data = bytearray()
    async for chunk in request.stream():
        data.extend(chunk)
        if len(data) > MAX_BYTES:
            raise HTTPException(413, "Payload too large")
    return bytes(data)


def decode(raw):
    try:
        data = json.loads(raw)
        if isinstance(data, dict):
            return data
    except (ValueError, RecursionError):
        pass
    raise HTTPException(400, "Invalid JSON")


class Slack:
    def __init__(self, mailbox, cipher):
        self.box, self.cipher = mailbox, cipher
        self.db, self.lock = mailbox.db, mailbox.lock
        self.flushing = asyncio.Lock()
        self.pending = slack_setup.Pending()
        with self.lock:
            self.db.executescript(SCHEMA)
            # Additive migration. Existing encrypted bindings and threads stay live.
            for table, columns in (
                ("ext_slack", {"authorized_at":"REAL DEFAULT 0", "callback_at":"REAL DEFAULT 0",
                               "channel_type":"TEXT DEFAULT ''"}),
                ("ext_slack_posts", {"probe":"INTEGER DEFAULT 0", "matched_at":"REAL DEFAULT 0"}),
            ):
                existing = {r[1] for r in self.db.execute(f"PRAGMA table_info({table})")}
                for key, kind in columns.items():
                    if key not in existing:
                        self.db.execute(f"ALTER TABLE {table} ADD COLUMN {key} {kind}")
            self.db.execute("""CREATE INDEX IF NOT EXISTS ext_slack_probe ON ext_slack_posts(bot,revision)
                               WHERE probe=1""")
            mailbox.slack_offer = self.offer

    def get(self, name):
        with self.lock:
            row = self.db.execute("SELECT * FROM ext_slack WHERE bot=?", (name,)).fetchone()
        return dict(row) if row else None

    def keys(self, cfg):
        try:
            return json.loads(self.cipher.decrypt(cfg["credentials"].encode()))
        except (InvalidToken, ValueError):
            raise SlackError("credentials_unavailable") from None

    def view(self, name):
        with self.lock:
            cfg = self.db.execute("SELECT team,channel,peer,revision,authorized_at,callback_at,channel_type FROM ext_slack WHERE bot=?", (name,)).fetchone()
            if not cfg:
                return {"enabled": False}
            rows = self.db.execute("""SELECT p.id,p.state,p.error,r.created,r.answered,r.handoff
                FROM ext_slack_posts p JOIN ext_requests r ON r.id=p.id
                WHERE p.bot=? AND p.revision=? ORDER BY p.rowid DESC LIMIT 5""",
                (name, cfg["revision"])).fetchall()
            probe = self.db.execute("""SELECT id,state,error,matched_at FROM ext_slack_posts
                WHERE bot=? AND revision=? AND probe=1 ORDER BY rowid DESC LIMIT 1""",
                (name, cfg["revision"])).fetchone()
            return dict(cfg, enabled=True, recent=[dict(r) for r in rows],
                        probe=dict(probe) if probe else None)

    def configure(self, bot, revision, new=None, channel_type="", callback_at=0):
        name = bot["name"]
        with self.lock, self.db:
            current = self.db.execute("SELECT created, webhook_url FROM ext_bots WHERE name=?", (name,)).fetchone()
            saved = self.db.execute("SELECT revision FROM ext_slack WHERE bot=?", (name,)).fetchone()
            if (not current or bot["created"] != current["created"]
                    or revision != (saved[0] if saved else "")):
                raise HTTPException(409, "配置已变化，请重新打开")
            if new and current["webhook_url"]:
                raise HTTPException(409, "已有 Webhook，不能同时启用 Slack")
            if saved:
                # Synthetic tests never become jobs for the real bot on disconnect.
                self.db.execute("""UPDATE ext_requests SET archived=? WHERE bot=? AND answered=0 AND
                    id IN (SELECT id FROM ext_slack_posts WHERE bot=? AND revision=? AND probe=1)""",
                    (time.time(), name, name, revision))
                # Invalidate old thread claims before the next binding becomes visible.
                self.db.execute("""UPDATE ext_requests SET claimed=0,claim_until=0,claim_token='',
                    handoff='fallback' WHERE bot=? AND answered=0 AND handoff='slack'""", (name,))
                self.db.execute("DELETE FROM ext_slack WHERE bot=?", (name,))
            if new:
                self.db.execute("""INSERT INTO ext_slack
                    (bot,revision,credentials,team,channel,peer,own,authorized_at,channel_type,callback_at)
                    VALUES (?,?,?,?,?,?,?,?,?,?)""", (name, secrets.token_hex(12), *new, time.time(), channel_type, callback_at))

    def offer(self, ident, name, chat_id, *, probe=False):
        """Reserve before any poll can see the message, inside Mailbox.add."""
        if chat_id:
            return
        cfg = self.db.execute("SELECT revision FROM ext_slack WHERE bot=?", (name,)).fetchone()
        if not cfg:
            return
        now = time.time()
        taken = self.db.execute("""UPDATE ext_requests SET handoff='slack',claimed=?,claim_until=?,
            claim_token=?,notify_due=0 WHERE id=? AND claimed=0 AND link_sid='' AND chat_id=''""",
            (now, now + bot_mailbox.KEEP, secrets.token_hex(16), ident))
        if taken.rowcount:
            self.db.execute("INSERT INTO ext_slack_posts(id,bot,revision,state,due,probe) VALUES(?,?,?,'queued',?,?)",
                            (ident, name, cfg[0], now, int(probe)))

    def next_post(self):
        with self.lock, self.db:
            now = time.time()
            row = self.db.execute("""SELECT p.id,p.state,p.tries,p.probe,r.sender,r.text,b.*
                FROM ext_slack_posts p JOIN ext_slack b ON b.bot=p.bot AND b.revision=p.revision
                JOIN ext_requests r ON r.id=p.id WHERE p.due>0 AND p.due<=?
                AND r.handoff='slack' AND r.archived=0 AND r.answered=0 ORDER BY p.due LIMIT 1""",
                (now,)).fetchone()
            if row:
                self.db.execute("""UPDATE ext_slack_posts SET state='sending',due=?,tries=tries+1
                    WHERE id=?""", (now+60, row["id"]))
                return dict(row)

    def finish(self, row, thread=None, error="", retry=0):
        ident = row["id"]
        with self.lock, self.db:
            if retry and row["tries"] < 3:
                self.db.execute("""UPDATE ext_slack_posts SET state='queued',due=?,error=? WHERE id=?""",
                                (time.time()+max(1, retry), error, ident))
                return
            if row["probe"] and not thread:
                self.db.execute("UPDATE ext_requests SET archived=? WHERE id=?", (time.time(), ident))
                self.db.execute("UPDATE ext_slack_posts SET state='failed',due=0,error=? WHERE id=?",
                                (error, ident))
                return
            # A lost response may already have triggered work. Never repost or
            # open the legacy inbox automatically in that case.
            if error in ("transport_uncertain", "invalid_receipt", "interrupted") or error.startswith("http_5"):
                self.db.execute("UPDATE ext_slack_posts SET state='uncertain',due=0,error=? WHERE id=?",
                                (error, ident))
                return
            if thread:
                self.db.execute("""UPDATE ext_requests SET delivered=?,handoff=CASE WHEN needs_reply=1
                    THEN 'slack' ELSE 'slack_sent' END WHERE id=? AND handoff='slack'""", (time.time(), ident))
            else:
                self.db.execute("""UPDATE ext_requests SET claimed=0,claim_until=0,claim_token='',
                    handoff='fallback' WHERE id=? AND handoff='slack'""", (ident,))
            self.db.execute("UPDATE ext_slack_posts SET state=?,thread=?,due=0,error=? WHERE id=?",
                            ("posted" if thread else "fallback", thread, error, ident))

    async def flush(self, signal):
        if self.flushing.locked():
            return
        async with self.flushing:
            for _ in range(10):
                row = await asyncio.to_thread(self.next_post)
                if not row:
                    return
                try:
                    if row["state"] == "sending":
                        raise SlackError("interrupted")
                    # Only the configured mention is active. User content cannot tag the channel.
                    text = row["text"].replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
                    message = f"<@{row['peer']}> · {row['sender'] or 'TmuxWeb'} · {row['id']}\n{text}"
                    if len(message) > 4000:
                        raise SlackError("message_too_long")
                    result = await call("chat.postMessage", self.keys(row)["token"], {
                        "channel": row["channel"], "text": message, "unfurl_links": False,
                        "unfurl_media": False, "parse": "none"})
                    ts = result.get("ts")
                    if result.get("channel") != row["channel"] or not isinstance(ts, str) or not re.fullmatch(r"\d+\.\d+", ts):
                        raise SlackError("invalid_receipt")
                    await asyncio.to_thread(self.finish, row, ts)
                except SlackError as exc:
                    await asyncio.to_thread(self.finish, row, error=str(exc), retry=exc.retry)
                    signal(row["bot"])

    def match(self, cfg, thread):
        with self.lock:
            return self.db.execute("""SELECT r.id,r.claim_token FROM ext_slack_posts p
                JOIN ext_requests r ON r.id=p.id JOIN ext_slack b ON b.bot=p.bot AND b.revision=p.revision
                WHERE p.bot=? AND p.revision=? AND p.thread=? AND r.handoff='slack'
                AND r.needs_reply=1 AND r.answered=0 AND r.archived=0 AND r.chat_id=''""",
                (cfg["bot"], cfg["revision"], thread)).fetchone()

    def install(self, app, owner_session, reply, spawn, signal):
        path = "/api/ext-bots/{name}/slack"

        def owner(request, name):
            if request.headers.get("sec-fetch-site") == "cross-site" or not owner_session(request):
                raise HTTPException(403, "请使用宿主密码登录后管理 Slack")
            bot = self.box.get(name)
            if not bot:
                raise HTTPException(404, "机器人不存在")
            return bot

        async def bind(bot, revision, token, secret, channel, peer, channel_type, job):
            name = bot["name"]
            try:
                auth = await call("auth.test", token, {})
            except SlackError as exc:
                raise HTTPException(422, f"Slack 验证失败 · {exc}") from None
            if (job and job.phase and (auth.get("team_id") != job.team or auth.get("user_id") != job.own)):
                raise HTTPException(409, "Slack 工作区或应用不匹配")
            if not auth.get("team_id") or not auth.get("user_id") or auth["user_id"] == peer:
                raise HTTPException(422, "请选择同一工作区内的另一个成员或 Bot")
            encrypted = self.cipher.encrypt(json.dumps(dict(token=token, secret=secret)).encode()).decode()
            if self.pending.current(name, self.box.get(name)) is not job:
                raise HTTPException(409, "配置已变化，请重新打开")
            self.configure(bot, revision, (encrypted, auth["team_id"], channel, peer, auth["user_id"]),
                           channel_type, job.callback_at if job else 0)
            if job:
                self.pending.drop(name, job)
            signal(name)

        self.pending.install(app, path, self, owner, body, decode, spawn, bind)

        @app.get(path)
        async def settings(name: str, request: Request, response: Response):
            response.headers["Cache-Control"] = "no-store"
            bot = owner(request, name)
            result = dict(self.view(name), webhook_conflict=bool(bot["webhook_url"]))
            if setup := self.pending.public(name, bot):
                result["setup"] = setup
            return result

        @app.put(path)
        async def connect(name: str, request: Request):
            bot = owner(request, name)
            if bot["webhook_url"]:
                raise HTTPException(409, "已有 Webhook，不能同时启用 Slack")
            data = decode(await body(request))
            ticket = data.pop("setup_ticket", None)
            channel_type = data.pop("channel_type", "")
            if channel_type not in ("", "private", "public"):
                raise HTTPException(422, "请选择私密或公开频道")
            if set(data) != {"token", "secret", "channel", "peer", "revision"} or not all(
                    isinstance(v, str) for v in data.values()):
                raise HTTPException(422, "请提供完整的 Slack 配置")
            channel, peer = data["channel"], data["peer"]
            token, secret = data["token"], data["secret"]
            if not (re.fullmatch(r"[CG][A-Z0-9]{5,20}", channel)
                    and re.fullmatch(r"[UW][A-Z0-9]{5,20}", peer)
                    and re.fullmatch(r"xoxb-[\w.-]{10,500}", token, re.ASCII)
                    and re.fullmatch(r"[!-~]{16,128}", secret)):
                raise HTTPException(422, "请检查频道 ID、成员 ID、Bot Token 和 Signing Secret")
            job = self.pending.require(name, bot, ticket) if ticket is not None else None
            if job and (not job.consumed or data["revision"] or job.kind != channel_type or job.secret != secret):
                raise HTTPException(409, "Installation does not match")
            if not job and self.pending.current(name, bot):
                raise HTTPException(409, "请先完成或取消当前设置")
            await bind(bot, data["revision"], token, secret, channel, peer, channel_type, job)
            return self.view(name)

        @app.delete(path)
        async def disconnect(name: str, request: Request, revision: str):
            self.configure(owner(request, name), revision)
            signal(name)
            return self.view(name)

        @app.post(path + "/test")
        async def test(name: str, request: Request, revision: str, probe: bool = False):
            owner(request, name)
            try:
                ident = await asyncio.to_thread(self.box.add, name,
                    "TmuxWeb connection test. Please reply in this thread with OK.",
                    slack_test=revision or "-", slack_probe=probe)
            except bot_mailbox.Stale:
                raise HTTPException(409, "请重新打开 Slack 设置") from None
            spawn(self.flush(signal))
            return {"id": ident}

        @app.post(path + "/events")
        async def events(name: str, request: Request):
            cfg = self.get(name)
            pending = self.pending.current(name, self.box.get(name)) if not cfg and name in self.pending.jobs else None
            ts = request.headers.get("x-slack-request-timestamp", "")
            sig = request.headers.get("x-slack-signature", "")
            if (not (cfg or (pending and pending.secret)) or not re.fullmatch("[0-9]{10}", ts) or abs(time.time()-int(ts)) > 300
                    or not re.fullmatch("v0=[0-9a-f]{64}", sig)):
                raise HTTPException(403, "Invalid Slack event")
            raw = await body(request)
            try:
                secret = self.keys(cfg)["secret"] if cfg else pending.secret
            except SlackError:
                raise HTTPException(503, "Slack credentials unavailable") from None
            expected = hmac.new(secret.encode(), b"v0:" + ts.encode() + b":" + raw, hashlib.sha256)
            if not hmac.compare_digest("v0=" + expected.hexdigest(), sig):
                raise HTTPException(403, "Invalid Slack signature")
            data = decode(raw)
            if pending:
                if data.get("type") != "url_verification" or not isinstance(data.get("challenge"), str):
                    raise HTTPException(403, "Slack connection not active")
                pending.callback_at = time.time()
                return {"challenge": data["challenge"]}
            if data.get("type") == "url_verification" and isinstance(data.get("challenge"), str):
                with self.lock, self.db:
                    self.db.execute("UPDATE ext_slack SET callback_at=? WHERE bot=? AND revision=?",
                                    (time.time(), name, cfg["revision"]))
                return {"challenge": data["challenge"]}
            e = data.get("event")
            if (data.get("type") != "event_callback" or data.get("team_id") != cfg["team"]
                    or not isinstance(e, dict) or e.get("type") != "message"
                    or e.get("channel") != cfg["channel"] or e.get("user") != cfg["peer"]
                    or e.get("subtype") not in (None, "bot_message")
                    or not isinstance(e.get("thread_ts"), str) or not isinstance(e.get("ts"), str)
                    or not re.fullmatch(r"[0-9]+\.[0-9]+", e["ts"]) or e["thread_ts"] == e["ts"]
                    or not isinstance(e.get("text"), str) or not e["text"].strip()
                    or len(e["text"]) > 100_000 or "\x00" in e["text"]):
                return {"ok": True}
            row = self.match(cfg, e["thread_ts"])
            if not row and not request.headers.get("x-slack-retry-num"):
                # A fast bot can reply before chat.postMessage returns its ts.
                with self.lock:
                    sending = self.db.execute("""SELECT 1 FROM ext_slack_posts
                        WHERE due>0 AND state='sending' AND revision=? LIMIT 1""", (cfg["revision"],)).fetchone()
                if sending:
                    raise HTTPException(503, "Slack receipt pending")
            if row:
                try:
                    await reply(name, row["id"], e["text"], token=row["claim_token"])
                    with self.lock, self.db:
                        self.db.execute("""UPDATE ext_slack_posts SET matched_at=?
                            WHERE id=? AND revision=? AND probe=1 AND matched_at=0""",
                            (time.time(), row["id"], cfg["revision"]))
                except (KeyError, bot_mailbox.Stale, ValueError):
                    pass  # Removed, released or already answered since the lookup.
            return {"ok": True}
