"""One private Codex App Server per opt-in Linux pane, shared with its native TUI."""
import asyncio
import hashlib
import json
import os
from pathlib import Path
import signal
import sys
import tempfile
import uuid

from websockets import unix_connect
from websockets.exceptions import WebSocketException

import chat_ipc as ipc
import codex_forms as forms
from hermes_forms import Receipts, decode_answers


async def binding(channel):
    loaded = await channel.rpc("thread/loaded/list", {"limit": 12})
    if loaded.get("nextCursor"):
        raise ValueError("incomplete thread list")
    candidates = []
    for value in loaded["data"]:
        sid = str(uuid.UUID(value))
        thread = (await channel.rpc("thread/read", {"threadId": sid, "includeTurns": False}))["thread"]
        if thread["id"] != sid:
            raise ValueError("thread changed")
        # Title generation loads a second, ephemeral thread in the same cwd.
        if thread.get("ephemeral") or thread.get("parentThreadId") or thread.get("threadSource") != "user":
            continue
        candidates.append(thread)
    if len(candidates) != 1:
        raise ValueError("ambiguous foreground thread")
    thread = candidates[0]
    sid = thread["id"]
    if (not thread.get("canAcceptDirectInput") or Path(thread["cwd"]).resolve() != Path.cwd()
            or thread["source"] not in ("cli", "vscode") or thread["status"]["type"] not in ("idle", "active")):
        raise ValueError("thread changed")
    if thread.get("path"):
        path = Path(thread["path"]).resolve()
        home = Path(os.environ.get("CODEX_HOME") or Path.home()/".codex")
        if not path.is_relative_to((home/"sessions").resolve()) or not path.name.endswith("-"+sid+".jsonl"):
            raise ValueError("unexpected rollout")
    return thread


async def current_turn(channel, sid, view="notLoaded"):
    turns = (await channel.rpc("thread/turns/list", {"threadId": sid, "limit": 1, "itemsView": view}))["data"]
    return turns[0] if turns and turns[0]["status"] == "inProgress" else {}


async def runtime(channel, sid):
    params = {"threadId": sid, "limit": 16}
    queue = await channel.rpc("thread/queue/list", params)
    texts = [" ".join(str(part.get("text", ""))[:160] for part in row["input"])[:160]
             for row in queue["data"][:16]]
    try:
        jobs = await channel.rpc("thread/backgroundTerminals/list", params)
    except ValueError:  # Older versions may implement the queue alone.
        jobs = None
    return {"provider": "codex", "items": texts, "steer": False,
            "more": bool(queue.get("nextCursor")), "jobs": None if jobs is None else
            [{"pid": row.get("osPid"), "command": str(row.get("command") or "")[:120]}
             for row in jobs["data"][:16]], "more_jobs": bool(jobs and jobs.get("nextCursor"))}


async def submit(channel, thread, action):
    sid = thread["id"]
    if action.get("session") and action["session"] != sid:
        return {"status": "stale"}
    text = ipc.string(action["prompt"], 100000)
    turn = action.get("turn")
    request_id = str(uuid.uuid4())
    params = {"threadId": sid, "clientUserMessageId": request_id,
              "input": [{"type": "text", "text": text, "text_elements": []}]}
    if turn:
        if thread["status"].get("activeFlags") or (await current_turn(channel, sid)).get("id") != turn:
            return {"status": "stale"}
        ack = await channel.rpc("turn/steer", dict(params, expectedTurnId=turn))
        accepted = ack.get("turnId") == turn
    else:
        ack = await channel.rpc("thread/queue/add", params)
        accepted = ack.get("queuedSubmission", {}).get("clientUserMessageId") == request_id
    return {"status": "submitted" if accepted else "unconfirmed", "session": sid, "id": request_id}


async def native_form(channel, thread, pane, pid, submission):
    sid = thread["id"]
    closed = {"status": "closed"}
    if thread["status"]["type"] != "active":
        return closed
    if not thread["status"].get("activeFlags"):
        # Non-blocking Codex questions are rollout events, answered by steering.
        async def capture():
            proc = await asyncio.create_subprocess_exec("tmux", "capture-pane", "-p", "-t", pane,
                                                        stdout=asyncio.subprocess.PIPE)
            data, _ = await proc.communicate()
            return data.decode(errors="replace") if proc.returncode == 0 else ""
        count = forms.codex_queued_questions(await capture()) if thread.get("path") else 0
        if not count:
            return closed
        turn = await current_turn(channel, sid)
        if not turn:
            return closed
        return await forms.async_question(Path.home(), pane, pid, submission, channel.rpc,
                                          sid, turn["id"], Path(thread["path"]), capture, count=count)
    resumed = (await channel.rpc("thread/resume", {"threadId": sid, "excludeTurns": True}))["thread"]
    if resumed["id"] != sid or resumed["cwd"] != thread["cwd"]:
        return closed
    if not await channel.wait_replay():
        return {"status": "unavailable"}
    turn = await current_turn(channel, sid)
    if not turn or len(channel.pending) != 1:
        return closed
    request = next(iter(channel.pending.values()))
    params = request["params"]
    if params.get("threadId") != sid or params.get("turnId") != turn["id"] or not params.get("itemId"):
        return closed
    home = Path.home()
    if request["method"] in ("item/commandExecution/requestApproval", "item/fileChange/requestApproval"):
        if request["method"] == "item/fileChange/requestApproval":
            live = await current_turn(channel, sid, "full")
            if live.get("id") != turn["id"] or request["id"] not in channel.pending:
                return closed
            turn = live
        details = forms.bound_details(request, turn.get("items", []))
        if not details:
            return closed
        title, detail, deny = details
        return await forms.approval_form(home, pane, pid, submission, sid, turn["id"], request, channel,
                                         title, detail, {"仅批准这一次": {"decision": "accept"},
                                                         "拒绝": {"decision": deny}})
    if request["method"] != "item/tool/requestUserInput" or not 1 <= len(params["questions"]) <= 8:
        return closed
    fields = []
    for q in params["questions"]:
        choices = [ipc.string(opt["label"], 400) for opt in q.get("options") or []]
        if (q.get("isSecret") or not q.get("id") or len(choices) > 12 or len(set(choices)) != len(choices)
                or any(prev["id"] == q["id"] for prev in fields)):
            return closed
        fields.append({"id": q["id"], "title": ipc.string(q["question"], 640), "choices": choices,
                       "description": "\n".join(opt["label"]+" · "+opt["description"]
                                                for opt in q.get("options") or [] if opt.get("description")),
                       "other": not choices or bool(q.get("isOther")), "multi": False})
    rev = hashlib.sha256(json.dumps([pane, pid, request], sort_keys=True).encode()).hexdigest()
    if submission is None:
        return {"status": "open", "form": {"provider": "Codex", "kind": "question",
                                            "revision": rev, "questions": fields}}
    if submission.get("revision") != rev:
        return closed
    try:
        answers = decode_answers(fields, submission.get("answers"))
    except ValueError:
        return {"status": "invalid"}
    receipts = Receipts(home/".config/tmuxweb-agent", pane, pid, submission)
    prior = receipts.access("claim", retry_pending=False)
    if prior:
        return prior
    status = await channel.answer(sid, request["id"], {"answers": {k: {"answers": [v]} for k,v in answers.items()}})
    receipts.access("finish", status)
    return {"status": status}


async def exchange(socket, pane, pid, action):
    async with unix_connect(str(socket), "ws://localhost", open_timeout=2, close_timeout=.2,
                            compression=None, max_size=2_000_000) as ws:
        channel = forms.RequestChannel(ws)
        await channel.rpc("initialize", {"clientInfo": {"name": "tmuxweb", "version": "1"},
                                         "capabilities": {"experimentalApi": True}})
        await ws.send(json.dumps({"method": "initialized"}))
        thread = await binding(channel)
        sid = thread["id"]
        if not ipc.foreground_owner(pid, os.getpid()):
            return {"status": "stale"}
        if action and action.get("runtime"):
            return await runtime(channel, sid)
        if action and action.get("binding"):
            turn = await current_turn(channel, sid) if action.get("steer") else {}
            return {"session": sid, "path": thread.get("path"), "busy": thread["status"]["type"] == "active",
                    "turn": turn.get("id") if not thread["status"].get("activeFlags") else None}
        if action and "prompt" in action:
            return await submit(channel, thread, action)
        return await native_form(channel, thread, pane, pid, action)


async def stop(proc):
    if proc and proc.returncode is None:
        try:
            proc.terminate()
            await asyncio.wait_for(proc.wait(), 3)
        except TimeoutError:
            proc.kill()
            await proc.wait()
        except ProcessLookupError:
            pass


async def run(binary, *args):
    pane, pid, path, listener = ipc.listener_paths("codex")
    lock = asyncio.Lock()
    cache = {}  # Short-lived, per owner. Never cache answers, sends or steering snapshots.
    loop = asyncio.get_running_loop()
    finished = asyncio.Event()
    for sig in (signal.SIGHUP, signal.SIGTERM):
        loop.add_signal_handler(sig, finished.set)
    loop.add_signal_handler(signal.SIGINT, lambda: None)

    async def client(reader, writer):
        action = result = None
        try:
            async with asyncio.timeout(9):
                ipc.peer(writer.get_extra_info("socket"))
                data = json.loads(await reader.readline())
                if data["pane"] != pane:
                    return
                action = data["action"]
                async with lock:
                    key = "runtime" if action == {"runtime": True} else "binding" if action == {"binding": True} else None
                    if key and key in cache and cache[key][0] > loop.time():
                        result = cache[key][1]
                    else:
                        if action and not key:
                            cache.clear()
                        result = await exchange(socket, pane, pid, action)
                        if key:
                            cache[key] = (loop.time() + .4, result)
                if result.get("form") and len(ipc.encode(result)) > ipc.MAX_FORM:
                    result = {"status": "unavailable"}
        except (WebSocketException, OSError, ValueError, TypeError, KeyError, TimeoutError, AttributeError):
            result = {"status": "unconfirmed" if action else "unavailable"}
        finally:
            try:
                if result is not None:
                    writer.write(ipc.encode(result))
                    await writer.drain()
            finally:
                writer.close()

    with tempfile.TemporaryDirectory(dir="/tmp", prefix="tw-cx-") as directory:
        socket = Path(directory)/"app.sock"
        addr = "unix://" + str(socket)
        args = [a for a in args if a != "--no-daemon"]
        config = args[:2] if args[:1] == ["-c"] else []
        app = await asyncio.create_subprocess_exec(binary, *config, "app-server", "--listen", addr,
                    stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.DEVNULL,
                    stderr=asyncio.subprocess.DEVNULL, start_new_session=True)
        tui = None
        try:
            async with asyncio.timeout(15):
                while not socket.exists():
                    if app.returncode is not None or finished.is_set():
                        raise RuntimeError("Codex App Server 启动失败，请检查 CLI 版本")
                    await asyncio.sleep(.08)
            async with await asyncio.start_unix_server(client, str(listener), limit=ipc.MAX_FRAME):
                path.symlink_to(listener.name)
                tui = await asyncio.create_subprocess_exec(binary, "--remote", addr, *args)
                watchers = [asyncio.create_task(w) for w in (tui.wait(), app.wait(), finished.wait())]
                await asyncio.wait(watchers, return_when=asyncio.FIRST_COMPLETED)
                return tui.returncode if tui.returncode is not None else 1
        finally:
            if path.is_symlink() and os.readlink(path) == listener.name:
                path.unlink(missing_ok=True)
            listener.unlink(missing_ok=True)
            await stop(tui)
            await stop(app)


if __name__ == "__main__":
    sys.exit(asyncio.run(run(*sys.argv[1:])))
