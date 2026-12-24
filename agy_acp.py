"""Antigravity ACP adapter. History comes from authenticated ACP replay, never a cwd guess."""
import asyncio
from collections import OrderedDict, deque
import os
import re
import sys
import time
import threading

import chat_ipc

from chat_ipc import encode, string
from kimi_acp import Owner, run
from transcript_reader import ToolSteps
from tmuxweb.agy_gateway import gateway_models, launch_config


CONVERSATION = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,127}")
MAX_TEXT = 256 * 1024
MAX_PAGE = 2 * 1024 * 1024


# A cached reply can only be reused after the verified live owner acknowledges
# the same revision. Bound the total number of retained pages across all panes.
_pages = OrderedDict()
_lock = threading.Lock()


def transcript(pid, pane, limit):
    key = (pid, pane, limit)
    with _lock:
        previous = _pages.get(key)
    reply = chat_ipc.query(pid, pane, {"transcript":limit, "known":previous.get("mtime") if previous else None}, "agy")
    if previous and reply.get("unchanged") and reply.get("session_id") == previous["session_id"]:
        return dict(previous, waiting=reply["waiting"])
    if reply.get("provider") == "agy" and reply.get("session_id"):
        with _lock:
            _pages[key] = reply
            _pages.move_to_end(key)
            while len(_pages) > 4:
                _pages.popitem(last=False)
    return reply


def conversation(args):
    if not args:
        return None
    if len(args) != 2 or args[0] != "--conversation" or not CONVERSATION.fullmatch(args[1]):
        raise ValueError("Antigravity 结构化 Chat 只支持 --conversation 会话ID，留空新建")
    return args[1]


class Antigravity(Owner):
    provider = "agy"
    label = "Antigravity"

    def __init__(self, resume=None, *, default_model="", allowed_models=None):
        super().__init__()
        self.default_model = "" if resume else default_model
        self.allowed_models = allowed_models
        self.replaying = resume
        self.messages = deque()
        self.steps = ToolSteps()
        self.models = []
        self.current = ""
        self.changing = False
        self.revision = time.time_ns()
        self.size = 0
        self.dropped = False
        self.sequence = 0
        self.partial = None

    async def open(self, call, init):
        params = dict(cwd=os.getcwd(), mcpServers=[])
        if self.replaying:
            if not (init.get("agentCapabilities") or {}).get("loadSession"):
                raise ValueError("此版本的 agy 不支持载入历史")
            sid = self.replaying
            result = await call("session/load", dict(params, sessionId=sid))
            if not isinstance(result, dict) or result.get("sessionId", sid) != sid:
                raise ValueError("Antigravity 返回了其他会话")
            self.partial = self.replaying = None
        else:
            result = await call("session/new", params)
            sid = string(result["sessionId"], 128)
        if not CONVERSATION.fullmatch(sid):
            raise ValueError("无效的 Antigravity 会话 ID")
        catalog = result.get("models") or {}
        for item in (catalog.get("availableModels") or [])[:256]:
            identifier = item.get("modelId") if isinstance(item, dict) else None
            if (isinstance(identifier, str) and 0 < len(identifier) <= 80 and identifier.isprintable()
                    and (not self.allowed_models or identifier in self.allowed_models)
                    and identifier not in self.models):
                self.models.append(identifier)
        current = catalog.get("currentModelId")
        self.current = current if current in self.models else ""
        # agy ACP can select the first advertised model instead of the CLI default.
        if self.default_model in self.models and self.current != self.default_model:
            await asyncio.wait_for(call("session/set_model", dict(sessionId=sid, modelId=self.default_model)), 6)
            self.current = self.default_model
        return sid, result

    async def model(self, call, action, busy):
        if not self.session:
            return {"status":"busy"}
        if action == {"models":True}:
            return dict(provider=self.provider, provider_label=self.label, current=self.current,
                        presets=self.models, catalog_source="provider")
        model = action.get("set_model")
        if model not in self.models:
            return {"status":"invalid"}
        if busy or self.changing or self.pending:
            return {"status":"busy"}
        self.changing = True
        try:
            await asyncio.wait_for(call("session/set_model", dict(sessionId=self.session,modelId=model)), 6)
            self.current = model
            return {"status":"applied","model":model}
        except (ValueError, OSError, asyncio.TimeoutError):
            return {"status":"unconfirmed"}
        finally:
            self.changing = False

    def register(self, ident, method, params):
        super().register(ident, method, params)
        _, form, _ = next(reversed(self.pending.values()))
        form.update(provider=self.label, request_id=str(ident)[:160])

    def append(self, role, text, *, chunk=False):
        if not isinstance(text, str) or not text:
            return
        if not chunk or self.partial != role:
            self.sequence += 1
            self.messages.append(dict(id=f"agy-{self.sequence}", role=role, text="",
                                      timestamp=None if self.replaying else time.time()))
            if role == "user":
                self.steps.user()
        self.partial = role if chunk else None
        message = self.messages[-1]
        if message.get("truncated"):
            return
        # Bound both the retained transcript and the encoded IPC reply.
        available = MAX_TEXT - len(message["text"])
        delta = text[:available]
        if len(text) > available:
            delta += "\n…（内容过长，已截断）"
            message["truncated"] = True
        message["text"] += delta
        self.size += len(delta)
        while len(self.messages) > 500 or self.size > MAX_PAGE:
            self.dropped = True
            self.size -= len(self.messages.popleft()["text"])
        self.revision += 1

    def update(self, event):
        kind = event.get("sessionUpdate")
        block = event.get("content")
        if kind in ("agent_message_chunk","user_message_chunk"):
            if not isinstance(block,dict) or block.get("type") != "text":
                return
            if kind == "user_message_chunk" and not self.replaying:
                return  # live sends were already recorded by the owner
            self.append("user" if kind == "user_message_chunk" else "assistant", block.get("text"), chunk=True)
        elif kind in ("tool_call","tool_call_update"):
            key, stamp = event.get("toolCallId"), None if self.replaying else time.time()
            if kind == "tool_call":
                self.steps.call(key, event.get("kind") or "tool", stamp, event.get("rawInput"))
            if event.get("status") in ("completed","failed"):
                self.steps.result(key, event["status"] == "failed", stamp)
            self.revision += 1

    def page(self, limit, busy, known=None):
        if not self.session:
            return {"status":"connecting"}
        if known == str(self.revision):
            return {"unchanged":True, "session_id":self.session, "waiting":busy}
        budget, messages = MAX_PAGE, []
        for row in reversed(self.messages):
            if len(messages) >= max(1, min(int(limit),500)):
                break
            budget -= len(encode(row))
            if budget < 0:
                break
            messages.append(row)
        messages.reverse()
        return dict(provider=self.provider, session_id=self.session, mtime=str(self.revision),
                    messages=messages, **self.steps.attach(messages), waiting=busy,
                    has_more=self.dropped or len(messages)<len(self.messages))


if __name__ == "__main__":
    try:
        env, default = launch_config()
        owner = Antigravity(conversation(sys.argv[2:]), default_model=default,
                            allowed_models=gateway_models(env))
        asyncio.run(run(sys.argv[1], owner=owner, child_env=env))
    except (OSError, ValueError, asyncio.TimeoutError, KeyError):
        print("Antigravity ACP 未连接。请先在本机运行 agy 登录，并检查会话 ID。", file=sys.stderr)
        sys.exit(1)
