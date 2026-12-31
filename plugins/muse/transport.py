"""Owner-issued virtual links. The mailbox row is the sole durable delivery ticket."""
import asyncio
import hashlib
import hmac
import re
import secrets
import sqlite3
import time
from urllib.parse import urlsplit

from fastapi import HTTPException, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from tmuxweb import bot_mailbox


class Change(BaseModel, extra="forbid"):
    muse_id: str = Field(pattern=r"^[a-zA-Z0-9][a-zA-Z0-9_-]{0,63}$")
    bot: str = Field(default="", max_length=24)
    revision: str = Field(default="", max_length=32)


def digest(value):
    return hashlib.sha256(value.encode()).hexdigest()


class Links:
    def __init__(self, plugin, mailbox, reply, signal, owner_session):
        self.plugin, self.box, self.reply, self.signal = plugin, mailbox, reply, signal
        self.db, self.lock = mailbox.db, mailbox.lock
        self.live = {}
        self.relay_sockets = {}
        self.workers = {}
        self.dirty = set()
        with self.lock, self.db:
            self.db.executescript("""
                CREATE TABLE IF NOT EXISTS muse_links(
                    id TEXT PRIMARY KEY, digest TEXT NOT NULL, revision TEXT NOT NULL,
                    bot TEXT UNIQUE, bound REAL NOT NULL);
                CREATE TRIGGER IF NOT EXISTS detach_muse_bot AFTER DELETE ON ext_bots
                BEGIN UPDATE muse_links SET bot=NULL WHERE bot=OLD.name; END;
                CREATE INDEX IF NOT EXISTS muse_pending ON ext_requests(bot,link_sid)
                    WHERE answered=0 AND link_sid!='';
            """)
            self.keys = dict(self.db.execute("SELECT id,digest FROM muse_links"))
        mailbox.link_offer = self.offer

        def admin(request):
            plugin.ctx.require_auth(request)
            origin = request.headers.get("origin")
            if (not owner_session(request) or not plugin.enabled()
                    or request.headers.get("sec-fetch-site") not in (None,"same-origin","none")
                    or (origin and urlsplit(origin).netloc != request.headers.get("host"))
                    or request.headers.get("x-tmuxweb-muse") != "chat"):
                raise HTTPException(403, "请从宿主设置管理 Muse 直连")

        @plugin.ctx.app.get("/api/muse/links")
        async def listing(request: Request):
            admin(request)
            with self.lock:
                rows = [dict(row) for row in self.db.execute(
                    "SELECT id,bot,revision,digest!='' AS active FROM muse_links ORDER BY id")]
                bots = [dict(row) for row in self.db.execute("""SELECT name,display_name FROM ext_bots
                    WHERE webhook_url='' AND name NOT IN (SELECT bot FROM muse_links WHERE bot IS NOT NULL)
                    ORDER BY name""")]
            for row in rows:
                row["online"] = plugin._is_online(row["id"])
            return JSONResponse(dict(items=rows,bots=bots),headers={"Cache-Control":"no-store"})

        @plugin.ctx.app.post("/api/muse/links/{action}")
        async def manage(request: Request, action: str, body: Change):
            admin(request)
            if action not in ("issue","rotate","revoke"):
                raise HTTPException(404)
            mid = body.muse_id
            if mid in ("default","main") or mid.startswith("account-"):
                raise HTTPException(422,"请选择独立的部署 ID")
            token = "" if action == "revoke" else "twml_" + secrets.token_urlsafe(32)
            revision = secrets.token_hex(12)
            with self.lock, self.db:
                self.db.execute("BEGIN IMMEDIATE")
                old = self.db.execute("SELECT * FROM muse_links WHERE id=?", (mid,)).fetchone()
                if action == "issue":
                    if old or mid in plugin.muses or mid in plugin._muse_tokens() or any(
                            r["muse_id"] == mid for r in plugin.sessions.values()):
                        raise HTTPException(409,"部署 ID 已存在，请使用新 ID 或轮换密钥")
                elif not old or old["revision"] != body.revision:
                    raise HTTPException(409, "配置已变化，请刷新")
                binding = not old or not old["digest"]
                if binding and not token:
                    raise HTTPException(409, "直连已撤销")
                bot = (body.bot or None) if binding else old["bot"]
                if binding and bot and not self.db.execute(
                        "SELECT 1 FROM ext_bots WHERE name=? AND webhook_url=''", (bot,)).fetchone():
                    raise HTTPException(409, "请选择没有 Webhook 的外部机器人")
                if not token and bot:
                    self.fallback(bot)
                try:
                    self.db.execute("""INSERT INTO muse_links VALUES (?,?,?,?,?)
                        ON CONFLICT(id) DO UPDATE SET digest=excluded.digest, revision=excluded.revision,
                        bot=excluded.bot, bound=excluded.bound""",
                        (mid, digest(token) if token else "", revision, bot if token else None,
                         time.time() if binding else old["bound"]))
                except sqlite3.IntegrityError:
                    raise HTTPException(409, "机器人已绑定其他 Muse") from None
            # The empty digest is a tombstone. Never fall back to a shared key.
            self.keys[mid] = digest(token) if token else ""
            socket = plugin.connections.get(mid)
            if socket:
                plugin._connection_lost(mid,socket,reason="credential_changed")
                try:
                    await socket.close(code=4401)
                except RuntimeError:
                    pass
            if not token and bot:
                signal(bot)
                for entry in list(plugin.queue):
                    if entry.get("mail") and entry["muse_id"] == mid:
                        await plugin._settle_entry(entry,error="Muse 直连已撤销")
            plugin._audit("link."+action,muse_id=mid)
            plugin.schedule_save()
            return JSONResponse(dict(id=mid,revision=revision,**({"token":token} if token else {})),
                                headers={"Cache-Control":"no-store"})

    def authorized(self, mid, token):
        expected = self.keys.get(mid)
        return bool(expected and token and hmac.compare_digest(expected, digest(token)))

    def offline(self, mid):
        self.live.pop(mid, None)
        self.relay_sockets.pop(mid, None)

    def connected(self, mid, hello, socket):
        caps = hello.get("capabilities")
        if isinstance(caps, list) and "relay" in caps and self.keys.get(mid):
            self.relay_sockets[mid] = socket
            self.online(mid, hello.get("channels"))

    def online(self, mid, channels):
        """Only the current daemon's advertised channels can accept bot traffic."""
        if mid not in self.relay_sockets or not self.keys.get(mid):
            return
        p = self.plugin
        with self.lock:
            row = self.db.execute("SELECT bot FROM muse_links WHERE id=?", (mid,)).fetchone()
        if not row or not row["bot"]:
            return
        bot = row["bot"]
        routes = {"":p._default_sid(mid)}
        for ch in channels if isinstance(channels,list) else ():
            if not isinstance(ch,dict):
                continue
            cid, tag = ch.get("channel_id"), ch.get("route_tag")
            if not isinstance(cid,str) or not isinstance(tag,str) or not re.fullmatch("[0-9a-f]{64}",tag):
                continue
            sessions = p._bound_sessions(mid,cid)
            # Never guess when either the session or the tag is ambiguous.
            routes[tag] = sessions[0]["id"] if len(sessions) == 1 and tag not in routes else None
        self.live[mid] = (bot,routes,asyncio.get_running_loop())
        self.replay(mid,bot)
        self.kick(mid)

    def route(self, mid, chat):
        p = self.plugin
        live = self.live.get(mid)
        if (not live or self.relay_sockets.get(mid) is not p.connections.get(mid)
                or not p.enabled() or not p._is_online(mid) or not p._scopes_for(mid)["delegate"]):
            return None
        sid = live[1].get(digest(chat) if chat else "")
        row = p.sessions.get(sid)
        if (not row or row["muse_id"] != mid or p._is_account(row) or row.get("archived")
                or not row.get("shared",True) or bool(row.get("channel_id")) != bool(chat)):
            return None
        return sid

    def offer(self, ident, bot, chat):
        """Runs inside the insert transaction, before a concurrent HTTP poll can claim."""
        if not self.live:
            return
        link = self.db.execute("SELECT id FROM muse_links WHERE bot=? AND digest!=''", (bot,)).fetchone()
        if link:
            mid = link["id"]
            live = self.live.get(mid)
            if live and self.reserve(mid,bot,ident,chat):
                live[2].call_soon_threadsafe(self.kick,mid)

    def reserve(self, mid, bot, ident, chat):
        sid = self.route(mid,chat)
        if not sid:
            return False
        now = time.time()
        return self.db.execute("""UPDATE ext_requests SET link_sid=?,claimed=?,claim_until=?,
            claim_token=?,notify_due=0 WHERE id=? AND bot=? AND claimed=0 AND delivered=0
            AND answered=0 AND archived=0 AND handoff=''""",
            (sid,now,now+bot_mailbox.KEEP,secrets.token_hex(16),ident,bot)).rowcount

    def fallback(self, bot, ident=None):
        self.db.execute("""UPDATE ext_requests SET link_sid='',claimed=0,claim_until=0,
            claim_token='',handoff='fallback' WHERE bot=? AND link_sid!='' AND answered=0
            AND (? IS NULL OR id=?)""",(bot,ident,ident))

    def replay(self, mid, bot):
        with self.lock, self.db:
            rows = self.db.execute("""SELECT r.id,r.chat_id FROM ext_requests r JOIN muse_links l
                ON l.bot=r.bot WHERE l.id=? AND l.digest!='' AND r.bot=? AND r.created>=l.bound
                AND r.created>=? AND r.answered=0 AND r.archived=0 AND r.delivered=0 AND r.claimed=0 AND r.handoff=''
                ORDER BY r.rowid""",(mid,bot,time.time()-bot_mailbox.KEEP)).fetchall()
            for row in rows:
                self.reserve(mid,bot,row["id"],row["chat_id"])

    def kick(self, mid):
        if mid not in self.live:
            return
        self.dirty.add(mid)
        if mid not in self.workers:
            self.workers[mid] = asyncio.create_task(self.drain(mid))

    def reserved(self, bot):
        with self.lock:
            return self.db.execute("""SELECT id,link_sid,chat_id,needs_reply,request_id,sender,text
                FROM ext_requests WHERE bot=? AND link_sid!='' AND answered=0 ORDER BY rowid""",
                (bot,)).fetchall()

    async def drain(self, mid):
        p = self.plugin
        try:
            while mid in self.dirty and mid in self.live:
                self.dirty.discard(mid)
                bot = self.live[mid][0]
                for row in await asyncio.to_thread(self.reserved,bot):
                    sid, ident = row["link_sid"],row["id"]
                    pid = "mail-" + ident
                    if pid in p.pending or mid not in self.live:
                        continue
                    if self.route(mid, row["chat_id"]) != sid:
                        with self.lock, self.db:
                            self.fallback(bot, ident)
                        self.signal(bot)
                        continue
                    try:
                        await p.submit(sid,row["text"],source="relay",caller=row["sender"],
                                       prompt_id=pid,mail=dict(bot=bot,id=ident,
                                           request_id=row["request_id"],needs_reply=bool(row["needs_reply"])))
                    except (HTTPException,OSError):
                        with self.lock,self.db:
                            self.fallback(bot,ident)
                        self.signal(bot)
        except Exception:
            p.log.exception("Muse link dispatch failed")
        finally:
            self.workers.pop(mid,None)

    def ticket(self, entry):
        mail = entry["mail"]
        with self.lock:
            return self.db.execute("""SELECT r.chat_id,r.claim_token FROM ext_requests r
                JOIN muse_links l ON l.bot=r.bot WHERE l.id=? AND l.digest!='' AND r.id=?
                AND r.bot=? AND r.link_sid=? AND r.answered=0""",
                (entry["muse_id"],mail["id"],mail["bot"],entry["session"])).fetchone()

    async def finish(self, entry, text, error):
        mail = entry["mail"]
        bot, ident = mail["bot"],mail["id"]
        row = self.ticket(entry)
        if not row:
            return
        if error or (mail["needs_reply"] and not text.strip()):
            with self.lock,self.db:
                self.fallback(bot,ident)
            self.signal(bot)
        elif mail["needs_reply"]:
            try:
                await self.reply(bot,ident,text,row["claim_token"],row["chat_id"])
            except (bot_mailbox.Stale,KeyError,ValueError):
                self.plugin.log.warning("Stale Muse reply %s",ident)
        else:
            with self.lock,self.db:
                self.db.execute("""UPDATE ext_requests SET delivered=?,link_sid='',claim_token=''
                    WHERE id=? AND bot=? AND claim_token=?""",(time.time(),ident,bot,row["claim_token"]))
