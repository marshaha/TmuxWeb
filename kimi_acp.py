"""TmuxWeb-owned Kimi ACP session. One stdio connection owns each live request."""
import asyncio
from collections import OrderedDict
import json
import os
from pathlib import Path
import re
import secrets
import sys
import threading
import time


from chat_ipc import deliver_handoff, MAX_FORM, MAX_FRAME, available, encode, foreground_owner, listener_paths, peer, query, string


def present(method, params):
    """Keep ACP option identities separate from their human-readable labels."""
    fields, values = [], {}
    if method == "session/request_permission":
        tool = params["toolCall"]
        string(tool["toolCallId"])
        details = []
        for block in tool.get("content", []):
            if block.get("type") == "content" and block.get("content", {}).get("type") == "text":
                details.append(string(block["content"]["text"], MAX_FORM))
            else:
                details.append(json.dumps(block, ensure_ascii=False))
        for key in ("rawInput", "locations"):
            if tool.get(key):
                details.append(json.dumps(tool[key], ensure_ascii=False))
        options = params["options"]
        if not isinstance(options,list) or not 1 <= len(options) <= 24:
            raise ValueError("unsupported permission choices")
        labels = [string(o["name"]) for o in options]
        ids = [string(o["optionId"]) for o in options]
        if len(set(ids)) != len(ids) or len(set(labels)) != len(labels):
            raise ValueError("ambiguous choices")
        # Scope must remain visible even if an agent uses a short option label.
        scopes = {"allow_once":"允许一次", "allow_always":"持续允许",
                  "reject_once":"拒绝一次", "reject_always":"持续拒绝"}
        is_question = tool["title"] == "AskUserQuestion"
        choices = labels if is_question else [label + " · " + scopes[o["kind"]] for label,o in zip(labels,options)]
        fields.append(dict(id="permission",title=string(tool["title"]),description="\n".join(details),
                           choices=choices,multi=False,other=False))
        values["permission"] = ids
        kind = "question" if is_question else "approval"
    elif method == "elicitation/create" and params.get("mode") == "form":
        schema = params["requestedSchema"]
        properties = schema["properties"]
        if (schema.get("type") != "object" or not 1 <= len(properties) <= 5
                or set(schema.get("required", [])) != set(properties)):
            raise ValueError("unsupported question schema")
        for key, prop in properties.items():
            if not re.fullmatch(r"q[0-9]+", key):
                raise ValueError("unknown Kimi question identifier")
            multi = prop["type"] == "array"
            if not multi and prop["type"] != "string":
                raise ValueError("unsupported property")
            options = prop["items"]["anyOf"] if multi else prop["oneOf"]
            if not 1 <= len(options) <= 24:
                raise ValueError("unsupported question choices")
            labels = [string(o.get("title") or o["const"]) for o in options]
            choices = [string(o["const"]) for o in options]
            if len(set(choices)) != len(choices) or len(set(labels)) != len(labels):
                raise ValueError("ambiguous choices")
            desc = [str(prop["description"])] if prop.get("description") else []
            desc += [label+" — "+string(o["description"]) for label,o in zip(labels,options) if o.get("description")]
            if not fields and params.get("message"):
                desc.insert(0, string(params["message"]))
            fields.append(dict(id=key,title=string(prop.get("title") or key),description="\n".join(desc),
                               choices=labels,multi=multi,other=False))
            values[key] = choices
        kind = "question"
    else:
        raise ValueError("unsupported ACP request")
    form = dict(provider="Kimi",kind=kind,revision=secrets.token_hex(32),questions=fields)
    if len(encode(form)) > MAX_FORM:
        raise ValueError("request too large")
    return form, values


def revision_of(form):
    return form["revision"]


class Owner:
    provider = "kimi"
    label = "Kimi"
    replaying = None
    changing = False

    def __init__(self):
        self.session = ""
        self.pending = OrderedDict()
        self.completed = {}
        # Multifaced (0.139): one owner, one ordered event journal.
        # Web/iOS/terminal all read this seq stream; prompts from any
        # face enter one FIFO queue, approvals resolve exactly once.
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

    def events_since(self, since):
        since = since if type(since) is int and since >= 0 else 0
        return {"seq": self.seq, "session": self.session,
                "events": [e for e in self.journal if e["seq"] > since],
                "pending": [item[1] for item in self.pending.values()],
                "queued": len(self.queue), "caps": self.caps()}

    def caps(self):
        return {"multiface": True, "faces": ["web", "ios", "terminal"],
                "terminal": "control", "queue": "fifo", "steer": False,
                "approval": "once", "events": "seq"}

    def enqueue(self, source, text, client_id=None):
        if client_id:
            if client_id in self.seen_clients:
                return {"status": "duplicate", "seq": self.seen_clients[client_id]}
            self.seen_clients[client_id] = self.seq + 1
            while len(self.seen_clients) > 128:
                self.seen_clients.popitem(last=False)
        if len(self.queue) >= 8:
            return {"status": "busy", "detail": "队列已满（8），请稍后再发"}
        self.queue.append((source, text, client_id))
        event = self.emit("user_prompt", source=source, text=text[:2000])
        return {"status": "queued", "seq": event["seq"], "position": len(self.queue)}

    def answer_terminal(self, choice, write):
        """Terminal face answers the oldest pending form by 1-based index.
        Same single-resolve path as Web/iOS: first answer wins."""
        if not self.pending:
            return {"status": "closed"}
        revision, (_, form, values) = next(iter(self.pending.items()))
        answers = {}
        for q in form["questions"]:
            if q["multi"] or not 1 <= choice <= len(q["choices"]):
                return {"status": "invalid"}
            answers[q["id"]] = {"indices": [choice - 1]}
        result = self.handle({"revision": revision, "answers": answers}, write)
        if result["status"] == "resolved":
            self.emit("approval_resolved", source="terminal", revision=revision)
        return result

    def register(self, ident, method, params):
        if (not self.session or params.get("sessionId") != self.session or len(self.pending) >= 16
                or any(item[0] == ident for item in self.pending.values())):
            raise ValueError("unbound request")
        form, values = present(method,params)
        self.pending[form["revision"]] = ident, form, values
        self.emit("approval_pending", revision=revision_of(form), form=form)

    def handle(self, action, write):
        if action is None:
            result = {"status":"closed","session":self.session}
            if self.pending:
                forms = [item[1] for item in self.pending.values()]
                result.update(status="open", form=forms[0], forms=forms)
            return result
        revision = action.get("revision")
        if revision in self.completed:
            return {"status":"resolved" if self.completed[revision] == action["answers"] else "closed"}
        if revision not in self.pending:
            return {"status":"closed"}
        ident, form, values = self.pending[revision]
        answers = action.get("answers", {})
        if set(answers) != set(values):
            return {"status":"invalid"}
        content = {}
        for q in form["questions"]:
            key = q["id"]
            answer = answers[key]
            indices = answer.get("indices")
            if (not isinstance(indices,list) or not indices or answer.get("other") is not None
                    or any(type(i) is not int or not 0 <= i < len(values[key]) for i in indices)
                    or len(set(indices)) != len(indices) or not q["multi"] and len(indices) != 1):
                return {"status":"invalid"}
            selected = [values[key][i] for i in indices]
            content[key] = selected if q["multi"] else selected[0]
        result = ({"outcome":{"outcome":"selected","optionId":content["permission"]}}
                  if "permission" in content else {"action":"accept","content":content})
        write({"jsonrpc":"2.0","id":ident,"result":result})
        del self.pending[revision]
        self.completed[revision] = answers
        if len(self.completed) > 64:
            del self.completed[next(iter(self.completed))]
        return {"status":"resolved"}


def resume_args(args):
    args = list(args)
    if "--session" not in args:
        return args, None
    if (len(args) < 2 or args[:-2] not in ([], ["--auto"])
            or args[-2] != "--session" or not re.fullmatch(r"session_[a-zA-Z0-9_-]{1,87}", args[-1])):
        raise ValueError("无效的 Kimi 会话 ID")
    return args[:-2], args[-1]


async def open_session(call, init, resume):
    params = {"cwd":os.getcwd(), "mcpServers":[]}
    if not resume:
        result = await call("session/new", params)
        return string(result["sessionId"], 160), result
    # session/resume avoids replaying a potentially enormous history. Never
    # silently start another conversation when the named one is unavailable.
    caps = init.get("agentCapabilities") or {}
    if isinstance((caps.get("sessionCapabilities") or {}).get("resume"), dict):
        method = "session/resume"
    elif caps.get("loadSession") is True:
        method = "session/load"
    else:
        raise ValueError("当前 Kimi ACP 不支持恢复原会话")
    result = await call(method, dict(params, sessionId=resume))
    if not isinstance(result, dict) or result.get("sessionId", resume) != resume:
        raise ValueError("Kimi ACP 恢复的会话不匹配")
    return resume, result


async def run(binary, *launch_args, owner=None, child_env=None):
    import readline
    launch_args, resume = resume_args(launch_args)
    owner = owner or Owner()
    pane, pid, path, listener = listener_paths(owner.provider)
    child = await asyncio.create_subprocess_exec(binary, *launch_args,"acp",stdin=asyncio.subprocess.PIPE,
                                                 stdout=asyncio.subprocess.PIPE,limit=MAX_FRAME,
                                                 env=dict(os.environ,KIMI_CODE_NO_AUTO_UPDATE="1") if owner.provider == "kimi" else child_env)
    def write(message):
        child.stdin.write(encode(message))
    turn = None
    completed_at = None
    switching_until = 0
    lines = asyncio.Queue()
    typing = threading.Event()

    async def prompt(text):
        nonlocal completed_at
        try:
            reply = await call("session/prompt",{"sessionId":owner.session,"prompt":[{"type":"text","text":text}]})
            if reply.get("stopReason") == "end_turn":
                completed_at = time.time()
        except (ValueError,OSError) as exc:
            if owner.provider == "agy":
                print("Antigravity 请求未完成，请检查登录或网络状态。",file=sys.stderr,flush=True)
            else:
                print(str(exc),file=sys.stderr,flush=True)
        finally:
            owner.pending.clear()
            if owner.provider == "agy":
                owner.revision += 1
            owner.emit("turn_done")
            print(flush=True)
            drain_queue()

    def start_prompt(text, source="terminal", client_id=None):
        # Single writer: every face enqueues; owner runs FIFO one turn
        # at a time. Returns status dict (submitted|queued|duplicate|busy).
        if owner.changing or not owner.session or time.monotonic() < switching_until:
            return {"status": "busy"}
        idle = turn is None or turn.done()
        result = owner.enqueue(source, text, client_id)
        if result["status"] == "queued":
            print(f"\n[{source}] {text}", flush=True)
            drain_queue()
            if idle and result["position"] == 1:
                result["status"] = "submitted"
        return result

    def drain_queue():
        nonlocal turn, completed_at
        current = asyncio.current_task()
        if turn is not None and not turn.done() and turn is not current or not owner.queue:
            return
        _source, text, _cid = owner.queue.pop(0)
        completed_at = None
        if owner.provider == "agy":
            owner.append("user", text)
        turn = asyncio.create_task(prompt(text))

    def owner_busy():
        return (not owner.session or bool(owner.pending) or turn is not None and not turn.done()
                or bool(readline.get_line_buffer()) or not lines.empty() or typing.is_set())

    async def serve(reader,writer):
        nonlocal switching_until
        try:
            peer(writer.get_extra_info("socket"))
            msg = json.loads(await asyncio.wait_for(reader.readline(),2))
            if msg.get("pane") == pane and foreground_owner(pid,os.getpid()):
                action = msg.get("action")
                if action == {"mode_status":True} or isinstance(action, dict) and "reserve_switch" in action:
                    busy = owner_busy()
                    result = {"session":owner.session, "status":"busy" if busy else "idle", "completed":completed_at}
                    if "reserve_switch" in action:
                        if action["reserve_switch"] != owner.session:
                            result = {"status":"stale"}
                        elif not busy:
                            switching_until = time.monotonic()+5
                elif owner.provider == "agy" and isinstance(action,dict) and ("models" in action or "set_model" in action):
                    result = await owner.model(call, action, turn is not None and not turn.done())
                elif owner.provider == "agy" and isinstance(action,dict) and "transcript" in action:
                    result = owner.page(action["transcript"], turn is not None and not turn.done(), action.get("known"))
                elif owner.provider == "agy" and action == {"binding":True}:
                    result = {"session":owner.session, "handoff":1}
                elif action == {"binding":True}:
                    state_dir = os.environ.get("KIMI_CODE_HOME") or Path.home()/".kimi-code"
                    result = {"session":owner.session,"home":str(Path(state_dir).resolve()),"handoff":1}
                elif isinstance(action, dict) and "handoff" in action:
                    result = deliver_handoff(owner, action, lambda text: start_prompt(text, "handoff"))
                elif isinstance(action,dict) and "events" in action:
                    result = owner.events_since(action.get("events"))
                elif action == {"cancel":True}:
                    owner.queue.clear(); owner.pending.clear()
                    owner.emit("cancelled", source="web")
                    write({"jsonrpc":"2.0","method":"session/cancel","params":{"sessionId":owner.session}})
                    result = {"status":"cancelled"}
                elif isinstance(action,dict) and "prompt" in action:
                    text = string(action["prompt"],100000)
                    if "room_session" in action and (owner.provider != "agy" or not owner.session
                                                     or action["room_session"] != owner.session):
                        result = {"status": "stale"}
                    elif "room_session" in action and owner_busy():
                        result = {"status": "busy"}
                    elif text.strip() == "/model":
                        result = {"status":"unsupported","detail":"此 ACP 会话使用 "+owner.label+" 配置的模型。交互式 /model 需要终端模式。"}
                    else:
                        result = start_prompt(text, action.get("source") or "web",
                                              action.get("client_id"))
                else:
                    result = owner.handle(action,write)
                await child.stdin.drain()
                writer.write(encode(result))
                await writer.drain()
        except (ValueError,OSError,KeyError,TypeError,AttributeError,asyncio.TimeoutError):
            pass
        finally:
            writer.close()

    pending = {}
    counter = 0
    async def call(method,params):
        nonlocal counter
        counter += 1
        ident = counter
        future = asyncio.get_running_loop().create_future()
        pending[ident] = future
        try:
            write({"jsonrpc":"2.0","id":ident,"method":method,"params":params})
            await child.stdin.drain()
            return await future
        finally:
            pending.pop(ident,None)

    async def messages():
        try:
            while line := await child.stdout.readline():
                msg = json.loads(line)
                method, ident = msg.get("method"), msg.get("id")
                if "method" not in msg:
                    future = pending.get(ident)
                    if future and not future.done():
                        if "error" in msg:
                            future.set_exception(ValueError(owner.label+" ACP: "+str(msg["error"].get("message","请求失败"))))
                        else:
                            future.set_result(msg["result"])
                elif ident is not None:
                    try:
                        owner.register(ident,method,msg["params"])
                        form = list(owner.pending.values())[-1][1]
                        lines = [f"\n{owner.label} 等待确认（Chat/手机/终端任一作答，先答生效）："]
                        for q in form["questions"]:
                            lines.append(q["title"])
                            lines += [f"  {i}. {c}" for i, c in enumerate(q["choices"], 1)]
                        lines.append("终端输入 /a <序号> 作答（多选/多题请用 Chat）。")
                        print("\n".join(lines), flush=True)
                    except (KeyError,TypeError,ValueError,AttributeError):
                        write({"jsonrpc":"2.0","id":ident,"error":{"code":-32602,"message":"Unsupported ACP request"}})
                elif method == "session/update" and (owner.session or owner.replaying) and msg["params"].get("sessionId") == (owner.session or owner.replaying):
                    update = msg["params"].get("update",{})
                    if owner.provider == "agy":
                        owner.update(update)
                        if owner.replaying:
                            continue
                    if update.get("sessionUpdate") in ("tool_call", "tool_call_update"):
                        title = update.get("title") or update.get("toolCallId") or "tool"
                        status = update.get("status") or ""
                        owner.emit("tool", title=str(title)[:200], status=str(status)[:40])
                        print(f"\n[tool] {title} {status}".rstrip(), flush=True)
                        continue
                    block = update.get("content") or {}
                    if not isinstance(block, dict):
                        continue
                    if update.get("sessionUpdate") == "agent_message_chunk" and block.get("type") == "text":
                        print("".join(c for c in block["text"] if c.isprintable() or c in "\n\t"),end="",flush=True)
        finally:
            owner.pending.clear()
            for future in pending.values():
                if not future.done():
                    future.set_exception(ConnectionError(owner.label+" ACP 已断开"))

    async def interact():
        init = await asyncio.wait_for(call("initialize",{"protocolVersion":1,
            "clientCapabilities":{"elicitation":{"form":{}}},"clientInfo":{"name":"tmuxweb","version":"1"}}),30)
        if init.get("protocolVersion") != 1:
            raise ValueError("不支持此 ACP 版本")
        opening = owner.open(call, init) if owner.provider == "agy" else open_session(call, init, resume)
        session_id, session = await asyncio.wait_for(opening,45)
        if resume:
            from tmuxweb import kimi_presence, hibernation
            profile = Path(os.environ.get("KIMI_CODE_HOME") or Path.home()/".kimi-code")
            live = kimi_presence.locate(profile.parent, os.getcwd(), child.pid)
            if not live or live[0] != session_id:
                raise ValueError("无法核对 Kimi 原会话")
            nonlocal completed_at
            completed_at = hibernation.last_clean_completion("kimi", live[1].parents[1]/"agents/main/wire.jsonl")
        if "--auto" in launch_args and not resume:
            # ACP creates its own session after the executable starts. Negotiate
            # the engine's permission mode before exposing it to the web client.
            modes = session.get("modes") or {}
            if modes.get("currentModeId") != "auto":
                if not any(m.get("id") == "auto" for m in modes.get("availableModes", [])):
                    raise ValueError("此 Kimi ACP 版本未提供自动模式，请选择终端界面")
                await asyncio.wait_for(call("session/set_mode", {"sessionId":session_id, "modeId":"auto"}), 15)
        owner.session = session_id
        if owner.provider == "agy":
            print("Antigravity 会话 ID "+session_id+"，退出后可用 agy --conversation "+session_id+" 续聊。",flush=True)
        print(owner.label+" Chat 已连接。可在 Chat 或此处输入消息，/exit 退出。",flush=True)
        loop = asyncio.get_running_loop()
        def read_input():
            while True:
                try:
                    value = input("› ")
                except (EOFError,OSError):
                    value = None
                typing.set()
                if loop.is_closed():
                    return
                loop.call_soon_threadsafe(lines.put_nowait,value)
                if value is None:
                    return
        threading.Thread(target=read_input,daemon=True).start()
        try:
            while True:
                line = await lines.get()
                typing.clear()
                if line is None or line.strip() == "/exit":
                    return
                if line.strip() == "/cancel":
                    owner.pending.clear()
                    write({"jsonrpc":"2.0","method":"session/cancel","params":{"sessionId":owner.session}})
                elif line.strip():
                    result = start_prompt(line, "terminal")
                    if result["status"] == "queued":
                        print(f"已排队（第 {result['position']} 位）。", flush=True)
                    elif result["status"] == "busy":
                        print(owner.label+" 队列已满或正在切换。",flush=True)
        finally:
            if turn and not turn.done():
                turn.cancel()

    jobs = []
    try:
        async with await asyncio.start_unix_server(serve,path=listener,limit=MAX_FRAME):
            path.symlink_to(listener.name)
            jobs = [asyncio.create_task(messages()),asyncio.create_task(interact())]
            done,_ = await asyncio.wait(jobs,return_when=asyncio.FIRST_COMPLETED)
            for task in done:
                task.result()
    finally:
        for task in jobs:
            task.cancel()
        await asyncio.gather(*jobs,return_exceptions=True)
        if path.is_symlink() and os.readlink(path) == listener.name:
            path.unlink(missing_ok=True)
        listener.unlink(missing_ok=True)
        if child.returncode is None:
            child.terminate()
            try:
                await asyncio.wait_for(child.wait(),3)
            except asyncio.TimeoutError:
                child.kill()
                await child.wait()


if __name__ == "__main__":
    asyncio.run(run(*sys.argv[1:]))
