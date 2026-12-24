"""Bridge one live native Claude PermissionRequest to the existing Chat form API."""
import contextlib
import fcntl
import json
import os
from pathlib import Path
import secrets
import signal
import socket
import sqlite3
import subprocess
import sys
import time

if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parent))
import chat_ipc as ipc
from claude_chat import Owner, permission_fields
from plugins.agent.hooks.observe import record
from tmuxweb.hibernation import claude_registry


def matching_call(event, config):
    """PermissionRequest omits tool_use_id. Only bind a unique outstanding main-thread call."""
    sid = event["session_id"]
    path = Path(event["transcript_path"]).resolve()
    if (event.get("hook_event_name") != "PermissionRequest" or event.get("agent_id") is not None
            or event.get("tool_name") == "ExitPlanMode" or not event.get("prompt_id")
            or path.parent.parent != (config/"projects").resolve()
            or path.name != sid + ".jsonl" or not path.is_file()):
        return None
    with path.open("rb") as stream:
        end = stream.seek(0, 2)
        stream.seek(max(0, end-512*1024))
        if stream.tell():
            stream.readline()
        data = stream.read(512*1024)
    pending = {}
    for line in data.splitlines():
        row = json.loads(line)
        if row.get("sessionId") != sid or row.get("isSidechain"):
            continue
        kind = row.get("type")
        if kind not in ("user", "assistant"):
            continue
        blocks = (row.get("message") or {}).get("content")
        if kind == "user" and (not isinstance(blocks, list) or not any(
                b.get("type") == "tool_result" for b in blocks)):
            pending.clear()
        for block in blocks if isinstance(blocks, list) else []:
            if kind == "assistant" and block.get("type") == "tool_use":
                pending[block["id"]] = block
            elif kind == "user" and block.get("type") == "tool_result":
                pending.pop(block["tool_use_id"], None)
    matches = [key for key, call in pending.items() if call.get("name") == event["tool_name"]
               and json.dumps(call.get("input"), sort_keys=True) == json.dumps(event["tool_input"], sort_keys=True)]
    return matches[0] if len(matches) == 1 else None


def serve(event, pane, pid, path, listener):
    config = Path(os.environ.get("CLAUDE_CONFIG_DIR") or Path.home()/".claude").resolve()
    cli = ipc.claude_ancestor(pid, os.getpid())
    if not cli or config.name != ".claude":
        return
    sid = event["session_id"]
    def live():
        return (ipc.claude_ancestor(pid, os.getpid()) == cli and
                claude_registry(config.parent, cli) == {"session": sid, "status": "waiting"})
    # The registry and JSONL can be published just after Claude starts the hook.
    for _ in range(12):
        if live() and (call := matching_call(event, config)):
            break
        time.sleep(.08)
    else:
        return
    request = {"tool_name": event["tool_name"], "input": event["tool_input"], "tool_use_id": call}
    fields = permission_fields(request)
    owner = Owner()
    owner.session = sid
    rid = secrets.token_hex(16)
    question = request["tool_name"] == "AskUserQuestion"
    form = {"provider":"Claude Code", "kind":"question" if question else "approval",
            "request_id":rid, "revision":secrets.token_hex(32), "questions":fields}
    if len(ipc.encode(form)) > ipc.MAX_FORM:
        return
    owner.requests[rid] = form, request

    def notice(rows):
        with contextlib.suppress(sqlite3.Error, OSError):
            record(Path.home()/".config/tmuxweb-agent/interactions.sqlite3", pane, pid, "claude",
                   (sid, "", "managed-snapshot", "", rows), time.time())

    deadline = time.monotonic()+600
    with socket.socket(socket.AF_UNIX) as server:
        server.bind(str(listener))
        server.listen(4)
        server.settimeout(.6)
        path.symlink_to(listener.name)
        try:
            notice([("chat:"+rid, "需要回答问题" if question else "等待工具审批")])
            while time.monotonic() < deadline and live():
                try:
                    conn, _ = server.accept()
                except TimeoutError:
                    continue
                with conn:
                    conn.settimeout(1)
                    try:
                        ipc.peer(conn)
                        with conn.makefile("rb") as stream:
                            msg = json.loads(stream.readline(ipc.MAX_FORM))
                        action = msg["action"]
                        if msg["pane"] != pane or not live():
                            continue
                        if action is not None and (not isinstance(action, dict) or
                                set(action) != {"revision", "answers"} or matching_call(event, config) != call):
                            conn.sendall(ipc.encode({"status":"closed"}))
                            continue
                        frames = []
                        reply = owner.handle(action, frames.append)
                        if frames:
                            decision = frames[0]["response"]["response"]
                            decision.pop("toolUseID", None)
                            if not question:
                                decision.pop("updatedInput", None)
                            if not live():
                                return
                            print(json.dumps({"hookSpecificOutput":{"hookEventName":"PermissionRequest",
                                                                     "decision":decision}}), flush=True)
                            with contextlib.suppress(OSError):
                                conn.sendall(ipc.encode(reply))
                            return
                        conn.sendall(ipc.encode(reply))
                    except (OSError, ValueError, KeyError, TypeError):
                        continue
        finally:
            if path.is_symlink() and os.readlink(path) == listener.name:
                path.unlink(missing_ok=True)
            listener.unlink(missing_ok=True)
            notice([])


def main():
    os.umask(0o077)
    raw = sys.stdin.buffer.read(ipc.MAX_FORM+1)
    if len(raw) > ipc.MAX_FORM:
        return
    event = json.loads(raw)
    if not isinstance(event, dict) or event.get("hook_event_name") != "PermissionRequest":
        return
    # Only one active callback may advertise this pane. Never displace another request.
    pane, pid, path, listener = ipc.listener_paths("claude_hook")
    with path.with_suffix(".lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        if ipc.available(pid, "claude_hook"):
            return
        path.unlink(missing_ok=True)
        serve(event, pane, pid, path, listener)


if __name__ == "__main__":
    def stop(*_):
        raise SystemExit(0)
    signal.signal(signal.SIGTERM, stop)
    signal.signal(signal.SIGHUP, stop)
    # Empty stdout leaves the original prompt in the TUI.
    with contextlib.suppress(OSError, ValueError, KeyError, TypeError, AttributeError, IndexError,
                             subprocess.SubprocessError):
        main()
