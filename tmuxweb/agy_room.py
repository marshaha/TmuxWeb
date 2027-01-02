"""Room-only identity for an existing native Linux Antigravity TUI.

Do not infer a destination from cwd, history, a process name or a prompt.
The foreground CLI must itself hold the conversation's presence lock.
"""
from pathlib import Path
import os
import re

import relay


def _stat(proc):
    # comm can contain spaces or ')'. Fields after it start with state.
    return (proc / "stat").read_text().rsplit(")", 1)[1].split()


def _locked_session(proc, presence):
    if not re.fullmatch(r"agy(?:\.\d+\.old)?", Path(os.readlink(proc / "exe")).name):
        return ""
    matches = set()
    for n, fd in enumerate((proc / "fd").iterdir()):
        if n >= 512:
            return ""
        try:
            target = Path(os.readlink(fd))
            if target.parent != presence or not re.fullmatch(
                    r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}\.lock", target.name):
                continue
            info = (proc / "fdinfo" / fd.name).read_text()
            inode = target.stat().st_ino
            if re.search(rf"^lock:\s+\d+:\s+FLOCK\s+ADVISORY\s+WRITE\s+{proc.name}"
                         rf"\s+\S+:{inode} 0 EOF$", info, re.M) and fd.samefile(target):
                matches.add(target.stem)
        except (OSError, ValueError):
            continue  # The CLI opens/closes unrelated descriptors while we inspect.
    return matches.pop() if len(matches) == 1 else ""


def native_session(pid, *, proc_root=Path("/proc"), presence=None):
    """Inspect only this pane and immediate children. No transcript or ps scan."""
    if not re.fullmatch(r"[1-9]\d{0,9}", str(pid)):
        return ""
    presence = presence or Path.home() / ".gemini/antigravity-cli/presence"
    parent = proc_root / str(pid)
    try:
        root = _stat(parent)
        tty, foreground = root[4:6]
        if tty == "0" or root[3] != str(pid):
            return ""
        children = (parent / "task" / str(pid) / "children").read_text().split()
        if len(children) > 32:
            return ""
        sessions = []
        for child in [str(pid), *children]:
            proc = proc_root / child
            stat = _stat(proc)
            if (stat[0] in ("T", "t", "Z", "X") or stat[2:6] != [foreground, str(pid), tty, foreground]
                    or (proc != parent and stat[1] != str(pid)) or proc.stat().st_uid != os.getuid()):
                continue
            session = _locked_session(proc, presence)
            if session and _stat(proc)[19] == stat[19]:
                sessions.append(session)
        return sessions[0] if len(sessions) == 1 else ""
    except (OSError, ValueError, IndexError):
        return ""


def _frame(frame, pane_id, pid):
    """Require a matching tmux pane, live cursor and stable physical capture."""
    lines = frame.rstrip("\n").split("\n")
    if len(lines) < 6 or lines[0] != lines[-1]:
        return False
    meta = lines[0].split()
    if (len(meta) != 10 or meta[:2] != [pane_id, str(pid)]
            or meta[6:8] != ["1", "0"] or not all(
                re.fullmatch(r"\d{1,10}", m) for m in meta[2:6])):
        return False
    width, height, row = int(meta[2]), int(meta[3]), int(meta[5])
    if not (24 <= width <= 2000 and height == len(lines)-2 and 0 < row < height-2):
        return False
    return width, row, meta[4], [relay.strip_ansi(line).rstrip() for line in lines[1:-1]]


def empty_composer(frame, pane_id, pid):
    data = _frame(frame, pane_id, pid)
    if not data:
        return False
    width, row, x, screen = data
    return (x == "2" and screen[row] == ">" and screen[row-1] == screen[row+1] == "─"*width
            and screen[row+2].startswith("? for shortcuts")
            and not any(screen[row+3:]) and relay.classify(frame) != "busy")


def send(transport, pane, pid, session, text):
    """One paste, at most one Enter. Never clear a draft or retry blindly."""
    import secrets
    import time
    from contextlib import suppress

    def same():
        return transport.pane_pid(pane) == pid and native_session(pid) == session

    name = "tw-agy-" + secrets.token_hex(12)
    try:
        transport._run("load-buffer", "-b", name, "-", input_bytes=text.encode())
        if not empty_composer(transport.cursor_frame(pane), pane, pid) or not same():
            return False
        transport._run("paste-buffer", "-p", "-b", name, "-d", "-t", pane)
    finally:
        with suppress(RuntimeError):
            transport._run("delete-buffer", "-b", name)
    # The TUI wraps the envelope over several rows. Require a matching
    # composer, not merely the same words in a previous assistant response.
    for _ in range(10):
        time.sleep(.1)
        frame = transport.cursor_frame(pane)
        if pasted(frame, pane, pid, text):
            if not same() or relay.classify(frame.splitlines()[-2]) == "busy":
                return False
            transport._run("send-keys", "-t", pane, "C-m")
            # Slow redraws may still show the paste after Enter. Observe
            # without sending more keys, even if the outcome stays unclear.
            for delay in (.35, .2, .3):
                time.sleep(delay)
                after = transport.cursor_frame(pane)
                if not same():
                    return False
                if empty_composer(after, pane, pid) or (
                        _frame(after, pane, pid) and relay.classify(after) == "busy"
                        and not pasted(after, pane, pid, text)):
                    return True
            return False
    return False


def pasted(frame, pane, pid, text):
    data = _frame(frame, pane, pid)
    if not data:
        return False
    width, y, _, rows = data
    # Agy 1.6 hides the shortcut hint once input is present. The right
    # aligned mode/model status stays below the bottom separator.
    footer = rows[y+2]
    if (rows[y+1] != "─"*width or any(rows[y+3:])
            or not (footer.startswith("? for shortcuts")
                    or re.fullmatch(r" +\S.* · \S.*", footer))):
        return False
    start = next((i for i in range(y-1, -1, -1) if rows[i] == "─"*width), None)
    if start is None or not rows[start+1].startswith("> "):
        return False
    # Match the actual text, allowing whitespace to vanish only at physical
    # wraps. A long path can wrap mid-word without a separator.
    offset = 0
    for i in range(start+1, y+1):
        line = rows[i]
        if i > start+1 and not line.startswith("  "):
            return False
        part = line[2:]
        if not part or not text.startswith(part, offset):
            return False
        offset += len(part)
        while offset < len(text) and text[offset].isspace():
            offset += 1
    return offset == len(text)
