#!/usr/bin/env python3
"""TmuxWeb relay MCP server (stdio, no dependencies).

One install per agent CLI, one endpoint: every host TmuxWeb manages becomes
reachable from any machine. The agent gets four tools:

    list_agents    which agent panes exist, on which host, idle or busy
    ask_agent      ask one of them a question and wait for the reply
    send_agent     type into its pane without waiting
    read_agent     read its screen (or its structured transcript)

Environment:

    TMUXWEB_URL    http://127.0.0.1:8787 by default
    TMUXWEB_TOKEN  the server's TMUX_WEB_API_TOKEN (required for the
                   general relay tools; optional when only a twroom_
                   room grant is configured -- grant-only stdio then
                   exposes exactly the eight room tools plus
                   grant-scoped create_session)
    TMUXWEB_ROOM_GRANT  optional twroom_ room grant issued by the human
                   owner for this pane; enables the eight room tools and
                   grant-scoped create_session.  It is sent as a header,
                   never in a prompt, tool argument or log.  Changing it
                   requires an MCP reconnect (listChanged=false).

Register it with the agent CLI, e.g.:

    codex mcp add tmuxweb --env TMUXWEB_URL=http://robo:8787 \
        --env TMUXWEB_TOKEN=... -- python3 /path/to/mcp_relay.py

    claude mcp add -s user tmuxweb --env ... -- python3 /path/to/mcp_relay.py

Check an install without an agent in the loop:

    TMUXWEB_URL=... TMUXWEB_TOKEN=... python3 mcp_relay.py --selftest
"""
from __future__ import annotations

import argparse
import base64
import hashlib
import io
import json
import os
import re
import subprocess
import sys
import time
import urllib.parse
from pathlib import Path
from typing import Any, BinaryIO

_CALLER_PANE: str | None = None

from relay_client import RelayError, base_url, request, request_raw, token

# MCP 文件传输走浏览器同款分块协议（见 web/assets/uploads.js）：一块 1MB，
# 每块 90s 超时（Cloudflare 单请求 100s 上限之内）、失败退避重试、409 按服务
# 端已有的字节数对齐续传。之前是整文件一次 PUT：慢链路上 120s 先断，断了从
# 头再传，64MB 文件在 40KB/s 下理论上永远传不完。
SEND_CHUNK = 1024 * 1024
SEND_CHUNK_MIN = 256 * 1024
SEND_CHUNK_TIMEOUT = 90.0
SEND_CHUNK_RETRIES = 3

PROTOCOL_VERSION = "2025-06-18"
EXECUTOR_INSTRUCTIONS = (
    "For a Relay task, use its request_id and private receipt with task_finish once. "
    "Success requires exit_code=0 and reply or artifact + sha256. Failure/cancellation needs the original error "
    "and exit_code. The server probes liveness. task_heartbeat is optional, never run a heartbeat loop. "
    "For marker-only requests or when task_finish is unavailable, reply on one line with the supplied TMUXWEB_REPLY_ marker followed by a JSON string or structured result. "
    "Use send_file for external artifacts and send_agent for separate reports. Copy target, caller, chat_id "
    "and in_reply_to from the originating envelope. Never echo a receipt or expose a file server."
)
SERVER_NAME = "tmuxweb-relay"
try:
    SERVER_VERSION = Path(__file__).with_name("VERSION").read_text(encoding="ascii").strip()
except OSError:
    SERVER_VERSION = "unknown"  # standalone script outside a numbered release
DEFAULT_ASK_TIMEOUT = 240


def pane_path(target: str, suffix: str = "") -> str:
    return f"/api/panes/{urllib.parse.quote(str(target), safe='')}{suffix}"


def file_notice(path: str, size: int, note: str) -> str:
    message = f"[file] {path} ({size} bytes)"
    return f"{message} — {note}" if note else message


def upload_progress(receipt: dict, offset: int, count: int, total: int) -> int:
    """Only a final receipt with the expected byte count confirms delivery."""
    if isinstance(receipt, dict):
        if (receipt.get("status") == "uploaded" and receipt.get("size") == total
                and receipt.get("path") and offset + count == total):
            return total
        next_offset = receipt.get("offset")
        if (receipt.get("status") == "partial" and type(next_offset) is int
                and offset < next_offset == offset + count < total):
            return next_offset
    raise RelayError("upload returned an incomplete or inconsistent receipt")


def resume_offset(value: int | None, total: int, conflicts: int) -> int:
    if type(value) is not int or not 0 <= value < total or conflicts > SEND_CHUNK_RETRIES:
        raise RelayError("upload could not reconcile the receiver's offset")
    return value


SHARE_TOOLS = {
    "list_shared_chats": "List imported chat links and their IDs. Scope w allows messages, r allows reading, empty is browser only.",
    "read_shared_chat": "Read the latest messages of one imported share by its ID.",
    "send_shared_chat": "Send a chat message to a writable imported share by ID. Read the conversation to follow replies; do not automatically resend.",
}


PROJECT_TOOLS = {
    "list_projects": "List project names (including empty projects) and their pane memberships.",
    "create_project": "Create an empty project. Existing names are reused.",
    "join_project": "Add the caller's pane to a project, keeping its other memberships.",
    "leave_project": "Remove the caller's pane from one project.",
    "remove_project_member": "Remove the specified target pane from one project.",
}


def project_listing(snapshot):
    members = {name: [] for name in snapshot["names"]}
    for pane, names in snapshot["memberships"].items():
        for name in names:
            members[name].append(pane)
    return {"projects": [{"name": name, "members": sorted(panes)} for name, panes in members.items()]}


def local_relay_url():
    return urllib.parse.urlsplit(base_url()).hostname in ("localhost", "127.0.0.1", "::1")


# Pane numbers belong to the receiving console; raw tmux IDs may include up
# to two host IDs (a federated child can publish an SSH host of its own).
CALLER_PATTERN = (r"^(?:(?:[a-f0-9]{16}~){0,2}%[0-9]+|[#@]?[1-9][0-9]{0,4}|"
                  r"@?[a-zA-Z][a-zA-Z0-9]{1,15}[#:/][1-9][0-9]{0,4})$")
CALLER_HINT = "请用 list_agents 确认发送窗格，填写 caller，例如 #32 或 old#32。"


def checked_caller(value):
    if not isinstance(value, str) or len(value) > 64 or not re.fullmatch(CALLER_PATTERN, value):
        raise ValueError("caller 缺失或格式无效。" + CALLER_HINT)
    return value


def wants_result(arguments):
    value = arguments.get("return_result", False)
    if type(value) is not bool:
        raise ValueError("return_result must be a JSON boolean")
    if value and arguments.get("submit", True) is not True:
        raise ValueError("return_result requires submit=true")
    return value


def project_target(name, arguments):
    field = "target" if name == "remove_project_member" else "caller"
    value = arguments.get(field)
    if field == "caller":
        return checked_caller(value)
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{field} is required; use a host-scoped pane ID or numbered handle")
    return value.strip()


# Exactly eight room tools.  Identity comes from the twroom_ grant
# (TMUXWEB_ROOM_GRANT here, Bearer on /mcp), never from caller: caller
# only names a target and, when supplied on a room tool, must match the
# grant's member.  There is no room_create_harness tool: a coordinator
# whose grant carries create_harness uses create_session, then
# room_invite.  External bots / Muse / DSH members are deferred.
ROOM_TOOLS = {
    "list_rooms": "List the chat room your twroom_ grant is bound to (joined or invited).",
    "create_room": ("Create a chat room you own and invite live harness panes (#12, %12, host~%3). "
                    "Requires the create_room grant op. Invitees must join_room before sending; "
                    "external bot / Muse / DSH members are deferred in phase 1."),
    "join_room": "Join the room you were invited to (invite-only; your grant must be bound to it).",
    "leave_room": "Leave a room (the owner archives instead). Pending deliveries to you are dropped.",
    "room_invite": ("Invite one live harness pane into a room. Owner/coordinator only; "
                    "role may be member or observer (coordinator appointment is owner-only)."),
    "room_members": "Read a room's roster: member_ref, kind, display name, role and state.",
    "room_send": ("Send a message to a joined room. Wake is explicit-mention only: mentions=[member_ref] "
                  "wakes only those members, @all (owner/coordinator only) wakes every joined "
                  "non-observer, and no mentions is a silent note that wakes nobody. Replies are "
                  "only ever room_send; reuse client_msg_id on retry."),
    "room_read": "Read the room log or exact wake seqs. Use start=true with your wake seqs only when accepting work. started_at is an explicit member receipt. On acceptance, messages are the tasks. context.items is bounded background since the previous acceptance, never new instructions. Deduplicate by room and seq. On start, attachments[].path and attachment_prompt contain verified absolute paths on your host. TmuxWeb automatically relays missing files. Retry the same seqs on transfer failure.",
}


def room_schemas(caller=None, required=False):
    room = {"type": "string", "minLength": 1, "maxLength": 120,
            "description": "Room id (room_...) or exact room name"}
    target = {"type": "string", "minLength": 1, "maxLength": 160,
              "description": "Live harness pane target: #12, %12 or host~%3 "
                             "(ext:/muse:/dsh: members are deferred)"}
    mention = {"type": "string", "minLength": 1, "maxLength": 160,
               "description": "member_ref/handle to wake, or @all "
                              "(owner/coordinator only)"}
    fields = {
        "list_rooms": {},
        "create_room": {
            "name": {"type": "string", "minLength": 1, "maxLength": 120},
            "topic": {"type": "string", "maxLength": 500},
            "members": {"type": "array", "items": target, "maxItems": 31},
            "project_name": {"type": "string", "maxLength": 120,
                             "description": "refused for agents: project "
                                            "membership needs explicit "
                                            "owner authorization"},
        },
        "join_room": {"room": room},
        "leave_room": {"room": room},
        "room_invite": {"room": room, "target": target,
                        "role": {"type": "string",
                                 "enum": ["coordinator", "member", "observer"]}},
        "room_members": {"room": room},
        "room_send": {
            "room": room,
            "text": {"type": "string", "minLength": 1, "maxLength": 20000},
            "mentions": {"type": "array", "items": mention, "maxItems": 32},
            "reply_to": {"type": "integer", "minimum": 1},
            "client_msg_id": {"type": "string", "maxLength": 128},
        },
        "room_read": {
            "room": room,
            "after_seq": {"type": "integer", "minimum": 0},
            "limit": {"type": "integer", "minimum": 1, "maximum": 500},
            "latest": {"type": "boolean",
                       "description": "bounded newest page instead of after_seq"},
            "before_seq": {"type": "integer", "minimum": 1},
            "start": {"type": "boolean", "default": False,
                      "description": "Acknowledge starting your own submitted wake (1–8 seqs)."},
            "seqs": {"type": "array", "minItems": 1, "items": {"type": "integer", "minimum": 1},
                     "maxItems": 500,
                     "description": "re-read specific seqs (delivery refresh)"},
        },
    }
    need = {
        "list_rooms": [], "create_room": ["name"], "join_room": ["room"],
        "leave_room": ["room"], "room_invite": ["room", "target"],
        "room_members": ["room"], "room_send": ["room", "text"],
        "room_read": ["room"],
    }
    # caller is accepted for compatibility but is never identity on room
    # tools: when present it must match the grant's member.
    room_caller = {"type": "string", "maxLength": 64, "pattern": CALLER_PATTERN,
                   "description": "Optional; must match the twroom_ grant's "
                                  "member. Identity comes from the grant."}
    result = []
    for name, description in ROOM_TOOLS.items():
        properties = dict(fields[name], caller=room_caller)
        result.append({"name": name, "description": description, "inputSchema": {
            "type": "object", "properties": properties,
            "required": list(need[name]), "additionalProperties": False}})
    return result


HANDOFF_TOOLS = {
    "handoff_context": "Read the goal, excerpt and last tool statuses from your delivered handoff.",
    "handoff_search": "Find literal text in your frozen handoff. Use the result index as handoff_read offset.",
    "handoff_read": "Read the frozen history, oldest first. Repeat with next.offset and next.char until next is null.",
}


def handoff_schemas(caller=None, required=False):
    result = []
    for name, description in HANDOFF_TOOLS.items():
        fields = {"grant":{"type":"string","pattern":"^thx_[a-f0-9]{48}$"}}
        need = ["grant"]
        if caller:
            fields["caller"] = caller
            if required:
                need.append("caller")
        if name != "handoff_context":
            fields["offset"] = {"type":"integer","minimum":0}
            fields["limit"] = {"type":"integer","minimum":1,"maximum":30}
        if name == "handoff_read":
            fields["char"] = {"type":"integer","minimum":0}
        if name == "handoff_search":
            fields["query"] = {"type":"string","minLength":1,"maxLength":160}
            need.append("query")
        result.append({"name":name,"description":description,"inputSchema":{
            "type":"object","properties":fields,"required":need,"additionalProperties":False}})
    return result


class RelayTools:
    """The tools themselves, kept free of protocol details so they stay testable."""

    def list_agents(self, arguments: dict) -> dict:
        peers = request("/api/relay/peers")["peers"]
        if not arguments.get("include_non_agents", False):
            peers = [peer for peer in peers if peer.get("provider")]
        return {"agents": [
            {
                "target": peer["id"],
                # 短编号：跨主机统一，人/agent 之间可以直接说 "#12"
                "number": peer.get("number"),
                # 服务端给的 handle 已经带联邦前缀（child#12）；没有就退回 #N
                **({"search_aliases": peer["search_aliases"]} if peer.get("search_aliases") else {}),
                "handle": peer.get("handle") or (f"#{peer['number']}" if peer.get("number") else peer["id"]),
                "host": peer.get("host_name") or peer.get("host_id"),
                "session": (peer.get("target") or "").split(":")[0],
                "window": peer.get("target"),
                "provider": peer.get("provider"),
                "status": peer.get("status"),
                "path": peer.get("path"),
                "title": peer.get("title"),
            }
            for peer in peers
        ]}

    def caller_pane(self) -> str:
        """Which tmux pane is this MCP client running inside?

        The server records parent→child edges, so it needs the caller's pane, and
        the only place that knows it is here: our own process tree. Walk up from
        this process until a pid matches a pane's `pane_pid`. Cached — a pane does
        not change under a running client, and this runs on every ask.
        """
        global _CALLER_PANE
        if _CALLER_PANE is not None:
            return _CALLER_PANE
        try:
            completed = subprocess.run(
                ["tmux", "list-panes", "-a", "-F", "#{pane_id}\t#{pane_pid}"],
                capture_output=True, text=True, timeout=5, check=False)
        except (OSError, subprocess.SubprocessError):
            return ""
        owners = {}
        for line in completed.stdout.splitlines():
            pane, _, pid = line.partition("\t")
            if pane and pid.strip().isdigit():
                owners[int(pid)] = pane
        pid = os.getpid()
        for _ in range(64):                     # 深度上限，防 /proc 数据异常时死循环
            if pid in owners:
                _CALLER_PANE = owners[pid]
                return _CALLER_PANE
            try:
                stat = Path(f"/proc/{pid}/stat").read_text()
            except OSError:
                break
            # comm 可能带空格/括号，ppid 是右括号后的第二个字段
            try:
                pid = int(stat.rsplit(")", 1)[1].split()[1])
            except (IndexError, ValueError):
                break
            if pid <= 1:
                break
        return ""

    def message_caller(self, arguments):
        configured = os.environ.get("TMUXWEB_CALLER")
        if configured is not None:
            bound = checked_caller(configured)
            if "caller" in arguments and checked_caller(arguments["caller"]) != bound:
                raise ValueError("caller 与此 stdio 客户端绑定的 TMUXWEB_CALLER 不一致，请省略 caller。")
            return bound
        if "caller" in arguments:
            return checked_caller(arguments["caller"])
        return checked_caller(self.caller_pane() if local_relay_url() else None)

    def ask_agent(self, arguments: dict) -> dict:
        target = self._target(arguments)
        question = self._text(arguments, "question", limit=20_000)
        timeout = int(arguments.get("timeout") or DEFAULT_ASK_TIMEOUT)
        timeout = max(5, min(timeout, 600))
        result = request("/api/relay/ask", {
            **{k: arguments[k] for k in ("request_id", "max_wait") if k in arguments},
            "target": target,
            "question": question,
            "timeout": timeout,
            "force": bool(arguments.get("force", False)),
            "source": arguments.get("source") or "mcp",
            "caller": self.message_caller(arguments), "require_caller": True,
        }, timeout=timeout + 30)
        if result.get("request_id"):
            return result
        return {"target": target, "reply": result.get("reply", ""), "pane": result.get("pane")}

    def send_agent(self, arguments: dict) -> dict:
        target = self._target(arguments)
        text = self._text(arguments, "text", limit=20_000)
        body = {"target": target, "text": text, "submit": bool(arguments.get("submit", True))}
        returning = wants_result(arguments)
        for key in ("chat_id", "in_reply_to"):
            if key in arguments:
                body[key] = arguments[key]
        body.update(caller=self.message_caller(arguments), require_caller=True)
        if returning or arguments.get("delegate") is True:
            body["delegate"] = True
        if returning:
            body.update(return_result=True, agent_only=True)
        result = request("/api/relay/message", body)
        # The server reports whether the paste actually left the prompt box;
        # an old server without the field is treated as submitted, as before.
        submitted = bool(result.get("submitted", True))
        return {"return_result": returning,
                **({"return_state": result.get("return_state", "unconfirmed")} if returning else {}),
                **({"call": result["call"]} if result.get("call") else {}), "target": target, "sent": submitted, "submitted": submitted,
                "pane": result.get("pane"), "retrying": bool(result.get("retrying", False)),
                "status": result.get("status", "sent" if submitted else "pasted_not_submitted")}

    def _resolve_host(self, value: str) -> str:
        """Accept a host id, a host name or "localhost" - names are friendlier."""
        wanted = (value or "").strip()
        if wanted in ("", "localhost"):
            return "localhost"
        try:
            hosts = request("/api/hosts").get("hosts", [])
        except RelayError:
            return wanted
        for host in hosts:
            if wanted in (host.get("id"), (host.get("name") or "")):
                return host.get("id") or wanted
        for host in hosts:
            if (host.get("name") or "").lower() == wanted.lower():
                return host.get("id") or wanted
        return wanted

    def run_command(self, arguments: dict) -> dict:
        """跑一条命令、拿 stdout/stderr/退出码 —— 远程调试的主流工具。

        比"抢一个 shell pane、敲命令、读屏、再猜输出"快一个数量级：一次调用一个结果。
        本机和远端都行（远端走已配置的 SSH/跳板机）。
        """
        command = self._text(arguments, "command", limit=20000)
        timeout = int(arguments.get("timeout") or 60)
        payload = {
            "command": command,
            "cwd": str(arguments.get("cwd") or ""),
            "timeout": max(1, min(timeout, 600)),
            "max_output": max(1000, min(int(arguments.get("max_output") or 200000), 2000000)),
        }
        host = str(arguments.get("host") or "").strip()
        if host and host != "localhost":
            resolved = self._resolve_host(host)
            if resolved != "localhost":
                payload["host"] = resolved
        return request("/api/exec", payload, timeout=payload["timeout"] + 30)

    def create_session(self, arguments: dict) -> dict:
        """Start a tmux session, optionally already running an agent.

        With TMUXWEB_ROOM_GRANT set this is the coordinator harness path:
        the grant rides in a header (never an argument/prompt) and the
        server enforces the create_harness op, room harness limits and
        no-privilege rules -- agent_args/full_access/trust_workspace and
        bot creation are refused locally and server-side.
        """
        grant = os.environ.get("TMUXWEB_ROOM_GRANT") or ""
        if grant:
            for field in ("agent_args", "full_access", "trust_workspace",
                          "bot_name", "inherit_skills", "inherit_mcp"):
                if arguments.get(field):
                    raise ValueError(
                        f"{field} is not permitted on grant-scoped "
                        "create_session (no arbitrary args / privilege "
                        "escalation / automatic trust)")
        elif any(arguments.get(field) for field in
                 ("full_access", "trust_workspace")):
            raise ValueError("full_access/trust_workspace are not available "
                             "on the MCP create_session surface")
        name = self._text(arguments, "name", limit=64)
        host = self._resolve_host(str(arguments.get("host") or "localhost"))
        payload = {
            "host": host,
            "name": name,
            "path": str(arguments.get("path") or ""),
            "create_dir": bool(arguments.get("create_dir", True)),
        }
        if arguments.get("bot_id"):
            payload["bot_id"] = str(arguments["bot_id"])
        if arguments.get("interface_mode"):
            payload["interface_mode"] = str(arguments["interface_mode"])
        if arguments.get("idempotency_key"):
            payload["idempotency_key"] = str(arguments["idempotency_key"])
        agent = str(arguments.get("agent") or "").strip()
        if agent or payload.get("bot_id"):
            if agent:
                payload["agent"] = agent
            if not grant:
                payload["agent_args"] = str(arguments.get("agent_args") or "")
            payload["keep_open"] = bool(arguments.get("keep_open", True))
            if arguments.get("structured_chat") is True:
                payload["structured_chat"] = True
            if arguments.get("kimi_chat") is True:
                payload["kimi_chat"] = True
        extra = {"headers": {"X-Tmuxweb-Room-Grant": grant}} if grant else {}
        result = request("/api/sessions", payload, timeout=120, **extra)
        session = result.get("session") or {}
        panes = result.get("panes") or []
        pane_id = panes[0].get("id") if panes else None
        number = panes[0].get("number") if panes else None
        if pane_id and not number and not (
                grant and not (os.environ.get("TMUXWEB_TOKEN")
                               or os.environ.get("TMUX_WEB_API_TOKEN"))):
            # 新会话的编号在 peers 里分配，顺手带回去，方便 agent 之间用 #N 指代
            # (grant-only stdio has no token for /api/relay/peers; the
            # create response already carries number/handle)
            try:
                for peer in request("/api/relay/peers").get("peers", []):
                    if peer.get("id") == pane_id:
                        number = peer.get("number")
                        break
            except RelayError:
                number = None
        return {
            "host": result.get("host", host),
            "session": session.get("session", name),
            "path": session.get("path", payload["path"]),
            "created_dir": session.get("created_dir", False),
            "command": session.get("command", ""),
            "pane": pane_id,
            "number": number,
            "handle": (panes[0].get("handle") if panes else None)
            or (f"#{number}" if number else pane_id),
            "duplicate": bool(result.get("duplicate")),
            **({"idempotency_key": result["idempotency_key"]}
               if result.get("idempotency_key") else {}),
        }

    def kill_session(self, arguments: dict) -> dict:
        """Close a pane, or a whole session.

        ``pane`` kills just that pane (the session stays if other panes are left);
        ``session`` closes everything.  A session with several panes should be
        trimmed with ``pane`` rather than nuked.
        """
        pane = str(arguments.get("pane") or "").strip()
        if pane:
            result = request(f"/api/panes/{urllib.parse.quote(pane, safe='')}",
                             method="DELETE", timeout=60)
            return {"scope": "pane", "pane": result.get("pane", pane),
                    "session": result.get("session", ""),
                    "session_alive": result.get("session_alive", False), "killed": True}
        name = self._text(arguments, "session", limit=64)
        host = self._resolve_host(str(arguments.get("host") or "localhost"))
        result = request(f"/api/sessions/{urllib.parse.quote(name, safe='')}"
                         f"?host={urllib.parse.quote(host, safe='')}",
                         method="DELETE", timeout=60)
        return {"scope": "session", "host": result.get("host", host),
                "session": result.get("session", name), "killed": True}

    def send_file(self, arguments: dict) -> dict:
        """Copy a file into the target pane's ``upload_files/``.

        Two ways to supply the bytes: a local ``path`` (read off this
        machine's disk, streamed 1MB at a time, never read whole into
        memory) or base64 ``content`` (already in memory, as the
        server-side /mcp endpoint receives it). When both are given,
        ``content`` wins — the same rule the server-side /mcp applies.

        Cross-host by design: the bytes travel through the console (the only
        thing both hosts can reach), land next to the target's working directory,
        and the target is told the absolute path - it never needs a mount or an
        ssh key of its own.

        Chunked like the browser uploader: each chunk is a PUT with
        ``total``/``offset``/``token``, and a dropped chunk is retried or
        resumed from the offset the server reports with 409.
        """
        target = self._target(arguments)
        content = arguments.get("content")
        data: bytes | None = None
        source = ""
        if content is not None:
            try:
                data = base64.b64decode(str(content), validate=True)
            except ValueError:
                raise ValueError("content is not valid base64")
            name = str(arguments.get("name") or "").strip()
            if not name:
                raise ValueError("name is required with content")
            if "/" in name or "\\" in name or name in {".", ".."}:
                raise ValueError("invalid file name: %s" % name)
            limit = int(os.environ.get("TMUXWEB_SEND_FILE_MAX") or 64 * 1024 * 1024)
            size = len(data)
            if size > limit:
                raise ValueError("file is %d bytes, over the %d limit" % (size, limit))
            # 和服务端 /mcp 的 content 分支同一条 tag 算法：同一份字节、同一个
            # 名字，两边算出同一个 .part，换边重试也能续上。
            tag = "mc" + hashlib.sha1(
                ("%s:%d:%s" % (name, size, hashlib.sha256(data).hexdigest())
                 ).encode()).hexdigest()[:16]
        else:
            source = str(arguments.get("path") or "").strip()
            if not source:
                raise ValueError(
                    "path or content is required (a local file path, or base64 file bytes)")
            if not os.path.isfile(source):
                raise ValueError("no such file: %s" % source)
            name = str(arguments.get("name") or "").strip() or os.path.basename(source)
            if not name or "/" in name or "\\" in name or name in {".", ".."}:
                raise ValueError("invalid file name: %s" % name)
            limit = int(os.environ.get("TMUXWEB_SEND_FILE_MAX") or 64 * 1024 * 1024)
            stat = os.stat(source)
            size = stat.st_size
            if size > limit:
                raise ValueError("file is %d bytes, over the %d limit" % (size, limit))
            # token 只认字母数字/-/_：取文件身份的哈希，同一份文件重试能找回同一个
            # .part 续传，换了内容（mtime 变了）就不会错续到旧文件上。
            tag = "mc" + hashlib.sha1(
                ("%s:%d:%d" % (name, size, stat.st_mtime_ns)).encode()).hexdigest()[:16]
        if "chat_id" in arguments or "in_reply_to" in arguments:
            if not arguments.get("chat_id") or not arguments.get("in_reply_to"):
                raise ValueError("Bot file replies require chat_id and in_reply_to")
            query = urllib.parse.urlencode(dict(
                target=target, caller=self.message_caller(arguments), chat_id=arguments["chat_id"],
                in_reply_to=arguments["in_reply_to"], name=name, notify=arguments.get("notify", True)))
            url = "/api/relay/bot-files?" + query
            if data is not None:
                return request_raw(url, data)
            with open(source, "rb") as stream:
                return request_raw(url, stream)
        directory = ""
        try:
            peers = request("/api/relay/peers").get("peers", [])
            for peer in peers:
                if target in (peer.get("id"), peer.get("handle"), str(peer.get("number"))):
                    base = peer.get("path") or ""
                    if base:
                        directory = base.rstrip("/") + "/upload_files"
                    break
        except RelayError:
            directory = ""
        if size == 0:
            query = urllib.parse.urlencode({"name": name, **({"dir": directory} if directory else {})})
            result = request_raw(pane_path(target, f"/files/upload?{query}"), b"",
                                 timeout=SEND_CHUNK_TIMEOUT)
            upload_progress(result, 0, 0, 0)
        elif data is not None:
            result = self._send_file_chunked(target, name, directory,
                                             io.BytesIO(data), size, tag, name)
        else:
            with open(source, "rb") as handle:
                result = self._send_file_chunked(target, name, directory,
                                                 handle, size, tag, source)
        note = str(arguments.get("note") or "").strip()
        sent = False
        if arguments.get("notify", True):
            try:
                # Automated upload notices can also originate outside any pane.
                notice = {"target": target, "submit": True, "text": file_notice(result.get("path") or name, size, note)}
                caller = os.environ.get("TMUXWEB_CALLER") or (self.caller_pane() if local_relay_url() else "")
                if caller:
                    notice.update(caller=checked_caller(caller), require_caller=True)
                sent = request("/api/relay/message", notice).get("submitted", True)
            except (RelayError, ValueError):
                sent = False
        return {"target": target, "path": result.get("path"), "size": result.get("size", size),
                "notified": sent}

    def _send_file_chunked(self, target: str, name: str, directory: str,
                           handle: BinaryIO, size: int, tag: str,
                           source_label: str) -> dict:
        """PUT the bytes 1MB at a time; returns the server's final response.

        ``handle`` is any seekable binary stream (a file opened off disk, or
        a BytesIO over base64-decoded content); ``source_label`` only names
        the source in the shrink error.
        """
        offset = 0
        chunk_size = SEND_CHUNK
        attempts = 0
        conflicts = 0
        result: dict = {}
        while offset < size:
            handle.seek(offset)
            count = min(chunk_size, size - offset)
            data = handle.read(count)
            if len(data) != count:
                raise RelayError("file shrank while uploading: %s" % source_label)
            query = urllib.parse.urlencode({
                "name": name, **({"dir": directory} if directory else {}),
                "offset": str(offset), "total": str(size), "token": tag,
            })
            try:
                result = request_raw(pane_path(target, f"/files/upload?{query}"), data,
                                     timeout=SEND_CHUNK_TIMEOUT)
            except RelayError as exc:
                if exc.status == 409 and exc.offset is not None:
                    # 对面已经有的字节和我们的预期不一致：从它那里接着传
                    conflicts += 1
                    offset = resume_offset(exc.offset, size, conflicts)
                    attempts = 0
                    continue
                if exc.status == 0:
                    # 连不上 console（URLError）：同一块退避重试，不从头再来
                    attempts += 1
                    if attempts > SEND_CHUNK_RETRIES:
                        raise
                    chunk_size = max(SEND_CHUNK_MIN, chunk_size // 2)
                    time.sleep(0.5 * attempts)
                    continue
                raise
            except (TimeoutError, OSError) as exc:
                # 慢链路上一块没能在 90s 内发完：块减半再试，而不是整个文件重来
                attempts += 1
                if attempts > SEND_CHUNK_RETRIES:
                    raise RelayError("upload stalled: %s" % exc) from exc
                chunk_size = max(SEND_CHUNK_MIN, chunk_size // 2)
                time.sleep(0.5 * attempts)
                continue
            attempts = 0
            offset = upload_progress(result, offset, len(data), size)
        return result

    def read_agent(self, arguments: dict) -> dict:
        target = self._target(arguments)
        if arguments.get("transcript"):
            limit = max(1, min(int(arguments.get("limit") or 50), 300))
            result = request(pane_path(target, f"/transcript?limit={limit}"))
            return {"target": target, "provider": result.get("provider"),
                    "session": result.get("session_id"), "messages": result.get("messages", [])}
        history = max(10, min(int(arguments.get("lines") or 80), 5000))
        result = request(pane_path(target, f"/capture?history={history}"))
        return {"target": target, "content": result.get("content", "")}

    def publish_home_card(self, arguments: dict) -> dict:
        """Put a card on the Home board so a human can see it at /home."""
        title = self._text(arguments, "title", limit=200)
        body = str(arguments.get("body") or "")[:20_000]
        pane = str(arguments.get("pane") or "").strip()
        if "pane" not in arguments:
            pane = os.getenv("TMUXWEB_CALLER") or (self.caller_pane() if local_relay_url() else "")
        kind = str(arguments.get("kind") or "note").strip() or "note"
        result = request("/api/home/cards", {"title": title, "body": body, "pane": pane, "kind": kind})
        return {"card": result, "visible_at": "/home"}

    def list_remote_hosts(self, arguments: dict) -> dict:
        hosts = request("/api/remote-hosts").get("hosts", [])
        return {"hosts": [
            {"id": host.get("id"), "name": host.get("name"), "hostname": host.get("hostname"),
             "port": host.get("port"), "username": host.get("username"),
             "auth_type": host.get("auth_type"), "jump_host_id": host.get("jump_host_id") or "",
             "jump_spec": host.get("jump_spec") or "",
             "fingerprint": host.get("fingerprint") or ""}
            for host in hosts
        ]}

    def add_remote_host(self, arguments: dict) -> dict:
        """Register an SSH host (optionally behind a jump host)."""
        payload = {
            "name": self._text(arguments, "name", limit=64),
            "hostname": self._text(arguments, "hostname", limit=255),
            "username": self._text(arguments, "username", limit=64),
            "port": int(arguments.get("port") or 22),
            "auth_type": str(arguments.get("auth_type") or "agent").strip() or "agent",
            "credential": str(arguments.get("credential") or ""),
            "jump_host_id": str(arguments.get("jump_host") or "").strip(),
            "jump_spec": str(arguments.get("jump") or "").strip(),
            "verify": bool(arguments.get("verify", True)),
        }
        result = request("/api/remote-hosts", payload, timeout=90)
        return {"host": {key: result.get(key) for key in
                         ("id", "name", "hostname", "port", "username", "auth_type", "jump_host_id",
                          "jump_spec")},
                "note": "the console sidebar picks it up on its next refresh"}

    def remove_remote_host(self, arguments: dict) -> dict:
        host_id = self._text(arguments, "id", limit=64)
        request(f"/api/remote-hosts/{host_id}", method="DELETE")
        return {"id": host_id, "removed": True}

    def list_home(self, arguments: dict) -> dict:
        limit = max(1, min(int(arguments.get("limit") or 20), 60))
        query = urllib.parse.urlencode({"listing":limit, "pane":str(arguments.get("pane") or "").strip()})
        board = request("/api/home?" + query)
        board["cards"] = board.get("cards", [])[:limit]
        board["favorites"] = board.get("favorites", [])[:limit]
        return board

    def remove_home_card(self, arguments: dict) -> dict:
        card_id = self._text(arguments, "id", limit=64)
        request(f"/api/home/cards/{card_id}", method="DELETE")
        return {"id": card_id, "removed": True}

    # ---------------------------------------------------------------- helpers
    @staticmethod
    def _target(arguments: dict) -> str:
        value = str(arguments.get("target") or "").strip()
        if not value:
            raise ValueError("target is required, e.g. \"%12\" or \"<host_id>~%3\" (see list_agents)")
        return value

    @staticmethod
    def _text(arguments: dict, field: str, *, limit: int) -> str:
        value = str(arguments.get(field) or "").strip()
        if not value:
            raise ValueError(f"{field} must not be empty")
        if len(value) > limit:
            raise ValueError(f"{field} is longer than {limit} characters")
        return value

    def dispatch(self, name: str, arguments: dict) -> Any:
        grant = os.environ.get("TMUXWEB_ROOM_GRANT") or ""
        has_token = bool(os.environ.get("TMUXWEB_TOKEN")
                         or os.environ.get("TMUX_WEB_API_TOKEN"))
        if grant and not has_token and name not in ROOM_TOOLS \
                and name != "create_session":
            raise ValueError(
                "grant-only stdio permits exactly the eight room tools "
                "plus grant-scoped create_session; configure "
                "TMUXWEB_TOKEN for the general relay tools")
        if name in ROOM_TOOLS:
            grant = os.environ.get("TMUXWEB_ROOM_GRANT") or ""
            if not grant:
                raise ValueError(
                    "room tools require a twroom_ grant: the owner issues "
                    "one per room/member and it is configured as "
                    "TMUXWEB_ROOM_GRANT in this MCP client's environment "
                    "(never in a prompt); reconnect the MCP client after "
                    "configuring it (listChanged=false). The shared server "
                    "token and caller do not authorize room tools.")
            args = {k: v for k, v in (arguments or {}).items() if k != "caller"}
            payload = {"tool": name, "arguments": args}
            if (arguments or {}).get("caller"):
                payload["caller"] = arguments["caller"]
            return request("/api/relay/rooms", payload,
                           headers={"X-Tmuxweb-Room-Grant": grant})
        if name == "task_create":
            return request("/api/relay/tasks", dict(arguments, caller=self.message_caller(arguments),
                                                    require_caller=True, source="mcp"))
        if name in ("task_status", "task_heartbeat", "task_finish"):
            args = dict(arguments)
            rid = args.pop("request_id", "")
            if not re.fullmatch("[a-zA-Z0-9_-]{1,80}", rid):
                raise ValueError("Invalid request_id")
            path = "/api/relay/tasks/" + rid
            return request(path) if name == "task_status" else request(path + "/" + name[5:], args)
        if name in HANDOFF_TOOLS:
            bound = os.getenv("TMUXWEB_CALLER") or (self.caller_pane() if local_relay_url() else "")
            if bound and arguments.get("caller", bound) != bound:
                raise ValueError("caller 与此客户端绑定不一致")
            return request("/api/chat/handoff/query", {"name":name, "arguments":dict(
                arguments, caller=checked_caller(bound or arguments.get("caller")))})
        if name == "list_shared_chats":
            return request("/api/imported-chats")
        if name in ("read_shared_chat", "send_shared_chat"):
            chat_id = arguments.get("id", "")
            if not isinstance(chat_id, str) or len(chat_id) != 24 or any(c not in "0123456789abcdef" for c in chat_id):
                raise ValueError("invalid imported chat ID")
            path = "/api/imported-chats/" + chat_id + "/messages"
            return request(path, {"text": arguments.get("text")}) if name == "send_shared_chat" else request(path)
        if name in PROJECT_TOOLS:
            if name == "list_projects":
                return project_listing(request("/api/pane-projects"))
            project = arguments.get("project")
            if name == "create_project":
                return request("/api/pane-projects", {"project": project})
            if name in ("join_project", "leave_project"):
                arguments = dict(arguments, caller=self.message_caller(arguments))
            target = project_target(name, arguments)
            change = "add" if name == "join_project" else "remove"
            return request(pane_path(target, "/projects"), {change: [project]}, method="PATCH")
        if name == "request_file_review":
            return request("/api/relay/file-reviews", {k: arguments.get(k) for k in ("target","requester","operation","path")})
        if name == "relay_tasks":
            from urllib.parse import urlencode
            pane = str(arguments.get("pane") or self.caller_pane() or "")
            if not pane:
                raise ValueError("pane is required")
            if not arguments.get("stage"):
                return request("/api/relay/tasks?" + urlencode({"pane": pane}))
            task_id = str(arguments.get("id") or "")
            if len(task_id) != 12 or any(c not in "0123456789abcdef" for c in task_id):
                raise ValueError("invalid task id")
            return request("/api/relay/tasks/" + task_id, {"pane":pane, "stage":arguments["stage"],
                                                          "result":arguments.get("result", "")})
        handlers = {
            "list_agents": self.list_agents,
            "ask_agent": self.ask_agent,
            "send_agent": self.send_agent,
            "read_agent": self.read_agent,
            "send_file": self.send_file,
            "run_command": self.run_command,
            "create_session": self.create_session,
            "kill_session": self.kill_session,
            "publish_home_card": self.publish_home_card,
            "list_remote_hosts": self.list_remote_hosts,
            "add_remote_host": self.add_remote_host,
            "remove_remote_host": self.remove_remote_host,
            "list_home": self.list_home,
            "remove_home_card": self.remove_home_card,
        }
        handler = handlers.get(name)
        if handler is None:
            raise ValueError(f"unknown tool: {name}")
        return handler(arguments or {})


def tool_schemas(*, require_project_caller=False, require_relay_caller=False, shared=True, room_grant=False) -> list[dict]:
    """The tool catalogue, shared with the server-side /mcp endpoint."""
    target = {"type": "string", "description": "pane target from list_agents, e.g. \"%12\" or \"<host_id>~%3\""}
    caller = {"type": "string", "maxLength": 64, "pattern": CALLER_PATTERN,
              "description": "Your own pane as listed by list_agents, e.g. #32 or old#32. "
                             "Shared HTTP clients must supply it; pane-local stdio can infer it."}
    projects = []
    for name, description in PROJECT_TOOLS.items():
        properties = {} if name == "list_projects" else {"project": {"type": "string", "minLength": 1, "maxLength": 64}}
        required = list(properties)
        if name in ("join_project", "leave_project"):
            if require_project_caller:
                required.append("caller")
            properties["caller"] = caller
        if name == "remove_project_member":
            properties["target"] = target
            required.append("target")
        projects.append({"name": name, "description": description, "inputSchema": {
            "type": "object", "properties": properties, "required": required, "additionalProperties": False}})
    if room_grant:
        projects.extend(room_schemas())
    if shared:
        projects.extend(handoff_schemas(caller, require_relay_caller))
        for name, description in SHARE_TOOLS.items():
            fields = {} if name == "list_shared_chats" else {"id": {"type": "string", "pattern": "^[a-f0-9]{24}$"}}
            if name == "send_shared_chat":
                fields["text"] = {"type": "string", "minLength": 1, "maxLength": 20000}
            projects.append({"name": name, "description": description, "inputSchema": {
                "type": "object", "properties": fields, "required": list(fields), "additionalProperties": False}})
    request_id = {"type":"string", "pattern":"^[a-zA-Z0-9_-]{1,80}$"}
    receipt = {"type":"string", "pattern":"^[0-9a-f]{24}$", "description":"Executor receipt in the task prompt"}
    def job(name, description, fields, required):
        return {"name":name, "description":description, "inputSchema":{
            "type":"object", "properties":dict(request_id=request_id, **fields),
            "required":required, "additionalProperties":False}}
    projects.extend([
        job("task_create", "Queue a durable agent pane task. Reuse request_id on retry.",
            dict(target=target, caller=caller, question={"type":"string","minLength":1,"maxLength":20000}),
            ["target","question"] + (["caller"] if require_relay_caller else [])),
        job("task_status", "Read queue_position (1 is head), blocking_reason, probe_state, probed_at, last_active_at, reply/error and artifact SHA-256. Poll the same ID while still_running.",
            {}, ["request_id"]),
        job("task_heartbeat", "Optional explicit acceptance or progress signal. Server probes liveness automatically.",
            dict(receipt=receipt), ["request_id","receipt"]),
        job("task_finish", "Executor writes immutable result. Include reply or artifact + sha256 for success, raw error otherwise.",
            dict(receipt=receipt, status={"type":"string","enum":["succeeded","failed","cancelled"]},
                 exit_code={"type":"integer","minimum":-2147483648,"maximum":4294967295},
                 reply={"oneOf":[{"type":"string","maxLength":100000},{"type":"object"},{"type":"array"}]},
                 sha256={"type":"string","pattern":"^[A-Fa-f0-9]{64}$"},
                 **{k:{"type":"string","maxLength":v} for k,v in
                    (("error",500000),("artifact",4096),("status_file",4096),("notes",8192))}),
            ["request_id","receipt","status","exit_code"]),
    ])
    tools = projects + [
        {
            "name": "list_agents",
            "description": ("List agent panes across every host this TmuxWeb server manages: each carries `handle` "
                            "(a short `#12`, also accepted as `@12`, you can pass to the other tools), `target` (the host-scoped pane id), "
                            "the host, the CLI and whether it is idle or busy."),
            "inputSchema": {
                "type": "object",
                "properties": {"include_non_agents": {"type": "boolean", "default": False}},
                "additionalProperties": False,
            },
        },
        {
            "name": "ask_agent",
            "description": ("Ask another agent (on this or any other host) a question and return its answer. "
                            "Busy targets queue. Poll task_status by request_id while still_running. "
                            "An external bot question goes to its bot-wide inbox. Its client selects the main chat."),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "target": target,
                    "question": {"type": "string", "minLength": 1, "maxLength": 20000},
                    "caller": caller,
                    "request_id": request_id, "max_wait": {"type":"integer","minimum":0,"maximum":600},
                    "timeout": {"type": "integer", "minimum": 5, "maximum": 600, "default": DEFAULT_ASK_TIMEOUT},
                    "force": {"type": "boolean", "default": False,
                              "description": "send even when the pane does not look idle"},
                },
                "required": ["target", "question"] + (["caller"] if require_relay_caller else []),
                "additionalProperties": False,
            },
        },
        {
            "name": "request_file_review",
            "description": "Ask the destination server's user to review a file read/write request. Metadata only. Acknowledgement requests manual handling and grants no file access. Poll relay_tasks for the result.",
            "inputSchema": {"type":"object","properties":{"target":target,"requester":{"type":"string","maxLength":80},
                "operation":{"enum":["read","write"]},"path":{"type":"string","maxLength":1024}},
                "required":["target","requester","operation","path"],"additionalProperties":False},
        },
        {
            "name": "relay_tasks",
            "description": "List delegated tasks for a pane, or explicitly report work on a received task. A final report requires a result.",
            "inputSchema": {"type":"object", "properties":{
                "pane":target, "id":{"type":"string"}, "stage":{"enum":["working","delivered","failed"]},
                "result":{"type":"string","maxLength":16000}}, "required":["pane"], "additionalProperties":False},
        },
        {
            "name": "send_agent",
            "description": ("Send a notification or assign work asynchronously. For assignments that need a "
                            "completion report, set return_result=true and identify the caller. New messages to "
                            "an external bot go to its bot-wide inbox, with no automatic chat selection. "
                            "For task reports supply the original chat_id and in_reply_to. Never retry an "
                            "unmatched report as a new message."),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "target": target,
                    "text": {"type": "string", "minLength": 1, "maxLength": 20000},
                    "caller": caller,
                    "in_reply_to": {"type": "string", "pattern": "^[A-Za-z0-9_-]{8,80}$",
                                    "description": "For a separate message back to an external bot, copy its original request_id and include chat_id. Prefer task_finish for queued tasks."},
                    "chat_id": {"type": "string", "pattern": "^[A-Za-z0-9_.:-]{1,128}$",
                                "description": "Exact external bot sidechat ID from the originating task. Requires in_reply_to."},
                    "submit": {"type": "boolean", "default": True},
                    "return_result": {"type": "boolean", "default": False,
                                      "description": "True: track the task and deliver its final result to the caller’s original agent session. Requires caller (local stdio can infer it) and submit=true. False or omitted: no automatic reply."},
                    "delegate": {"type": "boolean", "description": "Track this assignment through explicit delivery. Requires caller and submit."},
                },
                "required": ["target", "text"] + (["caller"] if require_relay_caller else []),
                "additionalProperties": False,
            },
        },
        {
            "name": "run_command",
            "description": ("Run a shell command and get stdout/stderr/exit code in one call - local or on any "
                            "managed host (SSH/jump chain included). This is how to debug efficiently: run the "
                            "tests, git, restart a service, tail a log, without taking over an interactive pane. "
                            "Exit 124 means the timeout hit; `truncated` means output was cut at max_output."),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "command": {"type": "string", "minLength": 1, "maxLength": 20000,
                                "description": "shell command, run through `bash -lc`"},
                    "host": {"type": "string",
                             "description": "host id or name from list_remote_hosts; omit for this machine"},
                    "cwd": {"type": "string", "description": "working directory (default: the server's root)"},
                    "timeout": {"type": "integer", "minimum": 1, "maximum": 600, "default": 60},
                    "max_output": {"type": "integer", "minimum": 1000, "maximum": 2000000,
                                   "default": 200000},
                },
                "required": ["command"],
                "additionalProperties": False,
            },
        },
        {
            "name": "create_session",
            "description": ("Start a new tmux session on any managed host, optionally already running a "
                            "coding agent (hermes/claude/codex/kimi/... as installed on that host). "
                            "A missing working directory is created. Use list_agents to see which "
                            "agents a host has."),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "name": {"type": "string", "minLength": 1, "maxLength": 64,
                             "description": "session name ([A-Za-z0-9][A-Za-z0-9_.-]*)"},
                    "host": {"type": "string", "description": "host id or name, default localhost"},
                    "path": {"type": "string", "description": "working directory (created when missing)"},
                    "agent": {"type": "string", "description": "start this agent instead of a shell"},
                    "agent_args": {"type": "string", "description": "extra arguments for the agent (refused on grant-scoped create_session)"},
                    "bot_id": {"type": "string", "maxLength": 24, "description": "open a Bot chat of this existing internal Bot, bound to the new pane"},
                    "interface_mode": {"type": "string", "enum": ["native", "structured"], "description": "one-off interface override for the new harness session"},
                    "idempotency_key": {"type": "string", "maxLength": 128, "description": "reuse on retry: the same key returns the same pane instead of creating another session"},
                    "create_dir": {"type": "boolean", "default": True},
                    "structured_chat": {"type":"boolean", "description":"Start a local Linux Claude Code or Kimi session with live Chat callbacks."},
                    "kimi_chat": {"type":"boolean", "description":"Start a new local Linux Kimi Chat over ACP; leave agent_args empty."},
                    "keep_open": {"type": "boolean", "default": True,
                                  "description": "keep the pane alive if the agent exits immediately"},
                },
                "required": ["name"],
                "additionalProperties": False,
            },
        },
        {
            "name": "kill_session",
            "description": ("Close a tmux pane or a whole session. Pass `pane` to close just that pane "
                            "(the session survives if it has other panes) - that is the polite option "
                            "when a session has several windows. Pass `session` to close everything in "
                            "it. Ask the agent to finish first either way."),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "pane": {"type": "string", "description": "pane to close, e.g. #125 or host~%12"},
                    "session": {"type": "string", "maxLength": 64,
                                "description": "session to close (all of its panes)"},
                    "host": {"type": "string", "description": "host id or name, used with session"},
                },
                "anyOf": [{"required": ["pane"]}, {"required": ["session"]}],
                "additionalProperties": False,
            },
        },
        {
            "name": "send_file",
            "description": ("Copy a file from this machine into another agent's working directory "
                            "(its upload_files/ folder) and tell that agent the absolute path. "
                            "Works across hosts: the bytes go through the console, so the two "
                            "machines need no shared mount and no ssh trust between them. "
                            "Supply the bytes as a local `path` (read by the stdio relay) or as "
                            "base64 `content` (accepted on both sides; the only form the "
                            "server-side /mcp endpoint accepts, since it cannot see the caller's "
                            "disk). When both are given, `content` wins. For an external bot task, "
                            "target ext:<bot> or its #number and supply caller, chat_id and in_reply_to "
                            "(original request_id). Publishes a private artifact; never start a file server."),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "target": target,
                    "caller": {"type": "string", "pattern": CALLER_PATTERN},
                    "chat_id": {"type": "string", "description": "Original bot chat ID for a task file."},
                    "in_reply_to": {"type": "string", "description": "Original bot task request_id."},
                    "path": {"type": "string",
                             "description": "local file to send (absolute path, read by the stdio "
                                            "relay; rejected by the server-side /mcp)"},
                    "content": {"type": "string",
                                "description": "base64 file bytes (accepted on both sides)"},
                    "name": {"type": "string", "description": "name at the destination (default: the same basename)"},
                    "note": {"type": "string", "description": "text to send along with the file"},
                    "notify": {"type": "boolean", "default": True,
                               "description": "send a file_ready mailbox notice for a bot, or a one-line notice for a pane"},
                },
                "required": ["target"],
                "anyOf": [{"required": ["path"]}, {"required": ["content"]}],
                "additionalProperties": False,
            },
        },
        {
            "name": "list_remote_hosts",
            "description": ("List the SSH hosts this TmuxWeb server knows: id, name, address, auth type and the jump host it "
                            "dials through. Credentials are never returned."),
            "inputSchema": {"type": "object", "properties": {}, "additionalProperties": False},
        },
        {
            "name": "add_remote_host",
            "description": ("Register an SSH host so its tmux panes show up in the console, optionally through a jump host. "
                            "Defaults to auth_type=agent (your local ssh agent key), so no secret needs to be passed. "
                            "verify=true fails when the host cannot be reached, verify=false stores it anyway."),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "name": {"type": "string", "minLength": 1, "maxLength": 64},
                    "hostname": {"type": "string", "minLength": 1, "maxLength": 255},
                    "username": {"type": "string", "minLength": 1, "maxLength": 64},
                    "port": {"type": "integer", "minimum": 1, "maximum": 65535, "default": 22},
                    "auth_type": {"type": "string", "enum": ["agent", "password", "key"], "default": "agent"},
                    "credential": {"type": "string", "maxLength": 100000,
                                   "description": "password or private key text; omit for auth_type=agent"},
                    "jump_host": {"type": "string",
                                  "description": "id of another saved host to dial through (see list_remote_hosts)"},
                    "jump": {"type": "string",
                             "description": "or type a jump host as user@host:port; it reuses this host's credential"},
                    "verify": {"type": "boolean", "default": True},
                },
                "required": ["name", "hostname", "username"],
                "additionalProperties": False,
            },
        },
        {
            "name": "remove_remote_host",
            "description": "Forget a saved SSH host by id; hosts that jumped through it fall back to a direct connection.",
            "inputSchema": {
                "type": "object",
                "properties": {"id": {"type": "string", "minLength": 1, "maxLength": 64}},
                "required": ["id"],
                "additionalProperties": False,
            },
        },
        {
            "name": "publish_home_card",
            "description": ("Publish a card to the TmuxWeb Home board (/home) so the human sees your result without opening this pane. "
                            "Use it for a finished summary, a decision that needs attention, or a link worth keeping."),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "title": {"type": "string", "minLength": 1, "maxLength": 200},
                    "body": {"type": "string", "maxLength": 20000,
                             "description": ("markdown - rendered on the card (bold, lists, code, links, "
                                             "tables). Use - [x] and - [ ] for progress. Set pane to group updates by project. Clicking opens the "
                                             "full text, so lead with the conclusion")},
                    "pane": {"type": "string", "description": "optional pane target this card belongs to, e.g. \"%12\""},
                    "kind": {"type": "string", "enum": ["note", "result", "alert", "link"], "default": "note"},
                },
                "required": ["title"],
                "additionalProperties": False,
            },
        },
        {
            "name": "list_home",
            "description": "List published Home cards by active project/session and recent MCP relay calls. Pass pane to scope to one session.",
            "inputSchema": {
                "type": "object",
                "properties": {"pane": {"type":"string","description":"Optional pane ID or #number"},
                               "limit": {"type": "integer", "minimum": 1, "maximum": 60, "default": 20}},
                "additionalProperties": False,
            },
        },
        {
            "name": "remove_home_card",
            "description": "Remove a card you published from the Home board by its id.",
            "inputSchema": {
                "type": "object",
                "properties": {"id": {"type": "string", "minLength": 1, "maxLength": 64}},
                "required": ["id"],
                "additionalProperties": False,
            },
        },
        {
            "name": "read_agent",
            "description": ("Read another agent's pane: plain screen text by default, or its structured transcript "
                            "(messages with roles) when transcript=true."),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "target": target,
                    "lines": {"type": "integer", "minimum": 10, "maximum": 5000, "default": 80},
                    "transcript": {"type": "boolean", "default": False},
                    "limit": {"type": "integer", "minimum": 1, "maximum": 300, "default": 50},
                },
                "required": ["target"],
                "additionalProperties": False,
            },
        },
    ]

    for tool in tools:
        schema = tool["inputSchema"]
        if tool["name"] in ("send_agent", "send_file"):
            schema["dependentRequired"] = {"chat_id":["in_reply_to"], "in_reply_to":["chat_id"]}
            schema["properties"]["chat_id"]["pattern"] = "^[A-Za-z0-9_.:-]{1,128}$"
            schema["properties"]["in_reply_to"]["pattern"] = "^[A-Za-z0-9_-]{8,80}$"
        if tool["name"] == "task_finish":
            schema["dependentRequired"] = {"artifact":["sha256"], "sha256":["artifact"]}
    return tools


_TOOL_SCHEMAS: list[dict] = tool_schemas()


def grant_tool_schemas() -> list[dict]:
    """Pure twroom_ surface: exactly the eight room-specific tools
    plus the existing create_session (joined owner/coordinator with
    the create_harness op only; enforced server-side)."""
    create = next(schema for schema in tool_schemas(shared=False)
                  if schema["name"] == "create_session")
    create = dict(create, description=(
        "Create a harness session for this room (joined owner/"
        "coordinator with the create_harness grant op only), then "
        "room_invite it. Room harness limits apply; agent_args/"
        "full_access/trust_workspace/bot_name are refused. Reuse "
        "idempotency_key on retry."))
    schema = create["inputSchema"]
    schema["required"] = list(dict.fromkeys([*schema["required"], "idempotency_key"]))
    schema["properties"]["idempotency_key"]["pattern"] = r"^[A-Za-z0-9_.:-]{1,128}$"
    return room_schemas() + [create]


# The three tools the server also runs in-process (PR #46) report REST
# failures with the HTTP status prefixed ("409: ..."); the other tools
# report the bare message. This mirrors tmux_web.py's mcp_http_error,
# which only those three branches use — ask_agent/read_agent errors stay
# bare on both sides (see test_busy_pane_errors_keep_the_pane_tail).
_STATUS_PREFIXED_TOOLS = frozenset({"create_session", "kill_session", "send_file"})


class MCPServer:
    def __init__(self, tools: RelayTools):
        self.tools = tools

    def _tools(self) -> list[dict]:
        grant = bool(os.environ.get("TMUXWEB_ROOM_GRANT"))
        has_token = bool(os.environ.get("TMUXWEB_TOKEN")
                         or os.environ.get("TMUX_WEB_API_TOKEN"))
        if grant and not has_token:
            return grant_tool_schemas()
        needs_caller = not local_relay_url() and not os.environ.get("TMUXWEB_CALLER")
        return tool_schemas(require_project_caller=needs_caller,
                            require_relay_caller=needs_caller,
                            room_grant=grant)

    @staticmethod
    def _result(payload: object, *, is_error: bool = False) -> dict:
        text = payload if isinstance(payload, str) else json.dumps(payload, ensure_ascii=False)
        return {"content": [{"type": "text", "text": text}], "isError": is_error}

    def handle(self, request_payload: dict) -> dict | None:
        request_id = request_payload.get("id")
        method = request_payload.get("method")
        if request_id is None:
            return None
        try:
            if method == "initialize":
                result = {
                    "protocolVersion": PROTOCOL_VERSION,
                    "capabilities": {"tools": {"listChanged": False}},
                    "serverInfo": {"name": SERVER_NAME, "version": SERVER_VERSION},
                }
                if any(t["name"] == "task_finish" for t in self._tools()):
                    result["instructions"] = EXECUTOR_INSTRUCTIONS
            elif method == "ping":
                result = {}
            elif method == "tools/list":
                result = {"tools": self._tools()}
            elif method == "tools/call":
                params = request_payload.get("params") or {}
                payload = self.tools.dispatch(str(params.get("name") or ""), params.get("arguments") or {})
                result = self._result(payload)
            else:
                return {"jsonrpc": "2.0", "id": request_id,
                        "error": {"code": -32601, "message": "Method not found"}}
            return {"jsonrpc": "2.0", "id": request_id, "result": result}
        except (ValueError, KeyError, TypeError) as exc:
            if method == "tools/call":
                return {"jsonrpc": "2.0", "id": request_id,
                        "result": self._result({"error": str(exc)}, is_error=True)}
            return {"jsonrpc": "2.0", "id": request_id, "error": {"code": -32602, "message": str(exc)}}
        except RelayError as exc:
            text = str(exc)
            tool_name = str(((request_payload.get("params") or {}).get("name") or ""))
            if tool_name in _STATUS_PREFIXED_TOOLS and 400 <= (exc.status or 0) < 600:
                text = "%s: %s" % (exc.status, text)
            detail: dict[str, Any] = {"error": text}
            if getattr(exc, "tail", ""):
                detail["pane_tail"] = exc.tail
            return {"jsonrpc": "2.0", "id": request_id, "result": self._result(detail, is_error=True)}

    def serve(self, source: BinaryIO, sink: BinaryIO) -> None:
        for raw_line in source:
            if not raw_line.strip():
                continue
            try:
                payload = json.loads(raw_line)
                response = self.handle(payload)
            except (json.JSONDecodeError, UnicodeDecodeError) as exc:
                response = {"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": str(exc)}}
            if response is not None:
                sink.write((json.dumps(response, ensure_ascii=False, separators=(",", ":")) + "\n").encode())
                sink.flush()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="TmuxWeb relay MCP server (stdio)")
    parser.add_argument("--selftest", action="store_true",
                        help="print the server URL and the agents it can see, then exit")
    args = parser.parse_args(argv)
    if args.selftest:
        print(f"server: {base_url()}  token: {'set' if token() else 'missing'}")
        try:
            agents = RelayTools().list_agents({})["agents"]
        except RelayError as exc:
            print(f"error: {exc}", file=sys.stderr)
            return 1
        for agent in agents:
            print(f"  {agent['target']:<24} {agent['status']:<8} {str(agent['provider'] or '-'):<8} "
                  f"{agent['host']:<16} {agent['title']}")
        print(f"{len(agents)} agent pane(s)")
        return 0
    token()  # fail loudly at startup instead of on the first tool call
    MCPServer(RelayTools()).serve(sys.stdin.buffer, sys.stdout.buffer)
    return 0


if __name__ == "__main__":
    sys.exit(main())
