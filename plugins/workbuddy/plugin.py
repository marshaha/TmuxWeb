"""WorkBuddy（在线版 workbuddy.ai）插件。

服务器上跑一个持久登录的浏览器（worker.py 子进程 + Playwright），TmuxWeb 这边
提供任务列表 / 对话 / 上传文件的页面与 API。登录态只存在插件数据目录的浏览器
profile 里（0700），不经过 TmuxWeb 的数据库；首次登录和登录过期时，在插件页面
里用截图 + 点击/输入转发完成（扫码或验证码都走这条路）。

为什么是子进程而不是进程内：浏览器会崩、会卡、要重启，隔离在 worker 里，
插件只通过 stdin/stdout 的 JSON 行协议跟它说话（和 dsh 插件的 bridge 同一思路，
只是这个 worker 是常驻的，因为浏览器和登录态要活着）。
"""
import asyncio
import base64
import mimetypes
import json
import os
import re
import shutil
import sys
import time
from contextlib import suppress
from pathlib import Path
from urllib.parse import urlsplit
from uuid import uuid4

from fastapi import HTTPException, Request
from fastapi.responses import JSONResponse, Response, StreamingResponse

from plugin_api import Plugin

_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))
import wb_http  # noqa: E402  同目录的 headless HTTP 客户端（上传附件到 WorkBuddy COS 用）

DEFAULT_BASE_URL = "https://www.workbuddy.ai/app?locale=zh-CN"
# 只允许把浏览器指向 WorkBuddy 自己的域名，避免配置被改成任意站点后
# 截图/输入转发变成一个通用远程浏览器。
ALLOWED_HOSTS = {"www.workbuddy.ai", "workbuddy.ai", "www.workbuddy.cn", "workbuddy.cn"}
TASK_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,127}")
SAFE_NAME = re.compile(r"[^\w.\- ]+", re.UNICODE)


class WorkerError(RuntimeError):
    def __init__(self, code, message):
        super().__init__(message)
        self.code = code
        self.message = message


class Worker:
    """常驻 worker 子进程的 JSON 行协议客户端。命令串行执行（一个浏览器）。"""

    def __init__(self, ctx):
        self.ctx = ctx
        self.proc = None
        self.reader = None
        self.lock = asyncio.Lock()
        self.seq = 0
        self.pending = {}
        self.started_at = 0.0

    def _command(self):
        cfg = self.ctx.config
        python = cfg.get("python") or sys.executable
        return [python, str(self.ctx.directory / "worker.py")]

    def _env(self):
        cfg = self.ctx.config
        data = self.ctx.data_dir
        profile = data / "profile"
        profile.mkdir(parents=True, exist_ok=True)
        try:
            os.chmod(profile, 0o700)
            os.chmod(data, 0o700)
        except OSError:
            pass
        env = dict(os.environ)
        env.update({
            "WB_PROFILE_DIR": str(profile),
            "WB_DATA_DIR": str(data),
            "WB_BASE_URL": cfg.get("base_url") or DEFAULT_BASE_URL,
            "WB_HEADLESS": "0" if cfg.get("headed") else "1",
            "WB_CHROMIUM_PATH": cfg.get("chromium_path") or "",
            "WB_MODEL": cfg.get("model") or "",
            "WB_CDP_URL": cfg.get("cdp_url") or "",
            "WB_PROXY": cfg.get("proxy") or "",
            "WB_IGNORE_HTTPS_ERRORS": "1" if cfg.get("ignore_https_errors") else "",
            "WB_VIEWPORT": cfg.get("viewport") or "1280x800",
            "PYTHONUNBUFFERED": "1",
        })
        return env

    async def _start(self):
        if self.proc is not None and self.proc.returncode is None:
            return
        log_path = self.ctx.data_dir / "worker.log"
        log = open(log_path, "ab", buffering=0)
        try:
            self.proc = await asyncio.create_subprocess_exec(
                *self._command(),
                stdin=asyncio.subprocess.PIPE,
                stdout=asyncio.subprocess.PIPE,
                stderr=log,
                env=self._env(),
            )
        finally:
            log.close()
        self.started_at = time.time()
        self.reader = asyncio.create_task(self._read_loop(self.proc))

    async def _read_loop(self, proc):
        try:
            while True:
                line = await proc.stdout.readline()
                if not line:
                    break
                try:
                    frame = json.loads(line)
                except ValueError:
                    continue
                fut = self.pending.pop(frame.get("id"), None)
                if fut is not None and not fut.done():
                    fut.set_result(frame)
        except (asyncio.CancelledError, ConnectionResetError):
            pass
        finally:
            for fut in self.pending.values():
                if not fut.done():
                    fut.set_exception(WorkerError("worker_died", "WorkBuddy worker 已退出，请重试"))
            self.pending.clear()
            if self.proc is proc:
                self.proc = None

    async def call(self, cmd, args=None, timeout=120):
        async with self.lock:
            await self._start()
            self.seq += 1
            rid = self.seq
            fut = asyncio.get_running_loop().create_future()
            self.pending[rid] = fut
            payload = json.dumps({"id": rid, "cmd": cmd, "args": args or {}},
                                 ensure_ascii=False).encode() + b"\n"
            try:
                self.proc.stdin.write(payload)
                await self.proc.stdin.drain()
            except (BrokenPipeError, ConnectionResetError) as exc:
                self.pending.pop(rid, None)
                raise WorkerError("worker_died", "WorkBuddy worker 已退出，请重试") from exc
            try:
                frame = await asyncio.wait_for(fut, timeout)
            except asyncio.TimeoutError as exc:
                self.pending.pop(rid, None)
                # 超时后 worker 状态未知（可能还在点页面），重启它而不是让后续命令排队等一个僵尸。
                await self.stop()
                raise WorkerError("timeout", f"WorkBuddy 操作超时（{timeout}s），worker 已重启") from exc
            if not frame.get("ok"):
                err = frame.get("error") or {}
                raise WorkerError(err.get("code", "worker_error"),
                                  err.get("message", "WorkBuddy worker 出错"))
            return frame.get("result") or {}

    async def stop(self):
        proc, self.proc = self.proc, None
        if self.reader is not None:
            self.reader.cancel()
            self.reader = None
        if proc is not None and proc.returncode is None:
            try:
                proc.stdin.close()
            except (BrokenPipeError, ConnectionResetError):
                pass
            try:
                await asyncio.wait_for(proc.wait(), 5)
            except asyncio.TimeoutError:
                proc.kill()
                await proc.wait()

    @property
    def running(self):
        return self.proc is not None and self.proc.returncode is None


class Courier:
    """What the relay needs from a pane, for a chat that has no terminal: deliver one message."""

    def __init__(self, plugin):
        self.plugin = plugin

    def send(self, task_id, text, submit=True, pane=None):
        if not submit:
            raise ValueError("WorkBuddy 对话没有输入框草稿，只能直接发送")
        try:
            self.plugin.from_worker(self.plugin.wb_call("send", {"task_id": task_id, "prompt": text, "files": []},
                                                        timeout=300), 320)
        except HTTPException as exc:
            raise RuntimeError(str(exc.detail)) from exc
        return True


def _check_base_url(ctx):
    url = ctx.config.get("base_url") or DEFAULT_BASE_URL
    parts = urlsplit(url)
    if parts.scheme != "https" or parts.hostname not in ALLOWED_HOSTS:
        raise WorkerError("bad_config",
                          f"base_url 只允许 WorkBuddy 域名（{sorted(ALLOWED_HOSTS)}），当前是 {url!r}")
    return url


class WorkBuddy(Plugin):
    def setup(self, ctx):
        self.ctx = ctx
        self.worker = Worker(ctx)
        self.loop = None
        self.courier = Courier(self)
        self.enabled = lambda: ctx.manager.is_enabled(ctx.name)
        ctx.on_shutdown(lambda: asyncio.ensure_future(self.worker.stop()))

        def owner(request):
            ctx.require_auth(request)
            if not self.enabled():
                raise HTTPException(404, "插件已关闭")

        def write_guard(request):
            owner(request)
            origin = request.headers.get("origin")
            from_console = request.headers.get("x-tmuxweb-dsh") == "chat"   # 控制台 Chat 视图发的写请求
            if (request.headers.get("sec-fetch-site") == "cross-site"
                    or (origin and urlsplit(origin).netloc != request.headers.get("host"))
                    or (request.headers.get("x-tmuxweb-workbuddy") != "page" and not from_console)):
                raise HTTPException(403, "请从 WorkBuddy 插件页面提交")

        async def run(cmd, args=None, timeout=120):
            try:
                _check_base_url(ctx)
                return await self.worker.call(cmd, args, timeout=timeout)
            except WorkerError as exc:
                status = {"not_logged_in": 409, "bad_config": 500,
                          "playwright_missing": 503, "timeout": 504}.get(exc.code, 502)
                raise HTTPException(status, exc.message) from exc

        async def preupload(entry):
            """收件即上传：把刚落到本地的附件在后台传到 WorkBuddy 的 COS，存成 resource_link 块。

            用户还在打字时上传就已经在跑，点发送只等 ACP 那一次 prompt RPC。
            """
            try:
                cookie = (await run("cookie", timeout=90)).get("cookie") or ""
                if not cookie:
                    raise RuntimeError("没有可用的 cookie")
                data = await asyncio.to_thread(entry["path"].read_bytes)
                mime = mimetypes.guess_type(entry["name"])[0] or "application/octet-stream"
                entry["block"] = await asyncio.to_thread(
                    wb_http.upload_file, cookie, entry["name"], data, mime)
            except Exception as exc:       # noqa: BLE001 —— 失败就留给 worker 同步重传
                entry["error"] = str(exc)[:200]

        @ctx.app.get("/api/workbuddy/status")
        async def status(request: Request):
            owner(request)
            result = await run("status", timeout=90)
            result["worker_running"] = self.worker.running
            return result

        @ctx.app.post("/api/workbuddy/worker/restart")
        async def restart(request: Request):
            write_guard(request)
            await self.worker.stop()
            return await run("status", timeout=90)

        @ctx.app.get("/api/workbuddy/screen")
        async def screen(request: Request):
            owner(request)
            result = await run("screen", timeout=60)
            return Response(base64.b64decode(result["image"]),
                            media_type=result.get("media_type", "image/jpeg"),
                            headers={"Cache-Control": "no-store",
                                     "X-WorkBuddy-Logged-In": "1" if result.get("logged_in") else "0",
                                     "X-WorkBuddy-Url": result.get("url", "")})

        @ctx.app.post("/api/workbuddy/input")
        async def relay_input(request: Request):
            write_guard(request)
            body = await request.json()
            kind = body.get("kind")
            if kind == "click":
                args = {"kind": kind, "x": float(body["x"]), "y": float(body["y"])}
            elif kind == "type":
                args = {"kind": kind, "text": str(body.get("text", ""))[:2000]}
            elif kind == "key":
                key = str(body.get("key", ""))
                if key not in {"Enter", "Tab", "Escape", "Backspace", "Delete",
                               "ArrowUp", "ArrowDown", "ArrowLeft", "ArrowRight"}:
                    raise HTTPException(422, "不支持的按键")
                args = {"kind": kind, "key": key}
            elif kind == "goto":
                args = {"kind": kind}
            else:
                raise HTTPException(422, "无效的输入类型")
            return await run("input", args, timeout=60)

        @ctx.app.post("/api/workbuddy/login/cookies")
        async def import_cookies(request: Request):
            write_guard(request)
            body = await request.json()
            cookies = body.get("cookies") if isinstance(body, dict) else body
            if not isinstance(cookies, list) or not cookies or len(cookies) > 200:
                raise HTTPException(422, "cookies 应为非空数组（Cookie-Editor 导出的 JSON）")
            return await run("import_cookies", {"cookies": cookies}, timeout=90)

        @ctx.app.get("/api/workbuddy/tasks")
        async def tasks(request: Request):
            owner(request)
            return await run("tasks", timeout=90)

        async def save_uploads(form):
            """把 multipart 文件暂存到插件数据目录，返回路径列表；调用方负责清理。"""
            files = [f for f in form.getlist("files") if getattr(f, "filename", "")]
            max_files = int(ctx.config.get("max_files") or 10)
            max_bytes = int(ctx.config.get("max_upload_mb") or 100) * 1024 * 1024
            if len(files) > max_files:
                raise HTTPException(422, f"一次最多 {max_files} 个文件")
            if not files:
                return [], None
            batch = ctx.data_dir / "uploads" / uuid4().hex
            batch.mkdir(parents=True, exist_ok=True)
            paths = []
            try:
                for upload in files:
                    name = SAFE_NAME.sub("_", Path(upload.filename).name).strip() or "file"
                    target = batch / name
                    size = 0
                    with open(target, "wb") as out:
                        while True:
                            chunk = await upload.read(1024 * 1024)
                            if not chunk:
                                break
                            size += len(chunk)
                            if size > max_bytes:
                                raise HTTPException(413, f"文件 {name} 超过上限")
                            out.write(chunk)
                    paths.append(str(target))
            except BaseException:
                shutil.rmtree(batch, ignore_errors=True)
                raise
            return paths, batch

        async def send_form(request, cmd, extra):
            write_guard(request)
            form = await request.form()
            prompt = str(form.get("prompt") or "").strip()
            paths, batch = await save_uploads(form)
            if not prompt and not paths:
                raise HTTPException(422, "消息和附件不能都为空")
            if cmd == "send" and extra.get("task_id"):
                # 控制台的插件页也走异步：立即确认，后台把上传+prompt 做完
                asyncio.create_task(deliver(extra["task_id"], prompt, [], paths, batch))
                return {"accepted": True, "id": extra["task_id"]}
            try:
                return await run(cmd, {**extra, "prompt": prompt, "files": paths}, timeout=300)
            finally:
                if batch is not None:
                    shutil.rmtree(batch, ignore_errors=True)

        @ctx.app.post("/api/workbuddy/tasks", status_code=201)
        async def create_task(request: Request):
            return await send_form(request, "create", {})

        @ctx.app.get("/api/workbuddy/tasks/{task_id}")
        async def task_detail(request: Request, task_id: str):
            owner(request)
            if not TASK_ID.fullmatch(task_id):
                raise HTTPException(422, "无效的任务 id")
            return await run("task", {"task_id": task_id}, timeout=90)

        @ctx.app.post("/api/workbuddy/tasks/{task_id}/messages")
        async def task_message(request: Request, task_id: str):
            if not TASK_ID.fullmatch(task_id):
                raise HTTPException(422, "无效的任务 id")
            ctype = (request.headers.get("content-type") or "").lower()
            if ctype.startswith("application/json"):
                write_guard(request)
                body = await request.json()
                text = str(body.get("text") or "").strip()
                entries = []
                for receipt in (body.get("receipts") or [])[:32]:
                    entry = receipts.pop((task_id, str(receipt)), None)
                    if entry is not None and entry["path"].is_file():
                        entries.append(entry)
                if not text and not entries:
                    raise HTTPException(422, "消息和附件不能都为空")
                asyncio.create_task(deliver(task_id, text, entries))
                return {"accepted": True, "id": body.get("id") or ""}
            return await send_form(request, "send", {"task_id": task_id})

        uploads = {}
        receipts = {}
        send_errors = {}
        wakers = {}

        def wake(task_id):
            for ev in list(wakers.get(task_id, ())):
                ev.set()

        async def deliver(task_id, text, entries, paths=None, batch=None):
            """点发送之后的全部重活：等预上传的块 → worker send。异步跑，不阻塞按钮。"""
            send_errors.pop(task_id, None)
            sending.add(task_id)
            wake(task_id)
            try:
                blocks, files = [], list(paths or [])
                for entry in entries or []:
                    future = entry.get("future")
                    if future is not None and not future.done():
                        with suppress(Exception):
                            await asyncio.wait_for(asyncio.shield(future), timeout=300)
                    block = entry.get("block")
                    if block:
                        blocks.append(block)
                    else:                    # 预上传失败：退回 worker 现传
                        files.append(str(entry["path"]))
                await run("send", {"task_id": task_id, "prompt": text,
                                   "files": files, "blocks": blocks}, timeout=600)
            except HTTPException as exc:
                send_errors[task_id] = str(exc.detail)
            except Exception as exc:         # noqa: BLE001
                send_errors[task_id] = f"{type(exc).__name__}: {exc}"[:200]
            finally:
                sending.discard(task_id)
                wake(task_id)
                if batch is not None:
                    shutil.rmtree(batch, ignore_errors=True)

        @ctx.app.put("/api/workbuddy/tasks/{task_id}/uploads/{token}")
        async def task_upload(request: Request, task_id: str, token: str, name: str, total: int, offset: int):
            """控制台 Chat 视图的分块附件上传（和 dsh 的 uploads 同样的 409/offset 语义）。"""
            write_guard(request)
            if not TASK_ID.fullmatch(task_id) or not re.fullmatch(r"[A-Za-z0-9_-]{8,64}", token):
                raise HTTPException(422, "无效的任务 id 或附件 token")
            if not (name and len(name.encode()) <= 255 and name not in (".", "..")
                    and all(c not in "/\\" and ord(c) >= 32 and ord(c) != 127 for c in name)):
                raise HTTPException(422, "无效的附件名")
            if not 0 <= offset <= total <= 256 * 1024 * 1024:
                raise HTTPException(413, "附件大小超出范围")
            key = (task_id, token)
            entry = uploads.get(key)
            if entry is None:
                if offset:
                    return JSONResponse({"offset": 0}, status_code=409, headers={"X-Upload-Offset": "0"})
                if len(uploads) >= 64:
                    raise HTTPException(429, "未完成的上传过多，请稍后重试")
                entry = uploads[key] = {"name": name, "total": total, "buf": bytearray()}
            if (entry["name"], entry["total"]) != (name, total):
                raise HTTPException(422, "附件信息不一致")
            if offset != len(entry["buf"]):
                return JSONResponse({"offset": len(entry["buf"])}, status_code=409,
                                    headers={"X-Upload-Offset": str(len(entry["buf"]))})
            data = bytearray()
            async for part in request.stream():
                data.extend(part)
            if len(entry["buf"]) + len(data) > total:
                raise HTTPException(413, "上传块过大")
            if not data and len(entry["buf"]) < total:
                raise HTTPException(422, "缺少文件数据")
            entry["buf"].extend(data)
            if len(entry["buf"]) < total:
                return {"offset": len(entry["buf"])}
            target = ctx.data_dir / "uploads" / uuid4().hex / entry["name"]
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(bytes(entry["buf"]))
            uploads.pop(key, None)
            item = {"path": target, "name": entry["name"], "block": None, "error": ""}
            item["future"] = asyncio.create_task(preupload(item))
            receipts[(task_id, token)] = item
            return {"receipt": token}

        @ctx.app.get("/api/workbuddy/tasks/{task_id}/events")
        async def task_events(request: Request, task_id: str):
            """SSE：和 dsh 的 /events 同构——snapshot{seq,role,time,text,files} + state{running,since,label}。"""
            owner(request)
            if not TASK_ID.fullmatch(task_id):
                raise HTTPException(404, "WorkBuddy 任务不存在")
            return StreamingResponse(stream_task(task_id), media_type="text/event-stream",
                                     headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"})

        sending = set()

        async def stream_task(task_id):
            yield "retry: 5000\n\n"
            last_sig = None
            tick = asyncio.Event()
            wakers.setdefault(task_id, set()).add(tick)
            try:
                while True:
                    if not self.enabled():
                        yield 'data: {"type":"offline"}\n\n'
                        return
                    try:
                        data = await run("task", {"task_id": task_id}, timeout=90)
                    except HTTPException:
                        yield 'data: {"type":"offline"}\n\n'
                        return
                    except asyncio.CancelledError:
                        raise
                    except Exception:
                        yield 'data: {"type":"offline"}\n\n'
                        return
                    msgs = []
                    for i, m in enumerate(data.get("messages") or []):
                        role = m.get("role") if m.get("role") in ("user", "assistant") else "assistant"
                        msgs.append({"seq": i + 1, "role": role, "time": None,
                                     "text": m.get("text") or "", "files": []})
                    error = send_errors.get(task_id) or (data.get("send_error") or "")
                    if error:
                        msgs.append({"seq": len(msgs) + 1, "role": "activity", "time": None,
                                     "text": f"发送失败：{error}", "files": [], "failed": True})
                    sig = json.dumps(msgs, ensure_ascii=False)
                    if sig != last_sig:
                        last_sig = sig
                        yield "data: " + json.dumps({"type": "snapshot", "messages": msgs}, ensure_ascii=False) + "\n\n"
                    pending = task_id in sending
                    running = bool(data.get("running")) or pending
                    label = "思考中" if data.get("running") else ("发送中…" if pending else "")
                    state = {"type": "state", "running": running, "since": None, "label": label}
                    yield "data: " + json.dumps(state, ensure_ascii=False) + "\n\n"
                    if running:
                        await asyncio.sleep(0.2)
                    else:
                        tick.clear()
                        try:
                            await asyncio.wait_for(tick.wait(), timeout=2.0)
                        except asyncio.TimeoutError:
                            pass
            finally:
                with suppress(Exception):
                    wakers.get(task_id, set()).discard(tick)

        def model_label(item):
            name = item.get("name") or ""
            credits = item.get("credits") or ""
            badge = item.get("badge") or ""
            suffix = " · ".join(x for x in (badge, credits) if x)
            return f"{name} · {suffix}" if suffix else name

        def model_payload(found):
            items = found.get("models") or []
            names = [model_label(item) if isinstance(item, dict) else str(item) for item in items]
            current = found.get("current") or ""
            match = next((n for n in names if n.split(" · ")[0] == current), current)
            return {"provider": "workbuddy", "catalog_source": "provider",
                    "current": match, "current_provider": "WorkBuddy",
                    "groups": [{"provider": "WorkBuddy", "models": names}],
                    "presets": []}

        @ctx.app.get("/api/workbuddy/tasks/{task_id}/models")
        async def task_models(request: Request, task_id: str):
            owner(request)
            if not TASK_ID.fullmatch(task_id):
                raise HTTPException(404, "WorkBuddy 任务不存在")
            return model_payload(await run("models", timeout=90))

        @ctx.app.post("/api/workbuddy/tasks/{task_id}/model")
        async def task_model(request: Request, task_id: str):
            write_guard(request)
            if not TASK_ID.fullmatch(task_id):
                raise HTTPException(404, "WorkBuddy 任务不存在")
            body = await request.json()
            found = await run("model", {"model": str(body.get("model") or "")}, timeout=60)
            return {**model_payload(await run("models", timeout=90)), "current": found.get("current") or ""}

        @ctx.app.get("/api/workbuddy/tasks/{task_id}/commands")
        async def task_commands(request: Request, task_id: str):
            owner(request)
            return {"provider": "workbuddy", "commands": [], "skills": []}

        @ctx.app.patch("/api/workbuddy/tasks/{task_id}")
        async def task_rename(request: Request, task_id: str):
            write_guard(request)
            if not TASK_ID.fullmatch(task_id):
                raise HTTPException(422, "无效的任务 id")
            body = await request.json()
            title = str(body.get("title") or "").strip()[:120]
            if not title:
                raise HTTPException(422, "标题不能为空")

            def save():
                path = ctx.data_dir / "tasks.json"
                try:
                    rows = json.loads(path.read_text())
                except (OSError, ValueError):
                    rows = []
                for row in rows:
                    if str(row.get("id")) == task_id:
                        row["title"] = title
                        row["updated_at"] = int(time.time())
                path.write_text(json.dumps(rows, ensure_ascii=False))
                return rows
            await asyncio.to_thread(save)
            return {"id": task_id, "title": title}

        @ctx.app.delete("/api/workbuddy/tasks/{task_id}")
        async def task_archive(request: Request, task_id: str):
            write_guard(request)
            if not TASK_ID.fullmatch(task_id):
                raise HTTPException(422, "无效的任务 id")
            stop = request.query_params.get("stop") == "1"
            if stop:
                with suppress(Exception):
                    await run("stop", {"task_id": task_id}, timeout=30)

            def drop():
                path = ctx.data_dir / "tasks.json"
                try:
                    rows = json.loads(path.read_text())
                except (OSError, ValueError):
                    rows = []
                rows = [r for r in rows if str(r.get("id")) != task_id]
                path.write_text(json.dumps(rows, ensure_ascii=False))
            await asyncio.to_thread(drop)
            return {"id": task_id, "archived": True}

        @ctx.app.post("/api/workbuddy/tasks/{task_id}/stop")
        async def task_stop(request: Request, task_id: str):
            write_guard(request)
            if not TASK_ID.fullmatch(task_id):
                raise HTTPException(422, "无效的任务 id")
            return await run("stop", {"task_id": task_id}, timeout=60)

        @ctx.app.get("/api/workbuddy/netlog")
        async def netlog(request: Request):
            owner(request)
            return await run("netlog", timeout=30)

        ctx.add_sidebar_button("WorkBuddy", f"{ctx.static_url}/index.html",
                               icon="plug", title="WorkBuddy 在线任务")

        async def mcp_create(args):
            prompt = str(args.get("prompt") or "").strip()
            if not prompt:
                return {"error": "prompt 不能为空"}
            return await run("create", {"prompt": prompt, "files": []}, timeout=300)

        async def mcp_tasks(args):
            return await run("tasks", timeout=90)

        async def mcp_task(args):
            task_id = str(args.get("task_id") or "")
            if not TASK_ID.fullmatch(task_id):
                return {"error": "无效的任务 id"}
            return await run("task", {"task_id": task_id}, timeout=90)

        ctx.add_mcp_tool("workbuddy_create_task", "在在线版 WorkBuddy 创建一个新任务并发送首条消息",
                         {"type": "object", "properties": {"prompt": {"type": "string"}},
                          "required": ["prompt"]}, mcp_create)
        ctx.add_mcp_tool("workbuddy_list_tasks", "列出通过 TmuxWeb 创建/打开过的 WorkBuddy 任务",
                         {"type": "object", "properties": {}}, mcp_tasks)
        ctx.add_mcp_tool("workbuddy_task", "读取一个 WorkBuddy 任务的当前对话与运行状态",
                         {"type": "object", "properties": {"task_id": {"type": "string"}},
                          "required": ["task_id"]}, mcp_task)


    # ---------------------------------------------------------- 主机列表行（类 dsh 的 chat 节点）
    def task_registry(self):
        """任务注册表：worker 写的数据目录 tasks.json（只读；不存在就当空）。"""
        try:
            return json.loads((self.ctx.data_dir / "tasks.json").read_text())
        except (OSError, ValueError):
            return []

    async def with_chat_sessions(self, snapshot):
        """给 /api/hosts 的返回值追加一行 kind=chat 的 WorkBuddy 主机，任务当作 chat_sessions。

        外观和 dsh 插件的 chat_hosts 一致：sidebar 会把它画成一个节点，下面的对话就是
        registry 里经 TmuxWeb 建过的任务（#编号 由 home_store.ensure_numbers 统一分配）。
        """
        if not self.enabled():
            return snapshot
        tasks = await asyncio.to_thread(self.task_registry)
        if not tasks:
            return snapshot
        ids = ["workbuddy:" + str(t.get("id")) for t in tasks if t.get("id")]
        numbers = await asyncio.to_thread(self.ctx.services.home_store.ensure_numbers, ids)
        sessions = []
        for t in tasks:
            tid = str(t.get("id") or "")
            if not tid:
                continue
            ref = "workbuddy:" + tid
            numbers_row = {"number": numbers[ref]} if numbers.get(ref) else {}
            sessions.append(dict(
                id=ref, session="workbuddy", title=t.get("title") or tid, command="workbuddy",
                provider="workbuddy", target="WorkBuddy", path="", active=False,
                workspace="任务", workspace_id="tasks",
                capabilities={"terminal": False}, **numbers_row))
        host = dict(id="workbuddy", name="WorkBuddy", kind="chat", status="online",
                    chat_label="WorkBuddy", panes=[], chat_sessions=sessions)
        return dict(snapshot, chat_hosts=[host])


    # ---------------------------------------------------------- 中继（#编号）通路
    async def wb_call(self, cmd, args=None, timeout=120):
        """Worker 调用；把 WorkerError 翻译成 HTTPException（relay 通路和 HTTP 路由共用）。"""
        try:
            return await self.worker.call(cmd, args, timeout=timeout)
        except WorkerError as exc:
            status = {"not_logged_in": 409, "bad_config": 500, "playwright_missing": 503,
                      "timeout": 504}.get(exc.code, 502)
            raise HTTPException(status, exc.message) from exc

    def from_worker(self, coroutine, timeout):
        """Called from a relay worker thread: run the coroutine on the app loop and wait."""
        try:
            asyncio.get_running_loop()
        except RuntimeError:
            if self.loop is not None:
                return asyncio.run_coroutine_threadsafe(coroutine, self.loop).result(timeout)
        coroutine.close()
        raise HTTPException(503, "WorkBuddy 还没有就绪，请稍后重试")

    async def peers(self):
        """The tasks as relay peers, so #N addressing and list_agents see them."""
        if not self.enabled():
            return []
        tasks = await asyncio.to_thread(self.task_registry)
        ids = ["workbuddy:" + str(t.get("id")) for t in tasks if t.get("id")]
        if not ids:
            return []
        numbers = await asyncio.to_thread(self.ctx.services.home_store.ensure_numbers, ids)
        rows = []
        for t in tasks:
            ref = "workbuddy:" + str(t.get("id"))
            number = numbers.get(ref)
            if not number:
                continue
            rows.append(dict(id=ref, number=number, handle="#%d" % number, host_name="WorkBuddy",
                             target="WorkBuddy", provider="workbuddy", status="idle", path="",
                             title=t.get("title") or str(t.get("id"))))
        return rows

    def relay_target(self, ref):
        """(transport, task_id, pane, host) for a relay addressed to ``workbuddy:<task>``."""
        task_id = ref.split(":", 1)[1]
        tasks = self.task_registry()
        row = next((t for t in tasks if str(t.get("id")) == task_id), None)
        if row is None:
            raise HTTPException(404, "没有这个 WorkBuddy 任务（可能已归档）")
        pane = dict(id=ref, provider="workbuddy", command="workbuddy",
                    title=row.get("title") or task_id, active=False)
        return self.courier, task_id, pane, "WorkBuddy"

    async def ask(self, task_id, text, timeout):
        """Send one message through the page and return the assistant's reply once the turn ends."""
        state = await self.wb_call("send", {"task_id": task_id, "prompt": text, "files": []}, timeout=300)
        started = len(state.get("messages") or [])
        deadline = time.monotonic() + max(5, timeout)
        while True:
            state = await self.wb_call("task", {"task_id": task_id}, timeout=90)
            messages = state.get("messages") or []
            if len(messages) > started and not state.get("running"):
                last = messages[-1]
                if last.get("role") == "assistant":
                    return last.get("text") or ""
            if time.monotonic() >= deadline:
                raise TimeoutError("WorkBuddy 对话没有在限定时间内答完")
            await asyncio.sleep(2.0)