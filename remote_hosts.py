from __future__ import annotations

import base64
import copy
from concurrent.futures import ThreadPoolExecutor
from functools import lru_cache
import io
import inspect
import zipfile
import gzip
import hashlib
import hmac
import json
import os
import re
import secrets
import sqlite3
import select
import shutil
import socket
import subprocess
import sys
import time

import terminal_selection
import providers
from terminal_selection import cursor_frame_args
from tmuxweb import bot_home, shell_prompt, agent_status, host_history, kimi_presence
from tmuxweb import agent_catalog, hibernation, sleep_bundle, sleep_owner
import tempfile
import shlex
import logging
import fcntl

import file_browser
import struct
import termios
import threading
import asyncio
from pathlib import Path

from cryptography.fernet import Fernet

import transcript_reader

HOST_ID_RE = re.compile(r"^[a-f0-9]{16}$")
AUTH_TYPES = ("password", "key", "agent")
# How commands reach a host. This is a different axis from ``auth_type``: an
# "agent" auth_type means "log in over SSH with the local ssh agent", while a
# transport of "agent" means "run commands through the WebSocket agent
# program on that host instead of over SSH at all".
TRANSPORTS = ("ssh", "agent")
# tmux splits targets on ":" and ".". Keep new session names boring so the
# name can be handed to tmux and to our pane references unchanged.
SESSION_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,63}$")


@lru_cache(maxsize=1)
def position_worker_archive():
    root = Path(__file__).resolve().parent
    files = ["agent_prompts.py", "terminal_selection.py", "providers/screen_layout.py",
             "providers/kimi_screen.py", "providers/codex_screen.py", "providers/claude_screen.py",
             "providers/hermes_screen.py", "providers/runtime_identity.py"]
    archive = io.BytesIO()
    with zipfile.ZipFile(archive, "w", compression=zipfile.ZIP_DEFLATED) as bundle:
        bundle.writestr("providers/__init__.py", "")
        bundle.write(root / "terminal_position_worker.py", "__main__.py")
        for name in files:
            bundle.write(root / name, name)
    return archive.getvalue()


# The payload argument contains only bounded pane identity, hashes and target indices.
# The program on stdin is always assembled from the service's own release files.
POSITION_BOOTSTRAP = """
import os, runpy, sys, tempfile
with tempfile.TemporaryDirectory(prefix="tmuxweb-position-") as directory:
    path = os.path.join(directory, "worker.pyz")
    with open(path, "wb") as stream:
        stream.write(sys.stdin.buffer.read())
    runpy.run_path(path, run_name="__main__")
"""


def prompt_region_lines(screen: str, lines: int = 3) -> list[str]:
    """Locate the editable input, excluding assistant history and terminal footers."""
    rows = screen.rstrip().splitlines()
    # Kimi wraps its editor with a border on every row. A wrapped fingerprint
    # spans these borders, and even a one-line editor sits above the status bars.
    for bottom in range(len(rows) - 1, max(-1, len(rows) - 8), -1):
        if not re.fullmatch(r"╰─+╯", rows[bottom].strip()):
            continue
        first = bottom
        while first and re.fullmatch(r"│.*│", rows[first - 1].strip()):
            first -= 1
        if first < bottom and first and re.fullmatch(r"╭─+╮", rows[first - 1].strip()):
            content = [row.strip()[1:-1].strip() for row in rows[first:bottom]]
            if re.match(r"^[>›❯](?:\s|$)", content[0]):
                content[0] = content[0][1:]
                return content
    # Hermes keeps the previous ❯ message in history when its composer is
    # replaced by a question. Only the region between its input rules is editable.
    if rows and rows[-1].lstrip().startswith("☤") and len(rows) >= 3 and re.fullmatch(r"─{4,}", rows[-2].strip()):
        for i in range(len(rows) - 3, -1, -1):
            rule = rows[i].strip()
            if rule.startswith("────") and rule.endswith("────"):
                editor = rows[i + 1:-2]
                return editor if editor and editor[0].lstrip().startswith("❯") else []
    start = max(0, len(rows) - max(2, lines))
    for i in range(len(rows) - 1, -1, -1):
        if rows[i].lstrip().startswith(("❯", "›")):
            start = min(start, i)
            break
    return rows[start:]


# Keep the harness title available for transcript discovery when the visible tmux
# pane title is the user's alias. A subsequent title set by the TUI wins here.
HARNESS_TITLE_FORMAT = transcript_reader.HARNESS_TITLE_FORMAT


def pane_name_args(pane_id, name):
    if not PANE_ID_RE.fullmatch(pane_id):
        raise ValueError("invalid pane id")
    if any(not c.isprintable() for c in name) or len(name) > 80:
        raise ValueError("名字须为最多 80 个可打印字符")
    target = ["-t", pane_id]
    if name:
        # Keep the latest program-supplied title even on the second rename.
        value = name[:-1] + r"\;" if name.endswith(";") else name
        return ["set-option", "-pF", *target, "@tmuxweb_original_title", HARNESS_TITLE_FORMAT,
                ";", "set-option", "-p", *target, "@tmuxweb_name", value,
                ";", "select-pane", *target, "-T", "#{@tmuxweb_name}"]
    return ["if-shell", "-F", *target, "#{&&:#{!=:#{@tmuxweb_name},},#{==:#{pane_title},#{@tmuxweb_name}}}",
            f"select-pane -t {pane_id} -T '#{{@tmuxweb_original_title}}'",
            ";", "set-option", "-pu", *target, "@tmuxweb_name",
            ";", "set-option", "-pu", *target, "@tmuxweb_original_title"]


def normalize_session_name(name: str) -> str:
    cleaned = str(name or "").strip()
    if not SESSION_NAME_RE.fullmatch(cleaned):
        raise ValueError("session name must be 1-64 characters: letters, digits, dot, dash or underscore")
    if ":" in cleaned:
        raise ValueError("session name must not contain ':'")
    return cleaned

def home_directory_word(directory: str) -> str:
    """Shell word for a create-session directory on the remote host.

    Clients prefill "$HOME/workspace" (host-row +); a plain
    shlex.quote would create a literal $HOME (or ~) directory on
    the remote. Emit "$HOME" unquoted-into-expansion plus the
    quoted remainder so the remote shell expands its own home.
    Anything else stays fully quoted.
    """
    for prefix in ("$HOME", "${HOME}", "~"):
        if directory == prefix:
            return '"$HOME"'
        if directory.startswith(prefix + "/"):
            # Always single-quote the remainder: shlex.quote leaves a
            # safe remainder like /workspace bare, which is valid shell
            # but not the documented "$HOME"'/workspace' shape.
            remainder = directory[len(prefix):]
            return '"$HOME"\'' + remainder.replace("'", "'\\''") + "'"
    return shlex.quote(directory)


def normalize_window_name(name: str) -> str:
    """窗口名可以带空格；控制字符和冒号会打乱 `#S:#W` 的显示，统一收拾掉。"""
    text = "".join(character for character in str(name or "") if character.isprintable())
    text = " ".join(text.replace(":", "：").split())
    if not text:
        raise ValueError("窗口名不能为空")
    return text[:64]


PANE_ID_RE = re.compile(r"^%[0-9]+$")

def screen_args(pane_id, history, visible_only=False):
    """Read cursor and joined rows in one tmux invocation. No input or probing."""
    if not PANE_ID_RE.fullmatch(pane_id):
        raise ValueError("invalid pane id")
    info = ("TW-CURSOR #{cursor_x} #{cursor_y} #{pane_height} #{cursor_flag} "
            "#{pane_in_mode} #{alternate_on} #{pane_current_command} #{pane_id} #{pane_pid} #{pid}")
    scroll = () if visible_only else ("-S", str(-max(20, min(history, 5000))))
    return ("display-message", "-p", "-t", pane_id, info, ";",
            "capture-pane", "-p", "-J", "-e", "-t", pane_id, *scroll)


def unpack_screen(raw):
    return shell_prompt.screen(raw, ANSI_RE)


ANSI_RE = re.compile(r"\x1b(?:\[[0-?]*[ -/]*[@-~]|\][^\x07]*(?:\x07|\x1b\\))")
# tmux escapes control characters in ``-F`` output when the client locale is
# not UTF-8 (a TAB becomes "_"), and rewrites non-ASCII text the same way. A
# printable separator plus a forced UTF-8 locale keep remote fields intact.
FIELD_SEPARATOR = "<::>"
LOGGER = logging.getLogger("tmuxweb.remote")

LOCALE_PRELUDE = "export LC_ALL=${TMUXWEB_REMOTE_LC:-C.UTF-8} LANG=${TMUXWEB_REMOTE_LC:-C.UTF-8}; "

# macOS keeps tmux in /opt/homebrew/bin, which a non-interactive ssh command does
# not have on PATH: resolve the binary once per host and hand it to the scripts.
TMUX_PROBE_SCRIPT = r"""
tmux_path=$(command -v tmux 2>/dev/null)
if [ -z "$tmux_path" ]; then
  for candidate in /opt/homebrew/bin/tmux /usr/local/bin/tmux /opt/local/bin/tmux "$HOME/bin/tmux" "$HOME/.local/bin/tmux"; do
    if [ -x "$candidate" ]; then tmux_path=$candidate; break; fi
  done
fi
if [ -z "$tmux_path" ]; then
  # A login shell can hang for ages on a slow host (rc files doing network work),
  # and this probe runs before every other command: bound it when `timeout` exists.
  bound=""
  if command -v timeout >/dev/null 2>&1; then bound="timeout 4"; fi
  for shell_name in bash zsh; do
    if command -v "$shell_name" >/dev/null 2>&1; then
      candidate=$($bound "$shell_name" -lc 'command -v tmux' 2>/dev/null | tr -d '\r' | head -1)
      if [ -n "$candidate" ]; then tmux_path=$candidate; break; fi
    fi
  done
fi
printf '%s' "$tmux_path"
"""

TMUX_MISSING_HINT = (
    "tmux is not installed (or not on PATH) on this host; checked PATH, /opt/homebrew/bin, "
    "/usr/local/bin. macOS: brew install tmux. Linux: sudo apt install tmux."
)

_TMUX_BIN_CACHE: dict[str, str] = {}

# How many tail bytes a transcript pull asks for. Starts generous and adapts per
# host: a slow pull halves it, a quick one doubles it back.
PAYLOAD_WINDOW_DEFAULT = 4 * 1024 * 1024
PAYLOAD_WINDOW_MIN = 1024 * 1024   # below this the tail holds too few messages to be useful
PAYLOAD_WINDOW_MAX = 4 * 1024 * 1024
_PAYLOAD_WINDOW: dict[str, int] = {}


def payload_window(host: dict) -> int:
    return _PAYLOAD_WINDOW.get(str(host.get("id") or host.get("hostname") or ""), PAYLOAD_WINDOW_DEFAULT)


def note_transcript_timeout(host: dict) -> None:
    """A timed-out pull halves the window and backs the cache TTL off.

    ``note_pull_duration`` only runs after a *successful* pull, so a host
    that always times out used to keep its 4MB window forever and retry the
    same 4MB pull every poll. A timeout proves the link cannot deliver the
    current window in time, so shrink it now and stop polling every 2s.
    """
    key = str(host.get("id") or host.get("hostname") or "")
    current = _PAYLOAD_WINDOW.get(key, PAYLOAD_WINDOW_DEFAULT)
    wanted = max(PAYLOAD_WINDOW_MIN, current // 2)
    if wanted != current:
        _PAYLOAD_WINDOW[key] = wanted
        LOGGER.warning("transcript window for %s: %d KB -> %d KB (pull timed out)",
                       host.get("name") or key, current // 1024, wanted // 1024)
    _TRANSCRIPT_TTL[key] = max(_TRANSCRIPT_TTL.get(key, TRANSCRIPT_CACHE_TTL), 10.0)


def note_pull_duration(host: dict, elapsed: float) -> None:
    """Shrink the window on a slow host, grow it back on a fast one."""
    key = str(host.get("id") or host.get("hostname") or "")
    current = _PAYLOAD_WINDOW.get(key, PAYLOAD_WINDOW_DEFAULT)
    if elapsed > 8.0:
        wanted = max(PAYLOAD_WINDOW_MIN, current // 2)
    elif elapsed < 2.5:
        wanted = min(PAYLOAD_WINDOW_MAX, current * 2)
    else:
        return
    if wanted != current:
        _PAYLOAD_WINDOW[key] = wanted
        log = LOGGER.warning if wanted < current else LOGGER.info
        log("transcript window for %s: %d KB -> %d KB (pull took %.1fs)",
            host.get("name") or key, current // 1024, wanted // 1024, elapsed)
# A failed probe costs a full SSH round trip; remember it briefly so a bad link does
# not pay for it on every request, but do retry later in case the host recovers.
_TMUX_BIN_FAILED: dict[str, float] = {}
_TMUX_BIN_RETRY_AFTER = 60.0


def tmux_cache_key(host: dict) -> str:
    return "%s|%s|%s" % (host.get("id", ""), host.get("hostname", ""), host.get("port", ""))


# Optional large-file projection. Hosts without Python retain the shell tail path.
def _codex_window(path, end, limit, window):
    """Run on the SSH host. Count visible messages, not tool-output bytes.

    Retain operational events within the ordinary tail only. Older events must
    never resurrect a question or alter the model or tool state of this turn.
    """
    rows = []
    seen = set()
    recent_bytes = history_bytes = 0
    for line in reverse_lines(path, end=end, chunk_size=256 * 1024):
        recent = recent_bytes < window
        if recent:
            recent_bytes += len(line.encode()) + 1
        # Reject large tool results before JSON decoding outside the live tail.
        if not recent and ('"message"' not in line[:512] or '"response_item"' not in line[:512]):
            continue
        try:
            event = json.loads(line)
        except (ValueError, RecursionError):
            continue
        if not isinstance(event, dict):
            continue
        kind, payload = event.get("type"), event.get("payload")
        if not isinstance(payload, dict):
            continue
        item = payload.get("type")
        if kind == "response_item" and item == "message":
            if payload.get("role") not in ("user", "assistant"):
                continue
            text = content_text(payload.get("content"), ("input_text", "output_text", "text"))
            if not text or text.startswith(CODEX_SKIP_PREFIXES):
                continue
            key = payload.get("id")
            if not key or not isinstance(key, (str, int)):
                key = (event.get("timestamp"), payload["role"], text)
            if key in seen:
                continue
            seen.add(key)
            # Drop base64 images and other blocks the Chat parser doesn't read.
            payload["content"] = text
            encoded = json.dumps(event, ensure_ascii=False, separators=(",", ":")).encode()
            if not recent:
                history_bytes += len(encoded) + 1
                if history_bytes > 2 * 1024 * 1024:
                    break
            rows.append(encoded)
            if len(seen) >= limit + 1:
                break
        elif recent:
            if kind == "event_msg" and item not in ("task_started", "task_complete", "turn_aborted", "item_completed"):
                continue
            if kind == "event_msg" and item == "item_completed" and "AgentMessage" not in line:
                continue
            if kind == "response_item" and item == "reasoning":
                continue
            if kind in ("response_item", "turn_context", "event_msg"):
                rows.append(line.encode())
    return b"".join(row + b"\n" for row in reversed(rows))


_CODEX_WINDOW = ("import json, os, sys\nfrom pathlib import Path\n"
                 + "CODEX_SKIP_PREFIXES = " + repr(transcript_reader.CODEX_SKIP_PREFIXES) + "\n"
                 + inspect.getsource(transcript_reader.reverse_lines)
                 + inspect.getsource(transcript_reader.content_text)
                 + inspect.getsource(_codex_window)
                 + "sys.stdout.buffer.write(_codex_window(sys.argv[1], *map(int, sys.argv[2:])))")


# Reuse local, read-only profile validation on SSH nodes. Never accept a
# path from a pane option or let an invalid Bot fall through to the host.
_REMOTE_BOT_HOME = (
    "import json, os, re, stat, sys\nfrom pathlib import Path\n"
    + f"PROFILES = {bot_home.PROFILES!r}\nID = re.compile({bot_home.ID.pattern!r})\n"
    + "\n".join(inspect.getsource(fn) for fn in (
        bot_home.root, bot_home.directory, bot_home.get, bot_home.chat_path,
        bot_home.binding, bot_home._hermes_paths, bot_home._native_profile,
        bot_home.sleep_profile))
    + r"""
pane = {"bot_chat": sys.argv[1]}
bot, chat = binding(pane)
pane["path"] = str(chat.resolve())
sleep_profile(pane, sys.argv[2])
base = directory(bot["id"])
if any(c in str(base) for c in "\r\n"):
    sys.exit(1)
print(base)
"""
)

REMOTE_TRANSCRIPT_SCRIPT = agent_status.STATUS_SHELL + r"""
# TMUXWEB_STATUS_ONLY=1 stops right after the session file is known and prints its verdict:
# the sweep uses that to ask "is this agent running" without pulling a transcript.
status_emit() {
  printf 'TMUXWEB_STATUS%s%s\nTMUXWEB_PROVIDER%s%s\nTMUXWEB_DECISION%s%s\n' "$sep" "$(status_of "$provider" "$1")" "$sep" "$provider" "$sep" "$(decision_of "$provider" "$1")"
  exit 0
}
pane=$1
limit=${2:-200}
sep='<::>'
header() {
  printf 'TMUXWEB_PROVIDER%s%s\nTMUXWEB_SESSION%s%s\nTMUXWEB_FORMAT%s%s\nTMUXWEB_ENCODING%s%s\nTMUXWEB_TITLE%s%s\n' \
    "$sep" "$provider" "$sep" "$1" "$sep" "$2" "$sep" "$encoding" "$sep" "$title"
  if [ -n "$3" ] && [ -e "$3" ]; then
    printf 'TMUXWEB_PRIMARY%s%s\n' "$sep" "$3"
    stamps=$(stat -c '%Y %s' -- "$3" 2>/dev/null || stat -f '%m %z' -- "$3" 2>/dev/null)
    printf 'TMUXWEB_STAMP%s%s\n' "$sep" "$stamps"
    # 会话文件里最后一条 model：模型选择器要显示"现在跑的是哪个"。
    # 只对 jsonl 做：hermes 走 state.db（二进制，且会话行里有 model，别去 grep 整个库）。
    if [ "$2" = jsonl ] && [ "$provider" != codex ]; then
      model=$(tail -c 262144 -- "$3" 2>/dev/null | grep -o '"model"[[:space:]]*:[[:space:]]*"[^"]*"' \
        | tail -1 | sed 's/.*"\([^"]*\)"$/\1/')
      printf 'TMUXWEB_MODEL%s%s\n' "$sep" "$model"
    fi
  fi
  printf 'TMUXWEB_PAYLOAD\n'
}
error() { printf 'TMUXWEB_ERROR%s%s\n' "$sep" "$1"; exit "${2:-20}"; }

# A pane's own process knows which session it runs: `--resume <id>` / `--session-id <id>`
# carry it in argv. Guessing by cwd + title is what the probes below do, and in a
# directory where several agents run side by side it guesses *another* conversation --
# the chat then sits on a transcript nobody is writing to and looks frozen.
# `ps -o args=` instead of /proc: remote hosts include macOS, which has no /proc.
session_hint() {
  root=${1:-0}
  [ -n "$root" ] || return 1
  kids=$(pgrep -P "$root" 2>/dev/null)
  grand=$(for child in $kids; do pgrep -P "$child" 2>/dev/null; done)
  great=$(for child in $grand; do pgrep -P "$child" 2>/dev/null; done)
  for pid in $root $kids $grand $great; do
    [ -n "$pid" ] || continue
    args=$(ps -o args= -p "$pid" 2>/dev/null) || continue
    case "$args" in
      *--resume*|*--session-id*|*" resume "*) ;;
      *) continue ;;
    esac
    id=$(printf '%s\n' "$args" | sed -n \
      -e 's/.*--resume[ =][/-]*\([0-9A-Za-z][0-9A-Za-z_-]\{5,\}\).*/\1/p' \
      -e 's/.*--session-id[ =][/-]*\([0-9A-Za-z][0-9A-Za-z_-]\{5,\}\).*/\1/p' \
      -e 's/.*[ ]resume[ ]\{1,\}\([0-9A-Za-z][0-9A-Za-z_-]\{5,\}\).*/\1/p' | head -1)
    if [ -n "$id" ]; then printf '%s' "$id"; return 0; fi
  done
  return 1
}
# Codex / Claude 有时被 shell 包着启动（`zsh -c 'codex …'`、后台进程、runtime 外壳），
# pane_current_command 就退化成 zsh/bash。这时只能看 pane_pid 的后代在跑什么，
# 否则脚本会直接报 "unsupported pane command"，对话视图也就空着。
# `--provider alpha` 在命令行上，比 config.yaml 的 model.provider 更接近事实：
# 同一个 config 下可以开不同 provider 的会话（model.provider 只是默认值）。
provider_hint() {
  root=${1:-0}
  [ -n "$root" ] || return 1
  kids=$(pgrep -P "$root" 2>/dev/null)
  grand=$(for child in $kids; do pgrep -P "$child" 2>/dev/null; done)
  great=$(for child in $grand; do pgrep -P "$child" 2>/dev/null; done)
  for pid in $root $kids $grand $great; do
    [ -n "$pid" ] || continue
    args=$(ps -o args= -p "$pid" 2>/dev/null) || continue
    case "$args" in
      *--provider*) printf '%s' "$(printf '%s\n' "$args" | sed -n 's/.*--provider[ =]\([A-Za-z0-9._/-]*\).*/\1/p' | head -1)"; return 0 ;;
    esac
  done
  return 1
}
# pane 里真正跑 hermes 的进程：hermes 由 python 引导 hermes_cli.main，
# 也可能是 `hermes ...` 壳包一层。pane_pid 是壳（zsh）——拿它的启动时间当锚点，
# agent 在 pane 里重启后会配到旧会话（壳的时间还是 pane 建的那天）。
# gateway 也是 hermes_cli.main，但它不是会话，别拿它当锚点。
hermes_agent_pid() {  # $1=pane_pid
  root=${1:-0}
  [ -n "$root" ] || return 1
  kids=$(pgrep -P "$root" 2>/dev/null)
  grand=$(for child in $kids; do pgrep -P "$child" 2>/dev/null; done)
  great=$(for child in $grand; do pgrep -P "$child" 2>/dev/null; done)
  for pid in $root $kids $grand $great; do
    [ -n "$pid" ] || continue
    args=$(ps -o args= -p "$pid" 2>/dev/null) || continue
    case "$args" in
      *gateway\ run*) continue ;;
      *hermes_cli.main*) printf '%s' "$pid"; return 0 ;;
    esac
  done
  return 1
}
# Hermes 自己给每个终端记一张条子（~/.hermes/terminal-sessions/tty-…），写着这个
# 终端当前开着哪个会话。条子比「按目录、按时间猜」可靠：同一目录开几个窗口、
# 新窗口的会话还没落库，都不会配错。条子必须是这个 agent 进程启动之后写的，
# 更早的是同一个终端上一个进程留下的。
# 返回 0=拿到会话；2=有条子但是旧的（agent 刚起，会话还没建好）；1=没有条子。
hermes_terminal_session() {  # $1=pane $2=agent start (epoch seconds)
  tty=$(${TMUX_BIN:-tmux} display-message -p -t "$1" '#{pane_tty}' 2>/dev/null)
  [ -n "$tty" ] || return 1
  crumb="$HOME/.hermes/terminal-sessions/tty-$(printf '%s' "${tty#/}" | tr '/' '-')"
  [ -f "$crumb" ] || return 1
  id=$(sed -n 's/.*"session_id": *"\([0-9A-Za-z_-]\{6,160\}\)".*/\1/p' "$crumb" 2>/dev/null | head -1)
  ts=$(sed -n 's/.*"ts": *\([0-9]\{1,\}\).*/\1/p' "$crumb" 2>/dev/null | head -1)
  [ -n "$id" ] && [ -n "$ts" ] || return 1
  [ "$ts" -ge $(( ${2:-0} - 2 )) ] || return 2
  printf '%s' "$id"
}
# The agent's own argv, for restart-and-resume: the pane root is often a shell,
# so walk the tree like session_hint, but only the executable (or the script an
# interpreter runs) names the agent — a shell whose -c string merely mentions
# one is not the agent, its child is.
agent_args() {
  root=${1:-0}
  [ -n "$root" ] || return 1
  kids=$(pgrep -P "$root" 2>/dev/null)
  grand=$(for child in $kids; do pgrep -P "$child" 2>/dev/null; done)
  great=$(for child in $grand; do pgrep -P "$child" 2>/dev/null; done)
  for pid in $root $kids $grand $great; do
    [ -n "$pid" ] || continue
    args=$(ps -o args= -p "$pid" 2>/dev/null) || continue
    [ -n "$args" ] || continue
    first=${args%% *}
    base=$(basename "$first" 2>/dev/null)
    case "$base" in
      claude|claude.*|claude-*|codex|codex.*|codex-*|kimi|kimi.*|kimi-*|hermes|hermes.*|hermes-*)
        printf '%s' "$args"; return 0 ;;
    esac
    case "$base" in
      node|nodejs|python|python3|bash|sh|zsh|dash)
        script=""
        for word in $args; do
          [ "$word" = "$first" ] && continue
          case "$word" in
            -c|--command|-e) break ;;  # the next word is a command string, not a script
            -*) continue ;;
            *) script=$word; break ;;
          esac
        done
        [ -n "$script" ] || continue
        sbase=$(basename "$script" 2>/dev/null)
        case "$sbase" in
          claude|claude.*|claude-*|codex|codex.*|codex-*|kimi|kimi.*|kimi-*|hermes|hermes.*|hermes-*)
            printf '%s' "$args"; return 0 ;;
        esac
        ;;
    esac
  done
  return 1
}
args_match() {  # $1=args $2=agent 名
  case "$1" in
    *"/$2 "*|*"/$2"|*"/$2-"*|"$2 "*|"$2"|"$2-"*) return 0 ;;
    *"/bin/$2"*) return 0 ;;
    *"/$2.js"*|*"/$2/bin/"*) return 0 ;;
  esac
  return 1
}
detect_provider() {
  root=${1:-0}
  case "$2" in
    claude*) printf '%s' claude; return 0 ;;
    codex*) printf '%s' codex; return 0 ;;
    kimi*) printf '%s' kimi; return 0 ;;
    python*|hermes*) printf '%s' hermes; return 0 ;;
  esac
  [ -n "$root" ] || return 1
  for pid in "$root" $(pgrep -P "$root" 2>/dev/null) \
      $(for child in $(pgrep -P "$root" 2>/dev/null); do pgrep -P "$child" 2>/dev/null; done) \
      $(for child in $(pgrep -P "$root" 2>/dev/null); do for grand in $(pgrep -P "$child" 2>/dev/null); do pgrep -P "$grand" 2>/dev/null; done; done); do
    [ -n "$pid" ] || continue
    args=$(ps -o args= -p "$pid" 2>/dev/null) || continue
    for agent in codex claude kimi hermes; do
      if args_match "$args" "$agent"; then printf '%s' "$agent"; return 0; fi
    done
  done
  return 1
}

payload_bytes=${TMUXWEB_PAYLOAD_BYTES:-4194304}
encoding=none
if command -v gzip >/dev/null 2>&1; then encoding=gzip; fi
emit() { if [ "$encoding" = gzip ]; then gzip -c; else cat; fi; }

info=$(${TMUX_BIN:-tmux} display-message -p -t "$pane" \
  "#{pane_current_path}${sep}#{pane_title}${sep}#{pane_current_command}" 2>/dev/null) \
  || error "pane not found: $pane" 21
cwd=${info%%"$sep"*}
rest=${info#*"$sep"}
title=${rest%%"$sep"*}
command=${rest##*"$sep"}
identity=$(${TMUX_BIN:-tmux} display-message -p -t "$pane" '#{pane_pid}|bot=#{@tmuxweb_bot_chat}' 2>/dev/null) ||
  error "pane identity unavailable" 21
pane_pid=${identity%%|bot=*}
bot_chat=""
case "$identity" in *'|bot='*) bot_chat=${identity#*|bot=};; esac
provider=$(detect_provider "$pane_pid" "$command") || provider=""
[ -n "$provider" ] || error "unsupported pane command: $command" 22

# Restart-and-resume only needs the live argv, not the transcript: answer it
# here so the caller pays one round trip instead of a full discovery.
if [ "${TMUXWEB_RESTART_INFO:-0}" = 1 ]; then
  pane_pid=$(${TMUX_BIN:-tmux} display-message -p -t "$pane" '#{pane_pid}' 2>/dev/null)
  hint=$(session_hint "$pane_pid") || hint=""
  args=$(agent_args "$pane_pid") || args=""
  printf 'TMUXWEB_PROVIDER%s%s\nTMUXWEB_SESSION%s%s\nTMUXWEB_ARGV%s%s\nTMUXWEB_PANE_PID%s%s\n' \
    "$sep" "$provider" "$sep" "$hint" "$sep" "$args" "$sep" "$pane_pid"
  exit 0
fi

# The login HOME and the harness profile differ on a Bot pane. Keep
# bootstrap/restart probes untouched and scope discovery to the bound chat.
if [ -n "$bot_chat" ]; then
  base=$(python3 -I -c __BOT_HOME__ "$bot_chat" "$provider" 2>/dev/null) ||
    error "Bot Chat profile unavailable" 23
  export HOME="$base"
  cwd="$base/chats/${bot_chat#*/}"
fi

if [ "$provider" = claude ]; then
  proj=$HOME/.claude/projects/$(printf '%s' "$cwd" | sed 's/[^A-Za-z0-9]/-/g')
  [ -d "$proj" ] || error "no Claude project directory for $cwd" 23
  file=""
  # exact match first: the id from argv, searched in every project dir because a resumed
  # session may have been started from a different cwd
  pane_pid=$(${TMUX_BIN:-tmux} display-message -p -t "$pane" '#{pane_pid}' 2>/dev/null)
  hint=$(session_hint "$pane_pid") || hint=""
  if [ -n "$hint" ]; then
    exact=$(ls "$HOME"/.claude/projects/*/"$hint".jsonl 2>/dev/null | head -1)
    [ -n "$exact" ] && file=$exact
  fi
  # Only the newest few files can belong to a live pane, and only their tail is
  # scanned: grepping whole 300 MB transcripts once per probe line took 50s+.
  candidates=$(ls -t "$proj"/*.jsonl 2>/dev/null | head -3)
  if [ -z "$file" ] && [ -n "$title" ]; then
    for candidate in $candidates; do
      if tail -c 262144 -- "$candidate" 2>/dev/null | grep -qF -- "$title"; then
        file=$candidate
        break
      fi
    done
  fi
  if [ -z "$file" ]; then
    # Score every candidate by how many on-screen lines appear in its tail and take the
    # best one. Taking the first candidate that matches a single line is how the wrong
    # session got picked: two agents on the same topic share plenty of lines.
    probes=$(${TMUX_BIN:-tmux} capture-pane -p -J -t "$pane" -S -80 2>/dev/null | awk 'length($0) >= 24' | tail -20)
    probe_file=$(mktemp 2>/dev/null || printf '/tmp/tmuxweb-probes.%s' "$$")
    printf '%s\n' "$probes" > "$probe_file" 2>/dev/null
    best=""
    best_score=0
    for candidate in $candidates; do
      score=$(tail -c 524288 -- "$candidate" 2>/dev/null | grep -c -F -f "$probe_file" 2>/dev/null)
      [ -n "$score" ] || score=0
      if [ "$score" -gt "$best_score" ]; then
        best=$candidate
        best_score=$score
      fi
    done
    rm -f "$probe_file" 2>/dev/null
    [ -n "$best" ] && [ "$best_score" -gt 0 ] && file=$best
  fi
  [ -n "$file" ] || file=$(printf '%s\n' "$candidates" | head -1)
  [ -n "$file" ] || error "no Claude transcript for $cwd" 23
  [ "${TMUXWEB_STATUS_ONLY:-0}" = 1 ] && status_emit "$file"
  header "$(basename "$file" .jsonl)" jsonl "$file"
  tail -c "$payload_bytes" -- "$file" 2>/dev/null | emit
  exit 0
fi

if [ "$provider" = codex ]; then
  bound_session=0
  id=""
  file=""
  # `codex resume <id>` names the session outright; the title index and the cwd scan
  # below both guess, and the guess picks a sibling session when several run here
  hint=""
  if [ -d /proc ] && [ -d "$HOME/.codex/thread-writer-locks" ] && command -v python3 >/dev/null 2>&1; then
    hint=$(python3 -I -c __CODEX_WRITER__ "$pane_pid" 2>/dev/null) || error "Codex thread unavailable" 23
    [ "$hint" != pending ] || error "this session has no messages yet" 23
  fi
  if [ -z "$hint" ]; then hint=$(session_hint "$pane_pid") || hint=""; fi
  if [ -n "$hint" ]; then
    if [ "${#hint}" -eq 36 ]; then
      exact=$(find "$HOME/.codex/sessions" \( -name "*-$hint.jsonl" -o -name "$hint.jsonl" \) 2>/dev/null | head -1)
      [ -n "$exact" ] || error "this session has no messages yet" 23
    else
      exact=$(find "$HOME/.codex/sessions" -name "*$hint*.jsonl" 2>/dev/null | head -1)
    fi
    if [ -n "$exact" ]; then
      file=$exact
      id=$hint
      case "$file" in *-"$hint".jsonl|*/"$hint".jsonl) bound_session=1;; esac
    fi
  fi
  # Never use another Bot conversation's matching title or cwd as proof.
  if [ -n "$bot_chat" ] && [ "$bound_session" != 1 ]; then
    error "Codex Bot conversation identity unavailable" 23
  fi
  short=$(printf '%s' "$title" | sed 's/ |.*//')
  if [ -z "$file" ] && [ -n "$short" ] && [ -f "$HOME/.codex/session_index.jsonl" ]; then
    # codex writes compact JSON (no space after the colon), so match both spellings;
    # only the spaced form used to be tried, which silently disabled this whole lookup
    id=$(grep -F -e "\"thread_name\":\"$short\"" -e "\"thread_name\": \"$short\"" \
      "$HOME/.codex/session_index.jsonl" 2>/dev/null \
      | tail -1 | sed -n 's/.*"id"[[:space:]]*:[[:space:]]*"\([^"]*\)".*/\1/p')
  fi
  [ -z "$file" ] && [ -n "$id" ] && file=$(find "$HOME/.codex/sessions" -name "*$id*.jsonl" 2>/dev/null | head -1)
  if [ -z "$file" ]; then
    # newest first: a fresh session in this cwd is the one just written, and `find`
    # hands back directory order, which picked older siblings
    candidates=$(find "$HOME/.codex/sessions" -name '*.jsonl' -mtime -30 2>/dev/null | head -300)
    candidates=$(ls -t $candidates 2>/dev/null)
    matches=""
    for candidate in $candidates; do
      if head -c 2000 -- "$candidate" 2>/dev/null | grep -qF -- "\"cwd\": \"$cwd\"" \
        || head -c 2000 -- "$candidate" 2>/dev/null | grep -qF -- "\"cwd\":\"$cwd\""; then
        matches="$matches $candidate"
      fi
    done
    count=$(printf '%s\n' $matches | grep -c . 2>/dev/null)
    if [ "${count:-0}" -eq 1 ]; then
      file=$(printf '%s\n' $matches | head -1)
    elif [ "${count:-0}" -gt 1 ]; then
      # several fresh sessions in one directory: pick the one whose tail the screen
      # actually shows, the same scoring the Claude branch uses
      probes=$(${TMUX_BIN:-tmux} capture-pane -p -J -t "$pane" -S -80 2>/dev/null | awk 'length($0) >= 24' | tail -20)
      probe_file=$(mktemp 2>/dev/null || printf '/tmp/tmuxweb-probes.%s' "$$")
      printf '%s\n' "$probes" > "$probe_file" 2>/dev/null
      best=""
      best_score=0
      for candidate in $matches; do
        score=$(tail -c 262144 -- "$candidate" 2>/dev/null | grep -c -F -f "$probe_file" 2>/dev/null)
        [ -n "$score" ] || score=0
        if [ "$score" -gt "$best_score" ]; then best=$candidate; best_score=$score; fi
      done
      rm -f "$probe_file" 2>/dev/null
      [ -n "$best" ] && [ "$best_score" -gt 0 ] && file=$best
      [ -n "$file" ] || file=$(printf '%s\n' $matches | head -1)
    fi
  fi
  [ -n "$file" ] || error "no Codex transcript for $cwd" 23
  [ "${TMUXWEB_STATUS_ONLY:-0}" = 1 ] && status_emit "$file"
  [ -n "$id" ] || id=$(basename "$file" .jsonl | sed 's/^rollout-[0-9T:.-]*-//')
  printf 'TMUXWEB_BOUND%s%s\n' "$sep" "${bound_session:-0}"
  size=$(stat -c '%s' -- "$file" 2>/dev/null || stat -f '%z' -- "$file" 2>/dev/null)
  if [ "${size:-0}" -gt "$payload_bytes" ] && command -v python3 >/dev/null 2>&1; then
    printf 'TMUXWEB_WINDOW%s%s\n' "$sep" codex
    header "$id" jsonl "$file"
    # Pin the reverse scan to the same byte offset that the next append uses.
    (python3 -I -c __CODEX_WINDOW__ "$file" "${stamps##* }" "$limit" "$payload_bytes" 2>/dev/null ||
      tail -c "$payload_bytes" -- "$file" 2>/dev/null) | emit
  else
    header "$id" jsonl "$file"
    tail -c "$payload_bytes" -- "$file" 2>/dev/null | emit
  fi
  exit 0
fi

if [ "$provider" = kimi ]; then
  # Several sessions can share a cwd and a title, and only the one being written now
  # has messages: pick the newest by updatedAt (falling back to the file mtime).
  # Picking the first glob match landed on dead sessions and reported "no messages".
  kimi_stamp() {
    value=$(sed -n 's/.*"updatedAt"[[:space:]]*:[[:space:]]*\([0-9]\{10,\}\).*/\1/p' "$1" 2>/dev/null | head -1)
    if [ -z "$value" ]; then
      value=$(stat -c %Y -- "$1" 2>/dev/null || stat -f %m -- "$1" 2>/dev/null || echo 0)
    fi
    case $value in
      [0-9][0-9][0-9][0-9][0-9][0-9][0-9][0-9][0-9][0-9][0-9][0-9]*) value=$((value / 1000)) ;;
    esac
    printf '%s' "${value:-0}"
  }
  pick_kimi() {  # $1 = 1 -> require the pane title to appear in state.json
    best=0
    best_wire=""
    best_id=""
    for state in "$HOME"/.kimi-code/sessions/wd_*/session_*/state.json; do
      [ -f "$state" ] || continue
      grep -qF -- "$cwd" "$state" 2>/dev/null || continue
      grep -qF '"archived": true' "$state" 2>/dev/null && continue
      wire=$(dirname "$state")/agents/main/wire.jsonl
      [ -f "$wire" ] || continue
      if [ "$1" = 1 ]; then
        [ -n "$title" ] || continue
        grep -qF -- "$title" "$state" 2>/dev/null || continue
      fi
      stamp=$(kimi_stamp "$state")
      if [ "$best_wire" = "" ] || [ "$stamp" -gt "$best" ]; then
        best=$stamp
        best_wire=$wire
        best_id=$(basename "$(dirname "$state")")
      fi
    done
    found=$best_wire
    found_id=$best_id
  }
  file=""
  id=""
  found=""
  found_id=""
  # Native presence belongs to the worker, not necessarily the tmux root PID.
  if command -v python3 >/dev/null 2>&1; then
    pid=$(${TMUX_BIN:-tmux} display-message -p -t "$pane" '#{pane_pid}' 2>/dev/null)
    marker=$(python3 -I -c __KIMI_PRESENCE__ "$cwd" "$pid" 2>/dev/null) || {
      [ "$?" = 3 ] && error "this session has no messages yet" 23
      error "Kimi 会话登记无法核对，请稍后重试" 23
    }
    if [ -n "$marker" ]; then
      folder=${marker%/presence/*}
      found=$folder/agents/main/wire.jsonl
      found_id=${folder##*/}
      [ "${TMUXWEB_STATUS_ONLY:-0}" = 1 ] || printf 'TMUXWEB_PRESENCE%s%s\n' "$sep" "$marker"
    fi
  fi
  [ -n "$found" ] || pick_kimi 1
  [ -n "$found" ] || pick_kimi 0
  file=$found
  id=$found_id
  [ -n "$file" ] || error "no Kimi transcript for $cwd" 23
  [ "${TMUXWEB_STATUS_ONLY:-0}" = 1 ] && status_emit "$file"
  header "$id" jsonl "$file"
  tail -c "$payload_bytes" -- "$file" 2>/dev/null | emit
  exit 0
fi

# One extra visible row proves has_more, including on older sqlite CLIs.
limit=$((limit + 1))
history_id=${3:-0}
case "$history_id" in *[!0-9]*) exit 24;; esac
# hermes: prefer the per-session jsonl the CLI keeps, else query state.db
pane_pid=$(${TMUX_BIN:-tmux} display-message -p -t "$pane" '#{pane_pid}' 2>/dev/null)
sid=$(session_hint "$pane_pid") || sid=""
# 锚点必须是 agent 进程自己的启动时间：pane_pid 是壳，agent 在 pane 里重启后
# 壳的时间还是 pane 建的那天，"最近启动" 就会配到旧会话。找不到 agent 进程
# （比如刚退出）才回落到 pane 的启动时间。
anchor_pid=$(hermes_agent_pid "$pane_pid") || anchor_pid=""
[ -n "$anchor_pid" ] || anchor_pid=$pane_pid
# agent 启动的绝对时间：挑会话时用来判断「哪个会话是这个窗口的」
pane_elapsed=$(ps -o etime= -p "$anchor_pid" 2>/dev/null | tr -d ' ' | awk -F'[-:]' '
  { if (NF==4) s=$1*86400+$2*3600+$3*60+$4
    else if (NF==3) s=$1*3600+$2*60+$3
    else if (NF==2) s=$1*60+$2
    else s=$1
    print s }')
[ -n "$pane_elapsed" ] || pane_elapsed=0
started_at=$(( $(date +%s) - pane_elapsed ))
if [ -z "$sid" ]; then
  sid=$(hermes_terminal_session "$pane" "$started_at"); crumb_state=$?
  # 条子还是上一个进程的：这个 agent 刚启动、会话还没建好。此时按目录或时间去猜
  # 只会配到别人的旧对话，宁可先空着等它。
  [ "$crumb_state" = 2 ] && error "this session has no messages yet" 23
  [ "$crumb_state" = 0 ] || sid=""
fi
if [ -n "$sid" ] && [ -f "$HOME/.hermes/sessions/$sid.jsonl" ]; then
  header "$sid" hermes-jsonl "$HOME/.hermes/sessions/$sid.jsonl"
  tail -c "$payload_bytes" -- "$HOME/.hermes/sessions/$sid.jsonl" 2>/dev/null | emit
  exit 0
fi
sqlite_bin=""
if command -v sqlite3 >/dev/null 2>&1; then
  sqlite_bin=$(command -v sqlite3)
else
  # non-interactive ssh sessions often miss conda/pyenv/homebrew PATHs
  for candidate in "$HOME/miniconda3/bin/sqlite3" "$HOME/anaconda3/bin/sqlite3" \
      "$HOME/.local/bin/sqlite3" /usr/local/bin/sqlite3 /usr/bin/sqlite3 /opt/homebrew/bin/sqlite3; do
    if [ -x "$candidate" ]; then sqlite_bin=$candidate; break; fi
  done
  if [ -z "$sqlite_bin" ] && command -v bash >/dev/null 2>&1; then
    sqlite_bin=$(bash -lc 'command -v sqlite3' 2>/dev/null | tail -1)
  fi
fi
if [ -n "$sqlite_bin" ] && [ -f "$HOME/.hermes/state.db" ] \
    && "$sqlite_bin" -readonly -json :memory: 'select 1' >/dev/null 2>&1; then
  cwd_sql=$(printf '%s' "$cwd" | sed "s/'/''/g")
  if [ -z "$sid" ]; then
    # 同一个 cwd 里常常并存好几个 hermes 会话（每个 pane 一个）。按「最近活跃」挑会让所有
    # pane 都落到同一个会话上——看着就是几个窗口显示一样的对话。改成挑起始时间离本 pane
    # 启动最近的：pane 是 `hermes` 之后才有的会话，谁先起就是谁。
    sid=$("$sqlite_bin" -readonly "$HOME/.hermes/state.db" \
      "select s.id from sessions s where s.cwd='$cwd_sql' order by abs(coalesce(s.started_at,0) - $started_at) asc limit 1" 2>/dev/null)
    if [ -z "$sid" ]; then
      # 这个 cwd 没记过会话（pane 里换过目录、或者是别的 profile 起的）：退一步按
      # 「启动时间最接近本 pane」挑。只认这个 agent 启动后两分钟内建的会话：不设
      # 这个窗口，新窗口会话落库前的几秒会配到别的目录的旧对话（定时任务之类）。
      sid=$("$sqlite_bin" -readonly "$HOME/.hermes/state.db" \
        "select s.id from sessions s where coalesce(s.started_at,0) between $started_at - 5 and $started_at + 120 order by abs(coalesce(s.started_at,0) - $started_at) asc limit 1" 2>/dev/null)
    fi
  fi
  [ -n "$sid" ] || error "this session has no messages yet" 23
  model=$("$sqlite_bin" -readonly "$HOME/.hermes/state.db" \
    "select coalesce(model,'') from sessions where id='$sid'" 2>/dev/null | head -1)
  # 模型走哪个 provider（config.yaml 的 model.provider），下拉里要显示出来。
  # 必须在 header 之前打印：header 末尾那行 TMUXWEB_PAYLOAD 是负载的开始，
  # 后面再补 header 字段会被当成负载（声明 gzip、实际是明文 → Not a gzipped file）。
  route=$(provider_hint "$pane_pid" || true)
  if [ -z "$route" ]; then
    route=$(awk '/^model:[[:space:]]*$/{f=1;next} f&&/^[^[:space:]]/{exit}
        f&&/^[[:space:]]+provider:/{sub(/^[[:space:]]+provider:[[:space:]]*/,"");gsub(/"/,"");print;exit}' \
      "$HOME/.hermes/config.yaml" 2>/dev/null)
  fi
  printf 'TMUXWEB_MODEL%s%s\nTMUXWEB_MODEL_PROVIDER%s%s\n' "$sep" "$model" "$sep" "$route"
  header "$sid" hermes-rows "$HOME/.hermes/state.db"
  # 必须走 emit：header 已经声明白 "$encoding"，这里直接 cat 会让客户端拿到
  # "声明 gzip、实际明文" 的负载（报 Not a gzipped file）
  # Filter the short activity hints on the source host, before transport.
  # Without Python the sqlite CLI below still returns categorical metadata.
  if command -v python3 >/dev/null 2>&1; then
    if rows=$(python3 - "$HOME/.hermes/state.db" "$sid" "$limit" "$history_id" <<'PREVIEW'
__HERMES_PYTHON__
import json, sqlite3, sys
db = sqlite3.connect("file:%s?mode=ro" % sys.argv[1], uri=True, timeout=5)
db.row_factory = sqlite3.Row
print(json.dumps([dict(r) for r in hermes_rows(db, sys.argv[2], int(sys.argv[3]), int(sys.argv[4] or 0))], ensure_ascii=False))
PREVIEW
    ); then
      printf '%s' "$rows" | emit
      exit 0
    fi
  fi
  final_expr=0
  if "$sqlite_bin" -readonly "$HOME/.hermes/state.db" 'select finish_reason,tool_calls from messages limit 0' >/dev/null 2>&1; then
    final_expr="(finish_reason in ('stop','end_turn') and coalesce(tool_calls,'') in ('','null','[]'))"
  fi
  if [ "${history_id:-0}" -gt 0 ]; then
    "$sqlite_bin" -readonly -json "$HOME/.hermes/state.db" \
      "select id, role, content, timestamp from messages where session_id='$sid' and active=1 and id<=$history_id and role in ('user','assistant') and coalesce(content,'')<>'' order by id desc limit $limit" 2>/dev/null | emit
  elif "$sqlite_bin" -readonly "$HOME/.hermes/state.db" "select tool_name,tool_call_id,tool_calls,json_valid('[]') from messages limit 0" >/dev/null 2>&1; then
    "$sqlite_bin" -readonly -json "$HOME/.hermes/state.db" "__HERMES_STEPS__" 2>/dev/null | emit
  else
    "$sqlite_bin" -readonly -json "$HOME/.hermes/state.db" \
      "select id, role, content, timestamp, $final_expr as turn_final from messages where session_id='$sid' and active=1 and role in ('user','assistant') and coalesce(content,'')<>'' order by id desc limit $limit" 2>/dev/null | emit
  fi
  exit 0
fi

# last resort: a Hermes install always ships a python3 runtime, so use its
# stdlib sqlite3 module instead of requiring a sqlite3 binary.
py=""
if command -v python3 >/dev/null 2>&1; then
  py=$(command -v python3)
else
  for candidate in "$HOME"/.hermes/tools/python-*/bin/python3 "$HOME/miniconda3/bin/python3" \
      "$HOME/anaconda3/bin/python3" /usr/local/bin/python3 /usr/bin/python3; do
    if [ -x "$candidate" ]; then py=$candidate; break; fi
  done
fi
if [ -n "$py" ] && [ -f "$HOME/.hermes/state.db" ]; then
  exec "$py" - "$HOME/.hermes/state.db" "$cwd" "$sid" "$limit" "$started_at" "$history_id" <<'PYTHON'
__HERMES_PYTHON__
import json
import os
import sqlite3
import sys

db, cwd, sid, limit = sys.argv[1], sys.argv[2], sys.argv[3], int(sys.argv[4])
pane_start = float(sys.argv[5]) if len(sys.argv) > 5 and sys.argv[5].strip() else 0.0
sep = "<::>"
try:
    con = sqlite3.connect("file:%s?mode=ro" % db, uri=True, timeout=5)
    con.row_factory = sqlite3.Row
    if not sid:
        row = con.execute(
            # 新 pane 的会话往往还是空的：别因为"空"就把别人的旧对话挑过来
            "select s.id from sessions s where s.cwd=? order by abs(coalesce(s.started_at,0) - ?)"
            " asc limit 1",
            (cwd, pane_start),
        ).fetchone()
        sid = row["id"] if row else ""
    if not sid:
        # 这个 cwd 没有会话记录时退一步：只认本 agent 启动后两分钟内建的会话，
        # 否则新窗口会话落库前会配到别的目录的旧对话
        row = con.execute(
            "select s.id from sessions s where coalesce(s.started_at,0) between ? - 5 and ? + 120"
            " order by abs(coalesce(s.started_at,0) - ?) asc limit 1",
            (pane_start, pane_start, pane_start),
        ).fetchone()
        sid = row["id"] if row else ""
    if not sid:
        sys.stdout.write("TMUXWEB_ERROR%sthis session has no messages yet\n" % sep)
        sys.exit(23)
    rows = [dict(row) for row in hermes_rows(con, sid, limit, int(sys.argv[6]) if len(sys.argv)>6 else None)]
except Exception as exc:  # noqa: BLE001 - report and let the caller fall back
    sys.stderr.write("hermes transcript export failed: %s\n" % exc)
    sys.exit(4)
info = os.stat(db)
model = ""
try:
    row = con.execute("select coalesce(model,'') from sessions where id=?", (sid,)).fetchone()
    if row:
        model = row[0] or ""
except Exception:  # noqa: BLE001 - the model line is optional
    model = ""
route = ""
try:
    import re as _re
    with open(os.path.expanduser("~/.hermes/config.yaml"), errors="replace") as handle:
        _inside = False
        for _line in handle.read().splitlines():
            if not _inside:
                if _re.match(r"^model:\s*$", _line):
                    _inside = True
                continue
            if _line and not _line[0].isspace():
                break
            _m = _re.match(r'^\s+provider:\s*"?([\w./-]+)"?', _line)
            if _m:
                route = _m.group(1)
                break
except Exception:  # noqa: BLE001 - the route line is optional too
    route = ""
sys.stdout.write(
    "TMUXWEB_STATUS%sunknown\nTMUXWEB_PROVIDER%shermes\nTMUXWEB_SESSION%s%s\nTMUXWEB_FORMAT%shermes-rows\n"
    "TMUXWEB_PRIMARY%s%s\nTMUXWEB_ENCODING%snone\nTMUXWEB_MODEL%s%s\n"
    "TMUXWEB_MODEL_PROVIDER%s%s\nTMUXWEB_STAMP%s%d %d\nTMUXWEB_PAYLOAD\n"
    % (sep, sep, sep, sid, sep, sep, db, sep, sep, model, sep, route,
       sep, int(info.st_mtime), info.st_size)
)
sys.stdout.write(json.dumps(rows, ensure_ascii=False))
PYTHON
  exit $?
fi
error "no Hermes transcript source on this host (no session jsonl, no sqlite3, no python3)" 24
""".replace("#{pane_title}", HARNESS_TITLE_FORMAT).replace(
    "__HERMES_STEPS__", transcript_reader.HERMES_STEPS_SQL.replace("__FINAL__", "$final_expr")
    .replace("__PREVIEW__", "NULL").replace("?1", "'$sid'").replace("?2", "$limit")).replace(
    "__BOT_HOME__", shlex.quote(_REMOTE_BOT_HOME)).replace(
    "__CODEX_WINDOW__", shlex.quote(_CODEX_WINDOW)).replace(
    "__CODEX_WRITER__", shlex.quote("import os, re, sys\nfrom pathlib import Path\n" +
        inspect.getsource(transcript_reader.codex_live_thread) +
        "\nsid = codex_live_thread(Path.home(), sys.argv[1])\nprint('pending' if sid == '' else sid or '')")).replace(
    "__HERMES_PYTHON__", "HERMES_STEPS_SQL = " + repr(transcript_reader.HERMES_STEPS_SQL) +
    "\nPROGRAMS = " + repr(transcript_reader.PROGRAMS) +
    "\nAGENT_TOOLS = " + repr(transcript_reader.AGENT_TOOLS) +
    "\n" + inspect.getsource(transcript_reader.step_args) +
    "\n" + inspect.getsource(transcript_reader.step_preview) +
    "\n" + inspect.getsource(transcript_reader.hermes_rows)).replace(
    "__KIMI_PRESENCE__", shlex.quote(Path(kimi_presence.__file__).read_text(encoding="utf-8")))


# Follow-up script for a pane whose transcript file is already known: it only
# stats the file and streams the bytes written since the last poll, so a busy
# agent costs "new bytes" instead of the whole 4 MB window every second.
REMOTE_TRANSCRIPT_TAIL_SCRIPT = r"""
file=$1
offset=${2:-0}
pane=$4
cap=${3:-4194304}
[ -f "$file" ] || exit 25
size=$(stat -c '%s' -- "$file" 2>/dev/null || stat -f '%z' -- "$file" 2>/dev/null) || exit 26
stamp=$(stat -c '%Y' -- "$file" 2>/dev/null || stat -f '%m' -- "$file" 2>/dev/null) || exit 26
mode=full
start=1
if [ "$size" -gt "$cap" ]; then start=$((size - cap + 1)); fi
if [ "$offset" -gt 0 ] && [ "$offset" -le "$size" ] && [ $((size - offset)) -le "$cap" ]; then
  mode=append
  start=$((offset + 1))
fi
encoding=none
if command -v gzip >/dev/null 2>&1; then encoding=gzip; fi
truncated=0
if [ "$start" -gt 1 ]; then truncated=1; fi
title=$(${TMUX_BIN:-tmux} display-message -p -t "$pane" '#{pane_title}' 2>/dev/null)
printf 'TMUXWEB_MODE<::>%s\nTMUXWEB_TRUNCATED<::>%s\nTMUXWEB_ENCODING<::>%s\nTMUXWEB_TITLE<::>%s\nTMUXWEB_STAMP<::>%s %s\nTMUXWEB_PAYLOAD\n' \
  "$mode" "$truncated" "$encoding" "$title" "$stamp" "$size"
if [ "$encoding" = gzip ]; then
  tail -c +"$start" -- "$file" 2>/dev/null | gzip -c
else
  tail -c +"$start" -- "$file" 2>/dev/null
fi
""".replace("#{pane_title}", HARNESS_TITLE_FORMAT)

# Parsed remote transcripts are cached per (host, pane, limit) so a 1s UI poll
# only costs a tiny stat when nothing changed.
TRANSCRIPT_CACHE_LOCK = threading.Lock()
TRANSCRIPT_CACHE: dict[tuple, dict] = {}
TRANSCRIPT_CACHE_TTL = 2.0
# A poll that costs one ssh round trip should not happen every second on a slow
# host: remember how long the last pull took and reuse the parse for that long.
_TRANSCRIPT_TTL: dict[str, float] = {}


def transcript_ttl(host_id: str) -> float:
    return _TRANSCRIPT_TTL.get(host_id, TRANSCRIPT_CACHE_TTL)


def note_transcript_latency(host_id: str, elapsed: float) -> None:
    _TRANSCRIPT_TTL[host_id] = max(TRANSCRIPT_CACHE_TTL, min(10.0, round(elapsed, 1)))
TRANSCRIPT_CACHE_SIZE = 64


# Per (host, pane) incremental state: where we stopped reading and the bytes we
# have accumulated, so later polls only carry the new tail.
TRANSCRIPT_STATE_LOCK = threading.Lock()
TRANSCRIPT_STATE: dict[tuple, dict] = {}
TRANSCRIPT_STATE_SIZE = 64
TRANSCRIPT_BUFFER_BYTES = 4 * 1024 * 1024
# Formats whose primary is a plain-text transcript file, so the follow path
# may tail it for appended bytes. hermes-rows pins a SQLite database as its
# primary: tailing it appends binary pages to the JSON buffer, and every
# follow poll then fails to parse ("remote message rows are not valid JSON").
# Rows always re-run discovery (a fresh sqlite query) instead.
TAILABLE_TRANSCRIPT_FORMATS = frozenset({"jsonl", "hermes-jsonl"})
# A torn rows payload must not blank the chat when the previous poll was
# fine: serve the last good parse while it is fresh. Past this age the
# error surfaces, so a persistent failure is never hidden.
ROWS_STALE_FALLBACK_SECONDS = 60.0


def transcript_state(host_id: str, pane_id: str) -> dict | None:
    with TRANSCRIPT_STATE_LOCK:
        return TRANSCRIPT_STATE.get((host_id, pane_id))


def store_transcript_state(host_id: str, pane_id: str, state: dict) -> None:
    with TRANSCRIPT_STATE_LOCK:
        TRANSCRIPT_STATE[(host_id, pane_id)] = state
        used = 0
        for index, (k, v) in enumerate(sorted(TRANSCRIPT_STATE.items(), key=lambda item: -item[1].get("at", 0))):
            used += sys.getsizeof(v.get("buffer")) + sys.getsizeof(v.get("remainder"))
            if index >= TRANSCRIPT_STATE_SIZE or used > 64 * 1024 * 1024:
                TRANSCRIPT_STATE.pop(k, None)


def drop_transcript_state(host_id: str, pane_id: str) -> None:
    with TRANSCRIPT_STATE_LOCK:
        TRANSCRIPT_STATE.pop((host_id, pane_id), None)


def cache_entry(key: tuple):
    with TRANSCRIPT_CACHE_LOCK:
        return TRANSCRIPT_CACHE.get(key)


def store_cache_entry(key: tuple, entry: dict) -> None:
    # Count retained text and nested tool/widget payloads once at insertion.
    def weight(value):
        if isinstance(value, dict):
            return sys.getsizeof(value) + sum(weight(v) for v in value.values())
        if isinstance(value, (list, tuple)):
            return sys.getsizeof(value) + sum(weight(v) for v in value)
        return sys.getsizeof(value)

    entry["weight"] = weight(entry["data"])
    with TRANSCRIPT_CACHE_LOCK:
        TRANSCRIPT_CACHE[key] = entry
        used = 0
        for index, (k, v) in enumerate(sorted(TRANSCRIPT_CACHE.items(), key=lambda item: -item[1].get("at", 0))):
            used += v.get("weight", 0)
            if index >= TRANSCRIPT_CACHE_SIZE or used > 32 * 1024 * 1024:
                TRANSCRIPT_CACHE.pop(k, None)


def _parse_info_output(text: str) -> dict:
    """``TMUXWEB_*<::>value`` lines from a helper that prints no payload
    (restart info): the same header shape as parse_transcript_response,
    without requiring a TMUXWEB_PAYLOAD marker."""
    info = {}
    for line in (text or "").splitlines():
        if "<::>" not in line:
            continue
        key, value = line.split("<::>", 1)
        info[key.strip()] = value.strip()
    return info


def _split_argv(text: str) -> list[str]:
    """Best-effort argv split for a ``ps -o args=`` line: quoted arguments
    survive shlex; a malformed line falls back to plain whitespace."""
    try:
        return shlex.split(text or "")
    except ValueError:
        return (text or "").split()


def parse_transcript_response(stdout: bytes) -> tuple[dict, str]:
    """Split the helper's header block from the (possibly gzipped) payload.

    Header lines are plain text; the payload is JSONL, gzipped on the wire when
    the remote host has gzip, because a serialized transcript is mostly repeated
    JSON and the remote uplink is the bottleneck.
    """
    marker = b"\nTMUXWEB_PAYLOAD\n"
    index = stdout.find(marker)
    header_bytes = stdout if index < 0 else stdout[:index]
    header = {}
    for line in header_bytes.decode(errors="replace").splitlines():
        if "<::>" not in line:
            continue
        key, value = line.split("<::>", 1)
        header[key.strip()] = value.strip()
    if header.get("TMUXWEB_ERROR"):
        raise RuntimeError(header["TMUXWEB_ERROR"])
    if index < 0:
        raise RuntimeError("remote transcript response is incomplete")
    payload = stdout[index + len(marker):]
    if header.get("TMUXWEB_ENCODING") == "gzip" and payload:
        try:
            payload = gzip.decompress(payload)
        except (OSError, EOFError) as exc:
            raise RuntimeError("cannot decode the remote transcript payload: %s" % exc) from None
    return header, payload.decode(errors="replace")


REMOTE_LIST_SCRIPT = r"""
dir=$1
if [ ! -d "$dir" ]; then
  printf 'TMUXWEB_ERROR\tnot a directory: %s\n' "$dir"
  exit 3
fi
printf 'TMUXWEB_PATH\t%s\n' "$(cd "$dir" 2>/dev/null && pwd -P)"
# 类型用 POSIX test 判断，大小/时间按平台挑 stat：
# GNU 的 find 打印选项和 `stat -c` 在 macOS 上都没有，BSD `stat -f` 的 %H 系列也不稳，
# 所以两边都试、都不依赖专有输出格式。
find "$dir" -mindepth 1 -maxdepth 1 -exec sh -c '
  for p in "$@"; do
    if [ -L "$p" ]; then k=l
    elif [ -d "$p" ]; then k=d
    elif [ -f "$p" ]; then k=f
    else k=o
    fi
    size=0
    mtime=0
    if stat -c %s "$p" >/dev/null 2>&1; then
      size=$(stat -c %s "$p" 2>/dev/null)
      mtime=$(stat -c %Y "$p" 2>/dev/null)
    else
      size=$(stat -f %z "$p" 2>/dev/null)
      mtime=$(stat -f %m "$p" 2>/dev/null)
    fi
    [ -n "$size" ] || size=0
    [ -n "$mtime" ] || mtime=0
    printf "%s\t%s\t%s\t%s\n" "$k" "$size" "$mtime" "$p"
  done
' sh {} +
"""


def parse_remote_listing(raw: str, directory: str, show_hidden: bool = False,
                        limit: int = 2000) -> dict:
    """Normalise remote find/stat output into the payload the local browser returns."""
    resolved = directory
    entries = []
    for line in raw.splitlines():
        if not line:
            continue
        if line.startswith("TMUXWEB_PATH\t"):
            resolved = line.split("\t", 1)[1]
            continue
        if line.startswith("TMUXWEB_ERROR\t"):
            raise RuntimeError(line.split("\t", 1)[1])
        fields = line.split("\t", 3)
        if len(fields) != 4:
            continue
        kind, size, mtime, path = fields
        name = os.path.basename(path.rstrip("/")) or path
        if not show_hidden and name.startswith("."):
            continue
        lowered = kind.lower()
        if lowered in {"d", "directory"} or lowered.startswith("directory"):
            entry_type = "dir"
            size_value = 0
        elif lowered in {"f", "regular file", "regular empty file"} or lowered.startswith("regular"):
            entry_type = "file"
            size_value = int(size) if size.isdigit() else 0
        elif lowered in {"l", "symbolic link"} or lowered.startswith("symbolic link"):
            entry_type = "link"
            size_value = int(size) if size.isdigit() else 0
        else:
            entry_type = "other"
            size_value = int(size) if size.isdigit() else 0
        try:
            mtime_value = float(mtime)
        except ValueError:
            mtime_value = 0.0
        entries.append({"name": name, "path": path, "type": entry_type, "size": size_value,
                        "mtime": mtime_value, "mode": ""})
    entries.sort(key=lambda item: (item["type"] != "dir", item["name"].lower()))
    truncated = len(entries) > limit
    if truncated:
        entries = entries[:limit]
    parent = os.path.dirname(resolved.rstrip("/")) or None
    return {"path": resolved, "parent": parent, "entries": entries, "truncated": truncated}


def ssh_mux_enabled() -> bool:
    return os.environ.get("TMUX_WEB_SSH_MUX", "1").strip().lower() not in {"0", "false", "no", "off"}


def control_persist_seconds() -> int:
    """How long a multiplexed SSH connection survives idle.

    60s was too short for a UI that polls every 10-20s: the socket died
    between polls, so every request paid a fresh TCP + key exchange and a
    jittery home uplink turned that into 8s of ConnectTimeout before the
    request even started. 600s keeps the connection across polls; a stale
    socket still falls back to a direct connection (see multiplex_failure).
    """
    try:
        return max(60, int(os.environ.get("TMUX_WEB_SSH_CONTROL_PERSIST", "600")))
    except ValueError:
        return 600


def ssh_mux_dir() -> Path:
    """Private directory holding SSH ControlMaster sockets.

    Multiplexing turns every remote tmux poll into a channel on an already
    authenticated connection instead of a fresh TCP + key exchange.
    """
    configured = os.environ.get("TMUX_WEB_SSH_MUX_DIR")
    if configured:
        directory = Path(configured).expanduser()
    else:
        base = os.environ.get("XDG_RUNTIME_DIR") or tempfile.gettempdir()
        directory = Path(base) / f"tmuxweb-mux-{os.getuid()}"
    directory.mkdir(parents=True, exist_ok=True)
    try:
        directory.chmod(0o700)
    except OSError:
        pass
    return directory


def head_bytes_cmd(count: int) -> str:
    return f"head -c {int(count)}"


def ssh_mux_path(host: dict) -> Path:
    # A connection authenticated with the old key cannot verify a new selection.
    route = [host, *(host.get("jump_chain") or [])]
    fields = ("hostname", "port", "username", "auth_type", "identity_file", "host_key")
    token = hashlib.sha256(json.dumps([[hop.get(k) for k in fields] for hop in route]).encode()).hexdigest()[:16]
    return ssh_mux_dir() / f"{host.get('id', 'unknown')}-{token}.sock"


def multiplex_failure(stderr: str) -> bool:
    lowered = (stderr or "").lower()
    return "control socket" in lowered or "multiplex" in lowered or "controlpath" in lowered


def identity_name(value: str) -> str:
    """Only a filename under the service account's .ssh, never an SSH expression."""
    name = value.strip().removeprefix("~/.ssh/")
    if not re.fullmatch(r"[\w][\w.@+-]{0,254}", name):
        raise ValueError("本机密钥请填写 ~/.ssh 下的文件名，如 id_ed25519")
    return name


def local_identity_files() -> list[str]:
    """Suggest key filenames without opening files or listing unrelated SSH data."""
    try:
        names = {p.name for p in (Path.home() / ".ssh").iterdir()
                 if not p.is_symlink() and p.is_file()}
    except FileNotFoundError:
        return []
    return sorted(name for name in names
                  if re.fullmatch(r"[\w][\w.@+-]{0,254}", name)
                  and not name.endswith((".pub", "-cert"))
                  and (name + ".pub" in names or name.startswith("id_") or name.endswith((".pem", ".key"))))


def validate_private_key_text(value: str) -> None:
    text = value.strip()
    if text.startswith(("ssh-ed25519 ", "ssh-rsa ", "ecdsa-sha2-")):
        raise ValueError("This is a public key, not a private key. Paste the complete OpenSSH private key.")
    valid_headers = (
        "-----BEGIN OPENSSH PRIVATE KEY-----", "-----BEGIN RSA PRIVATE KEY-----",
        "-----BEGIN EC PRIVATE KEY-----", "-----BEGIN PRIVATE KEY-----",
        "-----BEGIN ENCRYPTED PRIVATE KEY-----",
    )
    if not text.startswith(valid_headers) or "-----END " not in text:
        raise ValueError("Invalid private key format. Paste the complete private key including BEGIN/END lines.")


def host_key_fingerprint(host_key: str) -> str:
    parts = host_key.strip().split()
    if len(parts) < 3:
        raise ValueError("invalid host key")
    blob = base64.b64decode(parts[2], validate=True)
    digest = base64.b64encode(hashlib.sha256(blob).digest()).decode().rstrip("=")
    return "SHA256:" + digest


def scan_host_key(hostname: str, port: int = 22, timeout: int = 8) -> dict:
    completed = subprocess.run(
        ["ssh-keyscan", "-T", str(timeout), "-p", str(port), "-t", "ed25519,ecdsa,rsa", hostname],
        capture_output=True, text=True, timeout=timeout + 2, check=False,
    )
    keys = {}
    for line in completed.stdout.splitlines():
        parts = line.split()
        if len(parts) < 3 or parts[0].startswith("#"):
            continue
        try:
            fingerprint = host_key_fingerprint(line)
        except ValueError:
            continue
        keys.setdefault(fingerprint, {"host_key": line, "fingerprint": fingerprint, "algorithm": parts[1]})
    if not keys:
        raise RuntimeError(completed.stderr.strip() or "no SSH host key returned")
    choices = sorted(keys.values(), key=lambda key: key["algorithm"] != "ssh-ed25519")
    return {**choices[0], "keys": choices}  # old clients still see the preferred key


def pane_ref(host_id: str, pane_id: str) -> str:
    if not PANE_ID_RE.fullmatch(pane_id):
        raise ValueError("invalid pane id")
    if host_id == "localhost":
        return pane_id
    if not HOST_ID_RE.fullmatch(host_id):
        raise ValueError("invalid host id")
    return f"{host_id}~{pane_id}"


def split_pane_ref(value: str) -> tuple[str, str]:
    if PANE_ID_RE.fullmatch(value):
        return "localhost", value
    if "~" not in value:
        raise ValueError("invalid pane reference")
    host_id, pane_id = value.split("~", 1)
    # A child can publish one of its own SSH hosts. Preserve that child's
    # qualified target when stripping the outer federation node.
    inner = pane_id.split("~")
    if (not HOST_ID_RE.fullmatch(host_id) or len(inner) > 2 or
            (len(inner) == 2 and not HOST_ID_RE.fullmatch(inner[0])) or not PANE_ID_RE.fullmatch(inner[-1])):
        raise ValueError("invalid pane reference")
    return host_id, pane_id


PROCESS_TABLE_MARK = "__TMUXWEB_PROCESS_TABLE__"


def script_report(raw, pid):
    """Accept only the current pane generation and a recent fixed-vocabulary signal."""
    match = re.fullmatch(r"([0-9]+):([0-9]{13}):(working|blocked|done|idle|error)", str(raw))
    if not match or match[1] != str(pid):
        return None
    stamp = int(match[2]) / 1000
    if not -30 <= time.time() - stamp <= 3600:
        return None
    return {"state": match[3], "at": stamp}


def parse_tmux_panes(raw: str, host_id: str, separator: str = FIELD_SEPARATOR) -> list[dict]:
    panes = []
    for line in raw.splitlines():
        fields = line.split(separator)
        if len(fields) not in (12, 13, 14, 15, 16, 17, 19, 20):
            continue
        pane_id, target, session, window, window_name, index, command, title, path, active, width, height = fields[:12]
        activity = fields[12] if len(fields) > 12 else ""
        pane_pid = fields[13].strip() if len(fields) > 13 else ""
        if not PANE_ID_RE.fullmatch(pane_id):
            continue
        panes.append({
            "id": pane_ref(host_id, pane_id), "pane_id": pane_id, "host_id": host_id,
            "target": target, "session": session, "window": window, "window_name": window_name,
            "index": index, "command": command, "title": title, "path": path,
            "active": active == "1", "width": int(width), "height": int(height),
            "activity": int(activity) if str(activity).isdigit() else 0,
            **({"pane_pid": pane_pid} if pane_pid else {}),
            **({"script_signal": fields[14]} if len(fields) >= 15 and script_report(fields[14], pane_pid) else {}),
            **({"custom_name": fields[15].strip()} if len(fields) >= 16 and fields[15].strip() else {}),
        })
        if len(fields) == 20 and re.fullmatch(r"[0-9a-f]{24}/[0-9a-f]{24}", fields[19]):
            panes[-1]["bot_chat"] = fields[19]
        if len(fields) >= 19 and fields[16].startswith(("kimi/","hermes/")) and re.fullmatch(r"[0-9a-f]{64}", fields[17]):
            provider, sid = fields[16].split("/",1)
            if not sid or sleep_owner.SESSION.fullmatch(sid):
                panes[-1].update(sleep_owner=provider, sleep_build=fields[17],
                                 sleep_controller=fields[18])
                if sid:
                    panes[-1]["sleep_session"] = sid
    return panes


def _format_jump_spec(parsed: dict) -> str:
    return f"{parsed['username']}@{parsed['hostname']}:{parsed['port']}"


class UploadOffsetMismatch(RuntimeError):
    """The ``.part`` file on the far side is not where the client thinks it is."""

    def __init__(self, offset: str):
        super().__init__("upload offset mismatch")
        try:
            self.offset = int(str(offset).strip() or 0)
        except ValueError:
            self.offset = 0


class RemoteHostStore:
    def __init__(self, db_path: str | Path, key_path: str | Path):
        self.db_path = Path(db_path) if db_path != ":memory:" else db_path
        self.key_path = Path(key_path)
        self.fernet = Fernet(self._load_key())
        self.connection = sqlite3.connect(str(db_path), check_same_thread=False)
        # The column holds ciphertext, but this box can be a shared server: keep the
        # database readable by its owner only, like the key file next to it.
        if db_path != ":memory:":
            try:
                Path(db_path).chmod(0o600)
            except OSError:
                pass
        self.connection.row_factory = sqlite3.Row
        with self.connection:
            self.connection.execute("""
                CREATE TABLE IF NOT EXISTS remote_hosts (
                    id TEXT PRIMARY KEY, name TEXT NOT NULL, hostname TEXT NOT NULL,
                    port INTEGER NOT NULL, username TEXT NOT NULL, auth_type TEXT NOT NULL,
                    credential BLOB NOT NULL, host_key TEXT NOT NULL, fingerprint TEXT NOT NULL,
                    created_at REAL NOT NULL, enabled INTEGER NOT NULL DEFAULT 1,
                    position INTEGER NOT NULL DEFAULT 0, jump_host_id TEXT NOT NULL DEFAULT '',
                    jump_spec TEXT NOT NULL DEFAULT '', tmux_path TEXT NOT NULL DEFAULT ''
                )
            """)
            # One revocable token per host for the agent program: only the
            # sha256 of the token is stored, the plaintext is returned once
            # at issue time and never written anywhere else.
            self.connection.execute("""
                CREATE TABLE IF NOT EXISTS agent_tokens (
                    host_id TEXT PRIMARY KEY, token_hash TEXT NOT NULL,
                    created_at REAL NOT NULL, last_seen REAL
                )
            """)
            columns = {row[1] for row in self.connection.execute("PRAGMA table_info(remote_hosts)")}
            if "identity_file" not in columns:
                self.connection.execute("ALTER TABLE remote_hosts ADD COLUMN identity_file TEXT NOT NULL DEFAULT ''")
            if "transport" not in columns:  # databases from before the agent transport
                self.connection.execute(
                    "ALTER TABLE remote_hosts ADD COLUMN transport TEXT NOT NULL DEFAULT 'ssh'"
                )
            if "position" not in columns:  # databases from before manual ordering
                self.connection.execute(
                    "ALTER TABLE remote_hosts ADD COLUMN position INTEGER NOT NULL DEFAULT 0"
                )
            if "jump_host_id" not in columns:  # databases from before jump hosts
                self.connection.execute(
                    "ALTER TABLE remote_hosts ADD COLUMN jump_host_id TEXT NOT NULL DEFAULT ''"
                )
            if "jump_spec" not in columns:  # databases from before inline jump hosts
                self.connection.execute(
                    "ALTER TABLE remote_hosts ADD COLUMN jump_spec TEXT NOT NULL DEFAULT ''"
                )
            if "tmux_path" not in columns:  # databases from before the tmux path was remembered
                self.connection.execute(
                    "ALTER TABLE remote_hosts ADD COLUMN tmux_path TEXT NOT NULL DEFAULT ''"
                )

    def _load_key(self) -> bytes:
        if self.key_path.exists():
            return self.key_path.read_bytes().strip()
        self.key_path.parent.mkdir(parents=True, exist_ok=True)
        key = Fernet.generate_key()
        fd = os.open(self.key_path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        try:
            os.write(fd, key + b"\n")
        finally:
            os.close(fd)
        return key

    @staticmethod
    def parse_jump_spec(spec: str, *, default_user: str = "", default_port: int = 22) -> dict:
        """Parse ``[user@]host[:port]`` into a hop description.

        This lets a jump host be dialled without first saving it as a host of its
        own; it reuses the target's credential (a bastion that trusts the same key
        or password), which keeps credentials in one place.
        """
        spec = (spec or "").strip()
        if not spec:
            raise ValueError("jump host is empty")
        if "@" in spec:
            user, _, rest = spec.partition("@")
            user = user.strip()
        else:
            user, rest = default_user, spec
        rest = rest.strip()
        hostname, port = rest, int(default_port or 22)
        if rest.startswith("["):  # [ipv6]:port
            closing = rest.find("]")
            if closing < 0:
                raise ValueError("invalid jump host")
            hostname = rest[1:closing]
            tail = rest[closing + 1:]
            if tail.startswith(":"):
                port = int(tail[1:])
        elif rest.count(":") == 1:
            hostname, _, port_text = rest.partition(":")
            if port_text.isdigit():
                port = int(port_text)
            else:
                raise ValueError("invalid jump host port")
        elif rest.count(":") > 1:
            raise ValueError("wrap an IPv6 jump host in [] and add the port")
        hostname = hostname.strip()
        if not hostname or not user:
            raise ValueError("jump host needs a host and a user")
        if not (1 <= port <= 65535):
            raise ValueError("invalid jump host port")
        return {"hostname": hostname, "port": port, "username": user}

    def _checked_jump(self, jump_host_id: str | None, host_id: str = "") -> str:
        """Validate a jump reference: it must exist, not be self, and not loop."""
        jump_host_id = (jump_host_id or "").strip()
        if not jump_host_id:
            return ""
        if jump_host_id == host_id:
            raise ValueError("a host cannot be its own jump host")
        known = {row["id"] for row in self.connection.execute("SELECT id FROM remote_hosts")}
        if jump_host_id not in known:
            raise ValueError("jump host not found")
        seen = {host_id} if host_id else set()
        cursor = jump_host_id
        for _ in range(8):
            if cursor in seen:
                raise ValueError("jump host chain loops")
            seen.add(cursor)
            row = self.connection.execute(
                "SELECT jump_host_id FROM remote_hosts WHERE id = ?", (cursor,)
            ).fetchone()
            cursor = (row["jump_host_id"] if row else "") or ""
            if not cursor:
                return jump_host_id
        raise ValueError("jump host chain is too deep")

    @staticmethod
    def _validate_transport(transport: str) -> str:
        transport = (transport or "ssh").strip()
        if transport not in TRANSPORTS:
            raise ValueError("transport must be 'ssh' or 'agent'")
        return transport

    def add_host(self, *, name: str, hostname: str, port: int, username: str,
                 auth_type: str, credential: str, host_key: str, fingerprint: str,
                 jump_host_id: str = "", jump_spec: str = "", tmux_path: str = "",
                 transport: str = "ssh", identity_file: str = "") -> dict:
        if auth_type not in AUTH_TYPES:
            raise ValueError("invalid auth type")
        transport = self._validate_transport(transport)
        identity_file = identity_name(identity_file) if auth_type == "agent" and identity_file else ""
        if auth_type in {"password", "key"} and not credential:
            raise ValueError("this auth type needs a credential")
        if auth_type == "agent":
            credential = ""  # the local ssh agent / ~/.ssh keys prove identity
        if auth_type == "key":
            validate_private_key_text(credential)
        host_id = secrets.token_hex(8)
        if (jump_host_id or "").strip() and (jump_spec or "").strip():
            raise ValueError("choose a saved jump host or type one, not both")
        jump_host_id = self._checked_jump(jump_host_id)
        jump_spec = (jump_spec or "").strip()
        if jump_spec:
            parsed = self.parse_jump_spec(jump_spec, default_user=username, default_port=22)
            jump_spec = _format_jump_spec(parsed)
        encrypted = self.fernet.encrypt(credential.encode())
        position = self.connection.execute(
            "SELECT COALESCE(MAX(position), -1) + 1 FROM remote_hosts"
        ).fetchone()[0]
        with self.connection:
            self.connection.execute(
                "INSERT INTO remote_hosts (id, name, hostname, port, username, auth_type, credential,"
                " host_key, fingerprint, created_at, enabled, position, jump_host_id, jump_spec, tmux_path,"
                " transport, identity_file)"
                " VALUES (?,?,?,?,?,?,?,?,?,?,1,?,?,?,?,?,?)",
                (host_id, name, hostname, int(port), username, auth_type, encrypted,
                 host_key, fingerprint, time.time(), position, jump_host_id, jump_spec, tmux_path or "",
                 transport, identity_file),
            )
        return self.get_host(host_id)

    def get_host(self, host_id: str, *, include_credential: bool = False) -> dict:
        row = self.connection.execute("SELECT * FROM remote_hosts WHERE id = ?", (host_id,)).fetchone()
        if row is None:
            raise KeyError(host_id)
        result = dict(row)
        result["enabled"] = bool(result["enabled"])
        result.setdefault("transport", "ssh")   # rows written before the column existed
        encrypted = result.pop("credential")
        if include_credential:
            result["credential"] = self.fernet.decrypt(encrypted).decode()
        return result

    def list_hosts(self) -> list[dict]:
        return [self.get_host(row["id"]) for row in self.connection.execute(
            "SELECT id FROM remote_hosts ORDER BY position, created_at, name"
        )]

    def update_host(self, host_id: str, *, name: str | None = None, hostname: str | None = None,
                    port: int | None = None, username: str | None = None, auth_type: str | None = None,
                    credential: str | None = None, host_key: str | None = None,
                    fingerprint: str | None = None, jump_host_id: str | None = None,
                    jump_spec: str | None = None, tmux_path: str | None = None,
                    transport: str | None = None, identity_file: str | None = None) -> dict:
        """Edit a stored host. ``credential=None`` keeps the saved secret."""
        current = self.get_host(host_id, include_credential=True)
        auth = auth_type or current["auth_type"]
        if auth not in AUTH_TYPES:
            raise ValueError("invalid auth type")
        secret = current["credential"] if credential is None else credential
        if identity_file is None:
            identity_file = current["identity_file"]
        if auth == "agent":
            secret = ""
        if auth in {"password", "key"} and not secret:
            raise ValueError("password or private key is required")
        if auth == "key":
            validate_private_key_text(secret)
        fields = {
            "name": (name or current["name"]).strip(),
            "hostname": (hostname or current["hostname"]).strip(),
            "port": int(port or current["port"]),
            "username": (username or current["username"]).strip(),
            "auth_type": auth,
            "identity_file": identity_name(identity_file) if auth == "agent" and identity_file else "",
            "credential": self.fernet.encrypt(secret.encode()),
            "host_key": (host_key or current["host_key"]),
            "fingerprint": (fingerprint or current["fingerprint"]),
            "jump_host_id": self._checked_jump(
                current.get("jump_host_id", "") if jump_host_id is None else jump_host_id, host_id),
            "jump_spec": (current.get("jump_spec", "") if jump_spec is None else jump_spec or "").strip(),
            "tmux_path": (current.get("tmux_path", "") if tmux_path is None else tmux_path or "").strip(),
            "transport": (current.get("transport", "ssh") if transport is None
                          else self._validate_transport(transport)),
        }
        if fields["jump_host_id"] and fields["jump_spec"]:
            raise ValueError("choose a saved jump host or type one, not both")
        if fields["jump_spec"]:
            fields["jump_spec"] = _format_jump_spec(self.parse_jump_spec(
                fields["jump_spec"], default_user=fields["username"], default_port=22))
        if not fields["name"] or not fields["hostname"] or not fields["username"]:
            raise ValueError("name, hostname and username are required")
        with self.connection:
            self.connection.execute(
                "UPDATE remote_hosts SET name=?, hostname=?, port=?, username=?, auth_type=?,"
                " credential=?, host_key=?, fingerprint=?, jump_host_id=?, jump_spec=?, tmux_path=?,"
                " transport=?, identity_file=?"
                " WHERE id=?",
                (fields["name"], fields["hostname"], fields["port"], fields["username"],
                 fields["auth_type"], fields["credential"], fields["host_key"], fields["fingerprint"],
                 fields["jump_host_id"], fields["jump_spec"], fields["tmux_path"],
                 fields["transport"], fields["identity_file"], host_id),
            )
        return self.get_host(host_id)

    # -- agent tokens ------------------------------------------------------
    # The plaintext token is returned exactly once, by issue_agent_token.
    # Only its sha256 is stored; nothing here (or in the logs) ever sees the
    # plaintext again. Re-issuing rotates: the old token stops working at once.
    def issue_agent_token(self, host_id: str) -> str:
        self.get_host(host_id)          # KeyError when the host does not exist
        token = secrets.token_urlsafe(32)
        digest = hashlib.sha256(token.encode()).hexdigest()
        with self.connection:
            self.connection.execute(
                "INSERT INTO agent_tokens (host_id, token_hash, created_at, last_seen)"
                " VALUES (?,?,?,NULL)"
                " ON CONFLICT(host_id) DO UPDATE SET token_hash=excluded.token_hash,"
                " created_at=excluded.created_at, last_seen=NULL",
                (host_id, digest, time.time()),
            )
        LOGGER.info("agent token issued for host %s", host_id)
        return token

    def verify_agent_token(self, token: str) -> str | None:
        if not token or not isinstance(token, str):
            return None
        digest = hashlib.sha256(token.encode()).hexdigest()
        row = self.connection.execute(
            "SELECT host_id, token_hash FROM agent_tokens WHERE token_hash = ?", (digest,)
        ).fetchone()
        if row is None:
            return None
        # The lookup already matched, but compare in constant time anyway so
        # the check does not depend on the query planner's behaviour.
        if not hmac.compare_digest(row["token_hash"], digest):
            return None
        return row["host_id"]

    def revoke_agent_token(self, host_id: str) -> bool:
        with self.connection:
            cursor = self.connection.execute(
                "DELETE FROM agent_tokens WHERE host_id = ?", (host_id,))
        return cursor.rowcount > 0

    def agent_token_info(self, host_id: str) -> dict | None:
        row = self.connection.execute(
            "SELECT created_at, last_seen FROM agent_tokens WHERE host_id = ?", (host_id,)
        ).fetchone()
        if row is None:
            return None
        return {"created_at": row["created_at"], "last_seen": row["last_seen"]}

    def touch_agent_last_seen(self, host_id: str, at: float) -> None:
        with self.connection:
            self.connection.execute(
                "UPDATE agent_tokens SET last_seen=? WHERE host_id = ?", (float(at), host_id))

    def reorder_hosts(self, ordered_ids: list[str]) -> list[dict]:
        """Persist the sidebar order: the first id becomes position 0."""
        known = {row["id"] for row in self.connection.execute("SELECT id FROM remote_hosts")}
        if sorted(ordered_ids) != sorted(known):
            raise ValueError("the reorder list must contain every host exactly once")
        with self.connection:
            for position, host_id in enumerate(ordered_ids):
                self.connection.execute(
                    "UPDATE remote_hosts SET position=? WHERE id=?", (position, host_id)
                )
        return self.list_hosts()

    def delete_host(self, host_id: str) -> bool:
        with self.connection:
            # hosts that used it as a hop keep working directly instead of dangling
            self.connection.execute(
                "UPDATE remote_hosts SET jump_host_id = '' WHERE jump_host_id = ?", (host_id,)
            )
            self.connection.execute("DELETE FROM agent_tokens WHERE host_id = ?", (host_id,))
            cursor = self.connection.execute("DELETE FROM remote_hosts WHERE id = ?", (host_id,))
        return cursor.rowcount > 0

    def jump_chain(self, host: dict, limit: int = 5) -> list[dict]:
        """Inline ``jump_spec`` hop = one entry that reuses this host's credential."""
        """Every hop for a host, nearest first (A -> B -> C gives [B, C], both credentialed)."""
        spec = (host.get("jump_spec") or "").strip()
        if spec and not (host.get("jump_host_id") or "").strip():
            if not host.get("credential") and host.get("id"):
                # the inline hop borrows this host's secret, so it has to be loaded
                try:
                    host = self.get_host(host["id"], include_credential=True)
                except KeyError:
                    pass
            try:
                parsed = self.parse_jump_spec(spec, default_user=host.get("username") or "",
                                              default_port=22)
            except ValueError:
                return []
            return [{
                "id": "",
                "name": spec,
                "hostname": parsed["hostname"],
                "port": parsed["port"],
                "username": parsed["username"],
                # a bastion typed inline trusts the same key/password as the target
                "auth_type": host.get("auth_type") or "agent",
                "credential": host.get("credential") or "",
                "identity_file": host.get("identity_file") or "",
                "host_key": "",
                "inline": True,
            }]
        chain: list[dict] = []
        seen: set[str] = set()
        current = (host.get("jump_host_id") or "").strip()
        while current and len(chain) < max(1, limit):
            if current in seen:
                LOGGER.warning("jump chain loops at %s", current)
                break
            seen.add(current)
            try:
                hop = self.get_host(current, include_credential=True)
            except KeyError:
                break
            chain.append(hop)
            current = (hop.get("jump_host_id") or "").strip()
        return chain

    def jump_host(self, host: dict) -> dict | None:
        """The first hop for a host (with its credential) or None."""
        chain = self.jump_chain(host, limit=1)
        return chain[0] if chain else None


def _status_chunks(ids, max_chunks: int = 4, single_up_to: int = 8) -> list:
    """Split pane ids for parallel status probes.

    Small hosts stay one call (one round trip); a big host is split into
    contiguous chunks so the serial per-pane loop runs side by side instead
    of one pane after another. Shared by the SSH and agent transports.
    """
    if len(ids) <= single_up_to:
        return [ids]
    size = (len(ids) + max_chunks - 1) // max_chunks
    return [ids[i:i + size] for i in range(0, len(ids), size)]


class SSHRunner:
    def __init__(self, host: dict):
        self.host = host
        self.used_transports: set[str] = set()
        self.list_timings = None
        # the status sweep sets a short value: it would rather report "unknown"
        # than let one slow host stall the whole sweep
        self.capture_timeout: int | None = None
        # set by the app: persist the path we resolved so later sessions skip the probe
        self.on_tmux_bin = None
        # ``host["jump_chain"]`` is the resolved hops, nearest first, each with its
        # credential (see RemoteHostStore.jump_chain / the app's runner_for());
        # ``host["jump"]`` is kept as the first hop for callers that only need one.
        chain = host.get("jump_chain")
        if chain is None:
            first = host.get("jump")
            chain = [first] if first else []
        self.jump_chain = [hop for hop in chain if hop]
        self.jump = self.jump_chain[0] if self.jump_chain else None
        # set by the app when the stored host has no pinned key yet: it receives
        # the known_hosts line once the first connection succeeds
        self.on_host_key = None

    @staticmethod
    def _write_known_hosts(path: Path, pinned: str) -> Path:
        path.write_text((pinned.strip() + "\n") if pinned.strip() else "")
        path.chmod(0o600)
        return path

    def _known_hosts(self, directory: Path) -> Path:
        return self._write_known_hosts(directory / "known_hosts", self.host.get("host_key") or "")

    def _jump_known_hosts(self, directory: Path, hop: dict | None = None, index: int = 0) -> Path:
        hop = hop if hop is not None else (self.jump or {})
        return self._write_known_hosts(directory / f"known_hosts.jump{index}", hop.get("host_key") or "")

    def jump_description(self) -> str:
        return " -> ".join(f"{hop.get('username')}@{hop.get('hostname')}:{hop.get('port')}"
                           for hop in self.jump_chain)

    def _jump_options(self, *, identity_file: str | None, known_hosts: str,
                      hop: dict | None = None, nested_proxy: str | None = None) -> list[str]:
        """The inner ssh that carries the tunnel (-W %h:%p), optionally through another hop."""
        jump = hop if hop is not None else (self.jump or {})
        pinned = bool((jump.get("host_key") or "").strip())
        options = [
            "ssh", "-W", "%h:%p", "-p", str(jump.get("port") or 22),
            "-o", "ConnectTimeout=8",
            "-o", "ServerAliveInterval=15", "-o", "ServerAliveCountMax=2",
            "-o", "StrictHostKeyChecking=yes" if pinned else "StrictHostKeyChecking=accept-new",
            "-o", f"UserKnownHostsFile={known_hosts}",
            "-o", "LogLevel=ERROR",
        ]
        if identity_file:
            if jump.get("identity_file"):
                options += ["-F", "none"]  # do not append IdentityFile entries from ssh_config
            options += ["-o", "BatchMode=yes", "-o", "PreferredAuthentications=publickey",
                        "-o", "PasswordAuthentication=no", "-o", "IdentitiesOnly=yes",
                        "-i", identity_file]
        elif jump.get("auth_type") == "password":
            options += ["-o", "BatchMode=no", "-o", "PreferredAuthentications=password",
                        "-o", "PubkeyAuthentication=no", "-o", "KbdInteractiveAuthentication=no",
                        "-o", "NumberOfPasswordPrompts=1"]
        else:
            options += ["-o", "BatchMode=yes", "-o", "PreferredAuthentications=publickey",
                        "-o", "PasswordAuthentication=no", "-o", "KbdInteractiveAuthentication=no"]
        if nested_proxy:
            # this hop is itself reached through the next one: the value is a shell
            # command line, so it has to be quoted before it is embedded
            options += ["-o", f"ProxyCommand={nested_proxy}"]
        options.append(f"{jump.get('username')}@{jump.get('hostname')}")
        return [shlex.quote(option) for option in options]

    def host_key_pinned(self) -> bool:
        return bool((self.host.get("host_key") or "").strip())

    def command(self, remote_command: str, *, tty: bool = False, known_hosts: str = "/dev/null",
                identity_file: str | None = None, multiplex: bool | None = None,
                tmux_bin: str | None = None,
                host_key_pinned: bool = True,
                jump_proxy: str | None = None) -> tuple[list[str], dict[str, str]]:
        # NOTE: ssh takes the *first* value it sees for an option, so BatchMode
        # must be decided per auth mode below - emitting "BatchMode=no" here made
        # agent mode wait on a password prompt instead of failing fast.
        command = [
            "ssh", "-T" if not tty else "-tt", "-p", str(self.host["port"]),
            "-o", "ConnectTimeout=8",
            "-o", "ServerAliveInterval=15", "-o", "ServerAliveCountMax=2",
            # an unpinned host is accepted once, then pinned for every later call
            "-o", "StrictHostKeyChecking=yes" if host_key_pinned else "StrictHostKeyChecking=accept-new",
            "-o", f"UserKnownHostsFile={known_hosts}",
            "-o", "LogLevel=ERROR",
        ]
        if jump_proxy:
            # distinct credentials per hop: ProxyCommand runs its own ssh
            command += ["-o", f"ProxyCommand={jump_proxy}"]
        use_mux = ssh_mux_enabled() if multiplex is None else multiplex
        if use_mux:
            command += [
                "-o", "ControlMaster=auto", "-o", f"ControlPath={ssh_mux_path(self.host)}",
                "-o", "ControlPersist=%d" % control_persist_seconds(),
            ]
        if identity_file:
            if self.host.get("identity_file"):
                command += ["-F", "none"]
            command += ["-o", "BatchMode=yes", "-o", "PreferredAuthentications=publickey",
                        "-o", "PasswordAuthentication=no", "-o", "IdentitiesOnly=yes", "-i", identity_file]
        elif self.host.get("auth_type") == "password":
            command += ["-o", "BatchMode=no", "-o", "PreferredAuthentications=password",
                        "-o", "PubkeyAuthentication=no", "-o", "KbdInteractiveAuthentication=no",
                        "-o", "NumberOfPasswordPrompts=1"]
        else:
            # agent mode: offer the local agent/default keys, never fall back to a prompt
            command += ["-o", "BatchMode=yes", "-o", "PreferredAuthentications=publickey",
                        "-o", "PasswordAuthentication=no", "-o", "KbdInteractiveAuthentication=no"]
        prelude = LOCALE_PRELUDE
        pinned = os.environ.get("TMUX_WEB_REMOTE_PAYLOAD_BYTES", "").strip()
        window = int(pinned) if pinned.isdigit() else payload_window(self.host)
        prelude += f"export TMUXWEB_PAYLOAD_BYTES={window}; "
        if tmux_bin:
            prelude += f"export TMUX_BIN={shlex.quote(tmux_bin)}; "
        command += [f"{self.host['username']}@{self.host['hostname']}", prelude + remote_command]
        environment = ({"SSH_ASKPASS_REQUIRE": "force", "DISPLAY": ":0"}
                       if self.host.get("auth_type") == "password" else {})
        return command, environment

    def tmux_binary(self) -> str:
        """Absolute path of tmux on the remote host (resolved once per host)."""
        configured = os.environ.get("TMUX_WEB_TMUX_PATH", "").strip()
        if configured:
            return configured
        stored = str(self.host.get("tmux_path") or "").strip()
        if stored.startswith("/"):
            # resolved by an earlier session and saved with the host: no probe at all
            _TMUX_BIN_CACHE[tmux_cache_key(self.host)] = stored
            return stored
        key = tmux_cache_key(self.host)
        cached = _TMUX_BIN_CACHE.get(key)
        if cached:
            return cached
        failed_at = _TMUX_BIN_FAILED.get(key)
        if failed_at is not None and (time.monotonic() - failed_at) < _TMUX_BIN_RETRY_AFTER:
            # fall back to a bare `tmux` rather than refusing to talk to the host
            return "tmux"
        try:
            completed = self.run(TMUX_PROBE_SCRIPT, timeout=self.probe_timeout, resolve_tmux=False)
        except RuntimeError as exc:
            # the probe itself stalled: a slow link, not necessarily a missing binary.
            # Fall back to a bare `tmux` (the script's default) and retry the probe later.
            _TMUX_BIN_FAILED[key] = time.monotonic()
            LOGGER.warning("tmux probe timed out on %s: %s", self.host.get("name") or key, exc)
            return "tmux"
        if completed.returncode != 0:
            detail = completed.stderr.decode(errors="replace").strip()
            _TMUX_BIN_FAILED[key] = time.monotonic()
            raise RuntimeError(detail or TMUX_MISSING_HINT)
        path = completed.stdout.decode(errors="replace").strip().splitlines()
        found = path[0].strip() if path else ""
        if not found:
            _TMUX_BIN_FAILED[key] = time.monotonic()
            raise RuntimeError(TMUX_MISSING_HINT)
        _TMUX_BIN_FAILED.pop(key, None)
        _TMUX_BIN_CACHE[key] = found
        if callable(getattr(self, "on_tmux_bin", None)):
            try:
                self.on_tmux_bin(found)
            except (KeyError, ValueError, OSError):
                LOGGER.warning("could not store the tmux path for %s", self.host.get("name") or key)
        return found

    def build_jump_proxy(self, directory: Path) -> tuple[str | None, list[tuple[dict, Path]]]:
        """Prepare every hop's credential files and nest the tunnels.

        Returns (proxy_command, [(hop, password_file), ...]) - the password files
        feed the askpass script, which picks one per hostname.
        """
        if not self.jump_chain:
            return None, []
        passwords: list[tuple[dict, Path]] = []
        # innermost first: the farthest hop is dialled directly
        nested: str | None = None
        for index in range(len(self.jump_chain) - 1, -1, -1):
            hop = self.jump_chain[index]
            identity, password = self._prepare_auth(hop, directory, f"jump{index}.")
            if password:
                passwords.append((hop, password))
            known_hosts = self._jump_known_hosts(directory, hop, index)
            parts = self._jump_options(identity_file=identity, known_hosts=str(known_hosts),
                                       hop=hop, nested_proxy=nested)
            nested = " ".join(parts)
        return nested, list(reversed(passwords))

    def _prepare_auth(self, host: dict, directory: Path, prefix: str) -> tuple[str | None, Path | None]:
        """Write this hop's key or password file; return (identity_file, password_file)."""
        identity_file = None
        password_file = None
        if host.get("auth_type") == "agent" and host.get("identity_file"):
            name = identity_name(host["identity_file"])
            path = Path.home() / ".ssh" / name
            if path.is_symlink() or not path.is_file():
                raise RuntimeError(f"本机密钥 ~/.ssh/{name} 不存在或不是普通文件")
            identity_file = str(path)
        elif host.get("auth_type") == "key":
            identity = directory / f"{prefix}identity"
            identity.write_text(host.get("credential") or "")
            identity.chmod(0o600)
            identity_file = str(identity)
        elif host.get("auth_type") == "password":
            password_file = directory / f"{prefix}password"
            password_file.write_text(host.get("credential") or "")
            password_file.chmod(0o600)
        return identity_file, password_file

    def _write_askpass(self, directory: Path, password_file: Path | None,
                       hop_passwords: list[tuple[dict, Path]], askpass: Path) -> None:
        """One askpass for the whole chain: it picks the secret by the hostname in the prompt."""
        if not hop_passwords and password_file is None:
            return
        cases = []
        for hop, path in hop_passwords:
            hostname = str(hop.get("hostname") or "").strip()
            if hostname:
                cases.append(f'  *{hostname}*) cat {shlex.quote(str(path))} ;;')
        if password_file is not None:
            cases.append(f"  *) cat {shlex.quote(str(password_file))} ;;")
        else:
            cases.append("  *) exit 1 ;;")
        askpass.write_text("#!/bin/sh\ncase \"$1\" in\n" + "\n".join(cases) + "\nesac\n")
        askpass.chmod(0o700)

    @property
    def probe_timeout(self) -> int:
        return max(3, int(os.environ.get("TMUX_WEB_PROBE_TIMEOUT", "10")))

    @property
    def transcript_timeout(self) -> int:
        return max(5, int(os.environ.get("TMUX_WEB_TRANSCRIPT_TIMEOUT", "30")))

    def run(self, remote_command: str, *, input_bytes: bytes | None = None,
            timeout: int = 15, resolve_tmux: bool = True) -> subprocess.CompletedProcess:
        self.used_transports.add("ssh")
        with tempfile.TemporaryDirectory(prefix="tmux-remote-") as directory_name:
            directory = Path(directory_name)
            known_hosts = self._known_hosts(directory)
            identity_file, password_file = self._prepare_auth(self.host, directory, "")
            jump_proxy, hop_passwords = self.build_jump_proxy(directory)
            pass_fds: tuple[int, ...] = ()
            read_fd = write_fd = None
            environment = os.environ.copy()
            if password_file or hop_passwords:
                askpass = directory / "askpass.sh"
                self._write_askpass(directory, password_file, hop_passwords, askpass)
                environment["SSH_ASKPASS"] = str(askpass)
                environment["SSH_ASKPASS_REQUIRE"] = "force"
                environment["DISPLAY"] = ":0"
            tmux_bin = self.tmux_binary() if resolve_tmux else None
            pinned = self.host_key_pinned()
            command, extra_environment = self.command(
                remote_command, known_hosts=str(known_hosts), identity_file=identity_file, tmux_bin=tmux_bin,
                host_key_pinned=pinned, jump_proxy=jump_proxy,
            )
            environment.update(extra_environment)
            if read_fd is not None and write_fd is not None:
                os.write(write_fd, self.host["credential"].encode() + b"\n")
                os.close(write_fd)
            try:
                def execute(argv):
                    if self.list_timings is not None and remote_command.startswith(host_history.PRELUDE):
                        return host_history.timed_ssh(argv, self.list_timings, timeout=timeout,
                                                      env=environment, pass_fds=pass_fds)
                    return subprocess.run(argv, input=input_bytes, capture_output=True, timeout=timeout,
                                          check=False, env=environment, pass_fds=pass_fds, start_new_session=True)

                completed = execute(command)
                if completed.returncode != 0 and multiplex_failure(completed.stderr.decode(errors="replace")):
                    # A stale or unusable ControlMaster socket must never make a
                    # pane unreachable: retry once on a direct connection.
                    direct, _ = self.command(
                        remote_command, known_hosts=str(known_hosts), identity_file=identity_file,
                        multiplex=False, tmux_bin=tmux_bin, host_key_pinned=pinned, jump_proxy=jump_proxy,
                    )
                    completed = execute(direct)
                if completed.returncode == 0 and not pinned and self.on_host_key:
                    self._remember_host_key(known_hosts)
                return completed
            except subprocess.TimeoutExpired as exc:
                # callers catch RuntimeError/OSError: a stuck ssh must look like a
                # failed command, not escape as an unhandled 500
                raise RuntimeError(f"remote command timed out after {timeout}s") from exc
            finally:
                if read_fd is not None:
                    os.close(read_fd)

    def _remember_host_key(self, path: Path) -> None:
        """Hand the key ssh just accepted to the app so later calls pin it."""
        try:
            lines = [line.strip() for line in path.read_text(errors="replace").splitlines()
                     if line.strip() and not line.startswith("#")]
        except OSError:
            return
        if not lines:
            return
        try:
            self.on_host_key(lines[-1])
        except Exception:  # noqa: BLE001 - pinning must never break the request
            LOGGER.warning("could not remember the host key for %s", self.host.get("name"), exc_info=True)

    def check(self, timeout: int = 12) -> str:
        completed = self.run("printf TMUX_REMOTE_OK", timeout=timeout)
        if completed.returncode != 0:
            raise RuntimeError(completed.stderr.decode(errors="replace").strip() or "SSH connection failed")
        return completed.stdout.decode(errors="replace")

    def create_session(self, name: str, path: str = "", command: list[str] | None = None,
                       create_dir: bool = True, keep_open: bool = True, *, in_session: str = "", trust_agent: str = "") -> dict:
        """Start a detached tmux session on the remote host.

        A missing directory is created when ``create_dir`` is set (the default):
        the console is usually used to start a session in a directory it just
        invented, and requiring a separate manual mkdir is friction.  Creation
        failures still surface the directory name, not some tmux message.
        """
        name = normalize_session_name(name)
        directory = str(path or "").strip()
        tmux = "${TMUX_BIN:-tmux}"
        pieces = []
        if directory:
            quoted = home_directory_word(directory)
            if create_dir:
                # Say which case happened, so the console can tell the user a
                # directory was created instead of guessing (or lying).
                pieces.append(
                    f"if [ -d {quoted} ]; then echo TMUXWEB_DIR_EXISTED; "
                    f"else mkdir -p {quoted} 2>/dev/null && echo TMUXWEB_DIR_CREATED || "
                    f"{{ printf '%s\n' {shlex.quote('cannot create directory: ' + directory)} >&2; exit 4; }}; fi")
            pieces.append(f"[ -d {quoted} ] || {{ printf '%s\n' {shlex.quote('no such directory: ' + directory)} >&2; exit 3; }}")
            target = f" -c {quoted}"
        else:
            target = ""
        args = (["new-window", "-d", "-P", "-F", "#{pane_id}", "-t", f"={in_session}:", "-n", name]
                if in_session else ["new-session", "-d", "-s", name])
        # zsh (the login shell on macOS) expands a bare ``=name`` word to that command's
        # path and fails with "name: not found", so the exact-match target is always quoted.
        words = " ".join("'%s'" % word if word.startswith("=") and "'" not in word else shlex.quote(word)
                         for word in args)
        session = f"{tmux} {words}{target}"
        if command:
            supervisor = self.sleep_supervisor(command)
            # The remote trust wrapper expanduser()s this path;
            # hand it ~ form so "$HOME/workspace" resolves to the
            # remote home instead of a literal $HOME directory.
            trust_directory = directory
            for prefix in ("$HOME", "${HOME}"):
                if trust_directory == prefix or trust_directory.startswith(prefix + "/"):
                    trust_directory = "~" + trust_directory[len(prefix):]
                    break
            shell_text = agent_catalog.session_shell(command, keep_open, trust_agent, trust_directory, remote=True,
                                                    supervisor=supervisor)
            session += f" {shlex.quote(shell_text)}"
        pieces.append(session)
        completed = self.run(" && ".join(pieces))
        detail = completed.stderr.decode(errors="replace").strip()
        if completed.returncode != 0:
            if "duplicate session" in detail:
                raise RuntimeError("session already exists: %s" % name)
            raise RuntimeError(detail or "tmux new-session failed")
        stdout = completed.stdout.decode(errors="replace")
        new_id = next((line for line in reversed(stdout.splitlines()) if PANE_ID_RE.fullmatch(line)), "")
        if in_session and not new_id:
            raise RuntimeError("tmux did not return the new pane id")
        return {"session": in_session or name, **({"pane_id": new_id} if in_session else {}),
                "path": directory, "created_dir": "TMUXWEB_DIR_CREATED" in stdout,
                "command": shlex.join(command) if command else ""}

    def kill_pane(self, pane_id: str) -> dict:
        """Close one remote pane and report whether its session survived."""
        if not PANE_ID_RE.fullmatch(pane_id):
            raise ValueError("invalid pane id")
        tmux = "${TMUX_BIN:-tmux}"
        target = shlex.quote(pane_id)
        session = self.run(f"{tmux} display-message -p -t {target} '#{{session_name}}' 2>/dev/null",
                           timeout=15).stdout.decode(errors="replace").strip()
        killed = self.run(f"{tmux} kill-pane -t {target}", timeout=15)
        if killed.returncode != 0:
            detail = killed.stderr.decode(errors="replace").strip()
            if "no such pane" in detail or "can't find pane" in detail:
                raise RuntimeError("no such pane: %s" % pane_id)
            raise RuntimeError(detail or "tmux kill-pane failed")
        alive = False
        if session:
            alive = self.run(f"{tmux} has-session -t {shlex.quote(session)}", timeout=15).returncode == 0
        return {"pane": pane_id, "session": session, "session_alive": alive}

    def rename_session(self, session: str, name: str) -> dict:
        """远端会话改名；`session` 也可以是会话里的 pane id。"""
        new_name = normalize_session_name(name)
        tmux = "${TMUX_BIN:-tmux}"
        current = session
        if str(session).startswith("%"):
            if not PANE_ID_RE.fullmatch(session):
                raise ValueError("invalid pane id")
            current = self.run(f"{tmux} display-message -p -t {shlex.quote(session)} "
                               f"'#{{session_name}}' 2>/dev/null",
                               timeout=15).stdout.decode(errors="replace").strip()
        if not current:
            raise RuntimeError("unknown session")
        completed = self.run(f"{tmux} rename-session -t {shlex.quote(current)} "
                             f"{shlex.quote(new_name)} 2>&1", timeout=20)
        if completed.returncode != 0:
            detail = completed.stderr.decode(errors="replace").strip() or completed.stdout.decode(errors="replace").strip()
            if "duplicate session" in detail:
                raise RuntimeError("session already exists: %s" % new_name)
            raise RuntimeError(detail or "tmux rename-session failed")
        return {"session": new_name, "old": current}

    def rename_window(self, pane_id: str, name: str) -> dict:
        """远端窗口改名：用窗口里的任一 pane 定位。"""
        if not PANE_ID_RE.fullmatch(pane_id):
            raise ValueError("invalid pane id")
        clean = normalize_window_name(name)
        tmux = "${TMUX_BIN:-tmux}"
        completed = self.run(f"{tmux} rename-window -t {shlex.quote(pane_id)} "
                             f"{shlex.quote(clean)} 2>&1", timeout=20)
        if completed.returncode != 0:
            detail = completed.stderr.decode(errors="replace").strip() or completed.stdout.decode(errors="replace").strip()
            raise RuntimeError(detail or "tmux rename-window failed")
        return {"pane": pane_id, "window": clean}

    def kill_session(self, name: str) -> dict:
        """Close a remote session; ``no such session`` is reported as such."""
        name = normalize_session_name(name)
        quoted = shlex.quote(name)
        command = (f"${{TMUX_BIN:-tmux}} kill-session -t {quoted} 2>&1 || "
                   f"{{ echo \"no such session: {name}\" >&2; exit 3; }}")
        completed = self.run(command)
        detail = completed.stderr.decode(errors="replace").strip()
        if completed.returncode != 0:
            raise RuntimeError(detail or "tmux kill-session failed")
        return {"session": name, "killed": True}

    def probe_agents(self, timeout: int = 12) -> list[dict]:
        """Which coding agents this host can start (one ssh round trip)."""
        completed = self.run(agent_catalog.PROBE_SCRIPT, timeout=timeout)
        if completed.returncode != 0:
            raise RuntimeError(completed.stderr.decode(errors="replace").strip() or "agent probe failed")
        return agent_catalog.parse_probe(completed.stdout.decode(errors="replace"))

    @staticmethod
    def _pane_format() -> str:
        return FIELD_SEPARATOR.join([
            "#{pane_id}", "#{session_name}:#{window_index}.#{pane_index}", "#{session_name}",
            "#{window_index}", "#{window_name}", "#{pane_index}", "#{pane_current_command}",
            HARNESS_TITLE_FORMAT, "#{pane_current_path}", "#{pane_active}", "#{pane_width}", "#{pane_height}",
            "#{window_activity}", "#{pane_pid}", "#{@tmuxweb_status}", "#{@tmuxweb_name}", "#{@tmuxweb_sleep}",
            "#{@tmuxweb_sleep_build}", "#{@tmuxweb_sleep_controller}", "#{@tmuxweb_bot_chat}",
        ])

    @staticmethod
    def _list_panes_command() -> str:
        fmt = SSHRunner._pane_format()
        # 一次 SSH 同时取 pane 列表和进程表：进程表用来认出「被 shell 包着启动」的
        # agent（tmux 报的前台命令是 zsh，实际里面跑着 codex）。
        return (
            f"${{TMUX_BIN:-tmux}} list-panes -a -F {shlex.quote(fmt)} || exit $?; "
            f"printf '\\n{PROCESS_TABLE_MARK}\\n'; ps -A -o pid=,ppid=,args= 2>/dev/null || true"
        )

    def _parse_list_output(self, raw: str) -> list[dict]:
        pane_text, _, process_text = raw.partition(PROCESS_TABLE_MARK)
        panes = parse_tmux_panes(pane_text, self.host["id"])
        table = transcript_reader.parse_process_table(process_text)
        for pane in panes:
            pane["provider"] = pane.get("sleep_owner") or transcript_reader.provider_for_pane(pane, table)
        return panes

    def chat_pane(self, pane_id: str) -> dict:
        """Look up one live pane in a single round trip.

        When the foreground command does not name an agent (shell-wrapped
        CLI), provider detection needs the process table — but that used to
        cost a second SSH/agent round trip on every transcript poll. The
        shell now decides on the spot: the command field (7th) is matched
        against the adapters' own command prefixes, and ``ps`` only runs,
        in the same command, when no prefix matches. A sleep-owner pane
        still pays the ps: its provider is only trusted after the build
        check in parse_tmux_panes, which the shell cannot replicate.
        """
        if not PANE_ID_RE.fullmatch(pane_id):
            raise ValueError("invalid pane id")
        prefixes = sorted({prefix for adapter in transcript_reader.adapters()
                           for prefix in adapter.command_prefixes
                           if re.fullmatch(r"[a-z0-9_-]+", prefix)})
        known = "|".join(prefix + "*" for prefix in prefixes) or "''"
        display = "${TMUX_BIN:-tmux} " + shlex.join(
            ["display-message", "-p", "-t", pane_id, self._pane_format()])
        command = (
            f"line=$({display}) || exit $?; printf '%s\\n' \"$line\"; "
            f"cmd=$(printf '%s' \"$line\" | awk -F{shlex.quote(FIELD_SEPARATOR)} "
            f"'{{print tolower($7)}}'); "
            f"case \"$cmd\" in {known}) ;; *) "
            f"printf '\\n{PROCESS_TABLE_MARK}\\n'; "
            f"ps -A -o pid=,ppid=,args= 2>/dev/null || true;; esac"
        )
        result = self.run(command, timeout=self.probe_timeout)
        if result.returncode:
            raise RuntimeError(result.stderr.decode(errors="replace").strip() or "remote tmux lookup failed")
        panes = self._parse_list_output(result.stdout.decode(errors="replace"))
        if len(panes) != 1 or panes[0]["pane_id"] != pane_id:
            raise KeyError(pane_id)
        return panes[0]

    def list_panes(self, timeout: int = 15) -> list[dict]:
        command = self._list_panes_command()
        if self.list_timings is not None:
            command = host_history.PRELUDE + command
        completed = self.run(command, timeout=timeout)
        if completed.returncode != 0:
            detail = completed.stderr.decode(errors="replace").strip()
            if completed.returncode == 1 and ("no server running on" in detail or
                    ("error connecting to" in detail and "No such file or directory" in detail)):
                return []
            raise RuntimeError(detail or "remote tmux failed")
        return self._parse_list_output(completed.stdout.removeprefix(host_history.MARKER).decode(errors="replace"))

    def set_pane_name(self, pane_id: str, name: str) -> dict:
        """Name this pane (tmux user option ``@tmuxweb_name``); empty clears it."""
        clean = (name or "").strip()
        if len(clean) > 80:
            raise ValueError("名字太长（最多 80 字）")
        command = "${TMUX_BIN:-tmux} " + shlex.join(pane_name_args(pane_id, clean))
        completed = self.run(command, timeout=8)
        if completed.returncode != 0:
            detail = completed.stderr.decode(errors="replace").strip()
            raise RuntimeError(detail or "tmux set-option failed")
        return {"pane": pane_id, "name": clean}

    def ping(self, timeout: float = 3) -> None:
        """Cheapest liveness check: a TCP connect to the ssh port.

        No handshake, no auth, no tmux probe. A cold ``ssh true`` costs
        seconds — 17s on one of our links — and that latency is what used to
        turn a live host into "offline" in the sidebar. Through a jump host a
        direct socket says nothing about the far end, so that case falls back
        to ``true`` over SSH.
        """
        if self.jump_chain:
            completed = self.run("true", timeout=int(max(1, timeout)), resolve_tmux=False)
            if completed.returncode != 0:
                detail = completed.stderr.decode(errors="replace").strip()
                raise RuntimeError(detail or "remote host did not answer")
            return
        host = (self.host.get("hostname") or "").strip()
        try:
            port = int(self.host.get("port") or 22)
        except (TypeError, ValueError):
            port = 22
        if not host:
            raise RuntimeError("host has no address")
        try:
            with socket.create_connection((host, port), timeout=timeout):
                return
        except OSError as exc:
            raise RuntimeError("%s:%d 连不上: %s" % (host, port, exc)) from exc

    def command_approval_notices(self, pane, timeout):
        """Read the selected SSH pane's observer on its owner, only for command approvals."""
        pane_id, pid = pane["pane_id"], str(pane.get("pane_pid") or "")
        if not PANE_ID_RE.fullmatch(pane_id) or not pid.isdecimal():
            return []
        probe = """import json, pathlib, sqlite3, sys, time
path = pathlib.Path.home() / ".config/tmuxweb-agent/interactions.sqlite3"
with sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=.2) as db:
    rows = db.execute("SELECT session,request,title,detail FROM waits "
                      "WHERE pane=? AND pid=? AND provider='codex' AND title!='' AND at>? LIMIT 2",
                      (*sys.argv[1:], time.time() - 3600)).fetchall()
print(json.dumps([{"id":[s,r],"title":t,"detail":d} for s,r,t,d in rows]))
"""
        result = self.run(shlex.join(["python3", "-I", "-c", probe, pane_id, pid]),
                          resolve_tmux=False, timeout=timeout)
        return json.loads(result.stdout) if result.returncode == 0 else []

    def cursor_frame(self, pane_id: str) -> str:
        command = "${TMUX_BIN:-tmux} " + shlex.join(cursor_frame_args(pane_id, foreground=True))
        result = self.run(command, timeout=self.capture_timeout or 5)
        if result.returncode:
            raise RuntimeError("remote cursor capture failed")
        return result.stdout.decode(errors="replace")

    def inspect_position(self, pane, pid, provider):
        return self._position_worker({"action": "inspect", "pane": pane, "pid": str(pid), "provider": provider})

    def position_menu(self, pane, pid, provider, state, target, checked, operation, *, confirm_cache=False):
        return self._position_worker({"action": "position", "pane": pane, "pid": str(pid), "provider": provider,
                                      "state": state, "target": target, "checked": checked, "operation": operation, "confirm_cache": confirm_cache})

    def _position_worker(self, payload):
        result = self.run(shlex.join(["python3", "-I", "-c", POSITION_BOOTSTRAP, json.dumps(payload)]),
                          input_bytes=position_worker_archive(), timeout=15)
        if result.returncode:
            raise RuntimeError("remote terminal-position worker unavailable")
        try:
            reply = json.loads(result.stdout)
        except (TypeError, ValueError) as exc:
            raise RuntimeError("invalid terminal-position response from host") from exc
        if not isinstance(reply, dict):
            raise RuntimeError("invalid terminal-position response from host")
        if reply.get("status") == "changed":
            raise terminal_selection.Changed("远端选项已变化，请重新查看")
        if reply.get("status") == "invalid":
            raise ValueError("远端菜单不支持这组选择")
        if reply.get("status") != "ok" or "menu" not in reply:
            raise RuntimeError("remote terminal-position request could not be verified")
        return reply["menu"]

    @staticmethod
    def _capture_ansi_command(pane_id: str, history: int = 5000, visible_only: bool = False) -> str:
        scroll = "" if visible_only else f" -S -{max(20, min(history, 5000))}"
        return f"${{TMUX_BIN:-tmux}} capture-pane -p -J -e -t {shlex.quote(pane_id)}{scroll}"

    def capture_ansi(self, pane_id: str, history: int = 5000, pane: dict | None = None,
                     visible_only: bool = False) -> str:
        # pane is accepted for interface symmetry with the local backend and
        # ignored: remote transports never validate, the id check below is free
        if not PANE_ID_RE.fullmatch(pane_id):
            raise ValueError("invalid pane id")
        completed = self.run(self._capture_ansi_command(pane_id, history, visible_only),
                             timeout=self.capture_timeout or 15)
        if completed.returncode != 0:
            raise RuntimeError(completed.stderr.decode(errors="replace").strip() or "remote capture failed")
        return completed.stdout.decode(errors="replace")

    def capture_digest(self, pane_id: str, history: int = 5000) -> str:
        """Cheap content digest computed on the remote host.

        The pane text itself never crosses the network while nothing changes,
        which is what makes 0.5s polling affordable over SSH.
        """
        if not PANE_ID_RE.fullmatch(pane_id):
            raise ValueError("invalid pane id")
        command = "${TMUX_BIN:-tmux} " + shlex.join(screen_args(pane_id, history)) + " | cksum"
        completed = self.run(command, timeout=20)
        if completed.returncode != 0:
            raise RuntimeError(completed.stderr.decode(errors="replace").strip() or "remote capture failed")
        digest = completed.stdout.decode(errors="replace").strip()
        if not digest:
            raise RuntimeError("remote capture returned no digest")
        return digest

    def capture_screen(self, pane_id, history, *, visible_only=False):
        command = "${TMUX_BIN:-tmux} " + shlex.join(screen_args(pane_id, history, visible_only))
        result = self.run(command, timeout=self.capture_timeout or 15)
        if result.returncode:
            raise RuntimeError("remote screen capture failed")
        return unpack_screen(result.stdout.decode(errors="replace"))

    def answer_shell(self, pane_id, observed, answer, pane):
        capture = "${TMUX_BIN:-tmux} " + shlex.join(screen_args(pane_id, 20, True))
        result = self.run(capture, timeout=self.capture_timeout or 10)
        if result.returncode:
            raise RuntimeError("remote screen capture failed")
        args = shell_prompt.answer_args(pane_id, result.stdout.decode(errors="replace"), ANSI_RE, observed, answer)
        if not args:
            return False
        result = self.run(sleep_bundle.input_guard(pane_id) + "${TMUX_BIN:-tmux} " + shlex.join(args))
        if result.returncode:
            raise RuntimeError("remote prompt submission failed")
        return not result.stdout.strip()

    def snapshot_ansi(self, pane_id, history=5000, known_digest=None, pane=None):
        digest = self.capture_digest(pane_id, history)
        if digest == known_digest:
            return digest, None, None
        return (digest, *self.capture_screen(pane_id, history))

    def _probe_value(self, paths: list[str], marker="") -> str:
        """Cheap 'did anything change?' fingerprint for the cached transcript files."""
        if not paths:
            return ""
        quoted = " ".join(shlex.quote(path) for path in paths)
        command = (f"stat -c '%Y %s' -- {quoted} 2>/dev/null "
                   f"|| stat -f '%m %z' -- {quoted} 2>/dev/null")
        if marker:
            command = "test -f " + shlex.quote(marker) + " || exit 1; " + command
        completed = self.run(command, timeout=15)
        if completed.returncode != 0:
            return ""
        return " ".join(completed.stdout.decode(errors="replace").split())

    @staticmethod
    def _probe_mtime(value: str) -> float:
        tokens = value.split()
        stamps = []
        for index in range(0, len(tokens) - 1, 2):
            try:
                stamps.append(float(tokens[index]))
            except ValueError:
                continue
        return max(stamps) if stamps else 0.0

    def codex_catalog(self, pane_id):
        from tmuxweb import agent_models
        state = transcript_state(self.host.get("id"), pane_id) or {}
        if state.get("provider") != "codex":
            return []
        return agent_models.codex_catalog(state.get("primary"), runner=self)

    def sleep_supervisor(self, command):
        if hibernation.supports_launch(command, ("kimi", "hermes")):
            provider = Path(command[0]).name
            archive = sleep_bundle.install(self)
            if archive:
                return ["python3", "-I", archive, "own", self.host["id"], provider,
                        json.dumps(providers.get(provider).resume_template)]
        return []

    def wake_sleeping(self, pane):
        return sleep_bundle.invoke(self, pane, "wake")

    def park_idle(self, pane):
        return sleep_bundle.invoke(self, pane, "park", self.host["id"], hibernation.IDLE_SECONDS // 3600)

    def transcript(self, pane_id: str, limit: int = 200, refresh: bool = False, pane: dict | None = None) -> dict:
        """Pull a remote transcript's bytes and parse them here, like scp + local parse.

        Repeated polls reuse a cached parse: within the TTL no SSH call happens at
        all, and otherwise a single ``stat`` decides whether the bytes are refetched.
        """
        if not PANE_ID_RE.fullmatch(pane_id):
            raise ValueError("invalid pane id")
        if pane and pane.get("sleep_session"):
            return sleep_bundle.invoke(self, pane, "read", pane["sleep_session"], limit)
        limit = max(1, min(int(limit), 1000))
        host_id = self.host.get("id") or ""
        history_id = int((pane or {}).get("_history_id") or 0)
        key = (host_id, pane_id, limit)
        state = None if history_id else transcript_state(host_id, pane_id)
        entry = None if history_id else cache_entry(key)
        now = time.monotonic()
        # A file stat alone cannot detect /resume or a reused pane. Invalidate
        # every page size together, even when the old wire file never changes.
        identity = tuple(str((pane or {}).get(k) or "") for k in ("pane_pid", "path", "title"))
        if pane and (state or entry):
            previous = (state or entry).get("bot_chat") or ""
            if previous != (pane.get("bot_chat") or ""):
                refresh = True
        if state and state.get("provider") == "codex" and pane:
            if (state.get("identity") or ("",))[0] != identity[0]:
                refresh = True
        if state and state.get("provider") == "kimi":
            if (pane and state.get("identity") != identity) or (not state.get("marker") and self._relocation_due(state)):
                refresh = True
        if refresh:
            drop_transcript_state(host_id, pane_id)
            with TRANSCRIPT_CACHE_LOCK:
                for old in list(TRANSCRIPT_CACHE):
                    if old[:2] == key[:2]:
                        TRANSCRIPT_CACHE.pop(old, None)
            entry = state = None
        if entry and entry["data"].get("provider") in ("kimi", "codex") and (
                not state or entry["data"].get("session_id") != state.get("session")):
            entry = None
        if entry:
            if now - entry.get("at", 0) < transcript_ttl(host_id):
                return copy.deepcopy(entry["data"])
            if entry.get("probe") and self._probe_value(entry["probe"], entry.get("marker", "")) == entry.get("stamp"):
                entry["at"] = now
                data = copy.deepcopy(entry["data"])
                data["mtime"] = self._probe_mtime(entry["stamp"]) or data.get("mtime", 0)
                return data

        header: dict[str, str] = {}
        payload = b""
        poll_started = time.monotonic()
        # 跟读只对纯文本 transcript 有效：hermes-rows 的 primary 是 SQLite 库，
        # tail 它会把二进制页追加进 JSON 缓冲，下一次解析必坏。
        if (state and state.get("primary")
                and (not state.get("codex_window") or limit <= state.get("window_limit", 0))
                and state.get("format") in TAILABLE_TRANSCRIPT_FORMATS):
            try:
                header, payload, state = self._follow_transcript(host_id, pane_id, state)
            except RuntimeError:
                # 增量跟读超时（通常是链路卡住）：记一次慢，让窗口缩小、缓存
                # TTL 拉长，再回落到全量发现，而不是直接把 409 抛给前端。
                note_transcript_timeout(self.host)
                header, payload = {}, b""
        if not header:
            command = (f"sh -c {shlex.quote(REMOTE_TRANSCRIPT_SCRIPT)} "
                       f"sh {shlex.quote(pane_id)} {limit}" + (f" {history_id}" if history_id else ""))
            started_at = time.monotonic()
            try:
                completed = self.run(command, timeout=self.transcript_timeout)
            except RuntimeError as exc:
                # 超时也要记一次慢：之前只在成功拉取后调 note_pull_duration，
                # 所以反复超时的主机永远保持 4MB 窗口，每次重试都重新拉 4MB。
                note_transcript_timeout(self.host)
                # a degraded link shows up as a stalled ssh, not as a bad transcript
                raise RuntimeError(
                    f"读取远端 transcript 超时（{self.transcript_timeout}s），可能是到这台主机的网络较慢"
                ) from exc
            note_pull_duration(self.host, time.monotonic() - started_at)
            try:
                header, payload = parse_transcript_response(completed.stdout)
            except RuntimeError:
                if completed.returncode != 0:
                    detail = completed.stderr.decode(errors="replace").strip()
                    if detail:
                        raise RuntimeError(detail) from None
                raise
            if not history_id:
                drop_transcript_state(host_id, pane_id)
            state = {
                "provider": header.get("TMUXWEB_PROVIDER", ""),
                "bound": header.get("TMUXWEB_BOUND", "0"),
                "marker": header.get("TMUXWEB_PRESENCE", ""),
                "identity": identity,
                "bot_chat": (pane or {}).get("bot_chat", ""),
                "format": header.get("TMUXWEB_FORMAT", "jsonl"),
                "session": header.get("TMUXWEB_SESSION", ""),
                "primary": header.get("TMUXWEB_PRIMARY", ""),
                "offset": self._stamp_size(header.get("TMUXWEB_STAMP", "")),
                "buffer": "" if header.get("TMUXWEB_FORMAT") == "hermes-rows" else payload,
                "codex_window": header.get("TMUXWEB_WINDOW") == "codex",
                "window_limit": limit,
                "at": now,
                "pane": pane_id,
                "title": header.get("TMUXWEB_TITLE", ""),
                "relocated_at": now,
            }
            if state["primary"] and not history_id:
                store_transcript_state(host_id, pane_id, state)
        try:
            data = transcript_reader.parse_remote_payload(
                header.get("TMUXWEB_PROVIDER", ""), header.get("TMUXWEB_FORMAT", "jsonl"),
                state.get("buffer") or payload, limit, header.get("TMUXWEB_SESSION", ""), 0,
            )
        except transcript_reader.TranscriptError:
            # hermes-rows 才有这个回退：取坏的包（比如传输中途截断）不该直接把
            # 对话清空挂粉条。上一次取好的结果还新鲜就先顶着，下一次轮询会
            # 重新发现；超过 ROWS_STALE_FALLBACK_SECONDS 就让报错浮出来，
            # 持久失败不会被一直藏着。
            if (header.get("TMUXWEB_FORMAT") == "hermes-rows" and entry
                    and now - entry.get("at", 0) < ROWS_STALE_FALLBACK_SECONDS):
                return copy.deepcopy(entry["data"])
            raise
        note_transcript_latency(host_id, time.monotonic() - poll_started)
        if not data.get("messages"):
            raise RuntimeError("this session has no messages yet")
        stamp = header.get("TMUXWEB_STAMP", "")
        data["mtime"] = self._probe_mtime(stamp)
        data["pane"] = pane_id
        if data.get("provider") == "codex" and header.get("TMUXWEB_BOUND") != "1":
            data["open_questions"] = []
        if not data.get("model") and data.get("provider") != "codex":
            data["model"] = header.get("TMUXWEB_MODEL", "")
        data["model_provider"] = header.get("TMUXWEB_MODEL_PROVIDER", "")
        data.setdefault("host_id", self.host.get("id"))
        primary = header.get("TMUXWEB_PRIMARY", "")
        probe = [primary] if primary else []
        if primary and header.get("TMUXWEB_FORMAT") == "hermes-rows":
            probe.append(primary + "-wal")
        if history_id:
            return data
        store_cache_entry(key, {"data": copy.deepcopy(data), "at": now, "probe": probe, "stamp": stamp,
                                "marker": state.get("marker", ""), "bot_chat": state.get("bot_chat", "")})
        return data

    @staticmethod
    def _stamp_size(stamp: str) -> int:
        tokens = stamp.split()
        if len(tokens) >= 2:
            try:
                return int(tokens[1])
            except ValueError:
                return 0
        return 0

    @staticmethod
    def _relocation_due(state: dict) -> bool:
        """Re-locate the session file periodically, not only when it vanishes."""
        try:
            interval = float(os.environ.get("TMUX_WEB_TRANSCRIPT_RELOCATE", "30"))
        except ValueError:
            interval = 30.0
        if interval <= 0:
            return False
        return time.monotonic() - float(state.get("relocated_at") or 0) > interval

    def _follow_transcript(self, host_id: str, pane_id: str, state: dict) -> tuple[dict, bytes, dict]:
        """Read only the bytes appended since the last poll (or the tail window).

        Returns (header, payload, state); the header is empty when the fast path
        cannot be used and the caller should fall back to full discovery.
        """
        if self._relocation_due(state):
            return {}, b"", state
        command = (f"sh -c {shlex.quote(REMOTE_TRANSCRIPT_TAIL_SCRIPT)} "
                   f"sh {shlex.quote(state['primary'])} {int(state.get('offset') or 0)}"
                   f" 4194304 {shlex.quote(state.get('pane') or '%0')}")
        if state.get("marker"):
            command = "test -f " + shlex.quote(state["marker"]) + " || exit 1; " + command
        completed = self.run(command, timeout=60)
        try:
            header, payload = parse_transcript_response(completed.stdout)
        except RuntimeError:
            drop_transcript_state(host_id, pane_id)
            return {}, b"", state
        if header.get("TMUXWEB_ERROR"):
            drop_transcript_state(host_id, pane_id)
            return {}, b"", state
        mode = header.get("TMUXWEB_MODE", "full")
        stamp = header.get("TMUXWEB_STAMP", "")
        current_title = header.get("TMUXWEB_TITLE", "")
        # A new agent session in the same pane writes a new file: the pinned one
        # stops changing, which used to look like a frozen conversation.
        if current_title and state.get("title") and current_title != state["title"]:
            drop_transcript_state(host_id, pane_id)
            return {}, b"", state
        offset = self._stamp_size(stamp)
        if mode == "append":
            merged = state.get("remainder", "") + payload
            cut = merged.rfind("\n") + 1
            complete, remainder = merged[:cut], merged[cut:]
            buffer = state.get("buffer", "") + complete
            if state.get("codex_window"):
                # Rebuild before eviction would silently drop earlier messages.
                if len(buffer) > TRANSCRIPT_BUFFER_BYTES + 2 * 1024 * 1024:
                    return {}, b"", state
            else:
                buffer = buffer[-TRANSCRIPT_BUFFER_BYTES:]
        elif state.get("provider") == "codex" and header.get("TMUXWEB_TRUNCATED") == "1":
            return {}, b"", state
        elif header.get("TMUXWEB_TRUNCATED") == "1":
            # the window started mid-file, so drop the leading partial line
            cut = payload.find("\n") + 1
            buffer, remainder = (payload[cut:], "") if cut > 0 else ("", payload)
        else:
            buffer, remainder = payload, ""
        # relocated_at 只在（重）发现时刷新：每次跟读都重置它的话，30 秒重定位
        # 永远等不到，session 换了也只能靠标题变化才发现。
        state = {**state, "offset": offset, "buffer": buffer, "remainder": remainder,
                 "at": time.monotonic()}
        store_transcript_state(host_id, pane_id, state)
        header = {
            "TMUXWEB_PROVIDER": state.get("provider", ""),
            "TMUXWEB_BOUND": state.get("bound", "0"),
            "TMUXWEB_FORMAT": state.get("format", "jsonl"),
            "TMUXWEB_SESSION": state.get("session", ""),
            "TMUXWEB_PRIMARY": state.get("primary", ""),
            "TMUXWEB_STAMP": stamp,
        }
        return header, b"", state

    def list_files(self, directory: str, show_hidden: bool = False, limit: int = 2000) -> dict:
        """List a remote directory with POSIX tools only (no python3 needed)."""
        if "\x00" in directory or "\n" in directory:
            raise ValueError("invalid directory")
        command = f"sh -c {shlex.quote(REMOTE_LIST_SCRIPT)} sh {shlex.quote(directory)}"
        completed = self.run(command, timeout=45)
        stdout = completed.stdout.decode(errors="replace")
        if completed.returncode != 0 and "TMUXWEB_ERROR" not in stdout:
            detail = completed.stderr.decode(errors="replace").strip()
            raise RuntimeError(detail or "remote directory listing failed")
        payload = parse_remote_listing(stdout, directory, show_hidden,
                                       max(1, min(int(limit), 5000)))
        payload["host_id"] = self.host.get("id")
        return payload

    def find_suffix(self, base: str, relative: str, max_depth: int = 4, limit: int = 5) -> list[str]:
        """One ``find`` over SSH: paths under ``base`` that end with ``relative``.

        Agents often print paths relative to *their* own subdirectory, so a chat
        link can be one or two levels deeper than the pane's cwd. Pruning the
        usual vendor directories keeps this cheap; no python3 needed remotely.
        """
        relative = (relative or "").strip().lstrip("/")
        if not relative or relative.startswith("..") or "\x00" in relative or "\n" in relative:
            return []
        pattern = "*" + "".join("\\" + ch if ch in "*?[" else ch for ch in relative)
        depth = max(1, min(int(max_depth), 8))
        command = (
            f"cd {shlex.quote(base or '.')} 2>/dev/null && "
            "find . -maxdepth %d \\( -name .git -o -name node_modules -o -name .venv "
            "-o -name __pycache__ -o -name dist -o -name build -o -name target \\) -prune -o "
            f"-path {shlex.quote(pattern)} -print 2>/dev/null | head -{max(1, min(int(limit), 20))}"
        ) % depth
        completed = self.run(command, timeout=20)
        root = (base or ".").rstrip("/")
        hits = []
        for line in completed.stdout.decode(errors="replace").splitlines():
            line = line.strip()
            if not line.startswith("./"):
                continue
            hits.append(f"{root}/{line[2:]}")
        return hits

    def download_file(self, path: str, max_bytes: int) -> bytes:
        """Read a remote file; the size limit is enforced before the transfer."""
        if "\x00" in path or "\n" in path:
            raise ValueError("invalid path")
        quoted = shlex.quote(path)
        # distingish "missing" from "unreadable" so a stale link is a 404
        command = (f"if [ ! -f {quoted} ]; then echo 'no such file: {path}' >&2; exit 44; fi; "
                   f"head -c {int(max_bytes) + 1} -- {quoted}")
        completed = self.run(command, timeout=120)
        if completed.returncode != 0:
            detail = completed.stderr.decode(errors="replace").strip()
            raise RuntimeError(detail or "remote file could not be read")
        if len(completed.stdout) > max_bytes:
            raise RuntimeError("file is larger than the download limit")
        return completed.stdout

    def file_size(self, path: str) -> int | None:
        """Byte size of a remote file (None when it cannot be read)."""
        if "\x00" in path or "\n" in path:
            return None
        quoted = shlex.quote(path)
        # GNU stat 是 -c%s，BSD/macOS 是 -f%z；两边都试一次，反正只有一次往返
        completed = self.run(f"stat -c%s -- {quoted} 2>/dev/null || stat -f%z -- {quoted} 2>/dev/null",
                             timeout=20)
        if completed.returncode != 0:
            return None
        try:
            return int(completed.stdout.decode(errors="replace").strip().split()[0])
        except (ValueError, IndexError):
            return None

    def stream_range(self, path: str, start: int, length: int, chunk: int = 65536,
                     idle_timeout: float = 60.0):
        """按字节区间读远端文件：视频拖动进度条要 Range，否则浏览器得先下完整个文件。"""
        if "\x00" in path or "\n" in path:
            raise ValueError("invalid path")
        start = max(0, int(start))
        length = max(0, int(length))
        if not length:
            return
        quoted = shlex.quote(path)
        command = (f"if [ ! -f {quoted} ]; then echo 'no such file: {path}' >&2; exit 44; fi; "
                   f"tail -c +{start + 1} -- {quoted} 2>/dev/null | head -c {length}")
        process, directory = self.spawn(command)
        sent = 0
        try:
            assert process.stdout is not None
            while sent < length:
                ready, _, _ = select.select([process.stdout], [], [], idle_timeout)
                if not ready:
                    raise RuntimeError("remote read stalled for %ds" % int(idle_timeout))
                data = os.read(process.stdout.fileno(), min(chunk, length - sent))
                if not data:
                    break
                sent += len(data)
                yield data
        finally:
            if process.poll() is None:
                process.kill()
            shutil.rmtree(directory, ignore_errors=True)

    def stream_file(self, path: str, max_bytes: int, chunk: int = 65536,
                    idle_timeout: float = 90.0):
        """Yield a remote file in chunks instead of buffering the whole thing.

        A home uplink can deliver 25 KB/s while the same link accepts 800 KB/s the
        other way, so a 20 MB video blows any fixed timeout and the browser sees a
        dropped download.  Streaming decouples us from the link speed: the file
        arrives as fast as the line allows, and only *silence* is a failure.
        """
        if "\x00" in path or "\n" in path:
            raise ValueError("invalid path")
        quoted = shlex.quote(path)
        command = (f"if [ ! -f {quoted} ]; then echo 'no such file: {path}' >&2; exit 44; fi; "
                   f"{head_bytes_cmd(max_bytes + 1)} -- {quoted}")
        process, directory = self.spawn(command)
        sent = 0
        try:
            assert process.stdout is not None
            while True:
                ready, _, _ = select.select([process.stdout], [], [], idle_timeout)
                if not ready:
                    raise RuntimeError("remote download stalled for %ds" % int(idle_timeout))
                data = os.read(process.stdout.fileno(), chunk)
                if not data:
                    break
                sent += len(data)
                if sent > max_bytes:
                    raise RuntimeError("file is larger than the download limit")
                yield data
            code = process.wait(timeout=10)
            if code != 0:
                detail = (process.stderr.read() if process.stderr else b"").decode(errors="replace")
                raise RuntimeError(detail.strip() or "remote file could not be read")
        finally:
            if process.poll() is None:
                process.kill()
            shutil.rmtree(directory, ignore_errors=True)

    def spawn(self, remote_command: str, *, resolve_tmux: bool = False):
        """Start one ssh invocation with stdout as a pipe (used by stream_file)."""
        directory = tempfile.mkdtemp(prefix="tmux-remote-")
        base = Path(directory)
        known_hosts = self._known_hosts(base)
        identity_file, password_file = self._prepare_auth(self.host, base, "")
        jump_proxy, hop_passwords = self.build_jump_proxy(base)
        environment = os.environ.copy()
        if password_file or hop_passwords:
            askpass = base / "askpass.sh"
            self._write_askpass(base, password_file, hop_passwords, askpass)
            environment["SSH_ASKPASS"] = str(askpass)
            environment["SSH_ASKPASS_REQUIRE"] = "force"
            environment["DISPLAY"] = ":0"
        command, extra_environment = self.command(
            remote_command, known_hosts=str(known_hosts), identity_file=identity_file,
            tmux_bin=self.tmux_binary() if resolve_tmux else None,
            host_key_pinned=self.host_key_pinned(), jump_proxy=jump_proxy,
        )
        environment.update(extra_environment)
        process = subprocess.Popen(command, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                   stderr=subprocess.PIPE, env=environment, start_new_session=True)
        return process, directory

    def zip_files(self, paths: list[str], base: str, max_bytes: int, max_files: int) -> bytes:
        """Pull a ``tar`` stream in one SSH call and re-container it as a zip.

        Remote hosts then only need ``tar`` (universal) instead of ``zip``.
        """
        if not paths:
            raise ValueError("no files selected")
        base_path = base.rstrip("/") or "/"
        items = []
        for raw in paths:
            cleaned = raw.rstrip("/") or "/"
            if cleaned == base_path or cleaned.startswith(base_path + "/"):
                items.append(cleaned[len(base_path):].lstrip("/") or ".")
            else:
                items.append(cleaned)
        quoted = " ".join(shlex.quote(item) for item in items)
        # Fail before transferring gigabytes: one cheap `du` tells us the size.
        measure = (f"cd {shlex.quote(base_path)} && du -sk {quoted} 2>/dev/null "
                   f"| awk '{{s+=$1}} END {{print s+0}}'")
        try:
            measured = self.run(measure, timeout=20)
        except subprocess.TimeoutExpired:
            measured = None  # sizing a huge tree is not worth blocking the request
        try:
            kilobytes = int((measured.stdout.decode(errors="replace").strip() if measured else "") or 0)
        except ValueError:
            kilobytes = 0
        if kilobytes and kilobytes * 1024 > max_bytes:
            raise RuntimeError("selection is larger than the %d byte zip limit (%d KB on disk)"
                               % (max_bytes, kilobytes))
        command = (f"tar -cf - -C {shlex.quote(base_path)} -- {quoted} 2>/dev/null "
                   f"| head -c {int(max_bytes) + 1}")
        try:
            completed = self.run(command, timeout=int(os.environ.get("TMUX_WEB_ZIP_TIMEOUT", "180")))
        except subprocess.TimeoutExpired:
            raise RuntimeError("打包超时：选区太大或远端链路太慢，请减少文件后重试")
        payload = completed.stdout
        if not payload:
            detail = completed.stderr.decode(errors="replace").strip()
            raise RuntimeError(detail or "the remote host returned no archive data")
        if len(payload) > max_bytes:
            raise RuntimeError("selection is larger than the %d byte zip limit" % max_bytes)
        return file_browser.tar_to_zip(payload, max_bytes=max_bytes, max_files=max_files)

    def upload_chunk(self, part: str, data: bytes, offset: int) -> int:
        """Append one chunk to a remote ``.part`` file; returns the size afterwards."""
        if "\x00" in part or "\n" in part:
            raise ValueError("invalid path")
        directory = os.path.dirname(part) or "."
        quoted = shlex.quote(part)
        if offset:
            command = (f"sz=$(stat -c%s -- {quoted} 2>/dev/null || stat -f%z -- {quoted} 2>/dev/null || echo 0); "
                       f"[ \"$sz\" = \"{int(offset)}\" ] || {{ echo \"offset:$sz\" >&2; exit 43; }}; "
                       f"cat >> {quoted}; "
                       f"stat -c%s -- {quoted} 2>/dev/null || stat -f%z -- {quoted} 2>/dev/null")
        else:
            command = (f"mkdir -p -- {shlex.quote(directory)} && cat > {quoted} && "
                       f"stat -c%s -- {quoted} 2>/dev/null || stat -f%z -- {quoted} 2>/dev/null")
        completed = self.run(command, input_bytes=data, timeout=180)
        if completed.returncode != 0:
            detail = completed.stderr.decode(errors="replace").strip()
            if detail.startswith("offset:"):
                raise UploadOffsetMismatch(detail.split(":", 1)[1].strip())
            raise RuntimeError(detail or "remote chunk could not be written")
        try:
            return int(completed.stdout.decode(errors="replace").strip().splitlines()[-1])
        except (ValueError, IndexError):
            return offset + len(data)

    def finish_upload(self, part: str, path: str) -> None:
        completed = self.run(f"mv -f -- {shlex.quote(part)} {shlex.quote(path)}", timeout=60)
        if completed.returncode != 0:
            raise RuntimeError(completed.stderr.decode(errors="replace").strip() or "remote rename failed")

    def upload_file(self, path: str, data: bytes) -> None:
        """Write a remote file from raw bytes, creating the parent directory."""
        if "\x00" in path or "\n" in path:
            raise ValueError("invalid path")
        directory = os.path.dirname(path) or "."
        command = f"mkdir -p -- {shlex.quote(directory)} && cat > {shlex.quote(path)}"
        completed = self.run(command, input_bytes=data, timeout=180)
        if completed.returncode != 0:
            detail = completed.stderr.decode(errors="replace").strip()
            raise RuntimeError(detail or "remote file could not be written")

    def delete_file(self, path: str) -> None:
        """Remove one remote file (used by the chat attachments)."""
        if "\x00" in path or "\n" in path:
            raise ValueError("invalid path")
        completed = self.run(f"rm -f -- {shlex.quote(path)}", timeout=60)
        if completed.returncode != 0:
            detail = completed.stderr.decode(errors="replace").strip()
            raise RuntimeError(detail or "remote file could not be removed")

    def rename_path(self, path: str, new_name: str) -> str:
        """Rename in place on the remote host: one shell test, then ``mv -n`` semantics."""
        if "\x00" in path or "\x00" in new_name or "\n" in new_name:
            raise ValueError("invalid path")
        name = new_name.strip()
        if not name or name in {".", ".."} or "/" in name or "\\" in name:
            raise ValueError("invalid file name")
        target = f"{path.rstrip('/').rsplit('/', 1)[0]}/{name}" if "/" in path.rstrip("/") else name
        script = (
            f"src={shlex.quote(path)}; dst={shlex.quote(target)}; "
            'if [ ! -e "$src" ] && [ ! -L "$src" ]; then echo "路径不存在" >&2; exit 3; fi; '
            'if [ -e "$dst" ] || [ -L "$dst" ]; then echo "同名文件已存在" >&2; exit 4; fi; '
            'mv -- "$src" "$dst"'
        )
        completed = self.run(script, timeout=60)
        if completed.returncode != 0:
            detail = completed.stderr.decode(errors="replace").strip()
            raise RuntimeError(detail or "remote rename failed")
        return target

    def delete_path(self, path: str, recursive: bool = False) -> str:
        """Delete a remote file/symlink, or a directory (recursively only when asked)."""
        if "\x00" in path or "\n" in path:
            raise ValueError("invalid path")
        if recursive:
            script = f"rm -rf -- {shlex.quote(path)}"
        else:
            script = (
                f"target={shlex.quote(path)}; "
                'if [ -L "$target" ] || [ -f "$target" ]; then rm -f -- "$target"; '
                'elif [ -d "$target" ]; then rmdir -- "$target" 2>/dev/null '
                '|| { echo "目录不是空的，需要确认递归删除" >&2; exit 5; }; '
                'else echo "路径不存在" >&2; exit 3; fi'
            )
        completed = self.run(script, timeout=120)
        if completed.returncode != 0:
            detail = completed.stderr.decode(errors="replace").strip()
            raise RuntimeError(detail or "remote delete failed")
        return path

    def capture(self, pane_id: str, history: int = 5000, pane: dict | None = None,
                visible_only: bool = False) -> str:
        return ANSI_RE.sub("", self.capture_ansi(pane_id, history, visible_only=visible_only))

    def capture_many(self, pane_ids, history: int = 40, panes: dict | None = None) -> dict:
        """Capture several panes in one ssh call: pane text keyed by pane id.

        The status sweep needs a short tail of every pane on a host; doing that one
        ssh per pane made a 35-pane macmini cost 35 round trips.
        """
        script = self._capture_many_script(pane_ids, history)
        if script is None:
            return {}
        completed = self.run(script, timeout=self.capture_timeout or 15)
        if completed.returncode != 0 and not completed.stdout:
            raise RuntimeError(completed.stderr.decode(errors="replace").strip() or "remote capture failed")
        return self._parse_capture_many_output(completed.stdout.decode(errors="replace"))

    @staticmethod
    def _capture_many_script(pane_ids, history: int = 40) -> str | None:
        """The sweep's one-script capture, or None when there is nothing to ask."""
        ids = [pane for pane in pane_ids if PANE_ID_RE.fullmatch(str(pane or ""))]
        if not ids:
            return None
        ids = ids[:80]
        lines = max(20, min(int(history), 5000))
        return ("for pane in " + " ".join(shlex.quote(pane) for pane in ids) + "; do "
                "printf '\\036%s\\n' \"$pane\"; "
                "${TMUX_BIN:-tmux} capture-pane -p -J -t \"$pane\" -S -" + str(lines) + " 2>/dev/null; done")

    @staticmethod
    def _parse_capture_many_output(text: str) -> dict:
        """Split one capture script's \\x1e-marked output back per pane."""
        result = {}
        current = None
        buffer = []
        for line in text.split("\n"):
            if line.startswith("\x1e"):
                if current is not None:
                    result[current] = ANSI_RE.sub("", "\n".join(buffer))
                current = line[1:].strip()
                buffer = []
            elif current is not None:
                buffer.append(line)
        if current is not None:
            result[current] = ANSI_RE.sub("", "\n".join(buffer))
        return result

    def _status_many_chunk(self, ids) -> dict:
        """One ssh call asking the verdict for a few panes; see status_many."""
        script = self._status_many_script(ids)
        if script is None:
            return {}
        completed = self.run(script, timeout=self.transcript_timeout)
        return self._parse_status_many_output(completed.stdout.decode(errors="replace"))

    def status_many(self, pane_ids) -> dict:
        """Ask each agent pane's session file whether its turn is still running.

        The transcript script's status-only mode resolves the session file exactly
        like a transcript read would (same Claude/Kimi disambiguation) and prints
        nothing but the verdict.

        One host used to pay the per-pane loop serially: ~0.3-0.44s a pane, 7-11s
        for a 17-26 pane host, which was the whole pane sweep. Split into a few
        chunks and run them side by side; each chunk is still one ssh call, so a
        small host still costs exactly one round trip. A chunk that fails only
        loses its own panes (they stay unknown); the rest still land.
        """
        ids = [pane for pane in pane_ids if PANE_ID_RE.fullmatch(str(pane or ""))][:80]
        if not ids:
            return {}
        chunks = _status_chunks(ids)
        if len(chunks) == 1:
            return self._status_many_chunk(chunks[0])

        def _safe(chunk):
            try:
                return self._status_many_chunk(chunk)
            except Exception:
                return {}

        result: dict = {}
        with ThreadPoolExecutor(max_workers=len(chunks)) as pool:
            for partial in pool.map(_safe, chunks):
                result.update(partial)
        return result

    @staticmethod
    def _status_many_script(pane_ids) -> str | None:
        """The sweep's one-script status probe, or None when there is nothing to ask."""
        ids = [pane for pane in pane_ids if PANE_ID_RE.fullmatch(str(pane or ""))][:80]
        if not ids:
            return None
        return (
            "S=" + shlex.quote(REMOTE_TRANSCRIPT_SCRIPT) + "; "
            "for pane in " + " ".join(shlex.quote(pane) for pane in ids) + "; do "
            "out=$(TMUXWEB_STATUS_ONLY=1 sh -c \"$S\" sh \"$pane\" 1 2>/dev/null); "
            "printf '\\037%s %s %s\\n' \"$pane\" "
            "\"$(printf '%s' \"$out\" | sed -n 's/^TMUXWEB_STATUS" + FIELD_SEPARATOR + r"\(.*\)$/\1/p' | head -1)\" "
            "\"$(printf '%s' \"$out\" | sed -n 's/^TMUXWEB_DECISION" + FIELD_SEPARATOR + r"\(.*\)$/\1/p' | head -1)\"; done"
        )

    @staticmethod
    def _parse_status_many_output(text: str) -> dict:
        """Split one status script's \\x1f-marked output back per pane.

        One line per pane: ``\\x1f<pane> <status> [<decision>]`` — the third
        token is the needs-you decision point and is ignored here, so old
        two-token output still parses exactly as before.
        """
        result = {}
        for line in text.splitlines():
            if not line.startswith("\x1f"):
                continue
            pane, _, rest = line[1:].partition(" ")
            parts = rest.strip().split(" ")
            if pane and parts and parts[0]:
                result[pane] = parts[0]
        return result

    @staticmethod
    def _parse_verdicts_many_output(text: str) -> tuple[dict, dict]:
        """Split one status script's output into ({pane: status}, {pane: decision}).

        A missing decision token means "no" — fail closed, never fail open.
        """
        states, decisions = {}, {}
        for line in text.splitlines():
            if not line.startswith("\x1f"):
                continue
            pane, _, rest = line[1:].partition(" ")
            parts = rest.strip().split(" ")
            if not pane or not parts or not parts[0]:
                continue
            states[pane] = parts[0]
            decisions[pane] = len(parts) > 1 and parts[1] == "yes"
        return states, decisions

    def _verdicts_many_chunk(self, ids) -> tuple[dict, dict]:
        """One ssh call asking the verdict and the decision point for a few panes."""
        script = self._status_many_script(ids)
        if script is None:
            return {}, {}
        completed = self.run(script, timeout=self.transcript_timeout)
        return self._parse_verdicts_many_output(completed.stdout.decode(errors="replace"))

    def verdicts_many(self, pane_ids) -> tuple[dict, dict]:
        """(status_many, decision_many) in one ssh call per chunk.

        The sweep needs both the busy/idle verdict and the needs-you decision
        point; a second round trip per chunk would double the sweep's remote
        cost. Chunking and failure handling are status_many's: a failed chunk
        only loses its own panes.
        """
        ids = [pane for pane in pane_ids if PANE_ID_RE.fullmatch(str(pane or ""))][:80]
        if not ids:
            return {}, {}
        chunks = _status_chunks(ids)
        if len(chunks) == 1:
            return self._verdicts_many_chunk(chunks[0])

        def _safe(chunk):
            try:
                return self._verdicts_many_chunk(chunk)
            except Exception:
                return {}, {}

        states: dict = {}
        decisions: dict = {}
        with ThreadPoolExecutor(max_workers=len(chunks)) as pool:
            for part_states, part_decisions in pool.map(_safe, chunks):
                states.update(part_states)
                decisions.update(part_decisions)
        return states, decisions

    def restart_info(self, pane_id: str, pane: dict | None = None) -> dict:
        """The live agent argv + session hint for a pane, in one round trip.

        The transcript script's restart-info mode answers without locating a
        session file: the pane's own process tree already knows both.
        """
        if not PANE_ID_RE.fullmatch(pane_id):
            raise ValueError("invalid pane id")
        command = ("TMUXWEB_RESTART_INFO=1 sh -c " + shlex.quote(REMOTE_TRANSCRIPT_SCRIPT)
                   + " sh " + shlex.quote(pane_id) + " 1")
        completed = self.run(command, timeout=self.probe_timeout)
        if completed.returncode != 0:
            detail = completed.stderr.decode(errors="replace").strip()
            raise RuntimeError(detail or "remote restart info failed")
        info = _parse_info_output(completed.stdout.decode(errors="replace"))
        if info.get("TMUXWEB_ERROR"):
            raise RuntimeError(info["TMUXWEB_ERROR"])
        provider = info.get("TMUXWEB_PROVIDER") or ""
        pid = info.get("TMUXWEB_PANE_PID") or ""
        if provider == "hermes" and pid.isdigit():
            import hermes_forms
            result = self.run(shlex.join(["python3", "-I", "-", "restart-info", pid]),
                              input_bytes=Path(hermes_forms.__file__).read_bytes(),
                              resolve_tmux=False, timeout=self.probe_timeout)
            if result.returncode == 0:
                native = json.loads(result.stdout)
                if native.get("hermes_owner"):
                    return native
        argv = _split_argv(info.get("TMUXWEB_ARGV") or "")
        return {"provider": provider, "session_id": transcript_reader.explicit_resume_id(provider, argv),
                "argv": argv, "pane_pid": info.get("TMUXWEB_PANE_PID") or ""}

    def hermes_finished(self, session):
        from tmuxweb import harness_maintenance
        source = Path(harness_maintenance.__file__).read_bytes()
        cmd = shlex.join(["python3", "-I", "-", "hermes-finished", session])
        reply = self.run(cmd, input_bytes=source, timeout=self.probe_timeout, resolve_tmux=False)
        return reply.returncode == 0 and reply.stdout.strip() == b"true"

    def restart_status(self, pane_id):
        if not PANE_ID_RE.fullmatch(pane_id):
            raise ValueError("invalid pane")
        args = shlex.join(["sh", "-c", REMOTE_TRANSCRIPT_SCRIPT, "sh", pane_id, "1"])
        reply = self.run("TMUXWEB_STRICT_TURN=1 TMUXWEB_STATUS_ONLY=1 " + args, timeout=self.probe_timeout)
        return _parse_info_output(reply.stdout.decode(errors="replace")).get("TMUXWEB_STATUS") if not reply.returncode else None

    def restart_resume(self, pane_id, argv, pane=None, term_wait=None):
        from tmuxweb import pane_restart
        args = pane_restart.guarded_respawn(pane_id, pane["pane_pid"], argv, self.probe_agents(),
                                             supervisor=self.sleep_supervisor(argv))
        completed = self.run('${TMUX_BIN:-tmux} ' + shlex.join(args), timeout=self.probe_timeout)
        if completed.returncode:
            raise RuntimeError("远端 tmux 无法重启窗格")
        if completed.stdout.strip():
            raise pane_restart.RestartResumeError("窗格进程已变化，请刷新")

    def send_key(self, pane_id: str, key: str, pane: dict | None = None) -> None:
        self.send_keys(pane_id, [key], pane=pane)

    def send_keys(self, pane_id: str, keys: list[str], pane: dict | None = None) -> None:
        """一次 ssh 把整串键发完：菜单导航要 5~10 个键，逐条发就是 5~10 次往返。"""
        if not PANE_ID_RE.fullmatch(pane_id):
            raise ValueError("invalid pane id")
        if not keys:
            return
        sent = " ".join(shlex.quote(key) for key in keys)
        command = f"${{TMUX_BIN:-tmux}} send-keys -t {shlex.quote(pane_id)} {sent}"
        completed = self.run(sleep_bundle.input_guard(pane_id) + command)
        if completed.returncode != 0:
            raise RuntimeError(completed.stderr.decode(errors="replace").strip() or "remote key send failed")

    def screen(self, pane_id: str, lines: int = 12, timeout: int = 15) -> str:
        """Plain text of the pane's last lines, over one ssh round trip."""
        command = (f"${{TMUX_BIN:-tmux}} capture-pane -p -t {shlex.quote(pane_id)} "
                   f"-S -{max(1, lines)}")
        completed = self.run(command, timeout=timeout)
        if completed.returncode != 0:
            return ""
        return completed.stdout.decode(errors="replace")

    _prompt_region_lines = staticmethod(prompt_region_lines)

    @staticmethod
    def _fingerprint_matches(fingerprint: str, region: str) -> bool:
        """Match ignoring all whitespace (see TmuxBackend._fingerprint_matches)."""
        needle = "".join(fingerprint.split())
        if not needle:
            return False
        return needle in "".join(region.split())

    def _capture_bottom(self, tmux: str, target: str, lines: int = 3) -> str:
        """The prompt box area of a remote pane, whitespace-normalised for matching.

        A failed capture raises instead of returning "": the old empty string
        made the final check in send() read "fingerprint not found" as
        submitted.  The callers already catch (RuntimeError, OSError), so a
        failure now reports not-submitted instead of a false success.
        """
        completed = self.run(f"{tmux} capture-pane -p -t {target}", timeout=15)
        if completed.returncode != 0:
            raise RuntimeError(completed.stderr.decode(errors="replace").strip()
                               or "remote capture failed")
        screen = completed.stdout.decode(errors="replace")
        return " ".join(" ".join(self._prompt_region_lines(screen, lines)).split())

    def fingerprint_in_prompt(self, pane_id: str, fingerprint: str, lines: int = 3) -> bool:
        """Is the stored fingerprint still sitting in the prompt box?

        Same check as the local backend's, for the background retry loop:
        only the fingerprint is kept, never the text.  A failed capture
        raises (see _capture_bottom) so the caller can tell "unknown" from
        "gone".
        """
        if not fingerprint:
            return False
        tmux = "${TMUX_BIN:-tmux}"
        return self._fingerprint_matches(
            fingerprint, self._capture_bottom(tmux, shlex.quote(pane_id), lines))

    def _wait_for_paste_visible(self, tmux: str, target: str, fingerprint: str,
                                polls: int = 20, interval: float = 0.1) -> bool:
        """Wait until our pasted text shows up in the prompt box (see TmuxBackend).

        A capture that fails or times out just counts as "not visible yet";
        the caller presses anyway after the budget, so a flaky capture can
        never block a submit.
        """
        if not fingerprint:
            return False
        for index in range(max(0, polls)):
            try:
                if self._fingerprint_matches(fingerprint, self._capture_bottom(tmux, target)):
                    return True
            except (RuntimeError, OSError):
                pass
            if index + 1 < polls:
                time.sleep(interval)
        return False

    def send(self, pane_id: str, text: str, submit: bool = True, pane: dict | None = None,
             tries: int = 5, submit_delay: float | None = None,
             source: str = "web", client_id: str | None = None) -> bool:
        """Paste text into a remote pane and, when asked, press Enter until it submits.

        Returns True when the text is in (and, for submit, no longer sitting in
        the prompt box).  Returns False instead of raising when the Enter
        presses never move it: the paste itself succeeded, so the caller must
        report "pasted but not submitted", not a failed send.
        """
        if not PANE_ID_RE.fullmatch(pane_id):
            raise ValueError("invalid pane id")
        name = "web-" + secrets.token_hex(6)
        tmux = "${TMUX_BIN:-tmux}"
        target = shlex.quote(pane_id)
        clear = f"{tmux} send-keys -t {target} C-u; sleep 0.05; " if submit else ""
        command = (clear + f"{tmux} load-buffer -b {name} -; "
                   f"{tmux} paste-buffer -p -b {name} -d -t {target}")
        completed = self.run(sleep_bundle.input_guard(pane_id) + command, input_bytes=text.encode())
        if completed.returncode != 0:
            raise RuntimeError(completed.stderr.decode(errors="replace").strip() or "remote send failed")
        if not submit:
            return True
        # Same story as the local backend: a long paste over ssh can still be
        # in flight when the first C-m lands, so press again while the screen is
        # frozen.  An extra Enter on an empty prompt does nothing.
        delay = submit_delay if submit_delay is not None else 0.18 + min(2.0, len(text) / 2500.0)
        time.sleep(delay)
        fingerprint = " ".join((text or "").split())[-40:]
        # Do not press into a paste that has not landed yet; a miss just falls
        # through to the press-and-check loop below.
        self._wait_for_paste_visible(tmux, target, fingerprint)
        presses = 0
        submitted = False
        for attempt in range(max(1, tries)):
            pressed = self.run(f"{tmux} send-keys -t {target} C-m", timeout=15)
            if pressed.returncode != 0:
                raise RuntimeError(pressed.stderr.decode(errors="replace").strip() or "remote send failed")
            presses += 1
            if not fingerprint:
                submitted = True
                break
            time.sleep(0.5)
            if attempt + 1 >= tries:
                break
            # 屏幕还在动不代表提交了：直接看我们那行字还在不在输入框里。
            # 输入框从最后一个 ❯ 起、到底部（见 _prompt_region_lines），
            # transcript 在 ❯ 上面，不会误报未提交。
            # 一次失败的 capture 什么都证明不了：继续按，别把它当成已提交
            # （旧的空串读法），也别让一次 ssh 抖动把整个发送打成 503。
            try:
                if not self._fingerprint_matches(fingerprint, self._capture_bottom(tmux, target, lines=3)):
                    submitted = True
                    break
            except (RuntimeError, OSError):
                pass
        if not submitted and fingerprint:
            # The loop ended without seeing the text leave: confirm once more
            # (the last Enter may have submitted it) before calling it stuck.
            try:
                submitted = not self._fingerprint_matches(
                    fingerprint, self._capture_bottom(tmux, target, lines=3))
            except (RuntimeError, OSError):
                submitted = False
        if not submitted:
            LOGGER.warning("remote paste not submitted after %d enters: pane=%s", presses, pane_id)
        return submitted


class RemoteTerminalSession:
    def __init__(self, host: dict, pane_id: str, cols: int, rows: int):
        if not PANE_ID_RE.fullmatch(pane_id):
            raise ValueError("invalid pane id")
        self.host = host
        self.pane_id = pane_id
        self.tempdir = tempfile.TemporaryDirectory(prefix="tmux-remote-pty-")
        directory = Path(self.tempdir.name)
        runner = SSHRunner(host)
        known_hosts = runner._known_hosts(directory)
        identity_file, password_file = runner._prepare_auth(host, directory, "")
        jump_proxy, hop_passwords = runner.build_jump_proxy(directory)
        environment = os.environ.copy()
        if password_file or hop_passwords:
            askpass = directory / "askpass.sh"
            runner._write_askpass(directory, password_file, hop_passwords, askpass)
            environment.update({"SSH_ASKPASS": str(askpass), "SSH_ASKPASS_REQUIRE": "force", "DISPLAY": ":0"})
        # `${TMUX_BIN:-tmux}` is only right when the variable is exported: on macOS a
        # non-interactive ssh has no /opt/homebrew/bin on PATH, so passing the resolved
        # path here is what keeps `attach-session` from failing with "command not found".
        try:
            tmux_bin = runner.tmux_binary()
        except RuntimeError:
            tmux_bin = ""
        # A phone-sized attach leaves the window small once it detaches (with no client
        # left tmux keeps the last size), which then breaks the next viewer. Remember the
        # size here, attach, and put it back afterwards -- the remote shell keeps running
        # because our ssh closing turns into EOF on the attached pty.
        quoted = shlex.quote(pane_id)
        marker = re.sub(r"[^0-9A-Za-z]", "", pane_id) or "pane"
        remote_command = (
            f"TM=${{TMUX_BIN:-tmux}}; S={quoted}; F=/tmp/.tmuxweb-geom-{marker}; "
            f'prev=$($TM display -p -t "$S" "#{{window_width}}x#{{window_height}}" 2>/dev/null); '
            f'wm=$($TM show-options -w -v -t "$S" window-size 2>/dev/null); '
            f'wm=${{wm:-$($TM show-options -g -v window-size 2>/dev/null)}}; wm=${{wm:-latest}}; '
            f'printf \'%s\\n%s\\n\' "$prev" "$wm" > "$F" 2>/dev/null; '
            f'$TM attach-session -t "$S"; rc=$?; '
            f'if [ -n "$prev" ] && [ -z "$($TM list-clients -t "$S" -F . 2>/dev/null)" ]; then '
            f'$TM resize-window -t "$S" -x "${{prev%%x*}}" -y "${{prev##*x}}" 2>/dev/null; '
            f'$TM set-option -w -t "$S" window-size "${{wm:-latest}}" 2>/dev/null; fi; '
            f'rm -f "$F" 2>/dev/null; '
            f'exit $rc'
        )
        command, extra = runner.command(remote_command, tty=True, known_hosts=str(known_hosts),
                                        identity_file=identity_file, jump_proxy=jump_proxy,
                                        tmux_bin=tmux_bin or None)
        environment.update(extra)
        environment["TERM"] = "xterm-256color"
        self.master_fd, slave_fd = os.openpty()
        self.process = None
        self._closed = False
        try:
            self.process = subprocess.Popen(command, stdin=slave_fd, stdout=slave_fd, stderr=slave_fd,
                                            env=environment, close_fds=True, start_new_session=True)
            os.close(slave_fd)
            slave_fd = None
            self._set_size(cols, rows)
        except Exception:
            # see TerminalSession: a failed attach must not keep the pty, and
            # the tempdir holds key material, so drop that too
            self._close_failed_openpty(slave_fd)
            raise

    def _close_failed_openpty(self, slave_fd):
        """Best-effort cleanup after __init__ failed part-way through."""
        process = getattr(self, "process", None)
        if process is not None:
            if process.poll() is None:
                process.kill()
            try:
                process.wait(timeout=2)
            except subprocess.TimeoutExpired:
                pass
        if slave_fd is not None:
            try:
                os.close(slave_fd)
            except OSError:
                pass
        try:
            os.close(self.master_fd)
        except OSError:
            pass
        try:
            self.tempdir.cleanup()
        except Exception:
            pass
        self._closed = True

    def _set_size(self, cols: int, rows: int):
        cols, rows = max(20, min(int(cols), 500)), max(5, min(int(rows), 300))
        fcntl.ioctl(self.master_fd, termios.TIOCSWINSZ, struct.pack("HHHH", rows, cols, 0, 0))

    async def read(self):
        try: return await asyncio.to_thread(os.read, self.master_fd, 65536)
        except OSError: return b""

    async def write(self, data: bytes):
        if data: await asyncio.to_thread(os.write, self.master_fd, data)

    async def resize(self, cols: int, rows: int):
        await asyncio.to_thread(self._set_size, cols, rows)

    def restore_geometry(self):
        """Undo the window size our client imposed, over a fresh connection.

        Killing the ssh client can take the remote shell down before it reaches its own
        restore step, so the attach also drops the original size into a marker file and
        this runs the restore separately.
        """
        marker = re.sub(r"[^0-9A-Za-z]", "", self.pane_id) or "pane"
        quoted = shlex.quote(self.pane_id)
        script = (
            f"TM=${{TMUX_BIN:-tmux}}; S={quoted}; F=/tmp/.tmuxweb-geom-{marker}; "
            f'[ -f "$F" ] || exit 0; '
            f'prev=$(sed -n 1p "$F" 2>/dev/null); wm=$(sed -n 2p "$F" 2>/dev/null); '
            f'if [ -n "$prev" ] && [ -z "$($TM list-clients -t "$S" -F . 2>/dev/null)" ]; then '
            f'$TM resize-window -t "$S" -x "${{prev%%x*}}" -y "${{prev##*x}}" 2>/dev/null; '
            f'$TM set-option -w -t "$S" window-size "${{wm:-latest}}" 2>/dev/null; fi; '
            f'rm -f "$F" 2>/dev/null; exit 0'
        )
        try:
            runner = SSHRunner(self.host)
            directory = Path(self.tempdir.name)
            known_hosts = runner._known_hosts(directory)
            identity_file, password_file = runner._prepare_auth(self.host, directory, "")
            jump_proxy, hop_passwords = runner.build_jump_proxy(directory)
            environment = os.environ.copy()
            if password_file or hop_passwords:
                askpass = directory / "askpass.sh"
                runner._write_askpass(directory, password_file, hop_passwords, askpass)
                environment.update({"SSH_ASKPASS": str(askpass), "SSH_ASKPASS_REQUIRE": "force", "DISPLAY": ":0"})
            command, extra = runner.command(script, tty=False, known_hosts=str(known_hosts),
                                            identity_file=identity_file, jump_proxy=jump_proxy,
                                            tmux_bin=None)
            environment.update(extra)
            subprocess.run(command, capture_output=True, env=environment, timeout=20,
                           stdin=subprocess.DEVNULL)
        except (OSError, RuntimeError, subprocess.SubprocessError):
            pass

    async def close(self):
        if self._closed: return
        self._closed = True
        if self.process.poll() is None:
            self.process.terminate()
            try: await asyncio.to_thread(self.process.wait, 2)
            except subprocess.TimeoutExpired:
                self.process.kill(); await asyncio.to_thread(self.process.wait)
        try: os.close(self.master_fd)
        except OSError: pass
        await asyncio.to_thread(self.restore_geometry)
        self.tempdir.cleanup()
