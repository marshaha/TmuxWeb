"""Verify the live Kimi worker for native and ACP interface changes."""
import os
from pathlib import Path
import subprocess
import sys

import chat_ipc
from tmuxweb import hibernation, kimi_presence

ROOT = Path(__file__).resolve().parents[1]
WRAPPER = str(ROOT/"kimi_acp.py")
TRUST = [sys.executable, "-I", str(ROOT/"tmuxweb/launch_trust.py"), "kimi"]


def split_launch(command):
    args = list(command)
    prefix = args[:5] if args[:4] == TRUST else []
    args = args[len(prefix):]
    mode = "native"
    if args[:2] == [sys.executable, WRAPPER]:
        mode, args = "structured", args[2:]
    if not hibernation.supports_launch(args, ("kimi",)):
        return None
    return mode, prefix + args


def launch(mode, base):
    offset = 5 if base[:4] == TRUST else 0
    return [*base[:offset], sys.executable, WRAPPER, *base[offset:]] if mode == "structured" else base


def identity(pane, pid, child, mode, *, switching=False):
    profile = Path(os.environ.get("KIMI_CODE_HOME") or Path.home()/".kimi-code").resolve()
    if profile.name != ".kimi-code" or not chat_ipc.foreground_owner(pid, child):
        return None
    live = kimi_presence.locate(profile.parent, os.getcwd(), child)
    if not live:
        return None
    sid, marker, _ = live
    if mode == "structured":
        if not chat_ipc.is_owner_process(pid, child, "kimi"):
            return None
        status = chat_ipc.query(pid, pane, {"mode_status":True}, "kimi")
        if status.get("session") != sid or switching and status.get("status") != "idle":
            return None
    if switching:
        wire = marker.parents[1]/"agents/main/wire.jsonl"
        if (hibernation.last_clean_completion("kimi", wire) is None
                or hibernation.kimi_tasks_pending(wire) is not False):
            return None
        if mode == "native":
            screen = subprocess.check_output(["tmux","capture-pane","-p","-t",pane], text=True, timeout=1)
            if hibernation.visible_draft("kimi", screen) is not False:
                return None
    return sid
