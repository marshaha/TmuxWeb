"""Local supervisor support for changing the interface of one Claude conversation."""
import os
from pathlib import Path
import subprocess
import sys
import uuid

import chat_ipc
from tmuxweb import agent_catalog, hibernation

ROOT = Path(__file__).resolve().parents[1]
WRAPPER = str(ROOT/"claude_chat.py")


def split_launch(command):
    """Only switch between equivalent launches. Never replay a prompt or a custom settings file."""
    args = list(command)
    if args[:3] == [sys.executable, "-I", str(ROOT/"tmuxweb/launch_trust.py")] and args[3:4] == ["claude"]:
        args = args[5:]
    mode = "native"
    if args[:2] == [sys.executable, WRAPPER]:
        mode, args = "structured", args[2:]
    if not args or Path(args[0]).name != "claude":
        return None
    injected = agent_catalog.claude_native_command([args[0]])[1:]
    if injected and args[1:1+len(injected)] == injected:
        args = [args[0], *args[1+len(injected):]]
    if not hibernation.supports_launch(args):
        return None
    if any(arg.partition("=")[0] in ("--settings", "--ide", "--chrome", "--no-chrome", "--agent")
           for arg in args[1:]):
        return None
    return mode, args


def launch(mode, base):
    if mode == "structured":
        return [sys.executable, WRAPPER, *base]
    return agent_catalog.claude_native_command(base)


def identity(pane, pid, child, mode, *, switching=False):
    """Read the actual process registration, never a title or newest transcript."""
    profile = Path(os.environ.get("CLAUDE_CONFIG_DIR") or Path.home()/".claude").resolve()
    if profile.name != ".claude" or not chat_ipc.foreground_owner(pid, child):
        return None
    if mode == "structured":
        if not chat_ipc.is_owner_process(pid, child, "claude"):
            return None
        binding = chat_ipc.query(pid, pane, {"mode_status": True}, "claude")
    else:
        binding = hibernation.claude_registry(profile.parent, child)
    if not binding or not binding.get("session"):
        return None
    sid = str(uuid.UUID(binding["session"]))
    if binding["session"] != sid:
        return None
    if switching:
        files = list((profile/"projects").glob("*/"+sid+".jsonl"))
        if (len(files) != 1 or files[0].is_symlink() or not files[0].is_file()
                or files[0].stat().st_size == 0 or binding.get("status") != "idle"
                or chat_ipc.available(pid, "claude_hook")):
            return None
        if mode == "native":
            screen = subprocess.check_output(["tmux","capture-pane","-p","-t",pane], text=True, timeout=1)
            if hibernation.visible_draft("claude", screen) is not False:
                return None
    return sid
