"""Locate Kimi Code 2.x sessions by live process. Also shipped verbatim over SSH."""
import json
from pathlib import Path
import re
import socket
import subprocess
import sys
import time


class NotReady(ValueError):
    """A native client is starting or switching between sessions."""


def processes(root):
    """Include Kimi's native worker below its launcher on macOS."""
    raw = subprocess.check_output(["ps", "-A", "-o", "pid=,ppid=,etime=,comm="],
                                  timeout=4, text=True, errors="replace")
    now = time.time_ns() / 1e9
    children, agents = {}, {}
    for line in raw.splitlines():
        fields = line.split(None, 3)
        if len(fields) != 4:
            continue
        pid, parent, elapsed, command = fields
        children.setdefault(parent, []).append(pid)
        if Path(command).name not in ("kimi", "kimi-code"):
            continue
        days, _, clock = elapsed.rpartition("-")
        if not re.fullmatch(r"\d+(?::\d+){1,2}", clock) or (days and not days.isdigit()):
            continue
        age = int(days or 0)*86400 + sum(v*int(t) for v,t in zip((1,60,3600),reversed(clock.split(":"))))
        agents[pid] = now-age
    pending, seen = [str(root)], set()
    while pending:
        pid = pending.pop()
        if pid in seen:
            continue
        seen.add(pid)
        pending.extend(children.get(pid, ()))
    return {pid: agents[pid] for pid in seen if pid in agents}


def locate(home, cwd, root):
    """Return (session id, marker path, worker pid), None for old clients.

    A conflict must not fall through to a title or newest-file guess.
    """
    if not root or not cwd:
        return None
    sessions = Path(home) / ".kimi-code/sessions"
    if not sessions.is_dir():
        return None
    workers = processes(root)
    if not workers:
        return None
    found = []
    for marker in sessions.glob("wd_*/session_*/presence/*.json"):
        pid = marker.name.partition("-")[0]
        if pid not in workers:
            continue
        folder = marker.parent.parent
        try:
            with marker.open("rb") as stream:
                entry = json.loads(stream.read(4096))
        except FileNotFoundError:
            continue  # concurrent session change
        if (not isinstance(entry, dict) or entry.get("hostname") != socket.gethostname() or str(entry.get("pid")) != pid
                or entry.get("version") != 1):
            continue
        try:
            started = int(entry.get("startedAt", 0)) / 1000
        except (TypeError, ValueError):
            continue
        if not workers[pid]-3 <= started <= time.time_ns()/1e9+3:
            continue
        sid = folder.name
        with (folder / "state.json").open("rb") as stream:
            meta = json.loads(stream.read(1024*1024))
        if (any(c in str(marker) for c in ("\n", "\r", "<::>"))
                or not re.fullmatch(r"session_[A-Za-z0-9_-]{1,87}", sid) or not isinstance(meta, dict) or meta.get("id") != sid
                or meta.get("cwd") != cwd or meta.get("archived") or marker.resolve() != marker
                or not (folder/"agents/main/wire.jsonl").is_file()):
            raise ValueError("Kimi 会话登记与当前目录或记录不符")
        found.append((sid, marker, pid))
    if len(found) > 1:
        raise ValueError("Kimi 窗格存在多个活跃会话")
    if not found and next(sessions.glob("wd_*/session_*/presence"), None):
        # A new TUI may be between sessions or still creating its first wire.
        raise NotReady("Kimi 正在连接会话，暂不显示同目录历史")
    return found[0] if found else None


if __name__ == "__main__":
    try:
        match = locate(Path.home(), sys.argv[1], sys.argv[2])
    except NotReady:
        sys.exit(3)
    if match:
        print(match[1])
