"""Identify a foreground harness started with an interpreter on Linux.

Only inspect argv entry points in the terminal's foreground process group. A
prompt, process title or argument mentioning an agent cannot supply identity.
"""
from __future__ import annotations

import hashlib
from pathlib import Path
import re

RUNTIME = re.compile(r"node(?:js)?|bun|python(?:3(?:\.\d+)?)?")
NODE_SCRIPTS = {
    "hermes": ("/hermes-agent/ui-tui/dist/entry.js",),
    "claude": ("/@anthropic-ai/claude-code/cli.js",),
    "codex": ("/@openai/codex/bin/codex.js",),
    "gemini": ("/@google/gemini-cli/dist/index.js",),
    "opencode": ("/opencode-ai/bin/opencode",),
}
PYTHON_BIN = {"hermes":"hermes", "kimi":"kimi"}


def program(exe, argv):
    if not RUNTIME.fullmatch(exe) or len(argv) < 2:
        return None
    if exe.startswith("python"):
        args = list(argv[1:])
        while args and args[0] in ("-I", "-u", "-B"):
            args.pop(0)
        if args[:2] == ["-m", "hermes_cli.main"]:
            return "hermes"
        if args[:2] == ["-m", "kimi_cli"]:
            return "kimi"
        if args and args[0].startswith("/") and Path(args[0]).parent.name == "bin":
            return PYTHON_BIN.get(Path(args[0]).name)
        return None
    args = list(argv[1:])
    while args and args[0] in ("--enable-source-maps", "--no-warnings"):
        args.pop(0)
    if not args or not args[0].startswith("/"):
        return None
    return next((name for name, endings in NODE_SCRIPTS.items() if args[0].endswith(endings)), None)


def _stat(root, pid):
    fields = (root / pid / "stat").read_text().rpartition(") ")[2].split()
    # Following comm: state, ppid, pgrp, session, tty_nr, tpgid ... starttime.
    if len(fields) < 20 or fields[0] in ("T", "Z", "X") or fields[4] == "0":
        return None
    return fields[2], fields[4], fields[5], fields[19]



def foreground_stamp(pane_pid, root=Path("/proc")):
    """Identify a foreground process group even when the pane's original shell persists."""
    if not re.fullmatch(r"[0-9]+", str(pane_pid)):
        return ""
    try:
        pane = _stat(root, str(pane_pid))
        if not pane or not pane[2].isdecimal() or int(pane[2]) < 1:
            return ""
        group = pane[2]
        leader = _stat(root, group)
        if leader and leader[:3] == (group, pane[1], group):
            return group + "/" + leader[3]
    except (OSError, ValueError):
        pass
    return ""

def foreground(pane_pid, reported, root=Path("/proc")):
    if not RUNTIME.fullmatch(reported) or not re.fullmatch(r"[0-9]+", str(pane_pid)):
        return None
    try:
        pane = _stat(root, str(pane_pid))
        if not pane or not pane[2].isdecimal() or int(pane[2]) < 1:
            return None
        group = pane[2]
        pending, seen, matches = [group], set(), []
        while pending and len(seen) < 12:
            pid = pending.pop()
            if pid in seen:
                continue
            seen.add(pid)
            info = _stat(root, pid)
            if not info or info[:3] != (group, pane[1], group):
                continue
            process = root / pid
            exe = (process / "exe").resolve(strict=True)
            if RUNTIME.fullmatch(exe.name):
                with (process / "cmdline").open("rb") as stream:
                    argv = stream.read(8192).decode(errors="replace").split("\x00")
                name = program(exe.name, argv)
                same_family = exe.name.startswith("python") if reported.startswith("python") else exe.name == reported
                if name and same_family:
                    identity = f"{pid}/{info[3]}/{exe.stat().st_ino}"
                    matches.append((name, hashlib.sha256(identity.encode()).hexdigest()))
            children = (process / "task" / pid / "children").read_text().split()
            pending.extend(c for c in children if c.isdecimal())
        return matches[0] if not pending and len(matches) == 1 else None
    except (OSError, ValueError):
        return None
