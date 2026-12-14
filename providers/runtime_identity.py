"""Identify the agent in a terminal's foreground process group (Linux and macOS).

Only inspect argv entry points in the terminal's foreground process group. A
prompt, process title or argument mentioning an agent cannot supply identity.
"""
from __future__ import annotations

import hashlib
import os
from pathlib import Path
import re
import subprocess
import sys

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



def _ps_stat(_root, pid):
    """The same four facts where there is no /proc (macOS): group, terminal, foreground group, start."""
    out = subprocess.run(["/bin/ps", "-o", "pgid=,tpgid=,tty=,stat=,lstart=", "-p", pid], capture_output=True,
                         text=True, timeout=2, env={"LC_ALL": "C", "TZ": "UTC", "PATH": "/bin:/usr/bin"}).stdout
    fields = out.split(None, 4)
    if len(fields) < 5 or fields[3][:1] in ("T", "Z", "X") or not re.fullmatch(r"(?:tty)?[a-z]+[0-9]+", fields[2]):
        return None
    return fields[0], fields[2], fields[1], " ".join(fields[4].split())


def foreground_stamp(pane_pid, root=Path("/proc")):
    """Identify a foreground process group even when the pane's original shell persists."""
    if not re.fullmatch(r"[0-9]+", str(pane_pid)):
        return ""
    _stat = globals()["_ps_stat" if sys.platform == "darwin" and not root.is_dir() else "_stat"]
    try:
        pane = _stat(root, str(pane_pid))
        if not pane or not pane[2].isdecimal() or int(pane[2]) < 1:
            return ""
        group = pane[2]
        leader = _stat(root, group)
        if leader and leader[:3] == (group, pane[1], group):
            return group + "/" + leader[3]
    except (OSError, ValueError, subprocess.SubprocessError):
        pass
    return ""

class _Proc:
    """Linux: the process table as /proc shows it."""
    def __init__(self, root):
        self.root = root

    def stat(self, pid):
        return _stat(self.root, pid)

    def children(self, pid):
        return (self.root / pid / "task" / pid / "children").read_text().split()

    def image(self, pid):
        process = self.root / pid
        try:
            exe = (process / "exe").resolve(strict=True)
            inode = exe.stat().st_ino
        except OSError:
            # Upgraded while running: the kernel still holds the replaced binary open.
            target = os.readlink(process / "exe")
            if not target.endswith(" (deleted)"):
                raise
            exe, inode = Path(target[:-10]), os.stat(process / "exe").st_ino
        with (process / "cmdline").open("rb") as stream:
            argv = stream.read(8192).decode(errors="replace").split("\x00")
        return exe.name, inode, argv, lambda: {exe.name, (process / "comm").read_text().strip()}


class _Ps:
    """macOS: the same facts from ps and the kernel's exact argument list."""
    def __init__(self):
        self.kids = None

    def stat(self, pid):
        return _ps_stat(None, pid)

    def children(self, pid):
        if self.kids is None:
            out = subprocess.run(["/bin/ps", "-ax", "-o", "pid=,ppid="], capture_output=True, text=True, timeout=3,
                                 env={"LC_ALL": "C", "PATH": "/bin:/usr/bin"}).stdout
            self.kids = {}
            for row in out.splitlines():
                pair = row.split()
                if len(pair) == 2:
                    self.kids.setdefault(pair[1], []).append(pair[0])
        return self.kids.get(pid, [])

    def image(self, pid):
        import ctypes
        libc = ctypes.CDLL("/usr/lib/libc.dylib", use_errno=True)
        mib, size = (ctypes.c_int * 3)(1, 49, int(pid)), ctypes.c_size_t(1 << 20)  # CTL_KERN, KERN_PROCARGS2
        buf = ctypes.create_string_buffer(size.value)
        if libc.sysctl(mib, 3, buf, ctypes.byref(size), None, 0) != 0 or size.value < 8:
            raise OSError("process arguments unavailable")
        raw = buf.raw[:size.value]
        path, _, rest = raw[4:].partition(b"\0")
        argv = rest.lstrip(b"\0").split(b"\0")[:int.from_bytes(raw[:4], sys.byteorder)]
        exe = Path(path.decode()).resolve(strict=True)
        return (exe.name, exe.stat().st_ino, [a[:4096].decode(errors="replace") for a in argv[:64]],
                lambda: {exe.name, Path(path.decode()).name})


SHELLS = {"sh", "bash", "zsh", "dash", "ksh", "fish"}


def foreground(pane_pid, reported, natives=None, root=Path("/proc")):
    """Name the one agent in the terminal's foreground group, on Linux and macOS alike.

    `reported` is what tmux calls the group: an interpreter (the agent is a script), or a shell
    (the agent was started through a wrapper such as `zsh -c 'kimi; ...'`). `natives` maps an
    agent to the names its own binary runs under; they count only beneath a shell.
    """
    wrapped = reported in SHELLS and bool(natives)
    if not (wrapped or RUNTIME.fullmatch(reported)) or not re.fullmatch(r"[0-9]+", str(pane_pid)):
        return None
    table = _Ps() if sys.platform == "darwin" and not root.is_dir() else _Proc(root)
    try:
        pane = table.stat(str(pane_pid))
        if not pane or not pane[2].isdecimal() or int(pane[2]) < 1:
            return None
        group = pane[2]
        pending, seen, matches = [group], set(), []
        while pending and len(seen) < 12:
            pid = pending.pop()
            if pid in seen:
                continue
            seen.add(pid)
            info = table.stat(pid)
            if not info or info[:3] != (group, pane[1], group):
                continue
            exe, inode, argv, names = table.image(pid)
            name = None
            if RUNTIME.fullmatch(exe):
                name = program(exe, argv)
                if name and not wrapped:
                    same = exe.startswith("python") if reported.startswith("python") else exe == reported
                    name = name if same else None
            elif wrapped and pid != group:
                found = names()
                name = next((agent for agent, known in natives.items() if found & set(known)), None)
            if name:
                identity = f"{pid}/{info[3]}/{inode}"
                matches.append((name, hashlib.sha256(identity.encode()).hexdigest()))
                if not RUNTIME.fullmatch(exe):
                    continue  # a native agent's own helpers are part of it
            pending.extend(c for c in table.children(pid) if c.isdecimal())
        return matches[0] if not pending and len(matches) == 1 else None
    except (OSError, ValueError, subprocess.SubprocessError):
        return None
