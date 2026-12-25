"""A Claude Code stream-json session with pane-bound tool permission callbacks."""
import asyncio
from collections import OrderedDict
import json
import os
from pathlib import Path
import secrets
import signal
import sqlite3
import time
import sys
import threading
import uuid

import chat_ipc as ipc
from hermes_forms import decode_answers, short
from plugins.agent.hooks.observe import record


def permission_fields(request):
    tool, args = request["tool_name"], request["input"]
    if not short(tool, 200) or not isinstance(args, dict) or not short(request.get("tool_use_id"), 256):
        raise ValueError("invalid permission")
    if len(ipc.encode(request)) > ipc.MAX_FORM:
        raise ValueError("request too large to display in full")
    origin = request.get("agent_id")
    origin = "子 agent · " + origin if short(origin, 256) else ""
    if tool != "AskUserQuestion":
        if tool == "ExitPlanMode" and not short(args.get("plan"), ipc.MAX_FORM):
            raise ValueError("plan contents unavailable")
        detail = json.dumps(args, ensure_ascii=False, indent=2)
        return [{"id": "decision", "title": tool, "description": "\n".join(filter(None, (origin, detail))),
                 "choices": ["仅允许这一次", "拒绝"], "multi": False, "other": False}]
    questions = args.get("questions")
    if not isinstance(questions, list) or not 1 <= len(questions) <= 5:
        raise ValueError("invalid questions")
    fields = []
    for i, question in enumerate(questions):
        title, options = question["question"], question["options"]
        multi = question.get("multiSelect", False)
        if not short(title, 2000) or not isinstance(options, list) or not 1 <= len(options) <= 24 or type(multi) is not bool:
            raise ValueError("invalid question")
        labels = [option["label"] for option in options]
        if not all(short(label, 800) for label in labels) or len(set(labels)) != len(labels):
            raise ValueError("invalid choices")
        descriptions = [o["label"] + " · " + o["description"] for o in options if o.get("description")]
        fields.append({"id": str(i), "title": title, "choices": labels, "multi": multi, "other": True,
                       "description": "\n".join(filter(None, (origin, *descriptions)))})
    if len(set(field["title"] for field in fields)) != len(fields):
        raise ValueError("ambiguous answer keys")
    return fields


def control_reply(rid, result):
    return {"type": "control_response", "response": {"subtype": "success", "request_id": rid, "response": result}}


class Owner:
    def __init__(self, changed=lambda: None):
        self.changed = changed
        self.session = str(uuid.uuid4())
        self.requests = OrderedDict()
        self.completed = OrderedDict()
        self.busy = False
        self.switching_until = 0.0
        self.background = set()
        self.completed_at = None
        # Multifaced: one owner, one FIFO queue, one seq journal.
        # Web/iOS/terminal are faces of this same stream-json session;
        # no mode switch, no second client writing the conversation.
        self.seq = 0
        self.journal = []
        self.queue = []          # [(source, text, client_id)]
        self.seen_clients = OrderedDict()

    def emit(self, kind, **fields):
        self.seq += 1
        event = dict(seq=self.seq, kind=kind, **fields)
        self.journal.append(event)
        del self.journal[:-500]
        return event

    def caps(self):
        return {"multiface": True, "faces": ["web", "ios", "terminal"],
                "terminal": "control", "queue": "fifo", "steer": False,
                "approval": "once", "events": "seq"}

    def events_since(self, since):
        since = since if type(since) is int and since >= 0 else 0
        return {"seq": self.seq, "session": self.session,
                "events": [e for e in self.journal if e["seq"] > since],
                "pending": [form for form, _ in self.requests.values()],
                "queued": len(self.queue), "caps": self.caps()}

    def _drain(self, write):
        if self.busy or not self.queue:
            return
        _source, text, _cid = self.queue.pop(0)
        write({"type": "user", "session_id": self.session, "parent_tool_use_id": None,
               "message": {"role": "user", "content": text}})
        self.busy = True
        self.completed_at = None

    def submit(self, text, source, client_id, write):
        if time.monotonic() < self.switching_until:
            return {"status": "busy"}
        if client_id:
            if client_id in self.seen_clients:
                return {"status": "duplicate", "seq": self.seen_clients[client_id]}
            self.seen_clients[client_id] = self.seq + 1
            while len(self.seen_clients) > 128:
                self.seen_clients.popitem(last=False)
        if len(self.queue) >= 8:
            return {"status": "busy", "detail": "队列已满（8），请稍后再发"}
        idle = not self.busy
        self.queue.append((source, text, client_id))
        event = self.emit("user_prompt", source=source, text=text[:2000])
        print(f"\n[{source}] {text}", flush=True)
        self._drain(write)
        if idle and not self.queue:
            return {"status": "submitted", "seq": event["seq"]}
        return {"status": "queued", "seq": event["seq"], "position": len(self.queue)}

    def cancel(self, write, source="web"):
        self.queue.clear()
        for rid, (_, request) in list(self.requests.items()):
            write(control_reply(rid, {"behavior": "deny", "message": "Turn cancelled",
                                      "toolUseID": request["tool_use_id"]}))
            del self.requests[rid]
        self.changed()
        self.emit("cancelled", source=source)
        if self.busy:
            write({"type": "control_request", "request_id": "interrupt-" + secrets.token_hex(8),
                   "request": {"subtype": "interrupt"}})
        return {"status": "cancelled"}

    def answer_terminal(self, choice, write):
        """Terminal face answers the oldest pending form by 1-based index.
        Same single-resolve path as Web/iOS: first answer wins.
        Multi-select / multi-question stay in Chat (not weakened)."""
        if not self.requests:
            return {"status": "closed"}
        form, _request = next(iter(self.requests.values()))
        if len(form["questions"]) != 1:
            return {"status": "invalid", "detail": "多题请用 Chat 作答"}
        q = form["questions"][0]
        if q["multi"] or not 1 <= choice <= len(q["choices"]):
            return {"status": "invalid"}
        answers = {q["id"]: {"indices": [choice - 1]}}
        return self.handle({"revision": form["revision"], "answers": answers,
                            "_source": "terminal"}, write)

    def receive(self, msg, write):
        kind, rid = msg.get("type"), msg.get("request_id")
        if msg.get("session_id") not in (None, self.session):
            return
        if kind == "system" and msg.get("task_id"):
            if msg.get("subtype") == "task_started":
                self.background.add(msg["task_id"])
            elif msg.get("subtype") == "task_notification":
                self.background.discard(msg["task_id"])
        if kind == "control_cancel_request":
            if self.requests.pop(rid, None):
                self.changed()
        elif kind == "control_request":
            request = msg["request"]
            if not short(rid, 256) or rid in self.requests:
                raise ValueError("duplicate or invalid control request")
            if request.get("subtype") != "can_use_tool":
                write({"type": "control_response", "response": {"subtype": "error", "request_id": rid,
                                                               "error": "Unsupported control request"}})
                return
            try:
                fields = permission_fields(request)
                if len(self.requests) >= 32:
                    raise ValueError("too many pending requests")
            except (ValueError, TypeError, KeyError):
                write(control_reply(rid, {"behavior": "deny", "message": "请求超出 Chat 可完整展示的范围"}))
                return
            form = {"provider": "Claude Code", "kind": "question" if request["tool_name"] == "AskUserQuestion" else "approval",
                    "request_id": rid, "revision": secrets.token_hex(32), "questions": fields}
            self.requests[rid] = form, request
            self.changed()
            self.emit("approval_pending", revision=form["revision"], form=form)
            lines = ["\nClaude Code 等待确认（Chat/手机/终端任一作答，先答生效）："]
            for q in form["questions"]:
                lines.append(q["title"])
                lines += [f"  {i}. {c}" for i, c in enumerate(q["choices"], 1)]
            lines.append("终端输入 /a <序号> 作答（多选/多题请用 Chat）。")
            print("\n".join(lines), flush=True)
        elif kind == "result":
            self.busy = False
            self.completed_at = time.time() if not msg.get("is_error") and msg.get("subtype") == "success" else None
            # Background subagents can still hold callbacks after the main
            # turn emits its result. Their cancellation names the request.
            for rid, (_, request) in list(self.requests.items()):
                if not request.get("agent_id"):
                    write(control_reply(rid, {"behavior": "deny", "message": "Turn ended"}))
                    del self.requests[rid]
                    self.changed()
            if msg.get("is_error"):
                print(str(msg.get("result") or "Claude Code 请求失败"), flush=True)
            self.emit("turn_done")
            print(flush=True)
            self._drain(write)
        elif kind == "assistant":
            for block in msg.get("message", {}).get("content", []):
                if block.get("type") == "text":
                    print("".join(c for c in block["text"] if c.isprintable() or c in "\n\t"), flush=True)
                elif block.get("type") == "tool_use":
                    title = str(block.get("name") or "tool")[:200]
                    self.emit("tool", title=title, status="running")
                    print(f"\n[tool] {title}", flush=True)

    def handle(self, action, write):
        if action is None:
            forms = [form for form, _ in self.requests.values()]
            return {"status": "open", "form": forms[0], "forms": forms} if forms else {"status": "closed"}
        if action == {"mode_status": True} or "reserve_switch" in action:
            if self.busy or self.requests or self.background or self.queue:
                return {"session": self.session, "status": "busy"}
            if "reserve_switch" in action:
                if action["reserve_switch"] != self.session:
                    return {"status":"stale"}
                self.switching_until = time.monotonic() + 5
            return {"session": self.session, "status":"idle", "completed":self.completed_at}
        if action == {"binding": True}:
            return {"session": self.session, "handoff": 1}
        if "handoff" in action:
            return ipc.deliver_handoff(self, action, lambda text: self.handle({"prompt":text, "source":"handoff"}, write))
        if "events" in action:
            return self.events_since(action.get("events"))
        if action == {"cancel": True} or action.get("cancel") is True:
            return self.cancel(write, action.get("source") or "web")
        if "prompt" in action:
            text = ipc.string(action["prompt"], 100000)
            return self.submit(text, action.get("source") or "web",
                               action.get("client_id"), write)
        revision = action.get("revision")
        if revision in self.completed:
            return {"status": "resolved" if self.completed[revision] == action.get("answers") else "closed"}
        for rid, (form, request) in self.requests.items():
            if form["revision"] != revision:
                continue
            try:
                answers = decode_answers(form["questions"], action.get("answers"))
            except ValueError:
                return {"status": "invalid"}
            args = request["input"]
            if form["kind"] == "question":
                selected = {q["title"]: ", ".join(json.loads(answers[q["id"]])) if q["multi"] else answers[q["id"]]
                            for q in form["questions"]}
                args = dict(args, answers=selected)
            result = {"behavior": "allow", "updatedInput": args, "toolUseID": request["tool_use_id"]}
            if form["kind"] == "approval" and answers["decision"] == "拒绝":
                result = {"behavior": "deny", "message": "User declined", "toolUseID": request["tool_use_id"]}
            write(control_reply(rid, result))
            self.requests.pop(rid)
            self.changed()
            self.emit("approval_resolved", source=action.get("_source") or "web",
                      revision=revision)
            self.completed[revision] = action["answers"]
            if len(self.completed) > 64:
                self.completed.popitem(last=False)
            return {"status": "resolved"}
        return {"status": "closed"}


async def run(binary, *launch_args):
    pane, pid, path, listener = ipc.listener_paths("claude")
    changed = asyncio.Event()
    owner = Owner(changed.set)
    session_args = ["--session-id", owner.session]
    if len(launch_args) >= 2 and launch_args[-2] in ("--resume", "-r"):
        owner.session = str(uuid.UUID(launch_args[-1]))
        launch_args = launch_args[:-2]
        session_args = ["--resume", owner.session]
    notice_db = Path.home()/".config/tmuxweb-agent/interactions.sqlite3"
    def publish(rows):
        record(notice_db, pane, pid, "claude", (owner.session, "", "managed-snapshot", "", rows), time.time())
    stopping = False
    async def notices():
        while not stopping:
            if owner.requests:
                try:
                    await asyncio.wait_for(changed.wait(), 600)
                except asyncio.TimeoutError:
                    pass
            else:
                await changed.wait()
            changed.clear()
            if stopping:
                break
            rows = [("chat:" + rid, "需要回答问题" if form["kind"] == "question" else "等待工具审批")
                    for rid, (form, _) in owner.requests.items()]
            try:
                await asyncio.to_thread(publish, rows)
            except (sqlite3.Error, OSError):
                print("收件箱通知写入失败，Chat 仍可读取当前请求。", file=sys.stderr, flush=True)
                await asyncio.sleep(2)
                changed.set()

    child = await asyncio.create_subprocess_exec(binary, *launch_args, "--print", "--verbose", "--input-format", "stream-json",
        "--output-format", "stream-json", "--permission-prompt-tool", "stdio", *session_args,
        stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE, limit=ipc.MAX_FRAME)

    def write(frame):
        child.stdin.write(ipc.encode(frame))

    async def serve(reader, writer):
        try:
            ipc.peer(writer.get_extra_info("socket"))
            msg = json.loads(await asyncio.wait_for(reader.readline(), 2))
            if msg.get("pane") == pane and ipc.foreground_owner(pid, os.getpid()):
                result = owner.handle(msg.get("action"), write)
                await child.stdin.drain()
                writer.write(ipc.encode(result))
                await writer.drain()
        except (ValueError, TypeError, OSError, KeyError, asyncio.TimeoutError):
            pass
        finally:
            writer.close()

    async def messages():
        while line := await child.stdout.readline():
            owner.receive(json.loads(line), write)
            await child.stdin.drain()

    loop = asyncio.get_running_loop()
    lines = asyncio.Queue()
    def read_input():
        while True:
            try:
                value = input("› ")
            except (EOFError, OSError):
                value = None
            if loop.is_closed():
                return
            loop.call_soon_threadsafe(lines.put_nowait, value)
            if value is None:
                return
    async def terminal_face():
        # The pane terminal is a full face of the same owner session:
        # input enters the same FIFO queue as Web/iOS, /a answers the
        # pending single-choice form, /cancel interrupts + clears queue.
        while True:
            line = await lines.get()
            if line is None or line.strip() == "/exit":
                task.cancel()
                return
            text = line.strip()
            if not text:
                continue
            if text == "/cancel":
                owner.cancel(write, "terminal")
                print("已取消当前回合并清队列。", flush=True)
            elif text.startswith("/a "):
                try:
                    choice = int(text[3:].strip())
                except ValueError:
                    choice = 0
                result = owner.answer_terminal(choice, write)
                print("已作答。" if result["status"] == "resolved"
                      else result.get("detail") or "无待答项或序号无效（多选/多题请用 Chat）。", flush=True)
            else:
                result = owner.submit(line, "terminal", None, write)
                if result["status"] == "queued":
                    print(f"已排队（第 {result['position']} 位）。", flush=True)
                elif result["status"] == "busy":
                    print(result.get("detail") or "队列已满或正在切换。", flush=True)
            await child.stdin.drain()
    task = asyncio.current_task()
    for sig in (signal.SIGHUP, signal.SIGTERM):
        loop.add_signal_handler(sig, task.cancel)
    notifier = asyncio.create_task(notices())
    try:
        async with await asyncio.start_unix_server(serve, path=listener, limit=ipc.MAX_FRAME):
            path.symlink_to(listener.name)
            print("Claude Code 结构化会话已启动。Chat/手机/终端三面共控：此处可直接输入，/a <序号> 作答，/cancel 停止，/exit 退出。", flush=True)
            threading.Thread(target=read_input, daemon=True).start()
            face = asyncio.create_task(terminal_face())
            try:
                await messages()
            finally:
                face.cancel()
        if await child.wait():
            raise RuntimeError("Claude Code 进程退出，请核对已安装的 CLI 和登录状态")
    finally:
        stopping = True
        changed.set()
        await notifier
        try:
            await asyncio.to_thread(publish, [])
        except (sqlite3.Error, OSError):
            print("收件箱通知清除失败", file=sys.stderr, flush=True)
        if path.is_symlink() and os.readlink(path) == listener.name:
            path.unlink(missing_ok=True)
        listener.unlink(missing_ok=True)
        if child.returncode is None:
            child.terminate()
            try:
                await asyncio.wait_for(child.wait(), 3)
            except asyncio.TimeoutError:
                child.kill()
                await child.wait()


if __name__ == "__main__":
    try:
        asyncio.run(run(*sys.argv[1:]))
    except asyncio.CancelledError:
        pass
