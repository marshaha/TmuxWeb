import asyncio
import base64
from collections import OrderedDict
from contextlib import AsyncExitStack, asynccontextmanager, suppress
import json
from pathlib import Path
import re
import shlex
import sys
import time
from urllib.parse import quote, urlencode, urlsplit
from uuid import uuid4

from fastapi import HTTPException, Request
from fastapi.responses import JSONResponse, RedirectResponse, StreamingResponse
from pydantic import BaseModel, Field, UUID4

from plugins.dsh.uploads import Uploads
from plugin_api import Plugin
from plugins.dsh.bridge import LIMIT, MAX_MESSAGES, SID, TITLE_MAX, WORKSPACE, private_text


class Prompt(BaseModel):
    id: UUID4
    text: str = Field(max_length=16000)
    receipts: list[UUID4] = Field(default_factory=list, max_length=32)


class NewWorkspace(BaseModel):
    path: str = Field(min_length=2, max_length=1024)
    create: bool = True


class ModelChoice(BaseModel):
    provider: str = Field(min_length=1, max_length=60)
    model: str = Field(min_length=1, max_length=80)


class NewTitle(BaseModel):
    title: str = Field(min_length=1, max_length=TITLE_MAX)


REFUSED = {
    "unknown_workspace": (404, "dsh 工作区不存在"),
    "unknown_model": (422, "dsh 现在不提供这个模型"),
    "invalid_path": (422, "文件夹路径无效，或无法在 dsh 所在服务器上创建"),
    "name_conflict": (409, "已有同名的工作区"),
    # 423: the sidebar offers to stop the running work and archive anyway.
    "session_active": (423, "这个对话还在运行"),
    "session_conflict": (409, "dsh 无法在这个工作区新建对话"),
    "unmanaged": (409, "这个版本的 dsh 不支持在这里管理工作区"),
}


def command(directory):
    file = Path.home() / ".config/tmuxweb/dsh.json"
    if not file.exists():
        return [sys.executable, "-I", "-u", str(directory / "bridge.py")]
    cfg = json.loads(private_text(file))
    host, root = cfg["ssh"], cfg["root"]
    if not re.fullmatch(r"[\w.]+@[\w.-]+", host) or not Path(root).is_absolute():
        raise ValueError("invalid dsh location")
    remote = shlex.join([str(Path(root) / ".venv/bin/python"), "-I", "-u", str(Path(root) / "plugins/dsh/bridge.py")])
    return ["ssh", "-T", "-o", "BatchMode=yes", "-o", "StrictHostKeyChecking=yes", "-o", "ConnectTimeout=6",
            "-o", "ServerAliveInterval=15", "-o", "ServerAliveCountMax=2", "--", host, remote]


@asynccontextmanager
async def worker(directory, data, file=None):
    proc = await asyncio.create_subprocess_exec(*command(directory), stdin=asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL, limit=LIMIT * 2)
    try:
        proc.stdin.write(json.dumps(data, ensure_ascii=False).encode() + b"\n")
        await proc.stdin.drain()
        if file is not None:
            while block := await asyncio.to_thread(file.read, 256 * 1024):
                proc.stdin.write(block)
                await proc.stdin.drain()
        proc.stdin.close()
        yield proc.stdout
    finally:
        if proc.returncode is None:
            with suppress(ProcessLookupError):
                proc.terminate()
        try:
            await asyncio.wait_for(proc.wait(), 2)
        except asyncio.TimeoutError:
            with suppress(ProcessLookupError):
                proc.kill()
            await proc.wait()


async def receive(reader, timeout):
    line = await asyncio.wait_for(reader.readline(), timeout)
    if not line:
        raise ValueError("disconnected")
    frame = json.loads(line)
    if frame.get("error") == "unknown_session":
        raise HTTPException(404, "dsh 会话不存在")
    if frame.get("error") == "unknown_file":
        raise HTTPException(404, "这条交付记录没有该文件")
    if frame.get("error") == "expired_receipt":
        raise HTTPException(409, "文件引用已失效")
    if frame.get("error") == "attachment_rejected":
        raise HTTPException(422, "dsh 拒绝了此附件，请检查文件和会话限制")
    if frame.get("error") in REFUSED:
        status, text = REFUSED[frame["error"]]
        raise HTTPException(status, text)
    if "error" in frame:
        raise ValueError("gateway unavailable")
    return frame


class Feed:
    """Fan out one native follow. A lagging reader resumes from the bounded snapshot."""
    def __init__(self):
        self.rows = OrderedDict()
        self.ready = False
        self.state = None
        self.listeners = set()

    def snapshot(self):
        return dict(type="snapshot", messages=list(self.rows.values()))

    def publish(self, update):
        if update["type"] == "snapshot":
            self.rows = OrderedDict((m["seq"], m) for m in update["messages"][-MAX_MESSAGES:])
            self.ready = True
        elif update["type"] == "state":
            self.state = update
        elif update["type"] == "message":
            msg = update["message"]
            self.rows[msg["seq"]] = msg
            if len(self.rows) > MAX_MESSAGES:
                self.rows.popitem(last=False)
        for queue in self.listeners:
            if queue.full():
                while not queue.empty():
                    queue.get_nowait()
                queue.put_nowait(update if update["type"] == "offline" else self.snapshot())
                if self.state and update["type"] != "offline":
                    queue.put_nowait(self.state)
            else:
                queue.put_nowait(update)


class FileDownload(StreamingResponse):
    def __init__(self, chunks, headers, lifetime):
        super().__init__(chunks, media_type="application/octet-stream", headers=headers)
        self.lifetime = lifetime

    async def __call__(self, scope, receive, send):
        async with self.lifetime:
            await super().__call__(scope, receive, send)


class Courier:
    """What the relay needs from a pane, for a chat that has no terminal: deliver one message."""

    def __init__(self, plugin):
        self.plugin = plugin

    def send(self, sid, text, submit=True, pane=None, source="web", client_id=None):
        if not submit:
            raise ValueError("dsh 对话没有输入框草稿，只能直接发送")
        try:
            self.plugin.from_worker(self.plugin.call(dict(op="prompt", session=sid, id=str(uuid4()), text=text)), 60)
        except HTTPException as exc:
            raise RuntimeError(str(exc.detail)) from exc
        return True


class Dsh(Plugin):
    def setup(self, ctx):
        self.loop = None
        self.spawn = ctx.spawn
        self.numbers = ctx.services.home_store.ensure_numbers
        self.courier = Courier(self)
        self.host_label = ""
        self.list_task = None
        self.retry_after = 0
        self.enabled = lambda: ctx.manager.is_enabled(ctx.name)
        def owner(request):
            ctx.require_auth(request)
            if not self.enabled():
                raise HTTPException(404, "插件已关闭")

        self.directory = ctx.directory
        self.slots = asyncio.Semaphore(4)
        self.uploads = Uploads()
        self.lock = asyncio.Lock()
        self.items = []
        self.workspaces = None
        self.expires = 0
        self.active = {}

        @ctx.app.get("/dsh")
        async def page(request: Request):
            owner(request)
            sid = request.query_params.get("session", "")
            target = "/?" + urlencode({"pane": "dsh:" + sid, "mode": "chat"}) if SID.fullmatch(sid) else "/"
            return RedirectResponse(target, status_code=307, headers={"Cache-Control": "no-store"})

        @ctx.app.get("/api/dsh/sessions")
        async def sessions(request: Request):
            owner(request)
            return {"items": await self.catalog()}

        def chat_write(request):
            owner(request)
            origin = request.headers.get("origin")
            if (request.headers.get("sec-fetch-site") == "cross-site" or
                    (origin and urlsplit(origin).netloc != request.headers.get("host")) or
                    request.headers.get("x-tmuxweb-dsh") != "chat"):
                raise HTTPException(403, "请从当前 Chat 提交")

        @ctx.app.put("/api/dsh/sessions/{sid}/uploads/{token}")
        async def upload(request: Request, sid: str, token: UUID4, name: str, total: int, offset: int):
            chat_write(request)
            if not SID.fullmatch(sid):
                raise HTTPException(422, "无效的会话")
            async def finish(file):
                if self.slots.locked():
                    raise HTTPException(503, "dsh 正忙，请稍后重试")
                args = dict(op="upload", session=sid, name=name, size=total)
                try:
                    async with self.slots, asyncio.timeout(180), worker(self.directory, args, file) as reader:
                        frame = await receive(reader, 65)
                        return {"receipt":str(UUID4(frame["receipt"]))}
                except (OSError, KeyError, ValueError, asyncio.TimeoutError) as exc:
                    raise HTTPException(502, "附件传输未确认，请重试") from exc
            return await self.uploads.chunk((sid, token), name, total, offset, request, finish)

        @ctx.app.post("/api/dsh/sessions/{sid}/messages")
        async def send(request: Request, sid: str, prompt: Prompt):
            chat_write(request)
            if not SID.fullmatch(sid) or not (prompt.text.strip() or prompt.receipts):
                raise HTTPException(422, "无效的会话或消息")
            data = dict(op="prompt", session=sid, id=str(prompt.id), text=prompt.text)
            if prompt.receipts:
                data["receipts"] = list(dict.fromkeys(map(str, prompt.receipts)))
            return await self.call(data)

        async def change(data):
            """One registry change, then a fresh directory for whoever asks next."""
            try:
                return await self.call(data)
            finally:
                # Read the list again before answering, so the sidebar's next read shows the change.
                self.expires = 0
                with suppress(HTTPException):
                    await self.catalog()

        @ctx.app.post("/api/dsh/workspaces", status_code=201)
        async def add_workspace(request: Request, body: NewWorkspace):
            chat_write(request)
            return await change(dict(op="workspace_create", path=body.path.strip(), create=body.create))

        @ctx.app.patch("/api/dsh/workspaces/{wid}")
        async def rename_workspace(request: Request, wid: str, body: NewTitle):
            chat_write(request)
            if not WORKSPACE.fullmatch(wid) or not body.title.strip():
                raise HTTPException(422, "无效的工作区或名称")
            return await change(dict(op="workspace_rename", workspace=wid, title=body.title))

        @ctx.app.delete("/api/dsh/workspaces/{wid}")
        async def remove_workspace(request: Request, wid: str):
            chat_write(request)
            if not WORKSPACE.fullmatch(wid):
                raise HTTPException(422, "无效的工作区")
            return await change(dict(op="workspace_delete", workspace=wid))

        @ctx.app.post("/api/dsh/workspaces/{wid}/sessions", status_code=201)
        async def add_session(request: Request, wid: str):
            chat_write(request)
            if not WORKSPACE.fullmatch(wid):
                raise HTTPException(422, "无效的工作区")
            made = await change(dict(op="session_create", workspace=wid))
            return {"session": made["session"], "pane": "dsh:" + made["session"]}

        @ctx.app.patch("/api/dsh/sessions/{sid}")
        async def rename_session(request: Request, sid: str, body: NewTitle):
            chat_write(request)
            if not SID.fullmatch(sid) or not body.title.strip():
                raise HTTPException(422, "无效的会话或名称")
            return await change(dict(op="session_rename", session=sid, title=body.title))

        @ctx.app.delete("/api/dsh/sessions/{sid}")
        async def archive_session(request: Request, sid: str, stop: bool = False):
            chat_write(request)
            if not SID.fullmatch(sid):
                raise HTTPException(422, "无效的会话")
            return await change(dict(op="session_archive", session=sid, stop=stop))

        @ctx.app.get("/api/dsh/sessions/{sid}/models")
        async def models(request: Request, sid: str):
            owner(request)
            if not SID.fullmatch(sid):
                raise HTTPException(404, "dsh 会话不存在")
            found = await self.call(dict(op="models", session=sid))
            return dict(found, provider="dsh", catalog_source="provider", presets=[])

        @ctx.app.get("/api/dsh/sessions/{sid}/commands")
        async def commands(request: Request, sid: str):
            owner(request)
            if not SID.fullmatch(sid):
                raise HTTPException(404, "dsh 会话不存在")
            found = await self.call(dict(op="commands", session=sid))
            return dict(provider="dsh", commands=found["commands"], skills=found["skills"])

        @ctx.app.post("/api/dsh/sessions/{sid}/model")
        async def choose_model(request: Request, sid: str, body: ModelChoice):
            chat_write(request)
            if not SID.fullmatch(sid):
                raise HTTPException(422, "无效的会话")
            try:
                return await self.call(dict(op="model", session=sid, provider=body.provider, model=body.model))
            finally:
                self.expires = 0

        @ctx.app.get("/api/dsh/sessions/{sid}/deliveries/{seq}/{index}")
        async def delivery(request: Request, sid: str, seq: int, index: int, download: bool = False):
            owner(request)
            if not SID.fullmatch(sid) or not 0 <= seq < 2**53 or not 0 <= index < 2**31:
                raise HTTPException(404, "无效的文件编号")
            args = dict(session=sid, seq=seq, index=index)
            headers = {"Cache-Control": "private, no-store", "X-Content-Type-Options": "nosniff"}
            if not download:
                return JSONResponse(await self.call(dict(op="preview", **args)), headers=headers)
            if self.slots.locked():
                raise HTTPException(503, "dsh 正忙，请稍后重试")
            async with AsyncExitStack() as stack:
                await stack.enter_async_context(self.slots)
                try:
                    reader = await stack.enter_async_context(worker(self.directory, dict(op="download", **args)))
                    info = await receive(reader, 25)
                except (OSError, ValueError, asyncio.TimeoutError) as exc:
                    raise HTTPException(502, "文件读取失败，请检查源文件是否仍存在") from exc
                headers.update({"Content-Length": str(info["size"]), "Content-Disposition":
                                "attachment; filename*=UTF-8''" + quote(info["name"], safe="")})
                lifetime = stack.pop_all()

            async def chunks():
                remaining = info["size"]
                while remaining:
                    data = base64.b64decode((await receive(reader, 25))["chunk"], validate=True)
                    if not 0 < len(data) <= remaining:
                        raise ValueError("invalid file chunk")
                    remaining -= len(data)
                    yield data
            return FileDownload(chunks(), headers, lifetime)

        @ctx.app.get("/api/dsh/sessions/{sid}/events")
        async def events(request: Request, sid: str):
            owner(request)
            if not SID.fullmatch(sid) or sid not in {r["id"] for r in await self.catalog()}:
                raise HTTPException(404, "dsh 会话不存在")
            if sid not in self.active and len(self.active) >= 8:
                raise HTTPException(503, "实时连接已满")
            return StreamingResponse(self.stream(sid), media_type="text/event-stream",
                                     headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"})

    async def call(self, data):
        if self.slots.locked():
            raise HTTPException(503, "dsh 正忙，请稍后重试")
        try:
            async with self.slots, worker(self.directory, data) as reader:
                return await receive(reader, 25)
        except HTTPException:
            raise
        except (OSError, ValueError, KeyError, asyncio.TimeoutError) as exc:
            raise HTTPException(502, "dsh 未确认响应，请检查连接和对话记录") from exc

    def from_worker(self, coroutine, timeout):
        """Run one of this plugin's coroutines from a worker thread and wait for it."""
        try:
            asyncio.get_running_loop()
        except RuntimeError:
            if self.loop is not None:
                return asyncio.run_coroutine_threadsafe(coroutine, self.loop).result(timeout)
        coroutine.close()
        raise HTTPException(503, "dsh 还没有就绪，请稍后重试")

    def relay_target(self, ref):
        """(transport, session, pane, host) for a relay addressed to ``dsh:<session>``. Runs on a worker."""
        sid = ref[4:]
        if not self.enabled() or not SID.fullmatch(sid):
            raise HTTPException(404, "没有这个 dsh 对话")
        row = next((r for r in self.items if r["id"] == sid), None)
        if row is None or self.expires <= time.monotonic():
            items = self.from_worker(self.catalog(), 30)
            row = next((r for r in items if r["id"] == sid), None)
        if row is None:
            raise HTTPException(404, "没有这个 dsh 对话（可能已归档）")
        pane = dict(id=ref, provider="dsh", command="dsh", title=row["title"], active=row["running"])
        return self.courier, sid, pane, self.host_label or "dsh"

    async def peers(self):
        """The chats as relay peers, from the directory already in memory."""
        with suppress(HTTPException):
            await self.catalog()
        rows = [r for r in self.items if not r.get("blank")]
        numbers = await asyncio.to_thread(self.numbers, ["dsh:" + r["id"] for r in rows])
        return [dict(id="dsh:" + r["id"], number=numbers.get("dsh:" + r["id"]), handle="#%s" % numbers["dsh:" + r["id"]],
                     host_name=self.host_label or "dsh", target="dsh", provider="dsh",
                     status="working" if r["running"] else "idle", path="", title=r["title"])
                for r in rows if numbers.get("dsh:" + r["id"])]

    async def ask(self, sid, text, timeout):
        """Send one message and return the chat's reply once its turn ends."""
        row = next((r for r in await self.catalog() if r["id"] == sid), None)
        if row is None:
            raise HTTPException(404, "没有这个 dsh 对话（可能已归档）")
        if row["running"]:
            raise HTTPException(409, "这个 dsh 对话正在运行，稍后再问")
        deadline = time.monotonic() + timeout

        async def frame(reader):
            return await receive(reader, max(0.1, min(40, deadline - time.monotonic())))
        try:
            async with worker(self.directory, dict(op="follow", session=sid)) as reader:
                first = await frame(reader)
                while first["type"] != "snapshot":
                    first = await frame(reader)
                last = max((m["seq"] for m in first["messages"]), default=0)
                await self.call(dict(op="prompt", session=sid, id=str(uuid4()), text=text))
                started, reply = False, None
                while True:
                    update = await frame(reader)
                    rows = update["messages"] if update["type"] == "snapshot" else (
                        [update["message"]] if update["type"] == "message" else [])
                    for message in rows:
                        if message["seq"] > last:
                            started = started or message["role"] == "user"
                            if message["role"] == "assistant":
                                reply = message["text"]
                    if update["type"] == "offline":
                        raise HTTPException(502, "dsh 连接中断，没有等到回复")
                    if update["type"] == "state":
                        started = started or update["running"]
                        if started and not update["running"]:
                            return reply or ""
        except asyncio.TimeoutError as exc:
            raise TimeoutError("dsh 对话没有在限定时间内答完") from exc
        except (OSError, ValueError, KeyError) as exc:
            raise HTTPException(502, "dsh 未确认响应，请检查连接和对话记录") from exc

    async def catalog(self):
        self.loop = asyncio.get_running_loop()
        async with self.lock:
            if self.expires <= time.monotonic():
                result = await self.call({"op": "list"})
                self.host_label = result.get("host", "")
                self.items = result["items"]
                rows = result.get("workspaces")
                self.workspaces = None if rows is None else [
                    dict(id=row["id"], title=str(row["title"])[:TITLE_MAX], path=str(row["path"]))
                    for row in rows if WORKSPACE.fullmatch(str(row.get("id") or ""))]
                self.expires = time.monotonic() + 8
            return self.items

    async def with_chat_sessions(self, snapshot):
        """Decorate the owner-facing directory only. Native sessions never enter a tmux probe."""
        config = Path.home() / ".config/tmuxweb/dsh.json"
        try:
            route = json.loads(private_text(config)) if config.exists() else None
            if route is None and not (Path.home() / ".config/dsh-auth.env").is_file():
                return snapshot
            if route is not None and (not isinstance(route, dict) or
                                      not isinstance(route.get("ssh"), str)):
                return snapshot
            address = route["ssh"].split("@", 1)[1] if route is not None else ""
        except (OSError, ValueError, IndexError, KeyError, TypeError):
            return snapshot
        now = time.monotonic()
        if self.expires <= now and self.retry_after <= now:
            if self.list_task is None or self.list_task.done():
                async def refresh():
                    try:
                        await self.catalog()
                    except HTTPException:
                        self.retry_after = time.monotonic() + 30
                self.list_task = self.spawn(refresh())
            # Slow or unreachable gateways must not stall ordinary pane navigation.
            await asyncio.wait({self.list_task}, timeout=0.15)
        pending = self.list_task is not None and not self.list_task.done()
        if not (self.items or self.workspaces) or now - self.expires > 300:
            return dict(snapshot, dsh_pending=True) if pending else snapshot
        hosts = list(snapshot["hosts"])
        owner = next((h for h in hosts if (h["id"] == "localhost" if not route else
                     h.get("kind") == "ssh" and h.get("hostname") == address
                     and h.get("username") == route["ssh"].split("@", 1)[0])), None)
        if owner is None:
            owner = dict(id="dsh-gateway", name=self.host_label or address, kind="chat",
                         status="online", panes=[])
        # The same short numbers panes have, so a chat can be found, named and addressed as #N.
        numbers = await asyncio.to_thread(self.numbers, ["dsh:" + r["id"] for r in self.items if not r.get("blank")])
        sessions = [dict(id="dsh:" + r["id"], session="dsh", title=r["title"], command="dsh",
                         **({"number": numbers["dsh:" + r["id"]]} if numbers.get("dsh:" + r["id"]) else {}),
                         provider="dsh", target=self.host_label or owner["name"], path="",
                         workspace=r.get("workspace") or "未指定工作区", workspace_id=r.get("workspace_id") or "",
                         active=r["running"], managed=bool(r.get("managed")),
                         # Unified Chat capabilities (0.130.0), same
                         # fields as pane/muse rows: dsh carries
                         # attachments/model switching, no files endpoint, no
                         # terminal, no share/handoff adaptation yet.
                         capabilities={"terminal": False, "transcript": True,
                                       "translate": True, "share": False,
                                       "handoff_source": False,
                                       "handoff_target": False,
                                       "model_label": True,
                                       "model_switch": True,
                                       "attachments": True, "files": False,
                                       "queue": False, "interrupt": False,
                                       "prompt_card": False,
                                       "rename": True, "archive": True})
                    for r in self.items if not r.get("blank")]
        # Keep previously saved direct links usable, including a blank chat's first send.
        drafts = ["dsh:" + r["id"] for r in self.items if r.get("blank")]
        row = dict(owner, chat_sessions=sessions, dsh_drafts=drafts)
        if self.workspaces is not None:
            # The harness's own project list, empty workspaces included, so the sidebar can add to and
            # remove from it. A new chat has no message yet; it is listed apart with the workspace it joined.
            row["dsh_workspaces"] = self.workspaces
            row["dsh_new"] = [dict(id="dsh:" + r["id"], workspace_id=r.get("workspace_id") or "")
                              for r in self.items if r.get("blank") and r.get("managed")]
        if owner not in hosts:
            return dict(snapshot, chat_hosts=[row])
        hosts[hosts.index(owner)] = row
        return dict(snapshot, hosts=hosts)

    async def pump(self, sid, feed):
        try:
            async with worker(self.directory, dict(op="follow", session=sid)) as reader:
                while True:
                    frame = await receive(reader, 30)
                    if frame["type"] != "ping":
                        feed.publish(frame)
        except (HTTPException, OSError, ValueError, KeyError, asyncio.TimeoutError):
            feed.publish({"type": "offline"})

    async def stream(self, sid):
        if sid not in self.active:
            if len(self.active) >= 8:
                yield 'data: {"type":"offline"}\n\n'
                return
            feed = Feed()
            self.active[sid] = feed, asyncio.create_task(self.pump(sid, feed))
        feed, task = self.active[sid]
        queue = asyncio.Queue(maxsize=12)
        feed.listeners.add(queue)
        if task.done():
            queue.put_nowait({"type": "offline"})
        elif feed.ready:
            queue.put_nowait(feed.snapshot())
            if feed.state:
                queue.put_nowait(feed.state)
        try:
            yield "retry: 5000\n\n"
            while True:
                try:
                    item = await asyncio.wait_for(queue.get(), 15)
                except asyncio.TimeoutError:
                    if not self.enabled():
                        break
                    yield ": keepalive\n\n"
                    continue
                if not self.enabled():
                    break
                yield "data: " + json.dumps(item, ensure_ascii=False, separators=(",", ":")) + "\n\n"
                if item["type"] == "offline":
                    break
        finally:
            feed.listeners.discard(queue)
            if not feed.listeners:
                self.active.pop(sid, None)
                task.cancel()
                with suppress(asyncio.CancelledError):
                    await task
