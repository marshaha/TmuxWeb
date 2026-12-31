"""Host-published, immutable files for a single external bot task.

No paths or URLs in agent text are interpreted. The directory contains only
randomly named blobs. The mailbox DB holds the routing and expiry metadata.
"""
import asyncio
import base64
import hashlib
import json
import os
from pathlib import Path
import re
import secrets
import time
from urllib.parse import urlencode

import anyio
from fastapi import HTTPException, Request
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field, ValidationError

from tmuxweb import bot_mailbox

RID = r"^[a-zA-Z0-9_-]{8,80}$"
FID = r"^[a-f0-9]{32}$"
CHUNK = 192 * 1024
SCHEMA = """
CREATE TABLE IF NOT EXISTS ext_files (
 file_id TEXT PRIMARY KEY, grant_id TEXT NOT NULL, task TEXT NOT NULL,
 name TEXT NOT NULL, size INTEGER NOT NULL, sha256 TEXT NOT NULL,
 expires REAL NOT NULL, notice TEXT NOT NULL,
 UNIQUE (grant_id, task, name));
CREATE INDEX IF NOT EXISTS ext_files_expiry ON ext_files(expires);
"""


class Scope(BaseModel, extra="forbid", strict=True):
    chat_id: str = Field(pattern=bot_mailbox.CHAT_PATTERN)
    request_id: str = Field(pattern=RID)


class Read(Scope):
    file_id: str = Field(default_factory=str, pattern=FID)
    offset: int | None = Field(default=None, ge=0)


def download_spec():
    return {"/files/{file_id}": {"get": {
        "operationId": "download_artifact",
        "summary": "Download a published task file with this bot's Bearer header. Verify size and SHA-256.",
        "parameters": [dict(name=k, required=True, **{"in": dest}, schema=dict(type="string", pattern=pattern))
                       for k, dest, pattern in (("file_id","path",FID), ("chat_id","query",bot_mailbox.CHAT_PATTERN),
                                                ("request_id","query",RID))],
        "responses": {"200": {"description":"File bytes","content":{"application/octet-stream":{
            "schema":{"type":"string","format":"binary"}}}}, "206":{"description":"Single byte range"},
            "401":{"description":"Invalid bot token"}, "404":{"description":"File unavailable"}}
    }}}


def metadata(bot, scope, row):
    return dict(file_id=row["file_id"], name=row["name"], size=row["size"], sha256=row["sha256"],
                expires=row["expires"], download_path="/bot/"+bot+"/api/files/"+row["file_id"]+"?"+
                urlencode(dict(chat_id=scope.chat_id,request_id=scope.request_id)))


def attach(result, files):
    """Only published blobs are claimable. Never interpret a result path as a file."""
    if files:
        result["files"] = files
        digest = result.get("sha256")
        matches = [f for f in files if not digest or f["sha256"] == digest]
        if len(matches) == 1:
            result["file_id"] = matches[0]["file_id"]
            result["size"] = matches[0]["size"]
            if not digest:
                result["sha256"] = matches[0]["sha256"]


class Files:
    def __init__(self, store):
        self.store = store
        self.root = Path(os.environ.get("TMUXWEB_BOT_FILES") or Path.home()/".local/state/tmuxweb/bot-files")
        with store.lock:
            store.db.executescript(SCHEMA)

    def purge(self):
        # Keep revoked files unreachable immediately; unlink at the next sweep.
        with self.store.lock, self.store.db:
            rows = self.store.db.execute("""SELECT file_id FROM ext_files WHERE expires<=?
                OR NOT EXISTS(SELECT 1 FROM ext_routes r WHERE r.grant_id=ext_files.grant_id)
                LIMIT 256""", (time.time(),)).fetchall()
            if self.root.is_symlink():
                return
            for row in rows:
                if re.fullmatch(FID, row[0]):
                    (self.root / row[0]).unlink(missing_ok=True)
                self.store.db.execute("DELETE FROM ext_files WHERE file_id=?", (row[0],))

    def register(self, bot, scope, binding, sender, caller, record, notify):
        grant, task, expires = binding
        store = self.store
        with store.lock, store.db:
            store.db.execute("BEGIN IMMEDIATE")
            if expires <= time.time() or not store.db.execute(
                    "SELECT 1 FROM ext_routes WHERE grant_id=? AND bot=? AND target=?",
                    (grant, bot, caller)).fetchone():
                raise HTTPException(409, "Task expired or revoked")
            old = store.db.execute("SELECT * FROM ext_files WHERE grant_id=? AND task=? AND name=?",
                                   (grant, task, record["name"])).fetchone()
            if old:
                if old["sha256"] != record["sha256"]:
                    raise HTTPException(409, "File name already published with different content")
                return old
            count, total = store.db.execute("""SELECT count(CASE WHEN grant_id=? AND task=? THEN 1 END),
                coalesce(sum(size),0) FROM ext_files""", (grant, task)).fetchone()
            if count >= 32 or total+record["size"] > int(os.getenv("TMUXWEB_BOT_FILES_QUOTA") or 4*1024**3):
                raise HTTPException(413, "Bot file quota exceeded")
            record.update(notice=secrets.token_hex(8) if notify else "", expires=expires)
            store.db.execute("""INSERT INTO ext_files VALUES(?,?,?, ?,?,?,?,?)""",
                             (record["file_id"],grant,task,record["name"],record["size"],record["sha256"],
                              expires,record["notice"]))
            if notify:
                event = dict(event="file_ready", **scope.model_dump(), file_id=record["file_id"],
                             file=metadata(bot,scope,record))
                store.db.execute("""INSERT INTO ext_requests
                    (id,bot,caller,sender,text,needs_reply,created,chat_id,request_id,notice_grant)
                    VALUES(?,?,?,?,?,0,?,?,?,?)""", (record["notice"],bot,caller,sender,
                    json.dumps(event,ensure_ascii=False),time.time(),scope.chat_id,scope.request_id,grant))
                if store.mailbox.link_offer:
                    store.mailbox.link_offer(record["notice"], bot, scope.chat_id)
            return record

    def lookup(self, bot, binding, ident=""):
        grant, task, _ = binding
        with self.store.lock:
            self.store.check(bot)
            return self.rows(bot["name"], grant, task, ident)

    def rows(self, name, grant, task, ident=""):
        # Called under the mailbox lock, including when a completion is enqueued.
        return self.store.db.execute("""SELECT f.* FROM ext_files f JOIN ext_routes r ON r.grant_id=f.grant_id
            WHERE r.bot=? AND f.grant_id=? AND f.task=? AND f.expires>? AND (?='' OR f.file_id=?)
            ORDER BY f.rowid""",(name,grant,task,time.time(),ident,ident)).fetchall()


def install(app, store, news, caller, require_auth, resolve, limit):
    files = store.files
    slots = asyncio.Semaphore(4)

    def binding(name, scope, job=None):
        # Pin the original task instance, even if a request ID is recycled.
        if job is None:
            job = app.state.relay_jobs.store.lookup(scope.request_id, name)
        if job:
            data = json.loads(job["binding"])
            if data.get("chat_id") == scope.chat_id:
                return data["grant_id"],job["call"],job["created"]+bot_mailbox.KEEP
        else:
            with store.lock:
                row = store.db.execute("""SELECT grant_id, marker, created FROM ext_tasks
                    WHERE bot=? AND request_id=? AND chat_id=?""",
                    (name,scope.request_id,scope.chat_id)).fetchone()
                if row:
                    return row[0],row[1],row[2]+bot_mailbox.KEEP
        raise HTTPException(404, "Unknown task for this chat")

    async def publish(target, parent, chat_id, rid, filename, stream, notify=True):
        try:
            scope = Scope(request_id=rid,chat_id=chat_id)
        except ValidationError:
            raise HTTPException(422,"Provide the original chat_id and in_reply_to") from None
        if (not isinstance(filename,str) or not filename.strip() or len(filename.encode())>255
                or filename in (".","..") or re.search(r"[/\\\x00-\x1f\x7f]",filename)):
            raise HTTPException(422,"Invalid file name")
        name = bot_mailbox.name_of(await asyncio.to_thread(resolve,target))
        if not name or not parent:
            raise HTTPException(422,"A bot target and original caller are required")
        source = await asyncio.to_thread(resolve,parent)
        grant = await app.state.relay_jobs.external.return_grant(name,source,rid,chat_id)
        key = binding(name,scope)
        if key[0]!=grant or key[2]<=time.time():
            raise HTTPException(409,"Task expired or revoked")
        ident = secrets.token_hex(16)
        path = files.root/ident
        size, sha = 0, hashlib.sha256()
        async with slots:
            files.root.mkdir(mode=0o700,parents=True,exist_ok=True)
            if files.root.is_symlink() or files.root.stat().st_mode & 0o077:
                raise HTTPException(503,"Bot file storage must be private")
            keep = False
            handle = await anyio.open_file(path,"xb")
            try:
                async with handle:
                    async for chunk in stream:
                        size += len(chunk)
                        if size > limit:
                            raise HTTPException(413,"File too large")
                        sha.update(chunk)
                        await handle.write(chunk)
                    await handle.flush()
                    await asyncio.to_thread(os.fsync, handle.fileno())
                record = dict(file_id=ident,name=filename,size=size,sha256=sha.hexdigest())
                row = files.register(name,scope,key,parent,source,record,notify)
                keep = row["file_id"]==ident
            finally:
                if not keep:
                    path.unlink(missing_ok=True)
        if keep and row["notice"]:
            event = news.pop(name,None)
            if event:
                event.set()
        return dict(**metadata(name,scope,row),**scope.model_dump(),notified=bool(row["notice"]),duplicate=not keep)

    app.state.publish_bot_file = publish

    @app.put("/api/relay/bot-files")
    async def upload(request: Request, target: str, caller: str, chat_id: str, in_reply_to: str,
                     name: str, notify: bool=True):
        require_auth(request)
        if request.scope.get("tmuxweb.share") or request.headers.get("sec-fetch-site")=="cross-site":
            raise HTTPException(403,"Host credential required")
        return await publish(target,caller,chat_id,in_reply_to,name,request.stream(),notify)

    def locate(bot, scope, ident):
        rows = files.lookup(bot,binding(bot["name"],scope),ident)
        if not rows:
            raise HTTPException(404,"File unavailable")
        row = rows[0]
        path = files.root / row["file_id"]
        if (not re.fullmatch(FID, row["file_id"]) or files.root.is_symlink() or path.is_symlink()
                or not path.is_file() or path.stat().st_size != row["size"]):
            raise HTTPException(404,"File unavailable")
        return row,path

    @app.get("/bot/{name}/api/files/{file_id}")
    async def download(request: Request, name: str, file_id: str, request_id: str, chat_id: str):
        bot = caller(request,name)
        try:
            scope = Scope(chat_id=chat_id,request_id=request_id)
        except ValidationError:
            raise HTTPException(422,"Invalid task scope") from None
        if not re.fullmatch(FID,file_id) or any(len(request.query_params.getlist(k))!=1 for k in ("request_id","chat_id")):
            raise HTTPException(422,"Invalid file scope")
        row,path = await asyncio.to_thread(locate,bot,scope,file_id)
        if len(request.headers.getlist("range")) > 1 or "," in request.headers.get("range",""):
            raise HTTPException(416,"One byte range per request")
        return FileResponse(path,filename=row["name"],media_type="application/octet-stream",
            headers={"Cache-Control":"private, no-store","X-Content-Type-Options":"nosniff",
                     "ETag":'"'+row["sha256"]+'"',"X-Content-SHA256":row["sha256"]})

    def read(bot, args, job=None):
        if not args.file_id:
            if args.offset is not None:
                raise HTTPException(422,"Supply file_id with offset")
            rows = files.lookup(bot, binding(bot["name"], args, job))
            return {"files":[metadata(bot["name"],args,r) for r in rows]}
        row,path = locate(bot,args,args.file_id)
        result = metadata(bot["name"],args,row)
        if args.offset is not None:
            if args.offset>row["size"]:
                raise HTTPException(416,"Invalid offset")
            with path.open("rb") as fh:
                fh.seek(args.offset)
                data = fh.read(CHUNK)
            end = args.offset+len(data)
            result.update(offset=args.offset,content=base64.b64encode(data).decode(),
                          next_offset=end if end<row["size"] else None)
        return result
    return read
