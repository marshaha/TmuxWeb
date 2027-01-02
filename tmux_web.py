from __future__ import annotations

import asyncio
from contextlib import suppress
import base64
import copy
import hashlib
import hmac
import importlib.util
import json
import logging
import mimetypes
import os
import fcntl
import re
import secrets
import shlex
import smtplib
import socket
import sys
import urllib.error
import urllib.parse
import urllib.request
import ipaddress
from http.client import HTTPException
import signal
import struct
import subprocess
import termios
import sqlite3

from tmuxweb.auth_store import PasswordStore
import federation
from tmuxweb import git_tools
import chat_ipc
import claude_chat
import codex_shared
import kimi_acp
import agy_acp
from tmuxweb import agy_room
from tmuxweb import kimi_presence
from tmuxweb import bot_home, bot_workspace, share_console, shell_prompt
from tmuxweb import agent_calls, relay_jobs, pane_aliases
from tmuxweb import chat_handoff, handoff_context
from tmuxweb import event_log
from tmuxweb import approvals
import providers
from tmuxweb import message_queue
from plugin_api import PluginError, PluginManager, PluginServices, install_routes
import time
import threading
from collections import OrderedDict, defaultdict, deque
from typing import Literal
from weakref import WeakValueDictionary
from concurrent.futures import Future, ThreadPoolExecutor, as_completed
from concurrent.futures import TimeoutError as FuturesTimeout
from pathlib import Path
from html import escape
from urllib.parse import parse_qs, quote

import uvicorn
from fastapi import FastAPI, HTTPException, Query, Request, WebSocket, WebSocketDisconnect
from fastapi.encoders import jsonable_encoder
from fastapi.responses import (FileResponse, HTMLResponse, JSONResponse, RedirectResponse,
                               Response, StreamingResponse)
from pydantic import BaseModel, ConfigDict, Field, StrictInt, ValidationError, field_validator, model_validator
import file_browser
import relay_device
from tmuxweb import host_relay, relay_receipts
from tmuxweb import mcp_file_grants
from tmuxweb import home_activity
from tmuxweb.home_store import HomeStore, MAX_CARDS
import mcp_relay
from tmuxweb import shared_chats
from html import escape as html_escape
from cryptography.fernet import Fernet, InvalidToken
from tmuxweb import agent_status
from tmuxweb import agent_catalog
from tmuxweb import agent_models, search_query
import agent_skills
from tmuxweb import pane_restart, harness_maintenance, hibernation, sleep_owner, sleep_history, hermes_sleep, sleep_adoption
from tmuxweb import compression
from tmuxweb.request_id import (HEADER as REQUEST_ID_HEADER, RequestIdMiddleware,
                                install_logging as install_request_id_logging,
                                request_id_context, request_id_for_scope)
from tmuxweb import interface_modes
from tmuxweb import bot_activity, bot_mailbox, bot_relay, bot_slack
from tmuxweb import rooms as room_mod, chunk_uploads, room_access
import agent_prompts
import terminal_selection
from tmuxweb import host_history, needs_you_inbox
import push_devices
import relay
import transcript_reader
import hermes_forms
from tmuxweb import tunnel as tunnel_mod
from tmuxweb import transfer_tickets
from remote_hosts import (AUTH_TYPES, FIELD_SEPARATOR, cursor_frame_args, screen_args, unpack_screen, prompt_region_lines, RemoteHostStore, RemoteTerminalSession, SSHRunner,
                           UploadOffsetMismatch, HARNESS_TITLE_FORMAT, pane_name_args,
                          host_key_fingerprint, identity_name, local_identity_files, normalize_session_name, normalize_window_name,
                          pane_ref, scan_host_key, split_pane_ref,
                          validate_private_key_text, script_report)

LOGGER = logging.getLogger("tmux_web")


class PlainJSONResponse(JSONResponse):
    """Skip the recursive FastAPI walk for JSON-native poll results."""

    def render(self, content) -> bytes:
        try:
            body = super().render(content)
        except (TypeError, ValueError):
            # Preserve aliases, Decimal precision and FastAPI's type handling.
            pass
        else:
            # FastAPI filters SQLAlchemy-private keys even in nested dicts.
            # A match in ordinary text just takes the slower path.
            if b'"_sa' not in body:
                return body
        return super().render(jsonable_encoder(content))


def sanitized_error_detail(exc: BaseException) -> str:
    """Readable 500 detail without leaking paths, credentials, or payloads."""
    text = " ".join(str(exc).split())
    text = re.sub(r"(?i)\b(token|password|passwd|secret|authorization|cookie)\b\s*[:=]\s*\S+",
                  r"\1=[redacted]", text)
    text = re.sub(r"/(?:home|Users|root|tmp|var|etc)/[^\s:'\"]+", "[path]", text)
    text = re.sub(r"\b[A-Za-z0-9_\-]{32,}\b", "[redacted]", text)
    if len(text) > 240:
        text = text[:237] + "..."
    return f"服务器内部错误（{type(exc).__name__}）" + (f"：{text}" if text else "")

PANE_RE = re.compile(r"^%[0-9]+$")

# 用户给这段对话起的名字（tmux pane option）。pane_title 会被里面的程序改写，
# 窗口名和侧栏共用，所以单独存一份。
PANE_NAME_OPTION = "@tmuxweb_name"
MAX_PANE_NAME = 80
ANSI_RE = re.compile(r"\x1b(?:\[[0-?]*[ -/]*[@-~]|\][^\x07]*(?:\x07|\x1b\\))")

# Only SGR styling is meaningful in a read-only fragment. Strip other controls,
# including OSC hyperlinks, before counting visible lines or exposing the payload.
TAIL_CONTROL = re.compile(r"\x1b(?:\[[0-?]*[ -/]*[@-~]|\][^\x07\x1b]*(?:\x07|\x1b\\)|[ -/]*[0-~])|[\x00-\x08\x0b-\x1f\x7f-\x9f]")
TAIL_SGR = re.compile(r"\x1b\[[0-9;]*m")


def terminal_fragment(raw: str, lines: int) -> dict:
    styled = TAIL_CONTROL.sub(lambda m: m[0] if TAIL_SGR.fullmatch(m[0]) else "", raw)
    rows = styled.split("\n")
    plain = [TAIL_SGR.sub("", row).rstrip() for row in rows]
    visible = [i for i, row in enumerate(plain) if row][-lines:]
    text = "\n".join(plain[i] for i in visible)[-16384:]
    result = {"text": text}
    if visible and "\x1b[" in styled:
        # tmux can set a color above the first retained row and leave it active.
        start, end = visible[0], visible[-1] + 1
        inherited = []
        for code in TAIL_SGR.findall("\n".join(rows[:start])):
            if code in ("\x1b[m", "\x1b[0m") or code.startswith("\x1b[0;"):
                inherited.clear()
            if code not in ("\x1b[m", "\x1b[0m"):
                inherited.append(code)
        prefix = "".join(inherited)
        parts = [prefix]
        for i in range(start, end):
            if plain[i]:
                parts.append(rows[i].rstrip())
                if i != end - 1:
                    parts.append("\n")
            else:
                parts.extend(TAIL_SGR.findall(rows[i]))
        colored = "".join(parts)
        if len(colored) <= 16384 and 0 < colored.count("\x1b[") <= 192:
            result["ansi"] = colored
    result["digest"] = hashlib.sha1(result.get("ansi", text).encode()).hexdigest()
    return result


# Long polling on the transcript route: a steady-state poll hangs for up to
# this long waiting for the session file (or the agent's running state) to
# move, so one request replaces ~10 polls on a slow link. 25s stays under the
# usual 30s proxy idle timeout; 0 keeps the old poll-stub behaviour.
# A CLI can change conversations in place without writing to its old file.
TRANSCRIPT_BINDING_TTL = 5.0
LONG_POLL_MAX_SECONDS = 25.0
LONG_POLL_CHECK_SECONDS = 0.2
LONG_POLL_WAITING_CHECK_SECONDS = 1.0


def openlist_d_link(url: str) -> str:
    """openlist/alist 的直链必须是 `https://host/d/<目录>/<文件>`。

    缺了 `/d/` 的那一半，openlist 不回 404，而是回它自己的网页（200 + text/html），
    看着就是"播放器一直空着"。agent 抄地址时经常漏这一段，所以代理会补一次再试。
    已经是 /d/、或者压根没有路径的，返回空串（表示没有可试的变体）。
    """
    try:
        parts = urllib.parse.urlsplit(url)
    except ValueError:
        return ""
    path = parts.path or "/"
    if path.startswith("/d/") or path.rstrip("/") == "/d":
        return ""
    if not path.strip("/"):
        return ""
    return urllib.parse.urlunsplit((parts.scheme, parts.netloc, "/d" + path, parts.query, parts.fragment))


def clamp_long_poll_wait(value) -> float:
    """Clamp a client-supplied long-poll wait to 0..LONG_POLL_MAX_SECONDS."""
    try:
        seconds = float(value)
    except (TypeError, ValueError):
        return 0.0
    return max(0.0, min(LONG_POLL_MAX_SECONDS, seconds))


def transcript_widget_digest(messages) -> str:
    """Digest of structured widgets attached to existing rows.

    Widgets can be added to (or selected on) a row that is already
    the tail: mtime/count/last-id do not move, so a signature
    without this digest answered ``unchanged`` forever and iOS
    (transcript long-poll, no SSE) never saw the option buttons
    until a full reopen (0.176 root cause). Empty when no row
    carries widgets, keeping other providers' signatures stable.
    """
    rows = [(str(m.get("id")), m.get("widgets"))
            for m in messages or []
            if isinstance(m, dict) and m.get("widgets")]
    if not rows:
        return ""
    return hashlib.sha256(
        json.dumps(rows, sort_keys=True, default=str).encode()
    ).hexdigest()[:16]


# The cursor is a position hint, never an authorization token. Every request
# goes through the same pane lookup and share checks as a normal tail read.
CHAT_PAGE_ROWS = 40
CHAT_HISTORY_ROWS = 500
CHAT_PAGE_BYTES = 1024 * 1024


def page_anchor(pane_id, session, provider, row):
    fields = (pane_id, session, provider, row.get("id"), row.get("role"),
              row.get("timestamp"), row.get("text"))
    return hashlib.sha256(json.dumps(fields, ensure_ascii=False, default=str).encode()).hexdigest()[:32]


def transcript_window(data, pane_id, count, cursor, session, previous_depth=0):
    rows = data.get("messages") or []
    sid = data.get("session_id") or ""
    provider = data.get("provider")
    stop = len(rows)
    if cursor:
        if not session or sid != session:
            raise HTTPException(409, "transcript_session_changed")
        matches = [i for i, row in enumerate(rows)
                   if page_anchor(pane_id, sid, provider, row) == cursor]
        if len(matches) != 1 or not matches[0]:
            raise HTTPException(409, "transcript_cursor_stale")
        stop = matches[0]
    # Bound the serialized rows too. Never cache or return half a message.
    remaining = CHAT_PAGE_BYTES
    start = stop
    while start > max(0, stop - count):
        row = rows[start-1]
        if len(row.get("text") or "") > remaining:
            break
        remaining -= len(PlainJSONResponse(row).body) + 1
        if remaining < 0:
            break
        start -= 1
    if stop and start == stop:
        raise HTTPException(413, "transcript_message_too_large")
    depth = previous_depth + stop - start if previous_depth else len(rows) - start
    more = bool(start or data.get("has_more"))
    token = None
    if more and sid and start < stop and depth < CHAT_HISTORY_ROWS:
        token = f"{depth}." + page_anchor(pane_id, sid, provider, rows[start])
        row_id = str(rows[start].get("id") or "")
        if provider == "hermes" and re.fullmatch(r"[1-9][0-9]{0,17}", row_id):
            token += "." + row_id
    window = dict(messages=rows[start:stop], has_more=more, before_cursor=token,
                  session_id=sid, provider=provider)
    if cursor:
        return window
    return dict(data, **window)


def transcript_signature(mtime, messages) -> str:
    """Poll signature; last ``|`` segment stays the tail message id
    (clients extract it as the ``since`` anchor)."""
    digest = transcript_widget_digest(messages)
    tail = messages[-1].get("id") if messages else ""
    if not digest:
        return "%s|%s|%s" % (mtime, len(messages or []), tail)
    return "%s|%s|w%s|%s" % (mtime, len(messages or []), digest, tail)


def signature_widget_digest(signature: str) -> str:
    """Widget-digest segment of a client-echoed signature ('' when
    absent, e.g. signatures issued before 0.176)."""
    for segment in (signature or "").split("|"):
        if len(segment) == 17 and segment.startswith("w") and all(
                c in "0123456789abcdef" for c in segment[1:]):
            return segment[1:]
    return ""


def safe_next_url(value: str, default: str = "/") -> str:
    """Only a same-origin path may be used as a post-login target."""
    candidate = (value or "").strip()
    if not candidate.startswith("/") or candidate.startswith("//"):
        return default
    if any(char in candidate for char in ("\\", "\r", "\n", "\t")):
        return default
    return candidate


# 本机地址列表 + 缓存：ip/tailscale 子进程在云主机上能跑 6 秒，不能每次请求都问一遍
ADDRESS_CACHE: dict = {"at": 0.0, "value": []}
ADDRESS_TTL = 60.0
# 永远不要列出来的地址段：虚拟机 NAT（QEMU/VirtualBox 的 10.0.2.0/24）。
# 用 `TMUX_WEB_ADDRESS_SKIP=10.9.0.0/16,192.168.70.0/24` 追加自定义段。
ADDRESS_SKIP = ("10.0.2.0/24",)


def address_in_cidr(address: str, cidr: str) -> bool:
    try:
        return ipaddress.ip_address(address) in ipaddress.ip_network(cidr, strict=False)
    except ValueError:
        return False


def address_skip_list() -> list[str]:
    extra = (os.environ.get("TMUX_WEB_ADDRESS_SKIP") or "").strip()
    ranges = list(ADDRESS_SKIP)
    for item in extra.split(","):
        item = item.strip()
        if item and item not in ranges:
            ranges.append(item)
    return ranges

COOKIE_NAME = "tmux_web_session"
THEME_COOKIE = "tmux_theme"      # readable by scripts: pages paint in the account's theme before any fetch
SHARE_SLUG_RE = re.compile(r"^[a-z0-9][a-z0-9-]{2,47}$")
BASE_DIR = Path(__file__).resolve().parent
WEB_DIR = BASE_DIR / "web"


# The console's scripts, concatenated once at startup into one bundle: one
# request instead of sixteen, which matters most where a round trip costs a
# third of a second or more. Every file is an IIFE exporting a single
# window.Tmux* namespace, so concatenation cannot collide; files are joined
# with ";\n" so a missing trailing semicolon can never merge two files into
# one call, and sourceMappingURL lines are dropped (they would 404 under the
# bundle URL). theme.js stays separate: it must run synchronously before
# first paint. The order below is the order the tags used to load in.
CONSOLE_BUNDLE_SOURCES = (
    ("assets", "pane-cache.js"),
    ("assets", "workspace-tabs.js"),
    ("assets", "uploads.js"),
    ("assets", "composer-files.js"),
    ("assets", "path-links.js"),
    ("assets", "terminal-selection.js"),
    ("assets", "shell-chat.js"),
    ("assets", "chat-handoff.js"),
    ("assets", "translation.js"),
    ("assets", "prompt-card.js"),
    ("assets", "harness-interactions.js"),
    ("assets", "native-form.js"),
    ("assets", "diff-review.js"),
    ("assets", "relay-activity.js"),
    ("assets", "agents-panel.js"),
    ("assets", "perf-budget.js"),
    ("assets", "chat-search.js"),
    ("assets", "needs-you-inbox.js"),
    ("assets", "markdown-cjk.js"),
    ("assets", "video-cards.js"),
    ("assets", "upload-cards.js"),
    ("assets", "image-viewer.js"),
    ("assets", "transfer.js"),
    ("assets", "downloads.js"),
    ("assets", "pane-preview.js"),
    ("assets", "plugins-ui.js"),
    ("assets", "recents.js"),
    ("assets", "muse-accounts.js"),
    ("assets", "workbuddy-settings.js"),
    ("assets", "settings.js"),
)


SIDEBAR_ASSETS = {kind: (WEB_DIR / "assets" / f"sidebar-toolbar.{kind}").read_bytes()
                  for kind in ("js", "css")}
SIDEBAR_ASSETS["js"] += b";\n" + (WEB_DIR / "assets" / "search-query.js").read_bytes().replace(
    b'"__HAN_GROUPS__"', json.dumps(" ".join(search_query.HAN_GROUPS), ensure_ascii=False).encode()
)
SIDEBAR_ASSETS["js"] += b";\n" + (WEB_DIR / "assets" / "sidebar-bots.js").read_bytes()
SIDEBAR_ASSETS["js"] += b";\n" + (WEB_DIR / "assets" / "sidebar-rooms.js").read_bytes()
SIDEBAR_ASSETS["css"] += b"\n" + (WEB_DIR / "assets" / "sidebar-rooms.css").read_bytes()
SIDEBAR_ASSETS["js"] += b";\n" + (WEB_DIR / "assets" / "workspace-jump.js").read_bytes()
WORKSPACE_JUMP_HTML = (WEB_DIR / "workspace-jump.html").read_text(encoding="utf-8")
SIDEBAR_HASHES = {kind: hashlib.sha1(content).hexdigest()[:12] for kind, content in SIDEBAR_ASSETS.items()}


def sidebar_page(filename, route):
    html = (WEB_DIR / filename).read_text(encoding="utf-8")
    for kind, digest in SIDEBAR_HASHES.items():
        html = html.replace(f"__SIDEBAR_{kind.upper()}_HASH__", digest)
    nav, footer = (WEB_DIR / "sidebar-controls.html").read_text(encoding="utf-8").split("<!--FOOTER-->")
    footer, views = footer.split("<!--VIEWS-->")
    console = route == "/"
    files = '<button class="icon-btn" id="files-toggle" title="文件（当前 pane 目录）" aria-label="文件"><svg class="ico"><use href="#i-folder"/></svg></button>'
    jump = ('<button type="button" id="workspace-open-jump" class="icon-btn" aria-label="快速切换会话" '
            'aria-haspopup="dialog" title="快速切换会话 (Ctrl+K / Cmd+K)"><svg class="ico" aria-hidden="true" viewBox="0 0 24 24">'
            '<path d="M4 7h14m-4-4 4 4-4 4M20 17H6m4-4-4 4 4 4"/></svg></button>')
    bell = '<svg class="ico" aria-hidden="true"><use href="#i-bell"/></svg><span>待办</span>'
    inbox = ('<button class="inbox-btn" type="button" id="inbox-button" aria-haspopup="dialog" aria-controls="inbox-drawer" aria-expanded="false" aria-label="等你回答收件箱" title="等你回答">'
             + bell + '<span class="inbox-badge" id="inbox-badge" hidden></span></button>' if console else
             '<a class="inbox-btn" href="/?inbox=1" title="等你回答" aria-label="等你回答收件箱">'+bell+'</a>')
    views = views.replace("<!--INBOX-->", inbox)
    nav = (nav.replace(f'href="{route}" title=', f'href="{route}" aria-current="page" title=', 1)
           .replace('title="多窗口"', 'title="多窗口（几个会话并排）"' if console else 'title="多窗口"')
           .replace("<!--FILES-->", files if console else jump)
           .replace("__ACTIONS__", "brand-actions" if console else "side-actions")
           .replace("__REFRESH__", "refresh" if console else "reload")
           .replace("__COLLAPSE__", "sidebar-close" if console else "side-collapse")
           .replace("__COLLAPSE_ICON__", "i-chevron-left" if console else "i-collapse"))
    html = html.replace("<!--WORKSPACE_JUMP-->", WORKSPACE_JUMP_HTML)
    return html.replace("<!--SIDEBAR_NAV-->", nav).replace("<!--SIDEBAR_FOOT-->", footer.strip()).replace("<!--SIDEBAR_VIEWS-->", views.strip())


# The terminal library is more than half of the console's script bytes and Chat never
# touches it, so it is its own file: fetched after the first chat is on screen, or the
# moment the terminal view is opened.
TERMINAL_BUNDLE_SOURCES = (("vendor/xterm", "xterm.js"), ("vendor/xterm", "addon-fit.js"))


def build_console_bundle(sources=None) -> tuple[bytes, str]:
    """Concatenate the console scripts once; return (bytes, 12-char sha1).

    Bytes are read raw and split on "\\n" only: str.splitlines() would also
    split on the control bytes xterm.js legitimately carries inside string
    literals (\\x1c/\\x1d/\\x1e/\\x85), corrupting them into newlines.
    """
    parts = []
    for directory, name in sources or CONSOLE_BUNDLE_SOURCES:
        text = (WEB_DIR / directory / name).read_bytes().decode("utf-8")
        lines = [line for line in text.split("\n")
                 if not line.startswith("//# sourceMappingURL=")]
        parts.append("/* console.bundle: %s/%s */\n%s" % (directory, name, "\n".join(lines)))
    blob = ";\n".join(parts).encode("utf-8")
    return blob, hashlib.sha1(blob).hexdigest()[:12]


CONSOLE_BUNDLE_BYTES, CONSOLE_BUNDLE_HASH = build_console_bundle()
TERMINAL_BUNDLE_BYTES, TERMINAL_BUNDLE_HASH = build_console_bundle(TERMINAL_BUNDLE_SOURCES)


# The console app itself: it used to be a 156KB inline <script type="module">
# in index.html, re-downloaded on every console visit because the page is
# no-store. As a versioned asset it is fetched once and then served from the
# browser cache; a module script is deferred by default, so the <script
# type="module" src=...> tag at the old inline position keeps the execution
# order (deferred bundle first, then the app module).
CONSOLE_APP_BYTES = (WEB_DIR / "assets" / "console-app.js").read_bytes()
CONSOLE_APP_HASH = hashlib.sha1(CONSOLE_APP_BYTES).hexdigest()[:12]


SHARE_MODE_ASSETS = {kind: (WEB_DIR / "assets" / f"share-mode.{kind}").read_bytes() for kind in ("js", "css")}
SHARE_MODE_HASHES = {kind: hashlib.sha1(content).hexdigest()[:12] for kind, content in SHARE_MODE_ASSETS.items()}


def _resolve_server_version() -> str:
    """The deployed version the console compares against /api/version.

    The deployed worktree is a git checkout, so HEAD is the deploy marker:
    a pull + service restart moves it, a bare restart does not. Outside a
    git checkout (a tarball install) the tmux_web.py content hash plays the
    same role: it moves exactly when the server code changes. Either way
    the value is computed once at startup, so a running process always
    reports the version it booted with — which is what an already-open
    console page needs to notice a redeploy.
    """
    try:
        result = subprocess.run(
            ["git", "rev-parse", "--short", "HEAD"],
            cwd=BASE_DIR, capture_output=True, text=True, timeout=10,
        )
        head = (result.stdout or "").strip()
        if result.returncode == 0 and re.fullmatch(r"[0-9a-f]{7,40}", head or ""):
            return head
    except (OSError, subprocess.SubprocessError):
        pass
    return hashlib.sha1((BASE_DIR / "tmux_web.py").read_bytes()).hexdigest()[:12]


RELEASE_VERSION = (BASE_DIR / "VERSION").read_text(encoding="ascii").strip()
SERVER_VERSION = f"{RELEASE_VERSION}+{_resolve_server_version()}"


# The console styles: the 42KB <style> that used to sit in <head> plus the
# eight console stylesheets, concatenated once at startup in the order the
# cascade used to see them (head style first, then the links in document
# order). theme.css stays separate: it is shared by every page and must load
# after the console rules. The eight files stay on disk and keep their own
# routes: home.html and preview.html still link them individually.
CONSOLE_CSS_SOURCES = (
    "console-base.css",
    "recents.css",
    "path-links.css",
    "composer-files.css",
    "downloads.css",
    "video-cards.css",
    "upload-cards.css",
    "image-viewer.css",
    "pane-preview.css",
    "needs-you-inbox.css",
)


def build_console_css() -> tuple[bytes, str]:
    """Concatenate the console styles once; return (bytes, 12-char sha1)."""
    parts = []
    for name in CONSOLE_CSS_SOURCES:
        text = (WEB_DIR / "assets" / name).read_bytes().decode("utf-8")
        parts.append("/* console.css: %s */\n%s" % (name, text))
    blob = "\n".join(parts).encode("utf-8")
    return blob, hashlib.sha1(blob).hexdigest()[:12]


CONSOLE_CSS_BYTES, CONSOLE_CSS_HASH = build_console_css()


class LoginRateLimiter:
    def __init__(self, attempts: int = 5, window: int = 60):
        self.attempts = attempts
        self.window = window
        self.failures = defaultdict(deque)
        self.lock = threading.Lock()

    def check(self, key: str) -> None:
        now = time.monotonic()
        with self.lock:
            queue = self.failures[key]
            while queue and queue[0] <= now - self.window:
                queue.popleft()
            if len(queue) >= self.attempts:
                raise HTTPException(status_code=429, detail="too many login attempts", headers={"Retry-After": str(self.window)})

    def fail(self, key: str) -> None:
        with self.lock:
            self.failures[key].append(time.monotonic())

    def success(self, key: str) -> None:
        with self.lock:
            self.failures.pop(key, None)


class TmuxError(RuntimeError):
    pass


class SnapshotHistory:
    def __init__(self, max_lines: int = 20_000):
        self.max_lines = max_lines
        self._lines: dict[str, list[str]] = {}
        self._screens: dict[str, list[str]] = {}

    def update(self, pane_id: str, content: str) -> str:
        screen = content.splitlines()
        previous = self._screens.get(pane_id, [])
        accumulated = self._lines.get(pane_id, [])
        if not accumulated:
            accumulated = list(screen)
        elif screen != previous:
            overlap = 0
            maximum = min(len(previous), len(screen))
            for size in range(maximum, 0, -1):
                if previous[-size:] == screen[:size]:
                    overlap = size
                    break
            if overlap:
                accumulated.extend(screen[overlap:])
            else:
                accumulated.extend(["", "──────── screen update ────────", *screen])
        if len(accumulated) > self.max_lines:
            accumulated = accumulated[-self.max_lines:]
        self._lines[pane_id] = accumulated
        self._screens[pane_id] = screen
        return "\n".join(accumulated) + ("\n" if accumulated else "")


def effective_decision_point(surface_idle, native_decision, agent_waiting) -> bool:
    """Leg 1 of the needs-input gate with the host watcher merged in.

    The agent event wins when present: a hook firing is exact, and a
    control-mode + file decision is the same signal the server reads
    from the session file, only fresher. Otherwise the server's own
    decision stands. Agent silence (no agent, old agent, failed reply)
    changes nothing — the server gate (PR #24) remains the fallback,
    and the gate's other two legs (stable screen, parsed menu) still
    have to hold before anything lights up.
    """
    if agent_waiting:
        return True
    return bool(surface_idle or native_decision)


def _agent_waiting_source(agent_entry) -> str | None:
    """The watcher source ("hook" / "control-mode") for a pane, or None."""
    if not isinstance(agent_entry, dict) or not agent_entry.get("waiting"):
        return None
    source = agent_entry.get("source")
    return source if source in ("hook", "control-mode") else None


def _pane_needs_input_descriptor(pane: dict) -> dict:
    """What the host watcher needs to judge one pane."""
    return {"pane_id": pane.get("pane_id") or pane.get("id"),
            "pane_pid": str(pane.get("pane_pid") or ""),
            "provider": pane.get("provider") or transcript_reader.provider_for_command(pane.get("command"))
                        or pane.get("command") or "",
            "cwd": pane.get("path") or "",
            "title": pane.get("title") or ""}


def pane_hook_notices(transport, descriptor, timeout):
    """Keep observer lookups on the same host as the screen and submission."""
    try:
        watcher = getattr(transport, "needs_input_many", None)
        if watcher:
            waiting = watcher([descriptor], timeout=timeout)
            entry = waiting.get(descriptor["pane_id"]) if isinstance(waiting, dict) else None
            notices = entry.get("notices") if isinstance(entry, dict) else None
        elif descriptor["provider"] == "codex" and hasattr(transport, "command_approval_notices"):
            notices = transport.command_approval_notices(descriptor, timeout)
        else:
            return []
        return notices if isinstance(notices, list) else []
    except (RuntimeError, OSError, ValueError, federation.FederationError):
        # A transport failure says nothing about whether the approval ended.
        return None


def codex_screen_notice(text, menu):
    """A terminal-only notification for a complete live Codex permission dialog."""
    rows = (text or "").rstrip().splitlines()[-48:]
    command = next((i for i in reversed(range(len(rows))) if rows[i].lstrip().startswith("$ ")), 0)
    if not any(row.strip() == "Would you like to run the following command?" for row in rows[:command]):
        return None
    return {"kind": "notice", "source": "codex_screen_notice", "read_only": True,
            "title": "Codex 等待命令审批", "hint": menu["options"][0]["description"],
            "revision": "screen-" + menu["revision"], "options": [], "selected": menu["selected"],
            "choices": [item["label"] + (" · " + item["description"] if i and item.get("description") else "")
                        for i, item in enumerate(menu["options"])]}


def codex_followup_notice(text):
    if not text or "Queued follow-up inputs" not in text:
        return None
    count = agent_prompts.codex_queued_questions(text)
    if count:
        return {"kind": "notice", "source": "codex_followup", "read_only": True, "options": [],
                "title": f"Codex 有 {count} 道待答题", "revision": f"followup:{count}",
                "hint": "展开终端作答，然后按 Shift+← 打开 Codex 选项。"}
    return None


def codex_native_notice(text):
    if not text or "esc to cancel" not in text.rstrip()[-256:].lower():
        return codex_followup_notice(text)
    choices = agent_prompts.codex_tool_menu(text)
    if choices:
        return {"kind": "notice", "source": "codex_tool_permission", "read_only": True,
                "title": "Codex 等待工具授权", "revision": "mcp:" + "|".join(choices),
                "options": [], "hint": "正在核对当前工具请求"}
    return codex_followup_notice(text)


def native_interaction(pane: dict, text: str, notices: list, *, inspect_screen: bool = False) -> dict | None:
    """Require a native request for actions. A full Codex dialog can raise a read-only notice."""
    valid = [n for n in notices if isinstance(n, dict) and isinstance(n.get("title"), str)
             and n["title"] and isinstance(n.get("id"), list) and len(n["id"]) == 2
             and all(isinstance(part, str) for part in n["id"]) and n["id"][1]]
    if pane.get("provider") == "codex" and "esc to cancel" in (text or "")[-160:].lower():
        tool_notice = codex_native_notice(text)
        if tool_notice:
            return tool_notice
    permission = len(valid) == 1 and valid[0]["title"] == "等待工具审批"
    if pane.get("provider") == "codex" and (permission or inspect_screen or
            (text or "").rstrip().lower().endswith("press enter to confirm or esc to cancel")):
        prompt = agent_prompts.codex_command_approval(text)
        if prompt:
            if not permission and not inspect_screen:
                notice = codex_screen_notice(text, prompt)
                if notice or not valid:
                    return notice
            prompt["screen_revision"] = prompt["revision"]
            if permission and len(notices) == 1 and pane.get("pane_pid"):
                session, request = valid[0]["id"]
                command = prompt["options"][0]["description"][2:]
                fingerprint = "command-sha256:" + hashlib.sha256(command.encode()).hexdigest()
                if session and request != "permission" and valid[0].get("detail") == fingerprint:
                    prompt.update(verified=True, read_only=False, hint="选好后点「确认选择」批准一次或拒绝。记住前缀需在 Codex 中确认。")
                    if len(prompt["options"]) == 3:
                        prompt["options"][1]["native_only"] = True
            if not inspect_screen and not prompt.get("verified"):
                # Old or unrelated callbacks do not turn a terminal preview into a Chat form.
                notice = codex_screen_notice(text, prompt)
                if notice:
                    return notice
            identity = [pane.get("id"), pane.get("pane_pid"), valid, prompt["revision"]]
            prompt["revision"] = hashlib.sha256(json.dumps(identity).encode()).hexdigest()[:32]
            return prompt
        if permission and str(valid[0].get("detail", "")).startswith("command-sha256:"):
            # A completed command can leave the native notice behind until its close hook runs.
            return None
    if not valid:
        return codex_native_notice(text) if pane.get("provider") == "codex" else None
    if len(notices) == 1 and pane.get("provider") == "hermes" and pane.get("pane_pid"):
        notice = valid[0]
        # The installed observer uses this fixed title only for kind=clarify.
        if (notice["title"] == "需要回答问题" and isinstance(notice.get("detail"), str)
                and 0 < len(notice["detail"]) < 1200):
            prompt = agent_prompts.hermes_question(text, pane, expected_questions=notice["detail"])
            if prompt:
                identity = [pane.get("id"), notice["id"], prompt["revision"]]
                prompt.update(read_only=False, verified=True,
                              revision=hashlib.sha256(json.dumps(identity).encode()).hexdigest()[:32])
                return prompt
    return {"kind": "notice", "title": "交互通知", "read_only": True,
            "options": [{"label": n["title"], "description": "命令执行" if str(n.get("detail", "")).startswith("command-sha256:") else n.get("detail", "")} for n in valid],
            "revision": hashlib.sha256(json.dumps(valid, sort_keys=True).encode()).hexdigest(),
            "hint": "来自 harness 事件，可展开实时作答。"}


def _merge_agent_waiting(agent_waiting: dict, host_id: str, pane_id: str):
    """One pane's watcher entry out of a host-scoped waiting map."""
    if not isinstance(agent_waiting, dict):
        return None
    # Host-scoped only: "%0" exists on every host and means a different
    # pane, so an unscoped fallback would cross hosts.
    return agent_waiting.get(f"{host_id}~{pane_id}")


class TmuxBackend:
    @staticmethod
    def sleep_supervisor(command):
        if (command and command[:2] == [sys.executable, str(Path(kimi_acp.__file__).resolve())]
                and hibernation.supports_launch(command[2:], ("kimi",)) and sys.platform.startswith("linux")):
            return [sys.executable, "-I", str(Path(sleep_owner.__file__).resolve()), "kimi",
                    json.dumps(providers.get("kimi").resume_template)]
        if (command and command[:2] == [sys.executable, str(Path(claude_chat.__file__).resolve())]
                and hibernation.enabled() and sys.platform.startswith("linux")):
            return [sys.executable, "-I", str(Path(sleep_owner.__file__).resolve()), "claude",
                    json.dumps(providers.get("claude").resume_template)]
        if hibernation.supports_launch(command):
            harness = Path(command[0]).name
            return [sys.executable, "-I", str(Path(sleep_owner.__file__).resolve()), harness,
                    json.dumps(providers.get(harness).resume_template)]
        return []

    def needs_input_many(self, panes, timeout=10):
        from plugins.agent.agent import native_waits
        return {pid: {"notices": notices} for pid, notices in native_waits(panes).items()}

    @staticmethod
    def _reverse_lines(path: Path, chunk_size: int = 64 * 1024, max_line: int = 8 * 1024 * 1024):
        return transcript_reader.reverse_lines(path, chunk_size, max_line)

    @staticmethod
    def _run(*args: str, input_bytes: bytes | None = None, timeout: float | None = None) -> str:
        completed = subprocess.run(
            ["tmux", *args], input=input_bytes, capture_output=True, check=False, timeout=timeout
        )
        if completed.returncode != 0:
            detail = completed.stderr.decode(errors="replace").strip()
            raise TmuxError(detail or "tmux command failed")
        return completed.stdout.decode(errors="replace")

    def create_session(self, name: str, path: str = "", command: list[str] | None = None,
                       create_dir: bool = True, keep_open: bool = True, *, in_session: str = "", bot: dict | None = None,
                       chat_title: str = "", trust_agent: str = "") -> dict:
        try:
            name = normalize_session_name(name)
        except ValueError as exc:
            raise TmuxError(str(exc)) from exc
        directory = str(path or "").strip()
        made_directory = False
        if directory:
            # Clients prefill "$HOME/workspace" for a host-row new
            # session; expand $HOME here (expanduser only knows ~)
            # so it means this host's home, never a literal $HOME
            # directory under the server's cwd.
            for prefix in ("$HOME", "${HOME}"):
                if directory == prefix or directory.startswith(prefix + "/"):
                    directory = str(Path.home()) + directory[len(prefix):]
                    break
            resolved = Path(directory).expanduser()
            if not resolved.is_dir():
                if not create_dir:
                    raise TmuxError("no such directory: %s" % directory)
                if resolved.exists():
                    raise TmuxError("not a directory: %s" % directory)
                # A fresh session usually means a fresh project directory; make
                # it instead of making the user go and do it by hand.
                try:
                    resolved.mkdir(parents=True, exist_ok=True)
                except OSError as exc:
                    raise TmuxError("cannot create directory %s: %s" % (directory, exc)) from exc
                made_directory = True
            directory = str(resolved.resolve() if trust_agent or bot else resolved)
        args = (["new-window", "-d", "-P", "-F", "#{pane_id}", "-t", f"={in_session}:", "-n", name]
                if in_session else ["new-session", "-d", "-s", name])
        if bot:
            if not in_session:
                args += ["-P", "-F", "#{pane_id}", "-n", chat_title or name]
            for key, value in bot_home.environment(bot).items():
                args += ["-e", f"{key}={value}"]
        if directory:
            args += ["-c", directory]
        if command:
            supervisor = self.sleep_supervisor(command)
            args += [agent_catalog.session_shell(command, keep_open, bot["agent"] if bot else trust_agent, directory,
                                                 supervisor=supervisor)]
        try:
            output = self._run(*args)
            if bot:
                pid = output.strip()
                if not PANE_RE.fullmatch(pid):
                    raise TmuxError("tmux 未返回 Bot 窗格编号")
                self._run("set-option", "-p", "-t", pid, "@tmuxweb_bot_chat",
                          bot["id"] + "/" + Path(directory).name)
        except TmuxError as exc:
            if "duplicate session" in str(exc):
                raise TmuxError("session already exists: %s" % name) from exc
            raise
        return {"session": in_session or name, **({"pane_id": output.strip()} if in_session or bot else {}),
                "path": directory, "created_dir": made_directory,
                "command": agent_catalog.render(command) if command else ""}

    def rename_session(self, session: str, name: str) -> dict:
        """给会话改名。``session`` 也可以是该会话里的任一 pane id。"""
        new_name = normalize_session_name(name)
        current = session
        if str(session).startswith("%"):
            current = self.validate_pane(session).get("session") or ""
        if not current:
            raise TmuxError("unknown session")
        try:
            self._run("rename-session", "-t", current, new_name)
        except TmuxError as exc:
            detail = str(exc)
            if "duplicate session" in detail:
                raise TmuxError("session already exists: %s" % new_name) from exc
            if "can't find session" in detail or "no such session" in detail:
                raise TmuxError("no such session: %s" % current) from exc
            raise
        return {"session": new_name, "old": current}

    def rename_window(self, pane_id: str, name: str) -> dict:
        """给窗口改名。窗口没有独立 id 可寻址，用它的任一 pane 定位。"""
        pane = self.validate_pane(pane_id)
        try:
            clean = normalize_window_name(name)
        except ValueError as exc:
            raise TmuxError(str(exc)) from exc
        try:
            self._run("rename-window", "-t", pane_id, clean)
        except TmuxError as exc:
            if "no such" in str(exc) or "can't find" in str(exc):
                raise TmuxError("no such pane: %s" % pane_id) from exc
            raise
        return {"pane": pane_id, "window": clean, "session": pane.get("session") or ""}

    def set_pane_name(self, pane_id: str, name: str) -> dict:
        """给这段对话起个名字，存在 tmux 的 pane option ``@tmuxweb_name`` 里。

        pane_title 由里面的程序不停改写（bash 会填主机名、agent 会填任务摘要），
        窗口名又和侧栏共用，所以"这段对话叫什么"单独存一份；空名字即恢复默认。
        """
        pane = self.validate_pane(pane_id)
        clean = (name or "").strip()
        if len(clean) > MAX_PANE_NAME:
            raise TmuxError(f"名字太长（最多 {MAX_PANE_NAME} 字）")
        self._run(*pane_name_args(pane_id, clean))
        return {"pane": pane_id, "name": clean, **({"bot_chat": pane["bot_chat"]} if pane.get("bot_chat") else {})}

    def kill_pane(self, pane_id: str) -> dict:
        """Close one pane; the session survives if it has other panes."""
        pane = self.validate_pane(pane_id)
        session = pane.get("session") or ""
        try:
            self._run("kill-pane", "-t", pane_id)
        except TmuxError as exc:
            if "no such pane" in str(exc) or "can't find pane" in str(exc):
                raise TmuxError("no such pane: %s" % pane_id) from exc
            raise
        alive = True
        if session:
            try:
                self._run("has-session", "-t", session)
            except TmuxError:
                alive = False
        return {"pane": pane_id, "session": session, "session_alive": alive}

    def kill_session(self, name: str) -> dict:
        """Close a session (and every window/pane in it)."""
        try:
            name = normalize_session_name(name)
        except ValueError as exc:
            raise TmuxError(str(exc)) from exc
        try:
            self._run("kill-session", "-t", name)
        except TmuxError as exc:
            detail = str(exc)
            if "can't find session" in detail or "no such session" in detail:
                raise TmuxError("no such session: %s" % name) from exc
            raise
        return {"session": name, "killed": True}

    @staticmethod
    def _pane_format() -> str:
        return FIELD_SEPARATOR.join([
            "#{pane_id}", "#{session_name}:#{window_index}.#{pane_index}",
            "#{session_name}", "#{window_index}", "#{window_name}", "#{pane_index}",
            "#{pane_current_command}", HARNESS_TITLE_FORMAT, "#{pane_current_path}",
            "#{pane_active}", "#{pane_width}", "#{pane_height}", "#{window_activity}",
            "#{pane_pid}", "#{@tmuxweb_status}", "#{@tmuxweb_name}", "#{@tmuxweb_bot_chat}", "#{@tmuxweb_sleep}",
            "#{@tmuxweb_hermes_gateway}",
        ])

    @staticmethod
    def _parse_pane_line(line: str) -> dict | None:
        fields = line.split(FIELD_SEPARATOR)
        if len(fields) not in (12, 13, 14, 15, 16, 17, 18, 19):
            return None
        pane_id, target, session, window, window_name, index, command, title, path, active, width, height = fields[:12]
        activity = fields[12] if len(fields) > 12 else ""
        pane_pid = fields[13] if len(fields) > 13 else ""
        pane = {
            "id": pane_id,
            "host_id": "localhost",
            "target": target,
            "session": session,
            "window": window,
            "window_name": window_name,
            "index": index,
            "command": command,
            "title": title,
            "path": path,
            "active": active == "1",
            "activity": int(activity) if str(activity).isdigit() else 0,
            "width": int(width),
            "height": int(height),
        }
        if len(fields) >= 15 and script_report(fields[14], pane_pid):
            pane["script_signal"] = fields[14]
        if len(fields) >= 17 and fields[16]:
            pane["bot_chat"] = fields[16]
        if len(fields) >= 16 and fields[15].strip():
            # 用户给这段对话起的名字：pane_title 会被程序不停覆盖，窗口名和
            # 侧栏共用，所以单独放一个 pane option
            pane["custom_name"] = fields[15].strip()
        if len(fields) == 19 and fields[18]:
            pane["hermes_gateway"] = fields[18]
        if len(fields) >= 18:
            owner, sep, sid = fields[17].partition("/")
            if sep and owner in providers.names() and (not sid or sleep_owner.SESSION.fullmatch(sid)):
                pane["sleep_owner"] = owner
                if sid:
                    pane["sleep_session"] = sid
        if pane_pid:
            # lets transcript() skip its own display-message lookup;
            # older output without the field keeps the old dict shape
            pane["pane_pid"] = pane_pid
        return pane

    @staticmethod
    def _with_provider(pane: dict, table_cache: dict) -> dict:
        """Resolve one pane's provider, fetching the process table lazily.

        ``table_cache`` is shared across a listing so ``ps`` (and its dict
        copy) is paid at most once, and only when some pane's foreground
        command does not already name its agent. The verdict is identical
        to the old eager path: agy IPC first, then the sleep owner, then
        command/tree detection.
        """
        if chat_ipc.available(pane.get("pane_pid"), "agy"):
            pane["provider"] = "agy"
        elif pane.get("sleep_owner"):
            pane["provider"] = pane["sleep_owner"]
        elif provider := transcript_reader.provider_for_command(pane.get("command")):
            pane["provider"] = provider
        else:
            if "table" not in table_cache:
                table_cache["table"] = local_process_table()
            pane["provider"] = transcript_reader.provider_for_pane(pane, table_cache["table"])
        return pane

    def list_panes(self) -> list[dict]:
        raw = self._run("list-panes", "-a", "-F", self._pane_format())
        panes = [pane for line in raw.splitlines()
                 if (pane := self._parse_pane_line(line)) is not None]
        table_cache: dict = {}
        for pane in panes:
            self._with_provider(pane, table_cache)
        return panes

    def chat_pane(self, pane_id: str) -> dict:
        """One live pane via display-message, the local twin of the remote
        SSHRunner.chat_pane: the transcript poll validates a single pane
        generation (id + pane_pid + provider/custom_name) without listing
        every pane and resolving every provider on each unchanged poll."""
        if not PANE_RE.fullmatch(pane_id):
            raise TmuxError("invalid pane id")
        raw = self._run("display-message", "-p", "-t", pane_id, self._pane_format())
        lines = raw.splitlines()
        pane = self._parse_pane_line(lines[0]) if len(lines) == 1 else None
        if pane is None or pane["id"] != pane_id:
            raise TmuxError("pane not found")
        return self._with_provider(pane, {})

    def validate_pane(self, pane_id: str) -> dict:
        if not PANE_RE.fullmatch(pane_id):
            raise TmuxError("invalid pane id")
        for pane in self.list_panes():
            if pane["id"] == pane_id:
                return pane
        raise TmuxError("pane not found")

    def capture_many(self, pane_ids, history: int = 40, panes: dict | None = None) -> dict:
        """Local captures are a few ms each; this keeps the sweep's interface uniform.

        ``panes`` maps pane ids to dicts the caller already listed (the sweep's
        own listing): a listed pane skips its own validation, a missing entry
        falls back to it, and no mapping keeps the old behaviour entirely.
        """
        result = {}
        for pane_id in pane_ids:
            try:
                result[pane_id] = self.capture(pane_id, history, pane=(panes or {}).get(pane_id))
            except (RuntimeError, OSError, ValueError, TmuxError):
                continue
        return result

    def capture(self, pane_id: str, history: int = 500, pane: dict | None = None,
                visible_only: bool = False) -> str:
        # routes that already validated (pane_or_404) pass the pane through so
        # one request pays for one list, not two; direct callers validate here
        if pane is None:
            self.validate_pane(pane_id)
        history = max(20, min(history, 5000))
        if visible_only:
            # 只抓可见屏：等待输入的菜单一定在屏幕上，历史里的旧帧只会误导解析
            content = self._run("capture-pane", "-p", "-J", "-t", pane_id)
        else:
            content = self._run("capture-pane", "-p", "-J", "-t", pane_id, "-S", f"-{history}")
        return ANSI_RE.sub("", content)

    def capture_ansi(self, pane_id: str, history: int = 500, pane: dict | None = None,
                     visible_only: bool = False) -> str:
        if pane is None:
            self.validate_pane(pane_id)
        history = max(20, min(history, 5000))
        extra = () if visible_only else ("-S", f"-{history}")
        return self._run("capture-pane", "-p", "-J", "-e", "-t", pane_id, *extra)

    def cursor_frame(self, pane_id: str) -> str:
        return self._run(*cursor_frame_args(pane_id, foreground=True), timeout=2)

    def position_key(self, menu, key):
        return not self._run(*terminal_selection.guarded_key_args(menu, key), timeout=2).strip()

    def pane_pid(self, pane_id: str) -> str:
        return self._run("display-message", "-p", "-t", pane_id, "#{pane_pid}").strip()

    def restart_info(self, pane_id: str, pane: dict | None = None) -> dict:
        """The live agent argv + session hint for a pane, from /proc."""
        if pane is None:
            pane = self.validate_pane(pane_id)
        # never trust the pane dict's pid here: after a respawn it is stale,
        # and verification would conclude the process was never replaced
        pid = self.pane_pid(pane_id)
        provider = pane.get("provider") or transcript_reader.provider_for_command(pane.get("command"))
        if pid and provider == "hermes":
            bound = bot_home.binding(pane)
            native = (hermes_forms.restart_info(pid, Path.home(), profile_home=bot_home.directory(bound[0]["id"]))
                      if bound else hermes_forms.restart_info(pid, Path.home()))
            if native:
                return native
        argv: list[str] = []
        hint = ""
        if pid:
            if Path("/proc/self/cmdline").exists():
                found = transcript_reader.agent_argv(pid)
            else:
                found = transcript_reader.agent_argv_from_table(pid, local_process_table(ttl=0))
            if found:
                provider, argv = found
            hint = transcript_reader.explicit_resume_id(provider, argv)
        return {"provider": provider or "", "session_id": hint,
                "argv": argv, "pane_pid": pid}

    def restart_resume(self, pane_id, argv, pane=None, term_wait=None):
        bound = bot_home.binding(pane)
        if bound and argv[0] != bound[0]["agent"]:
            raise pane_restart.RestartResumeError("当前 harness 与 Bot 不匹配")
        options = {"environment": bot_home.environment(bound[0]), "cwd": str(bound[1])} if bound else {}
        command = pane_restart.guarded_respawn(pane_id, pane["pane_pid"], argv, agent_catalog.probe_local(),
                                               supervisor=self.sleep_supervisor(argv), **options)
        if self._run(*command).strip():
            raise pane_restart.RestartResumeError("窗格进程已变化，请刷新")
        invalidate_process_table()

    def transcript(self, pane_id: str, limit: int = 200, refresh: bool = False, pane: dict | None = None) -> dict:
        # `refresh` exists so the API can pass it for every transport: remote hosts cache
        # the pulled bytes, the local read is always fresh, so it is accepted and ignored.
        # Discovery and parsing live in transcript_reader so the exact same code
        # produces transcripts here and on SSH remote hosts.
        if pane is None:
            pane = self.validate_pane(pane_id)
        bound = bot_home.binding(pane)
        home = bot_home.directory(bound[0]["id"]) if bound else Path.home()
        cwd = str(bound[1]) if bound else pane.get("path", "")
        if pane.get("sleep_session"):
            sid = pane["sleep_session"]
            try:
                data = transcript_reader.read_transcript(pane["sleep_owner"], cwd, "", limit, home=home, hint=sid)
            except transcript_reader.TranscriptError as exc:
                raise TmuxError(str(exc)) from exc
            if data.get("session_id") != sid:
                raise TmuxError("找不到休眠前的原会话记录")
            return dict(data, pane=pane_id, hibernated=True)
        if pane.get("provider") == "agy" or chat_ipc.available(pane.get("pane_pid"), "agy"):
            data = agy_acp.transcript(pane["pane_pid"], pane_id, limit)
            if data.get("provider") != "agy" or not data.get("session_id"):
                raise TmuxError("Antigravity ACP 尚未连接，请检查终端登录状态")
            return dict(data, pane=pane_id)
        if shared_codex(pane):
            info = chat_ipc.query(pane["pane_pid"], pane_id, {"binding": True}, "codex")
            sid = info.get("session", "")
            if not re.fullmatch(r"[0-9a-f-]{36}", sid):
                raise TmuxError("Codex 尚未绑定唯一对话，请检查终端")
            page = {"messages": [], "has_more": False}
            if info.get("path"):
                path = Path(info["path"]).resolve()
                if not path.is_relative_to((home/".codex/sessions").resolve()) or not path.name.endswith("-"+sid+".jsonl"):
                    raise TmuxError("Codex 会话路径已变化")
                if path.is_file():
                    page = transcript_reader._codex_page(path, sid, limit)
                    page["path"] = str(path)
            return dict(page, provider="codex", pane=pane_id, session_id=sid,
                        waiting=bool(info.get("busy")), shared_codex=True)
        managed_claude = chat_ipc.available(pane.get("pane_pid"), "claude")
        if managed_claude:
            binding = chat_ipc.query(pane.get("pane_pid"), pane_id, {"binding": True}, provider="claude")
            session = binding.get("session", "")
            if not re.fullmatch(r"[0-9a-f-]{36}", session):
                raise TmuxError("Claude Code 会话正在连接")
            matches = list((home/".claude/projects").glob("*/" + session + ".jsonl"))
            if len(matches) != 1:
                return {"provider": "claude", "session_id": session, "messages": [], "pane": pane_id, "has_more": False}
            path = matches[0]
            data = transcript_reader.parse_claude(transcript_reader.reverse_lines(path), limit, session, path.stat().st_mtime)
            return dict(data, pane=pane_id, path=str(path))
        managed_kimi = kimi_acp.available(pane.get("pane_pid"))
        provider = "kimi" if managed_kimi else pane.get("provider") or transcript_reader.provider_for_command(pane.get("command"))
        if provider is None:
            raise TmuxError("structured transcript is not supported for this pane")
        # A resumed CLI session tells us exactly which transcript to read; the
        # local/web gateway does not, so the reader falls back to cwd probing.
        # The pid rides along with the listing now, so a validated pane skips
        # the extra display-message call; direct callers still pay for it.
        # A failing pid lookup must not kill the transcript: without it we just
        # lose the --resume hint and fall back to cwd probing.
        pid = pane.get("pane_pid") or ""
        if not pid:
            try:
                pid = self.pane_pid(pane_id)
            except (TmuxError, RuntimeError, OSError, ValueError):
                pid = ""
        hermes_binding = hermes_forms.terminal_session(pid, Path.home(), include_children=True,
            **({"profile_home":home} if bound else {})) if pid and provider == "hermes" else None
        if managed_kimi:
            binding = kimi_acp.query(pid,pane_id,{"binding":True})
            hint = binding.get("session")
            if not hint:
                raise TmuxError("Kimi ACP 会话正在连接")
        elif provider == "kimi":
            try:
                registration = kimi_presence.locate(home, cwd, pid)
            except kimi_presence.NotReady as exc:
                raise TmuxError("this session has no messages yet") from exc
            except (OSError, ValueError, subprocess.SubprocessError) as exc:
                raise TmuxError("Kimi 会话登记无法核对，请稍后重试") from exc
            hint = registration[0] if registration else None
        elif provider == "codex" and pid:
            hint = transcript_reader.codex_live_thread(home, pid)
            if hint is None:
                hint = transcript_reader.resume_session_hint(pid)
        elif hermes_binding:
            hint = hermes_binding[0]
        else:
            hint = transcript_reader.resume_session_hint(pid) if pid and provider != "kimi" else None
            if pid and provider == "claude":
                # Claude Code records which conversation each running process has open. Unlike the
                # start arguments it names a session begun without "--resume" and follows "/clear".
                live = hibernation.claude_registry(home, hibernation.agent_process(pid, "claude", local_process_table()))
                if live:
                    hint = live["session"]
        try:
            data = transcript_reader.read_transcript(
                provider, cwd, "" if bound else pane.get("title", ""), limit,
                home=home, hint=hint, screen=lambda: self.capture(pane_id, 80, pane=pane),
                **({"kimi_home":binding["home"]} if managed_kimi else {}),
                **({"history_id":pane["_history_id"]} if provider == "hermes" and pane.get("_history_id") else {}),
            )
        except transcript_reader.TranscriptError as exc:
            raise TmuxError(str(exc)) from exc
        if hermes_binding and data.get("session_id") != hint:
            raise TmuxError("此 Hermes 窗格的会话记录尚不可读")
        if provider == "kimi" and not managed_kimi and registration:
            if data.get("session_id") != hint or not registration[1].is_file():
                raise TmuxError("Kimi 会话已切换")
        data["pane"] = pane_id
        return data

    def capture_screen(self, pane_id, history, *, visible_only=False):
        return unpack_screen(self._run(*screen_args(pane_id, history, visible_only)))

    def answer_shell(self, pane_id, observed, answer, pane):
        self.guard_sleep_input(pane)
        raw = self._run(*screen_args(pane_id, 20, True), timeout=3)
        args = shell_prompt.answer_args(pane_id, raw, ANSI_RE, observed, answer)
        return bool(args) and not self._run(*args, timeout=3).strip()

    def snapshot_ansi(self, pane_id, history=5000, known_digest=None, pane=None):
        if pane is None:
            self.validate_pane(pane_id)
        content, cursor = self.capture_screen(pane_id, history)
        digest = hashlib.sha1(content.encode() + repr(cursor).encode()).hexdigest()
        return digest, None if digest == known_digest else content, cursor

    def list_files(self, directory: str, show_hidden: bool = False, limit: int = 2000) -> dict:
        try:
            return file_browser.list_directory(directory, show_hidden=show_hidden, limit=limit)
        except (file_browser.FileBrowserError, OSError, ValueError) as exc:
            raise TmuxError(str(exc)) from exc

    def find_suffix(self, base: str, relative: str, max_depth: int = 4, limit: int = 5) -> list[str]:
        """在 base 下面找以 relative 结尾的路径（agent 常报相对某个子目录的路径）。

        agent 说 ``reports/sample/note.md``，真实位置可能是 ``<cwd>/runs/001/reports/sample/note.md``。
        按层走，跳过 .git/node_modules 这类目录，最多 max_depth 层、limit 个结果。
        """
        import os as _os

        relative = (relative or "").strip().lstrip("/")
        if not relative or relative.startswith(".."):
            return []
        root = _os.path.abspath(_os.path.expanduser(base or "."))
        if not _os.path.isdir(root):
            return []
        skip = {".git", "node_modules", ".venv", "venv", "__pycache__", "dist", "build",
                ".mypy_cache", ".pytest_cache", "target", ".tox"}
        matches: list[str] = []
        visited = 0
        for current, dirs, _files in _os.walk(root):
            depth = 0 if current == root else _os.path.relpath(current, root).count(_os.sep) + 1
            if depth >= max_depth:
                dirs[:] = []
            dirs[:] = sorted(d for d in dirs if d not in skip)
            visited += 1
            if visited > 4000:
                break
            candidate = _os.path.join(current, relative)
            if _os.path.exists(candidate):
                matches.append(candidate)
                if len(matches) >= limit:
                    break
        return matches

    def download_file(self, path: str, max_bytes: int) -> bytes:
        resolved = file_browser.resolve_path(path)
        if not resolved.is_file():
            raise TmuxError("not a file: %s" % resolved)
        if resolved.stat().st_size > max_bytes:
            raise TmuxError("file is larger than the download limit")
        with resolved.open("rb") as handle:
            return handle.read(max_bytes + 1)

    def file_size(self, path: str) -> int | None:
        """Size of a local file, or None when it is missing/unreadable."""
        try:
            resolved = file_browser.resolve_path(path)
        except (OSError, ValueError):
            return None
        if not resolved.is_file():
            return None
        return resolved.stat().st_size

    def stream_file(self, path: str, max_bytes: int, chunk: int = 65536,
                    idle_timeout: float | None = None):
        """Yield a local file in chunks instead of buffering the whole thing.

        The remote runner already streams (``c680fdd``); the local one still
        read the full file, so a 500MB download over a slow Cloudflare link
        held the whole file in the single worker's memory for minutes and
        could not start sending until the last byte was read.
        """
        resolved = file_browser.resolve_path(path)
        if not resolved.is_file():
            raise TmuxError("not a file: %s" % resolved)
        if resolved.stat().st_size > max_bytes:
            raise TmuxError("file is larger than the download limit")
        # idle_timeout 只对远端有意义（等 ssh 管道），本地读盘不会卡住；
        # 参数存在是为了让调用方对两种 transport 用同一个签名。
        with resolved.open("rb") as handle:
            while True:
                data = handle.read(chunk)
                if not data:
                    break
                yield data

    def zip_files(self, paths: list[str], base: str, max_bytes: int, max_files: int) -> bytes:
        try:
            return file_browser.zip_paths(paths, base, max_bytes=max_bytes, max_files=max_files)
        except (file_browser.FileBrowserError, OSError, ValueError) as exc:
            raise TmuxError(str(exc)) from exc

    def upload_chunk(self, part: str, data: bytes, offset: int) -> int:
        """Append one chunk to a ``.part`` file; returns the size afterwards."""
        resolved = file_browser.resolve_path(part)
        resolved.parent.mkdir(parents=True, exist_ok=True)
        if offset:
            size = resolved.stat().st_size if resolved.exists() else 0
            if size != offset:
                raise UploadOffsetMismatch(size)     # 和远端一样：对不上就报当前位置
            with resolved.open("ab") as handle:
                handle.write(data)
        else:
            resolved.parent.mkdir(parents=True, exist_ok=True)
            with resolved.open("wb") as handle:
                handle.write(data)
        return resolved.stat().st_size

    def finish_upload(self, part: str, path: str) -> None:
        resolved_part = file_browser.resolve_path(part)
        resolved = file_browser.resolve_path(path)
        resolved.parent.mkdir(parents=True, exist_ok=True)
        os.replace(resolved_part, resolved)

    def upload_file(self, path: str, data: bytes) -> None:
        resolved = file_browser.resolve_path(path)
        resolved.parent.mkdir(parents=True, exist_ok=True)
        # Write beside the target and rename, so a dropped file never truncates
        # an existing one until the bytes are complete.
        temporary = resolved.with_name(f".{resolved.name}.upload-{secrets.token_hex(4)}")
        try:
            with temporary.open("wb") as handle:
                handle.write(data)
            os.replace(temporary, resolved)
        finally:
            if temporary.exists():
                temporary.unlink()

    def delete_file(self, path: str) -> None:
        resolved = file_browser.resolve_path(path)
        if resolved.is_file() or resolved.is_symlink():
            resolved.unlink()

    def rename_path(self, path: str, new_name: str) -> str:
        try:
            return file_browser.rename_path(path, new_name)
        except (file_browser.FileBrowserError, OSError, ValueError) as exc:
            raise TmuxError(str(exc)) from exc

    def delete_path(self, path: str, recursive: bool = False) -> str:
        try:
            return file_browser.remove_path(path, recursive)
        except (file_browser.FileBrowserError, OSError, ValueError) as exc:
            raise TmuxError(str(exc)) from exc

    def guard_sleep_input(self, pane):
        if not pane.get("sleep_owner"):
            return
        try:
            reply = sleep_owner.exchange(pane, "input")
        except (OSError, ValueError) as exc:
            raise TmuxError("无法核对会话状态，请刷新后重试") from exc
        if reply.get("phase") != "awake":
            sid = reply.get("session")
            if sid and sleep_owner.SESSION.fullmatch(sid):
                self.wake_sleeping(dict(pane, sleep_session=sid))
            raise TmuxError("正在恢复原会话，请稍后重试发送")

    def wake_sleeping(self, pane):
        if pane.get("sleep_session"):
            try:
                reply = sleep_owner.exchange(pane, "wake", session=pane["sleep_session"])
            except (ValueError, OSError) as exc:
                raise TmuxError("原会话暂时无法唤醒") from exc
            if reply.get("session") != pane["sleep_session"]:
                raise TmuxError("休眠会话身份已变化")
            if reply.get("phase") == "restoring":
                provider, sid = pane["sleep_owner"], pane["sleep_session"]
                if provider == "hermes":
                    if hermes_sleep.verified_ready(pane, reply, lambda *args: self._run(*args, timeout=3), sid):
                        return sleep_owner.exchange(pane,"ready",session=sid,child=reply["child"])
                    return reply
                if provider == "kimi" and reply.get("kimi_mode") == "structured":
                    if kimi_interface_ready(pane, reply, self):
                        return sleep_owner.exchange(pane,"ready",session=sid,child=reply["child"])
                    return reply
                if provider == "claude" and reply.get("claude_mode"):
                    if claude_interface_ready(pane, reply, self):
                        return sleep_owner.exchange(pane, "ready", session=sid, child=reply["child"])
                    return reply
                info = self.restart_info(pane["id"], pane=pane)
                if provider == "kimi":
                    screen = self._run("capture-pane", "-pJ", "-t", pane["id"], timeout=3)
                    live, _ = pane_restart.kimi_welcome(screen, pane.get("path"), allow_short_path=True)
                    try:
                        profile = bot_home.sleep_profile(pane, "kimi")
                        if pane.get("bot_chat") and (not reply.get("profile_id")
                                or reply["profile_id"] != sleep_owner.profile_identity(profile)):
                            return reply
                        registration = kimi_presence.locate(profile.parent, pane.get("path"), reply["child"])
                        if registration:
                            live = registration[0]
                    except (ValueError, OSError, subprocess.SubprocessError):
                        return reply
                else:
                    live = info.get("session_id")
                draft = hibernation.visible_draft(provider, screen) if provider == "kimi" else False
                composer = draft is False
                if provider == "kimi" and registration and draft is None:
                    live_pane = self.validate_pane(pane["id"])
                    composer = (str(live_pane.get("pane_pid")) == str(pane["pane_pid"])
                                and hibernation.kimi_startup_cache(
                                    live_pane, reply, registration, lambda: self.cursor_frame(pane["id"])))
                if provider in ("claude", "codex"):
                    # A start-up prompt (an update offer, a trust question) takes keys before
                    # the conversation does. Input is released once the empty composer shows.
                    composer = hibernation.visible_draft(
                        provider, self._run("capture-pane", "-pJ", "-t", pane["id"], timeout=3),
                        self._run("capture-pane", "-pJ", "-e", "-t", pane["id"], timeout=3)) is False
                if (live == sid and composer and info.get("provider") == provider and info.get("argv")
                        and str(info.get("pane_pid")) == str(pane["pane_pid"])):
                    # Use the live discovery path too, independently of the saved ID.
                    current = dict(pane)
                    # Kimi's native welcome has just independently confirmed the UUID.
                    # Its normal title/cwd fallback could find a more recent sibling.
                    if provider != "kimi":
                        current.pop("sleep_session")
                    try:
                        if self.transcript(pane["id"], 1, pane=current).get("session_id") == sid:
                            reply = sleep_owner.exchange(pane, "ready", session=sid, child=reply["child"])
                    except (OSError, ValueError, TmuxError):
                        pass
            return reply
        return False

    def send_key(self, pane_id: str, key: str, pane: dict | None = None) -> None:
        if pane is None:
            pane = self.validate_pane(pane_id)
        self.guard_sleep_input(pane)
        self._run("send-keys", "-t", pane_id, key)

    def send_keys(self, pane_id: str, keys: list[str], pane: dict | None = None) -> None:
        """一次把一串键发进去（菜单导航要走好几步，逐条发会慢得离谱）。"""
        if pane is None:
            pane = self.validate_pane(pane_id)
        self.guard_sleep_input(pane)
        if not keys:
            return
        self._run("send-keys", "-t", pane_id, *keys)

    def screen(self, pane_id: str, lines: int = 12) -> str:
        """Plain text of the pane's last lines (cheap, no history)."""
        try:
            return self._run("capture-pane", "-p", "-t", pane_id, "-S", f"-{max(1, lines)}")
        except TmuxError:
            return ""

    @staticmethod
    def submit_fingerprint(text: str) -> str:
        """The bit of text we look for in the input box after pressing Enter."""
        joined = " ".join((text or "").split())
        return joined[-40:] if joined else ""

    _prompt_region_lines = staticmethod(prompt_region_lines)

    @staticmethod
    def _fingerprint_matches(fingerprint: str, region: str) -> bool:
        """Match ignoring all whitespace: the screen wraps our text, so a line
        break can land mid-word and the joined region gains a space the text
        never had.  Comparing with whitespace stripped makes the wrap invisible.
        """
        needle = "".join(fingerprint.split())
        if not needle:
            return False
        return needle in "".join(region.split())

    def _screen_bottom(self, pane_id: str, lines: int = 3) -> str:
        """The prompt box area of the screen, whitespace-normalised for matching."""
        screen = self._run("capture-pane", "-p", "-t", pane_id) if hasattr(self, "_run") else ""
        return " ".join(" ".join(self._prompt_region_lines(screen, lines)).split())

    def still_in_prompt(self, pane_id: str, text: str, lines: int = 3) -> bool:
        """Is the text we just typed still sitting in the prompt box?

        Comparing whole screens is unreliable (TUIs repaint constantly, so "the
        screen changed" does not mean "it was submitted"); looking for our own
        text in the prompt box is the direct question.

        The prompt box starts at the ❯ marker and can span many lines for a
        long message, so the check takes everything from the last ❯ line to
        the bottom of the screen, plus the bottom lines as a fallback for
        prompts that do not use ❯.  A fixed 3-line window missed a fingerprint
        straddling the last two input lines (the divider and status line sit
        below them) and called a stuck multi-line paste submitted.  The
        transcript lives above the ❯ line, so anchoring there keeps a
        submitted message out of the check: after a submit the message stays
        visible in the transcript just above the input box, and a wider
        unanchored window would report a false not-submitted.
        """
        return self.fingerprint_in_prompt(pane_id, self.submit_fingerprint(text), lines)

    def fingerprint_in_prompt(self, pane_id: str, fingerprint: str, lines: int = 3) -> bool:
        """Is the stored fingerprint still sitting in the prompt box?

        Same check as still_in_prompt, but for a fingerprint instead of the
        full text: the background retry loop keeps only the fingerprint (it
        never stores the message), so this is the question it asks every
        round before pressing Enter again.
        """
        if not fingerprint:
            return False
        return self._fingerprint_matches(fingerprint, self._screen_bottom(pane_id, lines))

    def wait_for_paste_visible(self, pane_id: str, text: str,
                               polls: int = 20, interval: float = 0.1) -> bool:
        """Wait until our pasted text shows up in the prompt box.

        A paste bigger than the TUI can digest is still landing when the first
        C-m fires, and the key is dropped.  The length-based delay in
        press_enter_until_submitted is only a guess; this watches the screen
        instead.  Returns False when the text never shows (a pane whose prompt
        hides it, say) - the caller then presses anyway, so a missed
        fingerprint can never block a submit.
        """
        fingerprint = self.submit_fingerprint(text)
        if not fingerprint:
            return False
        for index in range(max(0, polls)):
            try:
                if self._fingerprint_matches(fingerprint, self._screen_bottom(pane_id)):
                    return True
            except TmuxError:
                pass
            if index + 1 < polls:
                time.sleep(interval)
        return False

    def press_enter_until_submitted(self, pane_id: str, text: str, python: bool = False,
                                    tries: int = 3) -> int:
        """Press Enter until the text actually leaves the prompt box.

        A paste bigger than the TUI can digest makes the first C-m land while it
        is still consuming input, and the key is dropped - the "text is in the
        box but nothing was sent" report.  Waiting longer is a guess; watching our
        own text in the bottom rows is not.  An extra Enter on an empty prompt is
        a no-op, so a false positive costs nothing.
        """
        delay = 0.12 + (0.25 if python else 0.0) + min(1.8, len(text) / 2500.0)
        time.sleep(delay)
        # Do not press into a paste that has not landed yet: one capture that
        # already shows the text is worth more than the guessed delay above.
        # A miss just falls through to the old press-and-check loop.
        self.wait_for_paste_visible(pane_id, text)
        presses = 0
        for attempt in range(max(1, tries)):
            self._run("send-keys", "-t", pane_id, "C-m")
            presses += 1
            time.sleep(0.5)
            if attempt + 1 >= tries:
                break
            try:
                if not self.still_in_prompt(pane_id, text):
                    break
            except TmuxError:
                break
        return presses

    def send(self, pane_id: str, text: str, submit: bool = True, pane: dict | None = None,
             source: str = "web", client_id: str | None = None) -> bool:
        """Paste text into a pane and, when asked, press Enter until it submits.

        Returns True when the text is in (and, for submit, no longer sitting in
        the prompt box).  Returns False instead of raising when the Enter
        presses never move it: the paste itself succeeded, so the caller must
        report "pasted but not submitted", not a failed send.
        """
        if pane is None:
            pane = self.validate_pane(pane_id)
        self.guard_sleep_input(pane)
        if submit and pane.get("hermes_gateway") and not text.lstrip().startswith("/"):
            session, _, profile = hermes_identity(pane)
            if pane["hermes_gateway"] != gateway_key(session):
                raise TmuxError("Hermes 会话已变化，请先在模型菜单切回终端发送")
            gateway_delivery(pane, profile, session, text)
            return True
        if submit and (pane.get("shared_session") or shared_codex(pane)):
            result = chat_ipc.query(pane["pane_pid"], pane_id, {
                "prompt": text, "session": pane.get("shared_session"), "turn": pane.get("shared_turn")}, "codex")
            if result.get("status") == "submitted":
                return True
            if result.get("status") == "stale":
                raise TmuxError("Codex 会话或回合已变化，未发送")
            raise TmuxError("Codex 未确认提交，请检查原生队列，未自动重发")
        if submit and (pane.get("provider") == "agy" or chat_ipc.available(pane.get("pane_pid"), "agy")):
            result = chat_ipc.query(pane["pane_pid"], pane_id, {"prompt":text, "source":source, "client_id":client_id}, "agy")
            if result.get("status") in ("submitted", "queued", "duplicate"):
                return True
            raise TmuxError(result.get("detail") or ("Antigravity 正在处理当前回合" if result.get("status") == "busy"
                                                    else "Antigravity 未确认接收，未自动重发"))
        if submit and chat_ipc.available(pane.get("pane_pid"), "claude"):
            result = chat_ipc.query(pane["pane_pid"], pane_id,
                                    {"prompt": text, "source": source, "client_id": client_id},
                                    provider="claude")
            if result.get("status") in ("submitted", "queued", "duplicate"):
                return True
            raise TmuxError(result.get("detail") or ("Claude Code 正在切换界面" if result.get("status") == "busy"
                                                     else "Claude Code 尚未确认接收"))
        if submit and kimi_acp.available(pane.get("pane_pid")):
            result = kimi_acp.query(pane["pane_pid"], pane_id, {"prompt":text, "source":source, "client_id":client_id})
            if result.get("status") in ("submitted", "queued", "duplicate"):
                return True
            if result.get("status") != "absent":
                raise TmuxError(result.get("detail") or "Kimi ACP 尚未确认接收，请核对当前回合")
        buffer_name = f"tmux-web-{secrets.token_hex(8)}"
        submitted = True
        presses = 0
        try:
            if submit:
                self._run("send-keys", "-t", pane_id, "C-u")
                time.sleep(0.05)
            self._run("load-buffer", "-b", buffer_name, "-", input_bytes=text.encode())
            self._run("paste-buffer", "-p", "-b", buffer_name, "-d", "-t", pane_id)
            if submit:
                presses = self.press_enter_until_submitted(
                    pane_id, text, python=pane.get("command") == "python3", tries=5)
                try:
                    submitted = not self.still_in_prompt(pane_id, text)
                except TmuxError:
                    submitted = False
                if not submitted:
                    LOGGER.warning("paste not submitted after %d enters: pane=%s", presses, pane_id)
        finally:
            subprocess.run(
                ["tmux", "delete-buffer", "-b", buffer_name],
                capture_output=True,
                check=False,
            )
        return submitted


class BackgroundResend:
    """Retry Enter in the background until a stuck paste submits.

    The in-request retry (#11) gives up after 5 tries; this picks up where
    it left off.  One task per pane, at most: a new send to the same pane
    supersedes the old task, so its Enter can never land in the new
    message's paste.  Only the fingerprint is kept, never the text.

    The loop only presses while the fingerprint is visibly in the prompt
    box, so it cannot hammer Enter into a permission dialog: the moment
    the text leaves the prompt it stops.  It stops, too, after time_limit
    (5 minutes) or when the pane is gone.  A restart drops the in-memory
    state - the client then shows "pasted but not submitted" instead of
    pretending the retry is still running.

    Records are keyed by the pane ref the routes already use (the chat and
    share routes pass the pane id; the relay rebuilds it from the resolved
    target), so a later send to the same pane finds and supersedes them.
    All dict access happens on the event loop; the blocking tmux/SSH calls
    go through asyncio.to_thread.
    """

    def __init__(self, interval: float = 2.0, time_limit: float = 300.0):
        self.interval = interval
        self.time_limit = time_limit
        self._resolver = None
        self._records: dict[str, dict] = {}
        self._tasks: dict[str, asyncio.Task] = {}

    def bind(self, resolver):
        """resolver(pane_id) -> (transport, actual_pane_id), as pane_transport."""
        self._resolver = resolver

    @staticmethod
    def _key(pane_id: str) -> str:
        return str(pane_id or "").strip()

    def status(self, pane_id: str) -> dict | None:
        """The public record for a pane: status, presses and reason only.

        The fingerprint is deliberately left out - the transcript response
        carries this record, and the text fragment must never leak there.
        """
        record = self._records.get(self._key(pane_id))
        if record is None:
            return None
        return {"status": record["status"], "presses": record["presses"],
                "reason": record.get("reason")}

    def start(self, pane_id: str, fingerprint: str) -> dict | None:
        """Start (or restart) the background retry for a pane."""
        if not fingerprint:
            return None
        key = self._key(pane_id)
        self.cancel(key, "superseded")
        record = {"pane": key, "status": "retrying", "presses": 0,
                  "reason": None, "fingerprint": fingerprint,
                  "generation": self._records.get(key, {}).get("generation", 0) + 1,
                  "started_at": time.monotonic()}
        self._records[key] = record
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            # No loop to run on (a sync caller): fail at once, never pretend.
            record["status"] = "failed"
            record["reason"] = "no event loop"
            return self.status(key)
        self._tasks[key] = loop.create_task(self._run(key, record))
        return self.status(key)

    def on_settled(self, pane_id, callback):
        record = self._records.get(self._key(pane_id))
        if record and record["status"] == "retrying":
            record["settled"] = callback

    @staticmethod
    def _notify(record):
        callback = record.pop("settled", None)
        if callback:
            try:
                callback(record["status"])
            except sqlite3.Error:
                LOGGER.exception("Unable to record relay submission outcome")

    def cancel(self, pane_id: str, reason: str = "superseded") -> dict | None:
        """Mark a pane's retry superseded and stop its task.  A no-op when idle."""
        key = self._key(pane_id)
        record = self._records.get(key)
        if record is None:
            return None
        task = self._tasks.pop(key, None)
        if task is not None and not task.done():
            task.cancel()
        if record["status"] == "retrying":
            record["status"] = "superseded"
            record["reason"] = reason
            self._notify(record)
        return self.status(key)

    async def _run(self, key: str, record: dict) -> None:
        fingerprint = record["fingerprint"]
        started_at = record["started_at"]
        try:
            if self._resolver is None:
                record["status"] = "failed"
                record["reason"] = "not bound"
                LOGGER.warning("background resend stopped, manager is not bound: pane=%s", key)
                return
            while True:
                if time.monotonic() - started_at > self.time_limit:
                    record["status"] = "failed"
                    record["reason"] = "timeout"
                    LOGGER.warning("background resend gave up after %d enters (%.0fs): pane=%s",
                                   record["presses"], self.time_limit, key)
                    return
                if self._records.get(key) is not record or record["status"] != "retrying":
                    return
                try:
                    transport, actual = self._resolver(key)
                    check = getattr(transport, "fingerprint_in_prompt", None)
                    if check is None:
                        record["status"] = "failed"
                        record["reason"] = "unsupported transport"
                        LOGGER.warning("background resend stopped, transport has no fingerprint check: pane=%s", key)
                        return
                    in_prompt = await asyncio.to_thread(check, actual, fingerprint)
                except asyncio.CancelledError:
                    raise
                except TmuxError:
                    record["status"] = "failed"
                    record["reason"] = "pane gone"
                    LOGGER.warning("background resend stopped, pane gone: pane=%s", key)
                    return
                except HTTPException:
                    # The resolver could not find the host or pane any more.
                    record["status"] = "failed"
                    record["reason"] = "pane gone"
                    LOGGER.warning("background resend stopped, pane gone: pane=%s", key)
                    return
                except (RuntimeError, OSError) as exc:
                    # A flaky capture or ssh hiccup: skip this round, keep going.
                    LOGGER.debug("background resend check failed, will retry: pane=%s error=%s", key, exc)
                    await asyncio.sleep(self.interval)
                    continue
                # The task may have been superseded while the check was running:
                # re-check before pressing, so a stale Enter can never land in
                # the new message's paste.
                if self._records.get(key) is not record or record["status"] != "retrying":
                    return
                if not in_prompt:
                    record["status"] = "submitted"
                    record["reason"] = None
                    LOGGER.info("background resend submitted after %d enters: pane=%s",
                                record["presses"], key)
                    return
                try:
                    await asyncio.to_thread(transport.send_key, actual, "Enter")
                except asyncio.CancelledError:
                    raise
                except TmuxError:
                    record["status"] = "failed"
                    record["reason"] = "pane gone"
                    LOGGER.warning("background resend stopped, pane gone: pane=%s", key)
                    return
                except (RuntimeError, OSError) as exc:
                    LOGGER.debug("background resend press failed, will retry: pane=%s error=%s", key, exc)
                    await asyncio.sleep(self.interval)
                    continue
                record["presses"] += 1
                await asyncio.sleep(self.interval)
        finally:
            self._notify(record)
            if self._tasks.get(key) is asyncio.current_task():
                self._tasks.pop(key, None)


def retry_or_fail(manager: BackgroundResend | None, pane_id: str, text: str) -> tuple[str, bool]:
    """Map a failed in-request submit to the background retry.

    Returns (status, retrying): "retrying" when a background task started,
    "pasted_not_submitted" when there is nothing to retry with (an empty
    fingerprint, or no manager at all).  The three message routes share
    this so the failure wording stays identical.
    """
    fingerprint = TmuxBackend.submit_fingerprint(text)
    if manager is None or not fingerprint:
        return "pasted_not_submitted", False
    manager.start(pane_id, fingerprint)
    return "retrying", True


class BatchPane(BaseModel):
    pane: str = Field(pattern=r"^%[0-9]+$", max_length=24)
    provider: str = Field(max_length=24)
    pid: str = Field(default="", pattern=r"^[0-9]*$", max_length=24)


class SleepAdoptionRequest(BaseModel):
    model_config = {"extra": "forbid", "strict": True}
    pane: str = Field(pattern=r"^%[0-9]{1,10}$")
    confirm: bool = False
    revision: str = Field(default="", max_length=80)


class SnapshotRequest(BaseModel):
    model_config = {"extra": "forbid", "strict": True}
    action: Literal["list", "inspect", "save", "plan", "delete", "restore", "configure", "retention"]
    id: str = Field(default="", pattern=r"^(?:[0-9]{13}-[a-f0-9]{10})?$")
    label: str = Field(default="", max_length=64)
    keep: int | None = Field(default=None, ge=1, le=1000)
    backup: bool = False
    sessions: list[str] = Field(default_factory=list, max_length=1024)
    confirm: bool = False
    interval: Literal[0, 5, 15, 30, 60] | None = None
    recover: bool = False

    @model_validator(mode="after")
    def check_operation(self):
        if self.action == "retention" and self.keep is None:
            raise ValueError("请设置保留份数")
        if self.keep is not None and self.action not in ("save", "retention"):
            raise ValueError("该操作不支持保留份数")
        if self.action in ("plan", "restore", "delete") and not self.id:
            raise ValueError("请选择快照")
        if self.action in ("delete", "restore", "configure") and not self.confirm:
            raise ValueError("请先确认操作")
        if self.action == "restore" and (not self.sessions or any(len(n)>128 for n in self.sessions)):
            raise ValueError("请选择会话")
        if self.action == "configure" and (self.interval is None or (self.recover and not self.interval)):
            raise ValueError("请选择保存间隔")
        return self


class RestartOptions(BaseModel):
    model_config = ConfigDict(extra="forbid")
    # None keeps the existing launch behavior for API clients without this field.
    full_access: bool | None = Field(default=None, strict=True)


class HarnessBatch(RestartOptions):
    panes: list[BatchPane] = Field(min_length=1, max_length=1024)


class HarnessUpgrade(BaseModel):
    name: str = Field(max_length=32)
    version: str = Field(max_length=80)


class PushTokenRequest(BaseModel):
    token: str = Field(min_length=1, max_length=512)
    platform: str = Field(default="ios", pattern=r"^ios$")
    bundle_id: str = Field(default="", max_length=200)


class HandoffRequest(BaseModel):
    # Old clients have no grant or model UI. Keep their deliveries excerpt-only.
    mode: str = Field(default="quick", pattern=r"^(quick|demand|smart|harness)$")
    compressor: str = Field(default="", max_length=64)
    model: str = Field(default="", max_length=48)
    consent: bool = Field(default=False, strict=True)
    source: str = Field(min_length=1, max_length=160)
    target: str = Field(min_length=1, max_length=160)
    request: str = Field(min_length=1, max_length=4000)
    revision: str = Field(default="", pattern=r"^(?:[0-9a-f]{64})?$")
    delivery: str = Field(default="preview", pattern=r"^(preview|direct|draft)$")


class ImportChatRequest(BaseModel):
    url: str = Field(min_length=1, max_length=2048)
    name: str = Field(default="", max_length=80)


class RelayChatMessage(BaseModel):
    text: str = Field(min_length=1, max_length=20000)


class ExternalBotRequest(BaseModel):
    name: str = Field(min_length=2, max_length=24)
    webhook_url: str = Field(default="", max_length=500)
    notify_email: str = Field(default="", max_length=200)


class ExternalBotRename(BaseModel, extra="forbid"):
    display_name: str = Field(max_length=48)


class ExternalBotNotify(BaseModel, extra="forbid"):
    notify_email: str = Field(max_length=200)
    pause: bool = False


class ExternalNoticeArchive(BaseModel, extra="forbid"):
    chat_id: str = Field(max_length=128)
    ids: list[str] = Field(min_length=1, max_length=200)


class ExternalBotClaim(BaseModel):
    claim_key: str = Field(default_factory=str, pattern=r"^[a-f0-9]{32}$")
    lease: int = Field(default=bot_mailbox.LEASE, ge=bot_mailbox.LEASE_RANGE[0], le=bot_mailbox.LEASE_RANGE[1])


class ExternalBotMail(BaseModel):
    host: str = Field(min_length=3, max_length=200)
    port: int = 465
    user: str = Field(min_length=3, max_length=200)
    # Left empty, the saved password stays.
    password: str = Field(default="", max_length=200)


class ExternalBotReply(BaseModel):
    text: str = Field(min_length=1, max_length=100_000)
    # The token the claim returned. Needed when the request was claimed; empty for a reply without a claim.
    claim_token: str = Field(default="", max_length=64)


class RelayChatAsk(RelayChatMessage):
    # Cloud bots give an HTTP call well under a minute; the answer can be collected later.
    wait: int = Field(default=45, ge=5, le=120)


class ShellAnswer(BaseModel):
    observed: str = Field(pattern=r"^[0-9a-f]{64}$")
    answer: str = Field(max_length=128)


class InputRequest(BaseModel):
    text: str = Field(min_length=1, max_length=100_000)
    submit: bool = True
    source: str = Field(default="web", max_length=16)
    client_id: str | None = Field(default=None, max_length=128)


ALLOWED_KEYS = {"BSpace", "DC", "Home", "End", "PPage", "NPage", "Escape", "Enter", "Tab", "BTab", "S-Left", "Space", "C-c", "C-d", "C-q", "C-s", "C-u", "Up", "Down", "Left", "Right"}
# Single-character keys: a menu answer is one character plus Enter ("y"/"n",
# a digit for a numbered list), and /prompt/choose already allows precisely
# this alphabet (keys_are_safe). Without them the needs-you card could only
# answer cursor menus through /key; multi-character strings are still 422.
ALLOWED_KEYS |= {chr(code) for code in range(ord("0"), ord("9") + 1)}
ALLOWED_KEYS |= {chr(code) for code in range(ord("a"), ord("z") + 1)}
ALLOWED_KEYS |= {chr(code) for code in range(ord("A"), ord("Z") + 1)}

def interrupt_key(provider: str | None) -> str:
    """Which key stops a running turn for this agent CLI.

    Hermes interrupts on Ctrl+Q (Ctrl+C also interrupts but a second press within
    two seconds force-exits the TUI, so it is the wrong thing to send blindly).
    Claude Code, Codex and Kimi cancel on Escape.
    """
    return "C-q" if provider == "hermes" else "Escape"


def guard_panel_path(path: str) -> str:
    """File-panel deletes and renames must not aim at a root, home, or a top-level dir."""
    cleaned = os.path.normpath(os.path.expanduser(str(path or "").strip()))
    if cleaned in {"", os.sep} or cleaned == os.path.expanduser("~"):
        raise ValueError("拒绝操作文件系统根目录或整个家目录")
    if cleaned.count(os.sep) < 2:
        raise ValueError("路径范围太大，拒绝操作")
    return cleaned


class KeyRequest(BaseModel):
    key: str = Field(min_length=1, max_length=16)


class TailNavigationRequest(KeyRequest):
    snapshot: str = Field(min_length=64, max_length=64)


class RecentMenuSamples:
    """Share brief read-only observations between Chat viewers and the pane sweep."""
    def __init__(self):
        self.entries = OrderedDict()
        self.lock = threading.Lock()

    def read(self, key, capture):
        with self.lock:
            now = time.monotonic()
            entry = self.entries.get(key)
            if entry and (not entry[1].done() or now < entry[0]):
                future = entry[1]
                leader = False
            else:
                future = Future()
                self.entries[key] = (0, future)
                leader = True
            self.entries.move_to_end(key)
            if len(self.entries) > 128:
                self.entries.popitem(last=False)
        if not leader:
            return future.result()
        try:
            value = capture()
        except BaseException as exc:
            with self.lock:
                if self.entries.get(key, (None, None))[1] is future:
                    del self.entries[key]
                future.set_exception(exc)
            raise
        with self.lock:
            if self.entries.get(key, (None, None))[1] is future:
                self.entries[key] = (time.monotonic()+.75, future)
            future.set_result(value)
        return value

    def invalidate(self, pane):
        with self.lock:
            for key in [key for key in self.entries if key[0] == pane]:
                del self.entries[key]


class TerminalPosition(BaseModel):
    model_config = {"extra": "forbid"}
    confirm_cache: Literal[True] | None = None
    snapshot: str = Field(pattern=r"^[a-f0-9]{64}$")
    state: str = Field(pattern=r"^[a-f0-9]{64}$")
    request_id: str | None = Field(default=None, pattern=r"^[a-f0-9]{32}$")
    target: StrictInt | None = Field(default=None, ge=0, lt=20)
    checked: list[bool] | None = Field(default=None, min_length=2, max_length=20)

    @field_validator("checked", mode="before")
    @classmethod
    def checkbox_states(cls, value):
        if value is not None and (not isinstance(value, list) or any(type(item) is not bool for item in value)):
            raise ValueError("invalid checkboxes")
        return value


    @model_validator(mode="after")
    def one_selection(self):
        if (self.target is None) == (self.checked is None):
            raise ValueError("请选择一个定位目标或一组勾选项")
        return self

class PaneContentQuery(BaseModel):
    pane: str = Field(min_length=1, max_length=200)
    terms: list[str] = Field(min_length=1, max_length=128)

    @field_validator("terms")
    @classmethod
    def valid_terms(cls, terms):
        if len(" ".join(terms)) > 256 or any(not term.strip() for term in terms):
            raise ValueError("invalid search term")
        return [term.lower() for term in terms]


class PromptChoiceRequest(BaseModel):
    """选一个菜单项（index）或者直接发一个键（key: esc/enter/yes/no/数字）。"""

    index: int | None = Field(default=None, ge=0)
    key: str = Field(default="", max_length=16)
    revision: str = Field(default="", max_length=32)
    toggle: int | None = Field(default=None, ge=0)
    value: int | None = Field(default=None, ge=0)


class NativeFormAnswer(BaseModel):
    indices: list[StrictInt] = Field(max_length=24)
    other: str | None = Field(default=None, max_length=2000)


class NativeFormSubmit(BaseModel):
    revision: str = Field(pattern=r"^[0-9a-f]{64}$")
    answers: dict[str, NativeFormAnswer] = Field(min_length=1, max_length=5)


class TransferTicketRequest(BaseModel):
    """请求一张直连传输票据（走直连源站时替代 cookie 鉴权）。"""

    pane: str
    path: str = ""                 # zip 时可以空，基准目录放在 base 里更清楚
    direction: str = "down"        # down | up | zip
    size: int = 0                  # 上传时给总字节数，票据据此限制
    name: str = ""
    paths: list[str] = []          # direction=zip：要打包的路径


class FileRenameRequest(BaseModel):
    path: str = Field(min_length=1, max_length=4096)
    name: str = Field(min_length=1, max_length=255)


class FileDeleteRequest(BaseModel):
    paths: list[str] = Field(min_length=1, max_length=200)
    recursive: bool = False


class InterfaceModeRequest(BaseModel):
    session: str
    child: int
    mode: str
    revision: int | None = None
    # reject: 409 listing blockers; wait: let queue/turn finish first;
    # cancel: explicitly cancel queued messages (never silent)
    on_busy: str = "reject"


class QueueAddRequest(BaseModel):
    text: str
    submit: bool = True
    mode: str = "queue"


class GitCheckpointRequest(BaseModel):
    label: str = ""


class GitCommitRequest(BaseModel):
    message: str = ""
    paths: list[str] = []
    push: bool = False
    pr: bool = False


class GitRestoreRequest(BaseModel):
    ref: str


class GitWorktreeRequest(BaseModel):
    name: str = ""
    branch: str = ""


class ClientTraceRequest(BaseModel):
    pane: str = ""
    last_id: str = ""
    rendered: int = 0
    note: str = ""


class ClientLogRequest(BaseModel):
    app_version: str = ""
    platform: str = ""
    log: str = ""


class ExecRequest(BaseModel):
    """一口气跑完一条命令并拿到输出 —— 给远程调试的 agent 用（比抢一个交互 shell 快得多）。"""
    command: str = Field(min_length=1, max_length=20000)
    host: str = ""                       # 空 / local 表示本机，否则是 remote_hosts 里的 id 或名字
    cwd: str = ""
    timeout: int = Field(default=60, ge=1, le=600)
    max_output: int = Field(default=200_000, ge=1000, le=2_000_000)


class FedTokenRequest(BaseModel):
    """子节点签发的 auth key。ttl=0 表示永久（只能靠吊销收回）。"""
    label: str = Field(default="", max_length=64)
    scopes: list[str] = Field(default_factory=lambda: ["view"])
    panes: object = "all"                 # "all" | ["%12"] | {"favorite": true}
    ttl: int = Field(default=86400, ge=0, le=60 * 60 * 24 * 30)


class RelayDeviceBinding(BaseModel):
    public_key: str = Field(pattern=r"^[0-9a-f]{64}$", min_length=64, max_length=64)


class HostRelayGrantRequest(BaseModel):
    caller: str = Field(min_length=3, max_length=32)
    target: str = Field(min_length=2, max_length=32)
    ttl: int = Field(default=86400, ge=60, le=30 * 86400)


class BotToolImport(BaseModel):
    inherit_skills: bool
    inherit_mcp: bool


class BotDocumentUpdate(BaseModel):
    content: str = Field(max_length=65536)
    revision: str = Field(pattern=r"^[a-f0-9]{64}$")


class BotCreationPolicy(BaseModel):
    allow_bot_create: bool


class FedNodeRequest(BaseModel):
    """父节点记住的一个子节点：名字 + auth key（key 可带 @地址）+ 可选备用地址。"""
    label: str = Field(default="", max_length=64)
    allow_bot_create: bool = False
    prefix: str = Field(default="", max_length=16)      # 留空就从名字派生
    base_url: str = Field(default="", max_length=400)
    fallback_url: str = Field(default="", max_length=400)
    token: str = Field(default="", max_length=400)
    prefer: str = Field(default="direct", pattern="^(direct|public)$")   # 先走哪条线路


class FedTokenUpdate(BaseModel):
    """改一把已经签出去的 auth key；没给的字段保持不变。"""
    label: str | None = Field(default=None, max_length=64)
    scopes: list[str] | None = None
    panes: object | None = None
    ttl: int | None = Field(default=None, ge=0, le=60 * 60 * 24 * 30)


class FedFileRequest(BaseModel):
    """文件操作：路径 + 可选的新名字 / 递归标记。"""
    path: str = Field(min_length=1, max_length=4096)
    new_name: str = Field(default="", max_length=255)
    recursive: bool = False


class FedNodeAddresses(BaseModel):
    """直接改子节点的两条地址（顺序就是优先级）。"""
    base_url: str = Field(default="", max_length=400)
    fallback_url: str = Field(default="", max_length=400)


class FedPreferRequest(BaseModel):
    """先走哪条线路。"""
    prefer: str = Field(default="direct", pattern="^(direct|public)$")


class FedRouteRequest(BaseModel):
    """把某一类地址提到最前面：tailnet / lan / public。"""
    kind: str = Field(default="tailnet", pattern="^(tailnet|lan|public)$")


class ShareCreateRequest(BaseModel):
    pane_id: str
    slug: str = Field(min_length=3, max_length=48)
    password: str = Field(default="", max_length=256)
    expires_in: int = Field(ge=300, le=60 * 60 * 24 * 90)
    # read-only by default? no: existing behaviour keeps input enabled unless asked
    allow_input: bool = True
    allow_model_switch: bool = False
    allow_terminal: bool = False


class SharePermissionsRequest(BaseModel):
    allow_input: bool
    allow_model_switch: bool
    allow_terminal: bool


class ShareExtendRequest(BaseModel):
    seconds: int = Field(ge=300, le=60 * 60 * 24 * 90)


class SharePasswordRequest(BaseModel):
    password: str = Field(default="", max_length=256)


class PasswordChangeRequest(BaseModel):
    current: str = Field(default="")
    new: str = Field(default="", alias="next")

    class Config:
        populate_by_name = True


class SessionRenameRequest(BaseModel):
    """给 tmux 会话改名。"""
    host: str = "localhost"
    session: str
    name: str


class WindowRenameRequest(BaseModel):
    """给窗口改名（"pane 的名字"就是它所在的窗口名）。"""
    name: str


class PaneNameRequest(BaseModel):
    """给这段对话起名字（tmux pane option，空名字恢复默认）。"""
    name: str = ""


class RoomRequest(BaseModel):
    # Unknown fields (agent_args/...) are refused, never
    # silently dropped, on every room surface.
    model_config = ConfigDict(extra="forbid")


class RoomCreateRequest(RoomRequest):
    name: str = Field(min_length=1, max_length=120)
    topic: str = Field(default="", max_length=500)
    members: list[str] = Field(default_factory=list, max_length=31)
    project_name: str = Field(default="", max_length=120)
    settings: dict | None = None


class RoomPatchRequest(RoomRequest):
    name: str | None = Field(default=None, max_length=120)
    topic: str | None = Field(default=None, max_length=500)
    settings: dict | None = None


class RoomMemberRequest(RoomRequest):
    target: str = Field(min_length=1, max_length=160)
    role: Literal["coordinator", "member", "observer"] | None = None


class RoomJoinRequest(RoomMemberRequest):
    full_access: bool = Field(default=False, strict=True)
    child_once: bool = Field(default=False, strict=True)
    expected_bot_id: str | None = Field(default=None, max_length=24)
    role_prompt: str = Field(default="", max_length=800)


class RoomBriefRequest(RoomRequest):
    member_ref: str = Field(min_length=1, max_length=160)
    prompt: str = Field(min_length=1, max_length=800)
    client_msg_id: str = Field(min_length=1, max_length=96)
    authorize: bool = Field(default=False, strict=True)


class RoomAvatarRequest(RoomRequest):
    avatar: str = Field(max_length=20)
    member_ref: str = Field(default="", max_length=256)


class RoomMessageRequest(RoomRequest):
    file_ids: list[str] = Field(default_factory=list, max_length=8)
    text: str = Field(min_length=1, max_length=20000)
    mentions: list[str] = Field(default_factory=list, max_length=32)
    reply_to: int | None = Field(default=None, ge=1)
    client_msg_id: str | None = Field(default=None, max_length=128)


class RoomGrantRequest(RoomRequest):
    member_ref: str = Field(min_length=1, max_length=160)
    ops: list[str] | None = Field(default=None, max_length=16)


class RoomAccessRequest(RoomGrantRequest):
    replace: list[str] = Field(default_factory=list, max_length=64)


class RoomPauseRequest(RoomRequest):
    paused: bool = Field(strict=True)


class RoomResolveRequest(RoomRequest):
    action: Literal["retry", "skip", "recheck"]


class RoomHarnessRequest(RoomRequest):
    full_access: bool = Field(default=False, strict=True)
    child_once: bool = Field(default=False, strict=True)
    role_prompt: str = Field(default="", max_length=800)
    # Human-owner REST only.  Coordinators use create_session (grant
    # header) + room_invite; there is no room_create_harness MCP tool.
    agent: str = Field(default="", max_length=32)
    name: str = Field(default="", max_length=64)
    path: str = Field(default="", max_length=4096)
    host: str = Field(default="", max_length=64)
    bot_name: str = Field(default="", max_length=64)
    bot_id: str = Field(default="", max_length=24)
    interface_mode: str = Field(default="", max_length=16)
    idempotency_key: str = Field(default="", max_length=128)
    role: Literal["coordinator", "member", "observer"] = "member"


class SessionCreateRequest(BaseModel):
    bot_id: str = Field(default="", max_length=24)
    bot_name: str = Field(default="", max_length=64)
    inherit_skills: bool = True
    inherit_mcp: bool = True
    chat_id: str = Field(default="", max_length=24)
    host: str = Field(default="localhost", max_length=64)
    name: str = Field(min_length=1, max_length=64)
    path: str = Field(default="", max_length=4096)
    # Optional: start the session already running a coding agent.
    agent: str = Field(default="", max_length=32)
    agent_args: str = Field(default="", max_length=512)
    full_access: bool = Field(default=False, strict=True)
    trust_workspace: bool = Field(default=False, strict=True)
    kimi_chat: bool = False
    structured_chat: bool = False
    # "" = per-harness default preference; native|structured = one-off override
    interface_mode: str = Field(default="", max_length=16)
    # Reuse on retry: same key + same request returns the same pane.
    idempotency_key: str = Field(default="", max_length=128)
    create_dir: bool = True
    # Keep the pane alive (and say why) when the agent exits immediately.
    keep_open: bool = True


class ZipRequest(BaseModel):
    paths: list[str] = Field(default_factory=list, max_length=1000)
    base: str = Field(default="", max_length=4096)


class RemoteHostCreateRequest(BaseModel):
    name: str = Field(min_length=1, max_length=64)
    hostname: str = Field(min_length=1, max_length=255)
    port: int = Field(default=22, ge=1, le=65535)
    username: str = Field(min_length=1, max_length=64)
    auth_type: str
    identity_file: str = Field(default="", max_length=262)
    credential: str = Field(default="", max_length=100_000)
    # empty when the host was saved without a reachable scan: the key is pinned
    # on the first successful connection (trust on first use)
    host_key: str = Field(default="", max_length=20_000)
    fingerprint: str = Field(default="", max_length=256)
    confirm_fingerprint: str = Field(default="", max_length=256)
    # the hop to dial first: either a saved host id, or a "user@host:port" typed in
    # directly (it then borrows this host's credential); at most one of the two
    jump_host_id: str = Field(default="", max_length=64)
    jump_spec: str = Field(default="", max_length=300)
    # how commands reach the host: "ssh" (default) or "agent" (the WebSocket
    # agent program, installed over SSH); anything else is rejected below
    transport: str = Field(default="ssh", max_length=16)
    # saving with a wrong password/key is allowed: the host is stored and shows
    # up as offline until the credential is fixed
    verify: bool = True


class RemoteHostUpdateRequest(BaseModel):
    """Partial edit: omitted fields keep their stored value."""

    name: str | None = Field(default=None, min_length=1, max_length=64)
    hostname: str | None = Field(default=None, min_length=1, max_length=255)
    port: int | None = Field(default=None, ge=1, le=65535)
    username: str | None = Field(default=None, min_length=1, max_length=64)
    auth_type: str | None = None
    identity_file: str | None = Field(default=None, max_length=262)
    credential: str | None = Field(default=None, max_length=100_000)
    verify: bool | None = None
    host_key: str | None = Field(default=None, min_length=20, max_length=20_000)
    fingerprint: str | None = Field(default=None, min_length=8, max_length=256)
    jump_host_id: str | None = Field(default=None, max_length=64)
    jump_spec: str | None = Field(default=None, max_length=300)
    transport: str | None = None

    @field_validator("host_key", "fingerprint", mode="before")
    @classmethod
    def _empty_means_omitted(cls, value):
        # A host saved before its first successful connection stores an empty
        # key; the switch and edit-save payloads send that empty string back.
        # An empty string means "not provided" — never "clear the pinned key":
        # update_host keeps the stored value when it receives None.
        return None if value == "" else value


class RemoteHostReorderRequest(BaseModel):
    ids: list[str] = Field(min_length=0, max_length=500)


class RelayTimeoutError(Exception):
    """A relay question got no marked reply; ``tail`` carries the pane's last
    lines (the original error, when there is one), ``call`` the call record a
    late reply will land on, ``reason`` timeout/idle/blocked/unstarted."""

    def __init__(self, message: str, tail: str = "", call: str = "", reason: str = "timeout"):
        super().__init__(message)
        self.tail = tail
        self.call = call
        self.reason = reason


class McpToolError(Exception):
    def __init__(self, message: str, tail: str = ""):
        super().__init__(message)
        self.tail = tail


MCP_PROTOCOL_VERSION = "2025-06-18"


class HomeRecentRequest(BaseModel):
    pane: str = ""


class HomePinRequest(BaseModel):
    pane: str = ""
    label: str = ""
    pinned: bool = True


class HomePinRenameRequest(BaseModel):
    label: str = ""


class HomeFavoriteRequest(BaseModel):
    pane: str = Field(min_length=1, max_length=400)
    note: str = ""
    title: str = ""


AGENT_PREVIEW_CHARS = 6000

class HomeFavoriteTitleRequest(BaseModel):
    title: str = Field(default="", max_length=200)


class HomeClearRequest(BaseModel):
    project: str = Field(default='', max_length=64)
    ids: list[str] = Field(min_length=1, max_length=MAX_CARDS)


class HomeUndoRequest(BaseModel):
    undo: str = Field(pattern=r"^[a-f0-9]{32}$")


class HomeCardRequest(BaseModel):
    title: str = Field(min_length=1, max_length=200)
    body: str = ""
    pane: str = ""
    kind: str = "note"


class RelayAskRequest(BaseModel):
    request_id: str | None = Field(default=None, pattern=relay_jobs.ID)
    max_wait: int | None = Field(default=None, ge=0, le=600)
    require_caller: bool = False
    target: str = Field(min_length=1, max_length=64)
    question: str = Field(min_length=1, max_length=100_000)
    timeout: int = Field(default=180, ge=5, le=600)
    force: bool = False
    source: str = Field(default="", max_length=120)
    # 谁在问：MCP 客户端所在的 pane。空表示人/curl，图里就是根节点。
    caller: str = Field(default="", max_length=64)


class ModelSwitchRequest(BaseModel):
    # empty is allowed for CLIs whose /model opens its own picker
    model: str = Field(default="", max_length=80)
    # which provider the model belongs to (Hermes keeps several in one config)
    provider: str = Field(default="", max_length=60)
    # Codex reasoning level, typed with the model as --reasoning=<level>
    effort: str = Field(default="", max_length=12, pattern=r"^[a-z]{0,12}$")


class FileReviewRequest(BaseModel):
    target: str = Field(min_length=1, max_length=80)
    requester: str = Field(min_length=1, max_length=80)
    operation: str = Field(pattern=r"^(read|write)$")
    path: str = Field(min_length=1, max_length=1024)


class TaskUpdate(BaseModel):
    pane: str = Field(min_length=1, max_length=80)
    stage: str = Field(max_length=16)
    result: str = Field(default="", max_length=16000)


class RelayMessageRequest(BaseModel):
    chat_id: str = Field(default_factory=str, pattern=bot_mailbox.CHAT_PATTERN)
    in_reply_to: str = Field(default_factory=str, pattern=r"^[A-Za-z0-9_-]{8,80}$")
    require_caller: bool = False
    agent_only: bool = False
    return_result: bool = False
    delegate: bool = False
    caller: str = Field(default="", max_length=80)
    target: str = Field(min_length=1, max_length=64)
    text: str = Field(min_length=1, max_length=100_000)
    submit: bool = True


_PS_CACHE: dict[str, object] = {"at": 0.0, "table": {}}


def local_process_table(ttl: float = 10.0) -> dict:
    """本机进程表（pid -> (ppid, argv)），10 秒内复用。

    列 pane 时一次 ps 就够，不用每个 pane 各查一遍。
    """
    now = time.monotonic()
    if now - float(_PS_CACHE["at"] or 0.0) < ttl:
        return dict(_PS_CACHE["table"] or {})
    try:
        raw = subprocess.run(["ps", "-A", "-o", "pid=,ppid=,args="], capture_output=True,
                             text=True, timeout=5, check=False).stdout
    except (OSError, subprocess.SubprocessError):
        raw = ""
    table = transcript_reader.parse_process_table(raw)
    _PS_CACHE["at"] = now
    _PS_CACHE["table"] = table
    return dict(table)


def remote_skill_names(transport, provider, cwd):
    """Read the same metadata over pinned SSH if the agent is busy."""
    command = "python3 -I - " + shlex.quote(provider) + " " + shlex.quote(cwd)
    source = Path(agent_skills.__file__).read_bytes()

    def read(runner, timeout):
        result = runner.run(command, input_bytes=source, timeout=timeout, resolve_tmux=False)
        if result.returncode:
            raise RuntimeError("remote skill discovery failed")
        return json.loads(result.stdout)

    try:
        return read(transport, 6)
    except (RuntimeError, OSError, subprocess.TimeoutExpired):
        if (not isinstance(transport, SSHRunner) or transport.used_transports != {"agent"}
                or not transport.host_key_pinned()):
            raise
        LOGGER.info("Trying pinned SSH for Skill discovery on host %s", transport.host.get("id"))
        return read(SSHRunner(transport.host), 8)


def native_form_access(provider, local, pid=""):
    if provider == "agy":
        return "owner" if local and chat_ipc.available(pid, "agy") else "terminal"
    if provider == "claude" and (not local or not (chat_ipc.available(pid, "claude")
                                                  or chat_ipc.available(pid, "claude_hook"))):
        return "terminal"
    if provider == "kimi" and (not local or not kimi_acp.available(pid)):
        return "terminal"
    spec = providers.get(provider)
    return "owner" if spec and spec.native_form and (local or spec.remote_native_form) else "terminal"


def invalidate_process_table() -> None:
    """Drop the cached process table: the tree just changed (a pane was
    respawned), so the next listing must re-run ps or the new process is
    invisible to provider detection for the rest of the TTL."""
    _PS_CACHE["at"] = 0.0
    _PS_CACHE["table"] = {}


def gateway_key(session):
    return hashlib.sha256(session.encode()).hexdigest()


def hermes_identity(pane):
    bound = bot_home.binding(pane)
    profile = bot_home.directory(bound[0]["id"]) if bound else None
    notice = hermes_forms.terminal_session(pane.get("pane_pid"), Path.home(), profile_home=profile)
    if not notice or pane.get("sleep_session"):
        raise TmuxError("请先打开当前 Hermes 对话")
    return notice[0], int(notice[1].split(":")[1]), profile


def gateway_delivery(pane, profile, session, text=None):
    action = {"session":session}
    if text is None:
        action["probe"] = True
    else:
        action.update(text=text, input_id=secrets.token_hex(16))
    try:
        result = hermes_forms.on_host(pane["id"], pane["pane_pid"], None,
                                      profile_home=profile, gateway_prompt=action)
    except (OSError, ValueError, subprocess.SubprocessError):
        result = {}
    if result.get("status") == "busy":
        raise TmuxError("Hermes 有任务或待答请求，请完成后重试")
    if result.get("status") != ("idle" if text is None else "submitted"):
        if text is None:
            raise TmuxError("当前 Hermes 网关不可用，仍用终端发送")
        raise TmuxError("Hermes 未确认接收，请核对对话。未自动重发或粘贴到终端")


def kimi_interface_ready(pane, owner, transport):
    try:
        profile = bot_home.sleep_profile(pane, "kimi")
        if pane.get("bot_chat") and (not owner.get("profile_id")
                or sleep_owner.profile_identity(profile) != owner["profile_id"]):
            return False
        live = kimi_presence.locate(profile.parent, pane.get("path"), owner["child"])
        if not live or live[0] != owner["session"]:
            return False
        if owner["kimi_mode"] == "structured":
            if not chat_ipc.is_owner_process(pane["pane_pid"], owner["child"], "kimi"):
                return False
            info = chat_ipc.query(pane["pane_pid"], pane["id"], {"mode_status":True}, "kimi")
            return info.get("session") == live[0] and info.get("status") == "idle"
        screen = transport.capture(pane["id"], pane=pane, visible_only=True)
        return hibernation.visible_draft("kimi", screen) is False
    except (OSError, ValueError, subprocess.SubprocessError):
        return False


def claude_interface_ready(pane, owner, transport):
    """Verify the restored CLI by its live process identity before releasing input."""
    sid = owner["session"]
    if owner["claude_mode"] == "structured":
        pid = pane["pane_pid"]
        if not chat_ipc.available(pid, "claude"):
            return False
        result = chat_ipc.query(pid, pane["id"], {"mode_status": True}, "claude")
        return result.get("session") == sid and result.get("status") == "idle"
    bound = bot_home.binding(pane)
    home = bot_home.directory(bound[0]["id"]) if bound else Path.home()
    registry = hibernation.claude_registry(home, owner["child"])
    if registry != {"session": sid, "status": "idle"}:
        return False
    screen = transport.capture(pane["id"], pane=pane, visible_only=True)
    return hibernation.visible_draft("claude", screen) is False


def shared_codex(pane):
    return pane.get("host_id") in (None, "localhost") and chat_ipc.available(pane.get("pane_pid"), "codex")


def pane_metadata(pane: dict) -> dict:
    """Annotate a pane with its provider and what TmuxWeb can do with it.

    Clients can then hide actions that would only fail, instead of discovering
    support by triggering a 409.
    """
    provider = (pane.get("provider")
                or transcript_reader.provider_for_pane(pane, local_process_table()
                                                       if pane.get("host_id") in (None, "localhost") else None)
                or pane.get("provider") or transcript_reader.provider_for_command(pane.get("command")))
    if pane.get("host_id") in (None, "localhost") and chat_ipc.available(pane.get("pane_pid"), "kimi"):
        provider = "kimi"
    if pane.get("host_id") in (None, "localhost") and chat_ipc.available(pane.get("pane_pid"), "claude"):
        provider = "claude"
    shared = shared_codex(pane)
    if shared:
        provider = "codex"
    pane["provider"] = provider
    # mode_changed broadcast via existing hosts polling
    pane["interface_revision"] = interface_modes.LEDGER.state(
        pane.get("id") or "")["revision"]
    pane["capabilities"] = {
        **({"delivery": "codex_queue", "steer": "turn", "background_terminals": True} if shared else {}),
        "transcript": bool(provider),
        "terminal": True,
        "relay": bool(provider),
        "native_form": ("owner" if provider == "claude" and pane.get("sleep_owner") == "claude"
                        and pane.get("host_id") in (None, "localhost") and not pane.get("sleep_session")
                        else native_form_access(provider, pane.get("host_id") in (None, "localhost"), pane.get("pane_pid"))),
        # any pane can be shared; ones without a transcript fall back to screen text
        "share": True,
        # Unified Chat capabilities (0.130.0): same field names the
        # muse/dsh chat rows report, so clients gate one Chat UI on
        # caps alone. A pane with a transcript supports the full set;
        # a bare shell keeps only terminal/files/rename-ish surfaces.
        "translate": bool(provider),
        "handoff_source": bool(provider),
        "handoff_target": bool(provider),
        "model_label": bool(provider),
        "model_switch": bool(provider),
        "attachments": True,
        "files": True,
        "queue": bool(provider),
        "interrupt": bool(provider),
        "prompt_card": bool(provider),
        "rename": True,
        "archive": False,
        # Multifaced (0.139/0.140): one owner broadcasts seq events to
        # web/iOS/terminal; terminal can view+input+answer for Kimi/agy
        # ACP and Claude stream-json alike. Codex shared steers via
        # its queue, plain TUI is terminal-owned (Chat mirrors).
        # attach: can native TUI and a structured client concurrently
        # attach the same session? Hermes gateway and Codex shared
        # app-server yes (TUI stays master, structured side channel);
        # Claude/Kimi/agy structured protocols are stdio subprocesses
        # with no attach to a running TUI, so one owner mirrors to the
        # terminal instead of dual-writing. Claude native TUI still
        # gets concurrent hook approvals (attach=hook).
        "multiface": (
            {"faces": ["web", "ios", "terminal"], "terminal": "control",
             "queue": "fifo", "steer": False, "approval": "once", "events": "seq",
             "attach": "owner_mirror"}
            if pane.get("host_id") in (None, "localhost") and (
                chat_ipc.available(pane.get("pane_pid"), "kimi")
                or chat_ipc.available(pane.get("pane_pid"), "agy")
                or chat_ipc.available(pane.get("pane_pid"), "claude"))
            else {"faces": ["web", "ios", "terminal"], "terminal": "control",
                  "queue": "codex_queue", "steer": "turn", "approval": "once",
                  "events": "transcript", "attach": "app_server"}
            if shared else
            {"faces": ["web", "ios", "terminal"], "terminal": "control",
             "queue": False, "steer": False, "approval": "terminal",
             "events": "transcript",
             "attach": {"hermes": "gateway", "claude": "hook"}.get(provider, "tui_only")}),
    }
    return pane


class TerminalSession:
    def __init__(self, pane_id: str, cols: int, rows: int):
        self.pane_id = pane_id
        # Read the size BEFORE attaching: tmux resizes the window as soon as the client
        # shows up (the pty starts at 0x0), so a later query would record the size we
        # just imposed and "restoring" it would be a no-op.
        self.previous_geometry = self._tmux_value(
            "display", "-p", "-t", pane_id, "#{window_width}x#{window_height}")
        # set-option is a session command: a pane target would not resolve, and the
        # restored size would fall back to the global 80x24
        self.session_name = self._tmux_value("display", "-p", "-t", pane_id, "#{session_name}")
        # how this window decides its size: "latest"/"largest"/... or manual. Restoring
        # the size leaves the window on `manual` (resize-window forces it), which stops it
        # following clients, so the mode has to come back too.
        own_mode = self._tmux_value("show-options", "-w", "-v", "-t", pane_id, "window-size")
        self.window_size_mode = own_mode or self._tmux_value(
            "show-options", "-g", "-v", "window-size") or "latest"
        self.master_fd, slave_fd = os.openpty()
        environment = os.environ.copy()
        environment["TERM"] = "xterm-256color"
        self.process = None
        self._closed = False
        try:
            self.process = subprocess.Popen(
                ["tmux", "attach-session", "-t", pane_id],
                stdin=slave_fd,
                stdout=slave_fd,
                stderr=slave_fd,
                start_new_session=True,
                env=environment,
                close_fds=True,
            )
            os.close(slave_fd)
            slave_fd = None
            self._set_size(cols, rows)
        except Exception:
            # A failed attach must not keep the pty: under fd pressure the
            # constructor itself is what raises (EMFILE from Popen), and the
            # two fresh descriptors would otherwise leak one pair per retry.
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
        self._closed = True

    @staticmethod
    def _tmux_value(*args: str) -> str:
        """Best-effort tmux query: a terminal must still open when this fails."""
        try:
            result = subprocess.run(["tmux", *args], capture_output=True, text=True, timeout=4)
        except (OSError, subprocess.SubprocessError):
            return ""
        return result.stdout.strip()

    def restore_geometry(self) -> None:
        """Put the window size back after the last client leaves.

        tmux derives a window's size from the clients still attached; when the phone is
        the last one and detaches, the window keeps the 47x40 it was handed, so the pane
        stays tiny for the next viewer. Restoring needs three steps: `resize-window`
        sets the size but pins `window-size` to manual (the session then stops following
        its clients), and unsetting it alone falls back to `default-size` (80x24), so the
        session's default-size is temporarily pointed at the size we are restoring.
        """
        geometry = getattr(self, "previous_geometry", "")
        if "x" not in geometry:
            return
        cols, _, rows = geometry.partition("x")
        if not (cols.isdigit() and rows.isdigit()):
            return
        if self._tmux_value("list-clients", "-t", self.pane_id, "-F", "."):
            return                      # someone is watching: their size wins
        session = getattr(self, "session_name", "") or self.pane_id
        # Only this window is touched: other windows of the same session and other
        # sessions keep their own size, which is what a viewer expects.
        self._tmux_value("resize-window", "-t", self.pane_id, "-x", cols, "-y", rows)
        mode = getattr(self, "window_size_mode", "") or "latest"
        self._tmux_value("set-option", "-w", "-t", self.pane_id, "window-size", mode)

    def _set_size(self, cols: int, rows: int) -> None:
        cols = max(20, min(int(cols), 500))
        rows = max(5, min(int(rows), 300))
        fcntl.ioctl(self.master_fd, termios.TIOCSWINSZ, struct.pack("HHHH", rows, cols, 0, 0))
        # The child inherits the pty instead of opening it (start_new_session + inherited
        # fds), so it never becomes this tty's controlling terminal and the kernel does not
        # deliver SIGWINCH. Without this signal tmux keeps its old size and never repaints:
        # resizing a phone terminal did nothing at all.
        process = getattr(self, "process", None)
        if process is not None and process.poll() is None:
            try:
                os.kill(process.pid, signal.SIGWINCH)
            except (ProcessLookupError, PermissionError):
                pass

    async def read(self) -> bytes:
        try:
            return await asyncio.to_thread(os.read, self.master_fd, 65536)
        except OSError:
            return b""

    async def write(self, data: bytes) -> None:
        if data:
            await asyncio.to_thread(os.write, self.master_fd, data)

    async def resize(self, cols: int, rows: int) -> None:
        await asyncio.to_thread(self._set_size, cols, rows)

    async def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        if self.process.poll() is None:
            self.process.terminate()
            try:
                await asyncio.to_thread(self.process.wait, 2)
            except subprocess.TimeoutExpired:
                self.process.kill()
                await asyncio.to_thread(self.process.wait)
        try:
            os.close(self.master_fd)
        except OSError:
            pass
        await asyncio.to_thread(self.restore_geometry)


def session_token(password: str, secret: str) -> str:
    return hmac.new(secret.encode(), password.encode(), hashlib.sha256).hexdigest()


def hash_share_password(password: str, salt: bytes | None = None) -> str:
    salt = salt or secrets.token_bytes(16)
    digest = hashlib.pbkdf2_hmac("sha256", password.encode(), salt, 200_000)
    return f"pbkdf2_sha256$200000${salt.hex()}${digest.hex()}"


def verify_share_password(password: str, encoded: str) -> bool:
    try:
        algorithm, iterations, salt_hex, digest_hex = encoded.split("$", 3)
        if algorithm != "pbkdf2_sha256":
            return False
        actual = hashlib.pbkdf2_hmac("sha256", password.encode(), bytes.fromhex(salt_hex), int(iterations))
        return hmac.compare_digest(actual.hex(), digest_hex)
    except (ValueError, TypeError):
        return False


logger = logging.getLogger("tmux_web")


SHARE_SCHEMA = """
    CREATE TABLE IF NOT EXISTS shares (
        id TEXT PRIMARY KEY,
        slug TEXT NOT NULL UNIQUE,
        pane_id TEXT NOT NULL,
        provider TEXT NOT NULL,
        session_id TEXT NOT NULL,
        title TEXT NOT NULL,
        password_hash TEXT,
        created_at REAL NOT NULL,
        expires_at REAL NOT NULL,
        revoked_at REAL,
        allow_input INTEGER NOT NULL DEFAULT 1,
        allow_model_switch INTEGER NOT NULL DEFAULT 0,
        allow_terminal INTEGER NOT NULL DEFAULT 0
    )
"""


def ensure_share_schema(connection) -> None:
    """Create the shares table and add columns that newer versions need."""
    with connection:
        connection.execute(SHARE_SCHEMA)
        connection.execute(shared_chats.SCHEMA)
        connection.execute(shared_chats.CHECK_SCHEMA)
        connection.execute("CREATE TABLE IF NOT EXISTS bot_share_starts (share TEXT NOT NULL, chat TEXT NOT NULL,"
                           " at REAL NOT NULL, PRIMARY KEY(share, chat))")
        connection.execute("CREATE INDEX IF NOT EXISTS bot_share_starts_at ON bot_share_starts(at)")
        columns = {row[1] for row in connection.execute("PRAGMA table_info(shares)")}
        if "allow_input" not in columns:  # databases from before read-only shares
            connection.execute("ALTER TABLE shares ADD COLUMN allow_input INTEGER NOT NULL DEFAULT 1")
        for column in ("bot_host", "bot_id", "bot_instance"):
            if column not in columns:
                connection.execute(f"ALTER TABLE shares ADD COLUMN {column} TEXT NOT NULL DEFAULT ''")
        for flag in ("allow_model_switch", "allow_terminal"):
            if flag not in columns:
                connection.execute(f"ALTER TABLE shares ADD COLUMN {flag} INTEGER NOT NULL DEFAULT 0")


def create_app(
    backend: TmuxBackend | None = None,
    *,
    password: str | None = None,
    session_secret: str | None = None,
    terminal_factory=None,
    share_db: str | None = None,
    queue_db: str | None = None,
    approvals_db: str | None = None,
    calls_db: str | None = None,
    events_db: str | None = None,
    home_db: str | None = None,
    needs_you_inbox_db: str | None = None,
    push_db: str | None = None,
    push_sender=None,
    remote_store=None,
    remote_runner_factory=None,
    fed_store=None,
    fed_tokens=None,
    policy_store=None,
    password_db: str | None = None,
    plugins_dir: str | None = None,
    plugins: str | None = None,
    plugin_state: str | None = None,
    extension_db: str | None = None,
    rooms_db: str | None = None,
    resend_manager: BackgroundResend | None = None,
) -> FastAPI:
    install_request_id_logging()
    tmux = backend or TmuxBackend()
    # One background retry loop per pane, shared by the chat, share and relay
    # routes (and visible through the transcript polling channel).  Tests pass
    # their own manager to shrink the interval and the cap.
    resend_manager = resend_manager or BackgroundResend()
    configured_password = password if password is not None else os.environ.get("TMUX_WEB_PASSWORD")
    if not configured_password:
        raise RuntimeError("TMUX_WEB_PASSWORD must be set")
    secret = session_secret or os.environ.get("TMUX_WEB_SESSION_SECRET") or secrets.token_hex(32)
    # 直连传输票据：默认由会话密钥派生，所以不配也能用；独立配置便于轮换
    transfer_secret = (os.environ.get("TMUX_WEB_TRANSFER_SECRET")
                       or hashlib.sha256(("transfer:" + secret).encode()).hexdigest()).encode()
    transfer_ledger = transfer_tickets.Ledger()
    # The password can be changed from the console's settings panel; the store keeps a hash and,
    # once it exists, session tokens derive from that hash instead of the environment value.
    # A caller that passes `password` explicitly (the tests do) means "use exactly this": such an app must
    # not pick up the deployment's passwords.json, or a password changed from the UI would break every test.
    password_store = PasswordStore(
        password_db
        if password_db is not None
        else os.environ.get("TMUX_WEB_PASSWORD_DB")
        or (None if password is not None else str(BASE_DIR / "passwords.json"))
    )

    def check_password(candidate: str) -> bool:
        if password_store.encoded():
            return password_store.verify(candidate)
        return hmac.compare_digest(candidate, configured_password)

    def token_seed() -> str:
        return password_store.material() or configured_password

    def expected_token() -> str:
        return session_token(token_seed(), secret)
    api_token = (os.environ.get("TMUX_WEB_API_TOKEN") or "").strip()
    # File transfers are buffered in memory, so both directions are capped.
    # 远端下载现在是流式的，内存不再随文件大小增长：默认放到 512MB，视频之类才下得动
    download_limit = int(os.environ.get("TMUX_WEB_FILE_DOWNLOAD_MAX", str(512 * 1024 * 1024)))
    zip_limit = int(os.environ.get("TMUX_WEB_ZIP_MAX", str(file_browser.DEFAULT_ZIP_BYTES)))
    zip_max_files = int(os.environ.get("TMUX_WEB_ZIP_MAX_FILES", str(file_browser.DEFAULT_ZIP_FILES)))
    upload_limit = int(os.environ.get("TMUX_WEB_FILE_UPLOAD_MAX", str(256 * 1024 * 1024)))
    # 单次（total=0）上传会把整包读进内存，超过这个尺寸就要求走分块协议。
    # 4MB 太严：远端机器上还没升级的 relay 会直接 413，而 tailnet 上 16MB
    # 整包只要几秒。16MB 既保住了"慢链路 / Cloudflare 下必须分块"，也不误伤
    # 老客户端 —— 真正的 CF 保护来自分块本身，不是这个数。
    # 流式下载里「多久没有任何字节」算失败：90s 太长，HTTP 响应会先干等；
    # 25s 足够覆盖慢链路抖动，又能让浏览器早点拿到 503 而不是挂住。
    download_idle = float(os.environ.get("TMUX_WEB_DOWNLOAD_IDLE_SECONDS", "25"))
    single_shot_upload_max = int(
        os.environ.get("TMUX_WEB_SINGLE_UPLOAD_MAX", str(16 * 1024 * 1024)))
    # The screen stream is a firehose for log panes (uvicorn, tail -f, make). Cap
    # how much history it transfers and how often, and trim oversized frames.
    stream_lines = int(os.environ.get("TMUX_WEB_STREAM_LINES", "800"))
    stream_first_lines = max(stream_lines, int(os.environ.get("TMUX_WEB_STREAM_FIRST_LINES", "1500")))
    stream_max_bytes = int(os.environ.get("TMUX_WEB_STREAM_MAX_BYTES", str(192 * 1024)))
    if importlib.util.find_spec("websockets") is None and importlib.util.find_spec("wsproto") is None:
        LOGGER.warning(
            "No WebSocket implementation installed: uvicorn rejects /ws/* with 404. "
            "Install the 'websockets' package (see requirements.txt)."
        )
    make_terminal = terminal_factory or TerminalSession
    jump_max_depth = max(1, int(os.environ.get("TMUX_WEB_JUMP_MAX_DEPTH", "5")))
    remote_hosts = remote_store or RemoteHostStore(
        os.environ.get("TMUX_WEB_HOST_DB", str(BASE_DIR / "remote_hosts.db")),
        os.environ.get("TMUX_WEB_HOST_KEY", str(BASE_DIR / ".remote_hosts.key")),
    )
    make_remote_runner = remote_runner_factory or SSHRunner
    observations = host_history.HostHistory(getattr(remote_hosts, "db_path", None))
    # 联邦：fed_nodes = 我们拉谁的 pane；fed_tokens = 我们发出去的令牌
    fed_db = os.environ.get("TMUX_WEB_FED_DB", str(BASE_DIR / "federation.db"))
    # 测试进程里默认用内存库：federation.db 装的是用户真实接入的子节点，一次测试跑不该
    # 读到它（会让搜索/中继结果多出几台机器），更不该写它。要测真实的库就显式传 fed_store。
    if "unittest" in sys.modules and fed_db != ":memory:":
        fed_db = ":memory:"
    fed_nodes = fed_store or federation.FederationStore(fed_db)
    fed_grants = fed_tokens or federation.FedGrants(fed_db)
    fed_policy = policy_store or federation.FedPolicy(fed_db)
    # Set after the plugins load (below): the agent plugin may offer a
    # runner factory and a per-host status provider. A closure, so routes
    # defined above this line still read the reassigned value at call time.
    agent_status_provider = None

    def runner_for(host: dict, *, prefer_agent: bool = False):
        """Build a runner; a host saved without a pinned key gets pinned on first use."""
        host = dict(host)
        if prefer_agent and agent_status_provider and agent_status_provider(host["id"]).get("agent_online"):
            # Search uses a connected, authenticated agent without changing the saved transport.
            host["transport"] = "agent"
        chain = remote_hosts.jump_chain(host, limit=jump_max_depth)
        if chain:
            host["jump_chain"] = chain
            host["jump"] = chain[0]
        runner = make_remote_runner(host)
        if hasattr(runner, "on_tmux_bin"):
            def remember_tmux(path: str) -> None:
                try:
                    remote_hosts.update_host(host["id"], tmux_path=path)
                except (KeyError, ValueError, OSError):
                    LOGGER.warning("could not persist tmux path for %s", host.get("name") or host.get("id"))
            runner.on_tmux_bin = remember_tmux
        if not (host.get("host_key") or "").strip() and hasattr(runner, "on_host_key"):
            def persist(line: str) -> None:
                try:
                    remote_hosts.update_host(host["id"], host_key=line,
                                             fingerprint=host_key_fingerprint(line))
                except (KeyError, ValueError, OSError):
                    LOGGER.warning("could not pin the host key of %s", host.get("name"), exc_info=True)
            runner.on_host_key = persist
        return runner
    share_db_path = share_db or os.environ.get("TMUX_WEB_SHARE_DB") or str(BASE_DIR / "shares.db")
    share_connection = sqlite3.connect(share_db_path, check_same_thread=False)
    share_connection.row_factory = sqlite3.Row
    share_lock = threading.Lock()
    login_limiter = LoginRateLimiter()
    ensure_share_schema(share_connection)
    # Bots outside TmuxWeb: what agents here ask them waits in a mailbox they collect over HTTP.
    mailbox = bot_mailbox.Mailbox(share_connection, share_lock)
    external_routes = bot_relay.Store(mailbox)
    mailbox_waiters: dict[str, asyncio.Future] = {}
    mailbox_news: dict[str, asyncio.Event] = {}
    def signal_mailbox(name):
        event = mailbox_news.pop(name, None)
        if event:
            event.set()

    mailbox_tasks: set = set()
    mailbox_flushing = asyncio.Lock()
    # Named in each notice so that two servers with a bot of the same name can be told apart.
    mailbox_server = (os.environ.get("TMUX_WEB_BOT_SERVER_NAME") or socket.gethostname()).strip()
    mailbox_outbox_poll = float(os.environ.get("TMUX_WEB_BOT_OUTBOX_POLL") or 20)
    # Production reuses the persisted host credential key. Injected stores may only supply a session secret.
    import_cipher = getattr(remote_hosts, "fernet", None) or Fernet(base64.urlsafe_b64encode(
        hmac.digest(secret.encode(), b"tmuxweb-imported-chat-storage", "sha256")))
    slack = bot_slack.Slack(mailbox, import_cipher)
    # Same rule as rooms/extensions: an app built with an explicit
    # password (the tests) must not adopt the deployment's home.db --
    # a room test creating project "tmuxweb" there polluted the shared
    # file and reddened test_project_rename_and_delete_endpoints in CI.
    home = HomeStore(home_db or os.environ.get("TMUX_WEB_HOME_DB")
                     or (":memory:" if password is not None
                         else str(BASE_DIR / "home.db")))
    # Needs-you inbox (borrow item 7): one row per lighting, own sqlite file
    # next to home.db — the mailbox.py store is agent-to-agent messaging and
    # has no pane/title/resolved columns, so it is not reused (see
    # needs_you_inbox.py for the decision).
    inbox_store = needs_you_inbox.NeedsYouInbox(
        needs_you_inbox_db or os.environ.get("TMUX_WEB_NEEDS_YOU_INBOX_DB")
        or (":memory:" if password is not None
            else str(BASE_DIR / "needs_you_inbox.db")))
    # "正在等"是活着的扫描得出的结论：进程一死就再没人能清它。不收拾的话这些行会
    # 一直挂着 —— 实测见过 135 条 open 对 0 个真正在等的 pane，铃铛就成了狼来了。
    # APNs push registry (native iOS client): own sqlite file next to
    # the inbox; sender is a logged no-op until APNS_* env is set
    # (see push_devices.py). Tests may inject a sender with a fake
    # transport.
    push_store = push_devices.PushDeviceStore(
        push_db or os.environ.get("TMUX_WEB_PUSH_DB")
        or (":memory:" if password is not None
            else str(BASE_DIR / "push_devices.db")))
    push_notifier = push_sender or push_devices.APNsSender(push_store)
    try:
        orphaned = inbox_store.resolve_open("restarted")
        if orphaned:
            logger.info("needs-you inbox: 归档 %d 条上次没清掉的\"正在等\"", orphaned)
    except sqlite3.Error:
        logger.warning("needs-you inbox: 归档失败", exc_info=True)

    mcp_auth_required = os.environ.get("TMUX_WEB_MCP_AUTH", "on").strip().lower() not in {
        "0", "off", "no", "false", "none",
    }
    if not mcp_auth_required:
        logger.warning("MCP endpoint /mcp is unauthenticated (TMUX_WEB_MCP_AUTH=off): "
                       "anyone who can reach this port can drive agent panes")

    app = FastAPI(title="Tmux Web Console", docs_url=None, redoc_url=None, openapi_url=None)
    app.add_middleware(compression.TextCompression)

    @app.middleware("http")
    async def transfer_cors(request: Request, call_next):
        """票据路由 (/t/*) 的 CORS。

        页面在 Cloudflare 域名上，字节发到直连源站，属于跨源；而直连源站拿不到
        控制台的 cookie（不同 host），鉴权全靠票据，所以这里不需要 credentials，
        只要放行方法/头，并让前端能读到 X-Upload-Offset 这类响应头。
        """
        if not request.url.path.startswith("/t/"):
            return await call_next(request)
        origin = request.headers.get("origin", "")
        headers = {
            "Access-Control-Allow-Origin": origin or "*",
            "Access-Control-Allow-Methods": "GET, PUT, HEAD, OPTIONS",
            "Access-Control-Allow-Headers": "Content-Type, X-Requested-With, X-Request-Id",
            "Access-Control-Expose-Headers": "X-Upload-Offset, Content-Length, Content-Disposition, X-Request-Id",
            "Access-Control-Max-Age": "600",
            "Vary": "Origin",
        }
        if request.method == "OPTIONS":
            return Response(status_code=204, headers=headers)
        response = await call_next(request)
        for key, value in headers.items():
            response.headers[key] = value
        return response

    @app.middleware("http")
    async def versioned_asset_cache(request: Request, call_next):
        """A ?v= asset URL is immutable for a year; anything else keeps its own headers.

        The console is used over Cloudflare from places where one round trip costs
        a third of a second or more, so a repeat visit must not re-download every
        script. Only versioned URLs get the long cache: the version changes when
        the bytes do (see ASSET_VERSION in web/index.html and the console bundle
        hash), so a stale immutable copy can never be served under a fresh URL.
        """
        response = await call_next(request)
        if (request.url.path.startswith(("/assets/", "/share-assets/"))
                and response.status_code == 200
                and "v" in request.query_params):
            response.headers["Cache-Control"] = "public, max-age=31536000, immutable"
        return response

    allowed_hosts = {item.strip().lower() for item in
                     os.environ.get("TMUX_WEB_ALLOWED_HOSTS", "").split(",") if item.strip()}
    if allowed_hosts:
        @app.middleware("http")
        async def enforce_allowed_hosts(request: Request, call_next):
            host = (request.headers.get("host") or "").split(":")[0].lower()
            if host and host not in allowed_hosts and not host.startswith(("127.0.0.1", "localhost")):
                return JSONResponse({"detail": "host not allowed"}, status_code=421)
            return await call_next(request)

    trust_proxy = os.environ.get("TMUX_WEB_TRUST_PROXY", "").strip().lower() in {"1", "true", "yes", "on"}

    def client_address(request: Request) -> str:
        """Real client IP; behind Cloudflare/nginx the socket peer is the proxy."""
        if trust_proxy:
            forwarded = request.headers.get("cf-connecting-ip") or ""
            if not forwarded:
                forwarded = (request.headers.get("x-forwarded-for") or "").split(",")[0].strip()
            if forwarded:
                return forwarded
        return request.client.host if request.client else "unknown"

    def login_key(request: Request, scope: str) -> str:
        # rate limit per real client, not per proxy address
        return f"{scope}:{client_address(request)}"

    def secure_cookie(request: Request) -> bool:
        setting = os.environ.get("TMUX_WEB_SECURE_COOKIES", "auto").strip().lower()
        if setting in {"1", "true", "yes", "on"}:
            return True
        if setting in {"0", "false", "no", "off"}:
            return False
        if trust_proxy and (request.headers.get("x-forwarded-proto") or "").lower() == "https":
            return True
        return request.url.scheme == "https"

    def transport_token() -> str:
        """Cookie minted from the general API token (WS transport only).

        Deliberately a different value from the owner cookie: the API
        token is a generic relay credential held by agent panes, so
        exchanging it must not manufacture human-owner authority
        (room grant issuance, pause, settings).  Owner authority comes
        only from the password login cookie (Web and iOS password
        login); token clients keep general API/WS access."""
        return session_token("api-token-transport:" + api_token, secret) \
            if api_token else ""

    def cookie_authenticated(token: str) -> bool:
        if not token:
            return False
        if hmac.compare_digest(token, expected_token()):
            return True
        transport = transport_token()
        return bool(transport) and hmac.compare_digest(token, transport)

    def authenticated(request: Request) -> bool:
        if request.scope.get("tmuxweb.share"):
            # Set only by share_console_call, after it matched the call to the share's grant.
            return True
        token = request.cookies.get(COOKIE_NAME, "")
        if cookie_authenticated(token):
            return True
        if not api_token:
            return False
        # Programmatic access (relay CLI, other agents on other servers) uses a
        # long-lived token instead of the interactive login cookie.
        supplied = request.headers.get("x-tmuxweb-token", "").strip()
        if not supplied:
            header = request.headers.get("authorization", "")
            if header.lower().startswith("bearer "):
                supplied = header[7:].strip()
        return bool(supplied) and hmac.compare_digest(supplied, api_token)

    def require_auth(request: Request) -> None:
        if not authenticated(request):
            raise HTTPException(status_code=401, detail="authentication required")

    def owner_session(request):
        return not request.scope.get("tmuxweb.share") and hmac.compare_digest(
            request.cookies.get(COOKIE_NAME, ""), expected_token())

    from tmuxweb import extensions
    allowed_theme = extensions.install(
        app, require_auth, home, trust_proxy=trust_proxy,
        is_owner=owner_session,
        path=extension_db or (":memory:" if password is not None else
             os.environ.get("TMUX_WEB_EXTENSION_DB") or str(BASE_DIR / "extensions.db")),
        market_url=os.environ.get("TMUX_WEB_MARKET_URL",""),
        public_key=os.environ.get("TMUX_WEB_MARKET_PUBLIC_KEY",""))

    PANE_NUMBER_RE = re.compile(r"^[#@]?(\d{1,5})$")

    def pane_ref_for(number: int) -> str:
        """编号 → 带主机作用域的 pane 引用；没分出去的号就是 404。"""
        pane_id = home.pane_for_number(number)
        if not pane_id:
            raise HTTPException(status_code=404,
                                detail=f"没有 #{number} 这个窗口（编号按首次出现分配，不会回收）")
        return pane_id

    FED_REF_RE = re.compile(r"^@?([a-z][a-z0-9]{1,15})\s*[#:/]\s*(\d{1,5})$")

    def resolve_fed_ref(text: str) -> str | None:
        """`child#12` → `<node_id>~%12`；对端编号由对端自己维护。"""
        match = FED_REF_RE.match((text or "").strip().lower())
        if not match:
            return None
        node = fed_nodes.by_prefix(match.group(1))
        if node is None:
            raise HTTPException(status_code=404, detail=f"没有叫 {match.group(1)} 的子节点")
        wanted = int(match.group(2))
        # 只查已有的 hosts 快照：这里是同步函数，在事件循环里发 HTTP 去问自己会死锁
        # （对端如果是本进程，它要等同一个循环来回应）。快照由侧栏每 20 秒刷新。
        for host in (hosts_snapshot["value"] or {}).get("hosts") or []:
            if host.get("kind") != "fed" or host.get("prefix") != match.group(1):
                continue
            if host.get("status") != "online":
                raise HTTPException(status_code=503,
                                    detail=f"{match.group(1)} 现在连不上：{host.get('error') or 'offline'}")
            for pane in host.get("panes") or []:
                if int(pane.get("number") or 0) == wanted:
                    return pane["id"]
            raise HTTPException(status_code=404, detail=f"{match.group(1)}#{wanted} 不存在")
        raise HTTPException(status_code=404,
                            detail=f"还没有 {match.group(1)} 的 pane 列表（打开控制台让它刷新一次）")

    def resolve_pane_ref(pane_ref: str) -> str:
        """`#12` / `12` / `child#12` 解析成真正的 pane 引用，其他写法原样返回。"""
        text = str(pane_ref or "").strip()
        federated = resolve_fed_ref(text)
        if federated:
            return federated
        match = PANE_NUMBER_RE.match(text)
        return pane_ref_for(int(match.group(1))) if match else text

    def fed_node(host_id: str) -> dict | None:
        """host_id 是联邦节点就返回它（含令牌），否则 None。"""
        if not host_id or host_id == "localhost":
            return None
        try:
            return fed_nodes.get_node(host_id, include_token=True)
        except KeyError:
            return None

    def fed_transport(host_id: str):
        node = fed_node(host_id)
        if node is None:
            return None
        return federation.FedTransport(node)

    def pane_or_404(pane_id: str, *, prefer_agent: bool = False) -> dict:
        pane_id = resolve_pane_ref(pane_id)
        try:
            host_id, actual_pane_id = split_pane_ref(pane_id)
        except ValueError as exc:
            raise HTTPException(status_code=404, detail="invalid pane reference") from exc
        if host_id != "localhost":
            federated = fed_transport(host_id)
            if federated is not None:
                try:
                    return federated.validate_pane(actual_pane_id)
                except federation.FederationAccessError as exc:
                    raise HTTPException(403, "子节点未授权访问该窗格") from exc
                except federation.FederationError as exc:
                    raise HTTPException(503, "子节点暂时无法连接，请稍后重试") from exc
                except RuntimeError as exc:
                    raise HTTPException(status_code=404, detail=str(exc)) from exc
            try:
                host = remote_hosts.get_host(host_id, include_credential=True)
                panes = runner_for(host, prefer_agent=prefer_agent).list_panes()
            except (KeyError, RuntimeError, OSError) as exc:
                raise HTTPException(status_code=503, detail=str(exc)) from exc
            for pane in panes:
                if pane.get("pane_id") == actual_pane_id:
                    return pane
            raise HTTPException(status_code=404, detail="remote pane not found")
        try:
            return tmux.validate_pane(pane_id)
        except TmuxError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc

    def chat_read_target(pane_ref):
        transport, actual = pane_transport(pane_ref)
        if hasattr(transport, "chat_pane"):
            if hasattr(transport, "chat_reader"):
                transport = transport.chat_reader()
            try:
                pane = transport.chat_pane(actual)
            except KeyError as exc:
                raise HTTPException(404, "remote pane not found") from exc
            except TmuxError as exc:
                # The local backend's single-pane lookup: a missing pane is
                # the same 404 pane_or_404 used to answer, not a 503.
                raise HTTPException(404, str(exc)) from exc
            except (RuntimeError, OSError) as exc:
                raise HTTPException(503, str(exc)) from exc
        else:
            pane = pane_or_404(pane_ref)
        return transport, actual, pane

    chat_lookups = {}
    # The running service keeps the record of who read which Chat across restarts.
    # Without it every restart would postpone all sleep decisions by a full idle window.
    chat_attention = hibernation.Attention(path=None if backend is not None or home_db else Path(
        os.environ.get("TMUX_WEB_HOME_DB") or BASE_DIR / "home.db").with_name("sleep-attention.json"))

    sleep_log = sleep_history.SleepHistory(chat_attention.path.with_name("sleep-history.json")
                                           if chat_attention.path else None)
    sleep_inventory = {}
    sleep_wakes = {}

    def wake_observed(pane, transport):
        try:
            reply = transport.wake_sleeping(pane)
            phase = reply.get("phase") if isinstance(reply, dict) else None
            sleep_log.record(pane, phase if phase in ("awake", "restoring", "parking") else "wake_failed")
            return phase
        except Exception:
            sleep_log.record(pane, "wake_failed")
            raise
        finally:
            sleep_log.save()

    def wake_for_chat(pane, transport):
        pid = (pane["id"], pane.get("pane_pid"))
        if not pane.get("sleep_session") or not pid or pid in sleep_wakes:
            return
        async def wake():
            try:
                phase = await asyncio.to_thread(wake_observed, pane, transport)
                if pane.get("sleep_owner") == "hermes":
                    # Verify readiness even if the browser is long-polling unchanged history.
                    for delay in (0.5, 1, 2, 4, 8):
                        if phase not in ("parking", "restoring"):
                            break
                        await asyncio.sleep(delay)
                        phase = await asyncio.to_thread(wake_observed, pane, transport)
            except (ValueError, OSError, RuntimeError, TmuxError, federation.FederationError):
                LOGGER.warning("unable to wake pane %s", pane["id"], exc_info=True)
            finally:
                sleep_wakes.pop(pid, None)
        sleep_wakes[pid] = asyncio.create_task(wake())

    async def lookup_chat_target(pane_id):
        # The transcript and preview open together. Share only in-flight lookups,
        # so the next poll still checks the current pane generation.
        task = chat_lookups.get(pane_id)
        if task is None:
            async def lookup():
                try:
                    return await asyncio.to_thread(chat_read_target, pane_id)
                finally:
                    chat_lookups.pop(pane_id, None)

            task = chat_lookups[pane_id] = asyncio.create_task(lookup())
            task.add_done_callback(lambda done: None if done.cancelled() else done.exception())
        result = await asyncio.shield(task)
        chat_attention.visit(result[2]["id"])
        return result

    def pane_provider(pane: dict) -> str:
        """Same resolution the pane listing uses (process tree first, then command)."""
        if pane.get("host_id") in (None, "localhost") and chat_ipc.available(pane.get("pane_pid"), "kimi"):
            return "kimi"
        if pane.get("host_id") in (None, "localhost") and chat_ipc.available(pane.get("pane_pid"), "claude"):
            return "claude"
        if shared_codex(pane):
            return "codex"
        return (pane.get("provider")
                or transcript_reader.provider_for_pane(
                    pane, local_process_table() if pane.get("host_id") in (None, "localhost") else None)
                or transcript_reader.provider_for_command(pane.get("command")) or "")

    def screen_provider(pane):
        return terminal_selection.provider_hint(pane, pane_provider(pane))

    def pane_transport(pane_ref: str, *, prefer_agent: bool = False):
        pane_ref = resolve_pane_ref(pane_ref)
        try:
            host_id, pane_id = split_pane_ref(pane_ref)
        except ValueError as exc:
            raise HTTPException(status_code=404, detail="invalid pane reference") from exc
        if host_id == "localhost":
            return tmux, pane_id
        federated = fed_transport(host_id)
        if federated is not None:
            return federated, pane_id
        if "~" in pane_id:
            raise HTTPException(404, "invalid nested pane reference")
        try:
            host = remote_hosts.get_host(host_id, include_credential=True)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail="remote host not found") from exc
        return runner_for(host, prefer_agent=prefer_agent), pane_id

    # The background retry loop resolves its pane fresh every round through
    # this, so it never holds a stale runner across a host change.
    resend_manager.bind(pane_transport)

    def relay_address(value):
        match = FED_REF_RE.fullmatch(value.strip().lower())
        if not match or int(match[2]) == 0:
            raise HTTPException(422, "expected a child pane handle such as windows#2")
        node = fed_nodes.by_prefix(match[1])
        if not node or not node["enabled"]:
            raise HTTPException(404, "child node unavailable")
        return node["id"], int(match[2])

    def local_relay_target(number):
        pane_id = home.pane_for_number(number)
        if not pane_id or not re.fullmatch(r"%[0-9]+", pane_id):
            raise HTTPException(404, "no local pane with this number")
        try:
            pane = pane_metadata(tmux.validate_pane(pane_id))
        except TmuxError as exc:
            raise HTTPException(404, "local relay pane unavailable") from exc
        if not pane.get("provider") or not pane.get("pane_pid"):
            raise HTTPException(409, "local relay target requires a running agent and pane PID")
        return pane, f"{pane_id}:{pane['pane_pid']}"

    def numbered_relay_pane(node_id, number):
        node = fed_node(node_id)
        if not node or not node["enabled"]:
            raise HTTPException(404, "child node unavailable")
        try:
            panes = federation.FedTransport(node).list_panes()
        except federation.FederationAccessError as exc:
            raise HTTPException(403, "child denied pane discovery") from exc
        except federation.FederationError as exc:
            raise HTTPException(503, "child pane directory unavailable") from exc
        for pane in panes:
            if str(pane.get("number")) == str(number):
                return pane
        raise HTTPException(404, "pane is no longer in the child directory")

    def chat_ref(value) -> bool:
        """True for a native harness chat (``dsh:<session>`` / ``muse:<session>``)
        while its plugin is on."""
        if not isinstance(value, str):
            return False
        match = re.fullmatch(r"([a-z0-9_-]+):[A-Za-z0-9][A-Za-z0-9_-]{0,127}", value)
        return match is not None and match[1] in manager.chat_providers()

    def chat_loop():
        """Targets are resolved on worker threads; the chat plugins answer on this loop."""
        for plugin in manager.chat_providers().values():
            plugin.loop = asyncio.get_running_loop()

    def relay_ref(value):
        # Called on a worker. Headless clients do not keep a sidebar snapshot warm.
        if FED_REF_RE.fullmatch(value.strip().lower()):
            return numbered_relay_pane(*relay_address(value))["id"]
        return resolve_pane_ref(value)

    def mcp_caller_ref(value):
        try:
            ref = mcp_relay.checked_caller(value)
            if FED_REF_RE.fullmatch(ref.lower()):
                # The child's live directory resolves and validates the numbered handle in one read.
                return relay_ref(ref)
            pane = relay_ref(ref)
            relay_target(pane)
            return pane
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc
        except HTTPException as exc:
            raise HTTPException(exc.status_code, f"caller {ref} 无法确认。{mcp_relay.CALLER_HINT}") from exc

    def relay_target(target: str):
        """Resolve a relay target to (transport, pane_id, pane, host_name)."""
        target = relay_ref(target)
        outside = bot_mailbox.name_of(target)
        if outside:
            bot = mailbox.get(outside)
            if not bot:
                raise HTTPException(404, "没有这个外部机器人")
            # No terminal and no harness: the request waits in its mailbox.
            return None, outside, dict(id=target, provider="bot", command="bot", title=bot["display_name"] or outside), "external"
        if chat_ref(target):
            # A harness chat has no terminal; its plugin delivers the message through the harness.
            return manager.loaded[target.split(":", 1)[0]].relay_target(target)
        try:
            host_id, pane_id = split_pane_ref(target)
        except ValueError as exc:
            raise HTTPException(status_code=404, detail="invalid pane reference") from exc
        if host_id == "localhost":
            try:
                return tmux, pane_id, tmux.validate_pane(pane_id), "localhost"
            except TmuxError as exc:
                raise HTTPException(status_code=404, detail=str(exc)) from exc
        federated = fed_transport(host_id)
        if federated is not None:
            if not federated.node["enabled"]:
                raise HTTPException(404, "child node unavailable")
            try:
                pane = federated.validate_pane(pane_id)
            except federation.FederationAccessError as exc:
                raise HTTPException(403, "child denied pane discovery") from exc
            except federation.FederationError as exc:
                raise HTTPException(503, "child pane directory unavailable") from exc
            except RuntimeError as exc:
                raise HTTPException(404, "child pane unavailable") from exc
            return federated, pane_id, pane, pane.get("prefix") or host_id
        try:
            host = remote_hosts.get_host(host_id, include_credential=True)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail="remote host not found") from exc
        runner = runner_for(host)
        try:
            panes = runner.list_panes()
        except (RuntimeError, OSError) as exc:
            raise HTTPException(status_code=503, detail=str(exc)) from exc
        for pane in panes:
            if pane.get("pane_id") == pane_id:
                return runner, pane_id, pane, host.get("name") or host_id
        raise HTTPException(status_code=404, detail="remote pane not found")

    def relay_hosts(include_fed: bool = True) -> list[tuple[str, str, object, list[dict]]]:
        """Every reachable transport plus its panes, for relay/status discovery.

        ``include_fed=False`` 用在"对外共享"的地方：我们只再分享自己拥有的主机，
        不把借来的子节点转手出去 —— 而且自指节点（把自己当节点加进来）会因此
        变成无限递归。
        """
        found: list[tuple[str, str, object, list[dict]]] = []
        try:
            found.append(("localhost", "localhost", tmux, tmux.list_panes()))
        except TmuxError:
            pass
        for remote in remote_hosts.list_hosts():
            try:
                credentialed = remote_hosts.get_host(remote["id"], include_credential=True)
                runner = runner_for(credentialed)
                found.append((remote["id"], remote.get("name") or remote["id"], runner, runner.list_panes()))
            except (KeyError, RuntimeError, OSError):
                continue
        for node in (fed_nodes.listing() if include_fed else []):
            if not node.get("enabled", True):
                continue
            try:
                full = fed_nodes.get_node(node["id"], include_token=True)
                federated = federation.FedTransport(full)
                found.append((node["id"], node.get("label") or node["prefix"], federated,
                              federated.list_panes()))
            except (KeyError, federation.FederationError, RuntimeError, OSError):
                continue
        return found

    # "Needs you" inbox (borrow item 7): pane_id -> {"signature", "record_id"}
    # for lightings still open. The row is written the first time a pane
    # lights up and resolved when the wait clears; the history outlives the
    # card (see needs_you_inbox.sync_lighting).
    inbox_lit: dict = {}
    inbox_lock = threading.Lock()
    inbox_observed: dict[str, float] = {}
    inbox_screen: set[str] = set()

    def observe_inbox(states, started, *, tail=False):
        # Capture timestamps order a fast tail read and a slow fleet sweep.
        with inbox_lock:
            for state in states:
                key = state["id"]
                prompt = state.get("prompt")
                screen = (prompt or {}).get("source") in ("codex_screen_notice", "codex_command_approval", "cursor_menu_notice", "codex_followup", "codex_tool_permission")
                if (tail or screen or not prompt) and started < inbox_observed.get(key, 0):
                    continue
                if tail and key in inbox_lit and key not in inbox_screen:
                    continue  # Only the native watcher can clear its own request.
                before_record = (inbox_lit.get(key) or {}).get("record_id")
                try:
                    needs_you_inbox.sync_lighting(inbox_store, inbox_lit, [state])
                except (sqlite3.Error, ValueError):
                    LOGGER.warning("needs-you inbox sync failed", exc_info=True)
                    continue
                after_record = (inbox_lit.get(key) or {}).get("record_id")
                if prompt and after_record and after_record != before_record:
                    # New needs-you lighting: wake registered phones.
                    # Fire-and-forget thread — APNs latency must not
                    # stall the sweep; the inbox row is the record.
                    title = str(state.get("title") or prompt.get("title") or "")
                    summary = needs_you_inbox.menu_summary(prompt)
                    threading.Thread(
                        target=push_notifier.notify_needs_you,
                        kwargs={"title": title, "summary": summary,
                                "pane_id": key},
                        daemon=True).start()
                inbox_observed[key] = max(started, inbox_observed.get(key, 0))
                if screen:
                    inbox_screen.add(key)
                else:
                    inbox_screen.discard(key)
            if not tail:
                present = {state["id"] for state in states}
                for key in set(inbox_observed) - present - inbox_lit.keys():
                    if inbox_observed[key] < started:
                        del inbox_observed[key]

    # Last sweep's per-phase seconds (capture / needs_input / describe),
    # for the log line: the total alone never says which phase is slow.
    pane_state_phases: dict = {}

    menu_samples = RecentMenuSamples()
    position_secret = hashlib.sha256(("terminal-position:" + secret).encode()).digest()

    def owner_menu(transport, actual, pane, owner_ref, allow_navigation):
        capture = getattr(transport, "cursor_frame", None)
        pid = pane.get("pane_pid")
        if not capture or not pid:
            return None
        provider = screen_provider(pane)
        if not provider:
            return None
        if hasattr(transport, "inspect_position"):
            # The owning host can bind the ticket to the actual foreground group.
            evidence = transport.inspect_position(actual, pid, provider)
        elif hasattr(transport, "position_key") or hasattr(transport, "position_menu"):
            evidence = terminal_selection.sample(lambda: capture(actual), actual, pid, provider,
                                                 owner=isinstance(transport, TmuxBackend))
        else:
            notice = agent_prompts.cursor_menu_notice(capture(actual), actual, pid)
            if not notice:
                return None
            return {"question": notice["hint"], "choices": notice["choices"], "selected": notice["selected"]}
        notice = terminal_selection.from_evidence(evidence, True)
        if not notice:
            return None
        nav = notice.get("navigation")
        if nav and allow_navigation:
            evidence["navigation"]["snapshot"] = terminal_selection.ticket(position_secret, owner_ref, nav["state"])
        else:
            evidence.pop("navigation", None)
        return evidence

    def cursor_notice(transport, actual, pane, text, owner_ref):
        foreground = terminal_selection.provider_hint(pane, "")
        if not terminal_selection.possible(text, foreground):
            return None
        try:
            # Preserve SGR: in some TUIs only the selected row's color changes.
            visible = text[-32768:].rsplit("\n", 40)[-40:]
            signature = hashlib.blake2s("\n".join(visible).encode(), digest_size=16).hexdigest()
            if isinstance(transport, federation.FedTransport):
                caps = pane.get("capabilities") or {}
                if not caps.get("cursor_menu"):
                    return None
                writable = caps.get("position") is True
                evidence = transport.client.cursor_menu(actual, signature if writable else "")
                return terminal_selection.from_evidence(evidence, writable)
            key = (owner_ref, pane.get("pane_pid"), pane.get("command"), signature)
            return menu_samples.read(key, lambda: terminal_selection.from_evidence(
                owner_menu(transport, actual, pane, owner_ref, True), True))
        except (TmuxError, RuntimeError, OSError, ValueError, subprocess.SubprocessError, federation.FederationError):
            LOGGER.debug("cursor snapshot unavailable for %s", actual, exc_info=True)
            return None

    def collect_pane_states() -> list[dict]:
        # Reuse the pane list /api/hosts just probed (the console and the board poll
        # it) instead of listing every host's panes again: the sweep only needs the
        # screens, one batched capture per host.
        sweep_t0 = time.monotonic()
        jobs = []
        snapshot = hosts_snapshot["value"]
        if snapshot and (time.time() - hosts_snapshot["at"]) < 15:
            for host in snapshot.get("hosts") or []:
                host_id = str(host.get("id") or "")
                panes = host.get("panes") or []
                if not panes or host.get("status") == "offline":
                    continue
                if host_id == "localhost":
                    transport = tmux
                elif fed_node(host_id) is not None:
                    # 子节点也是"一台主机"：它没有 SSH 凭据，走联邦 transport
                    try:
                        transport = fed_transport(host_id)
                    except (federation.FederationError, KeyError, RuntimeError, OSError):
                        continue
                else:
                    try:
                        transport = runner_for(remote_hosts.get_host(host_id, include_credential=True))
                    except (KeyError, RuntimeError, OSError, ValueError):
                        continue
                for pane in panes:
                    jobs.append((host_id, host.get("name") or host_id, transport, pane))
        else:
            for host_id, host_name, transport, panes in relay_hosts():
                for pane in panes:
                    jobs.append((host_id, host_name, transport, pane))
        if not jobs:
            return []

        sweep_timeout = int(os.environ.get("TMUX_WEB_STATE_CAPTURE_TIMEOUT", "8"))
        for _, _, transport, _pane in jobs:
            if hasattr(transport, "capture_timeout"):
                transport.capture_timeout = sweep_timeout

        # One round trip per host: the tail text is classified locally
        # afterwards, and the session-file verdict comes back in the same
        # packet. Agent transports send capture + status as one batch;
        # anything without capture_and_status_many runs the same two
        # calls as before, one each. Both calls also carry the needs-you
        # decision point (turn ended, or a tool call outstanding) in the
        # same packet — no second round trip per host per sweep.
        captured: dict[int, dict] = {}
        native: dict[str, str] = {}
        def grab_both(group):
            key, transport, host_id, pane_ids, panes, status_ids = group
            try:
                both = getattr(transport, "capture_and_status_many", None)
                if both is not None:
                    result = both(pane_ids, 40, status_ids=status_ids, panes=panes)
                    texts, states = result[0], result[1]
                else:
                    texts = transport.capture_many(pane_ids, 40, panes=panes)
                    verdicts = getattr(transport, "verdicts_many", None)
                    if status_ids and verdicts is not None:
                        states, _ = verdicts(status_ids)
                    else:
                        states = (transport.status_many(status_ids)
                                  if status_ids and hasattr(transport, "status_many") else {})
            except Exception:  # noqa: BLE001 - fall back to per-pane captures
                return key, {}, []
            # host-scoped: "%8" exists on several hosts and means a different pane
            scoped = lambda mapping: [
                (f"{host_id}~{pane_id}" if "~" not in str(pane_id) else str(pane_id), value)
                for pane_id, value in mapping.items()]
            return key, texts, scoped(states)
        groups: dict[int, tuple] = {}
        for job in jobs:
            host_id, _, transport, pane = job
            actual = pane.get("pane_id") or pane["id"]
            entry = groups.setdefault(
                id(transport), (id(transport), transport, host_id, [], {}, []))
            entry[3].append(actual)
            entry[4][actual] = pane
            provider = pane.get("provider") or transcript_reader.provider_for_command(pane.get("command"))
            if (host_id != "localhost" and provider
                    and (hasattr(transport, "status_many") or hasattr(transport, "verdicts_many"))):
                entry[5].append(actual)
        with ThreadPoolExecutor(max_workers=max(1, min(8, len(groups) or 1))) as pool:
            for index, texts, listing in pool.map(grab_both, list(groups.values())):
                captured[index] = texts
                for key, state in listing:
                    native[key] = state
        phases: dict = {"capture": time.monotonic() - sweep_t0}

        # Host watcher (agent 1.1+): one extra batch per agent host per
        # sweep, asking the on-host watcher which panes are waiting.
        # Duck-typed — SSH-only and federation transports have no
        # needs_input_many and are simply not asked; an agent that does
        # not know the op answers {} (see transport.py). Fail closed:
        # any failure here leaves the server gate as the fallback.
        # The per-host calls run in parallel: serially they cost the sum
        # of the watcher latencies (one slow host held the whole sweep);
        # each call is independent, so the wall time is the slowest host.
        agent_waiting: dict[str, dict] = {}

        def ask_host(group):
            _key, transport, host_id, _pane_ids, panes, _status_ids = group
            ask = getattr(transport, "needs_input_many", None)
            if ask is None:
                return host_id, {}
            try:
                waiting = ask([_pane_needs_input_descriptor(pane)
                               for pane in panes.values()], timeout=10)
            except Exception:  # noqa: BLE001 - no agent signal, not a failure
                return host_id, {}
            return host_id, waiting or {}

        agent_groups = [group for group in groups.values()
                        if getattr(group[1], "needs_input_many", None) is not None]
        if agent_groups:
            with ThreadPoolExecutor(max_workers=len(agent_groups)) as pool:
                for host_id, waiting in pool.map(ask_host, agent_groups):
                    for pane_id, entry in waiting.items():
                        if isinstance(entry, dict):
                            agent_waiting[f"{host_id}~{pane_id}"] = entry
        phases["needs"] = time.monotonic() - sweep_t0 - phases["capture"]

        # Ask each agent's own session file whether its turn is running: the screen lies
        # (a status bar saying "thinking: high" is a model setting, a TUI redraws while
        # idle) while the session file records the turn boundary. Remote verdicts
        # already came back with the captures above; only localhost is probed here.
        # A turn boundary affects busy/idle display. Only a native wait can open a card.
        local_agents = [job[3] for job in jobs
                        if job[0] == "localhost"
                        and (job[3].get("provider")
                             or transcript_reader.provider_for_command(job[3].get("command")))]
        if local_agents:
            def probe_local():
                out = []
                for pane in local_agents:
                    provider = pane.get("provider") or transcript_reader.provider_for_command(pane.get("command"))
                    try:
                        turn = {}
                        state = agent_status.status_for_pane(
                            provider, pane.get("path", ""), pane.get("title", ""), turn=turn,
                            **bot_home.status_options(pane))
                    except Exception:  # noqa: BLE001
                        continue
                    out.append((pane["id"], state, turn))
                return out
        else:
            def probe_local():
                return []

        turns = {}
        for key, state, turn in probe_local():
            turns[key] = turn
            if state in (agent_status.BUSY, agent_status.IDLE):
                native[key] = state

        busy_window = float(os.environ.get("TMUX_WEB_ACTIVITY_BUSY_SECONDS", "3"))
        now = time.time()


        def describe(job):
            host_id, host_name, transport, pane = job
            provider = pane.get("provider") or transcript_reader.provider_for_command(pane.get("command"))
            actual_pane_id = pane.get("pane_id") or pane["id"]
            text = captured.get(id(transport), {}).get(actual_pane_id)
            activity = pane.get("activity") or 0
            age = (now - activity) if activity else None
            surface = native.get(pane["id"])
            if isinstance(transport, federation.FedTransport):
                surface = pane.get("turn_status")
            if surface in (agent_status.BUSY, agent_status.IDLE):
                status, source = surface, "session"
            elif not provider and relay.at_shell_prompt(pane.get("command"), text):
                status, source = "idle", "screen"
            elif age is not None and age <= busy_window:
                status, source = "busy", "activity"
            elif text is not None:
                try:
                    status, source = relay.classify(text), "screen"
                except Exception:  # noqa: BLE001
                    status, source = "unknown", "screen"
            else:
                try:
                    state = relay.inspect(transport, actual_pane_id, provider, lines=40, pane=pane)
                    status, source = state["status"], "screen"
                except Exception:  # noqa: BLE001 - one slow or dead pane must not fail the sweep
                    status, source = "unknown", "screen"
            target = pane.get("target") or ""
            agent_entry = _merge_agent_waiting(agent_waiting, host_id, actual_pane_id) or {}
            agent_source = _agent_waiting_source(agent_entry)
            gated_prompt = native_interaction(dict(pane, provider=provider), text,
                                              agent_entry.get("notices") or [])
            if not gated_prompt and terminal_selection.provider_hint(pane, provider):
                gated_prompt = cursor_notice(transport, actual_pane_id, pane, text, pane["id"])
            owner = pane.get("pane_pid") or pane.get("turn_owner")
            report = script_report(pane.get("script_signal"), owner)
            if report and not gated_prompt:
                status = "busy" if report["state"] == "working" else "idle"
                source = "script"
                if report["state"] in ("blocked", "error"):
                    gated_prompt = {"kind": "notice", "source": "script_status", "read_only": True,
                                    "title": "脚本报告错误" if report["state"] == "error" else "脚本请求人工处理",
                                    "hint": "打开当前会话查看详情",
                                    "options": [], "revision": str(report["at"])}
            return {"id": pane["id"], "pane_id": actual_pane_id, "host_id": host_id,
                    "host_name": host_name, "target": target, "provider": provider, "pane_pid": pane.get("pane_pid") or pane.get("turn_owner"),
                    "script_done_at": report["at"] if report and report["state"] == "done" and source == "script" else None,
                    "turn": turns.get(pane["id"]) or pane.get("turn_record"),
                    "status": status, "status_source": source, "activity_age": age,
                    "needs_input": gated_prompt is not None,
                    # A screen hint can schedule a native lookup. It never supplies form content.
                    "native_probe": provider == "hermes" and any(marker in (text or "") for marker in
                        ("↑/↓", "Enter to lock", "needs your input", "允许这一次", "approve once")),
                    "agent_waiting": agent_source,
                    # Only a gated prompt ever leaves the server: an ungated
                    # parse is not shipped, so no client can render it as a
                    # "needs you" card on parsing alone.
                    "prompt": gated_prompt,
                    "title": pane.get("title", ""), "path": pane.get("path", ""),
                    "session": target.split(":")[0] if target else "",
                    "window": pane.get("window_name") or target}

        workers = max(4, min(32, int(os.environ.get("TMUX_WEB_STATE_WORKERS", "24"))))
        with ThreadPoolExecutor(max_workers=workers) as pool:
            states = list(pool.map(describe, jobs))
        phases["describe"] = time.monotonic() - sweep_t0 - phases["capture"] - phases["needs"]
        pane_state_phases.update(phases)
        # A lighting is history, not just a card: record the first sighting,
        # resolve it when the wait clears. A failed write must never fail the
        # sweep — the card is the live signal, the inbox is only history.
        observe_inbox([state for state, job in zip(states, jobs)
                       if state["prompt"] or captured.get(id(job[2]), {}).get(state["pane_id"]) is not None],
                      sweep_t0)
        # 编号在这里统一带上：relay / 主页 / MCP 拿到的 peer 都自带 #N
        try:
            numbers = home.ensure_numbers([pane["id"] for _, _, transport, pane in jobs
                                           if not isinstance(transport, federation.FedTransport)])
        except (sqlite3.Error, ValueError):
            numbers = {}
        for state, (_, _, transport, pane) in zip(states, jobs):
            child = isinstance(transport, federation.FedTransport)
            number = pane.get("number") if child else numbers.get(state["id"])
            if type(number) is int and 0 < number <= 99999:
                state["number"] = number
                state["handle"] = f"{transport.prefix if child else ''}#{number}"
            if pane.get("search_aliases"):
                state["search_aliases"] = list(pane["search_aliases"])
        return states

    # ``collect_pane_states`` inspects every pane on every host; the console polls
    # it every 9s and the Home board needs it for its counters. Cache it briefly and
    # refresh in the background so a page load never pays for the whole sweep.
    pane_state_cache: dict = {"at": 0.0, "states": []}
    pane_state_lock = threading.Lock()
    pane_state_busy = {"flag": False}
    # The last sweep that finished, for the adaptive interval below.
    pane_state_last: dict = {"finished_at": 0.0, "duration": 0.0}
    # The in-flight sweep's completion event: waiters join it instead of each
    # waiting on a private event that nobody ever sets.
    pane_state_event: dict = {"event": None}

    def _refresh_pane_states() -> None:
        started_at = time.time()
        try:
            states = collect_pane_states()
            try:
                inbox_store.turn_completions(pane_state_cache["states"], states)
            except sqlite3.Error:
                LOGGER.warning("could not update completed turns", exc_info=True)
            elapsed = time.time() - started_at
            with pane_state_lock:
                pane_state_cache.update({"at": time.time(), "states": states})
                pane_state_last.update({"finished_at": time.time(), "duration": elapsed})
            log = LOGGER.warning if elapsed > 3 else LOGGER.info
            phases = pane_state_phases
            log("pane state sweep: %d panes in %.1fs (capture %.1fs, needs %.1fs, describe %.1fs)",
                len(states), elapsed,
                phases.get("capture", 0.0), phases.get("needs", 0.0),
                phases.get("describe", 0.0))
        except Exception:  # noqa: BLE001 - a failed sweep must never kill the poller
            LOGGER.warning("pane state sweep failed after %.1fs", time.time() - started_at, exc_info=True)

    def pane_states_cached(wait: float = 3.0, ttl: float = 30.0, stale_ok: bool = False) -> list[dict]:
        """Last known pane states, refreshed once they are older than ``ttl``.

        ``wait`` bounds how long a caller blocks for a fresh sweep; a warm cache
        returns at once and a cold one returns whatever is already there after
        the deadline, while the sweep keeps running in the background.

        With ``stale_ok`` a stale but non-empty cache answers at once (the sweep
        refreshes behind it); only a cold cache waits, up to ``wait``. That is
        what /api/panes/status wants: the sweep takes seconds on a many-pane
        host, so waiting for it made every status poll cost the full deadline.

        A sweep also backs off after a slow one: no new sweep starts until at
        least ``TMUX_WEB_SWEEP_MIN_INTERVAL`` (default 60s) or twice the last
        sweep's duration (``TMUX_WEB_SWEEP_BACKOFF_FACTOR``, default 2) has
        passed since the last one finished. A 24s sweep used to re-run 30s
        later, so the tmux servers never idled and user ops queued behind
        sweep commands; freshness drops instead — performance first.
        """
        def refresh(event: threading.Event) -> None:
            try:
                _refresh_pane_states()
            finally:
                with pane_state_lock:
                    pane_state_busy["flag"] = False
                    event.set()

        with pane_state_lock:
            now = time.time()
            states = pane_state_cache["states"]
            if now - pane_state_cache["at"] < ttl:
                return states
            finished_at = pane_state_last["finished_at"]
            if finished_at:
                min_interval = max(
                    float(os.environ.get("TMUX_WEB_SWEEP_MIN_INTERVAL", "60")),
                    float(os.environ.get("TMUX_WEB_SWEEP_BACKOFF_FACTOR", "2"))
                    * pane_state_last["duration"])
                if now - finished_at < min_interval:
                    return states
            should_start = not pane_state_busy["flag"]
            if should_start:
                pane_state_busy["flag"] = True
                event = threading.Event()
                pane_state_event["event"] = event
            else:
                event = pane_state_event["event"]
        if should_start:
            threading.Thread(target=refresh, args=(event,), daemon=True).start()
        if stale_ok and states:
            # Answer from the cache at once; the sweep refreshes behind us.
            return states
        if event is not None:
            event.wait(max(0.0, wait))
        with pane_state_lock:
            return pane_state_cache["states"]

    hosts_snapshot: dict = {"at": 0.0, "value": None,
                            # 30s: the sidebar/console poll /api/hosts every 20s, so a
                            # 30s TTL (1.5x the poll interval) means a refresh at
                            # roughly every other poll instead of every poll, while
                            # pane lists, titles and host online state lag at most
                            # one TTL. A cold re-probe costs the slowest host's
                            # list_panes (1.3-7.7s live); a warm snapshot answers
                            # in ~10ms. Same freshness class as the 30s pane-state
                            # cache and close to the 25s home-entry TTL. ?refresh=1
                            # and per-host refresh still force a re-probe.
                            "ttl": float(os.environ.get("TMUX_WEB_HOSTS_TTL", "30")),
                            # Bumped on every snapshot write (full sweep,
                            # single-host refresh, created-pane publish), so
                            # the merged-body cache below can tell a pane/host
                            # change from a mere chat_sessions drift.
                            "revision": 0,
                            "task": None}
    # Reuse provider catalogs briefly for conditional requests only.
    # Plain GET and explicit refresh always merge the latest catalogs.
    hosts_merged: dict = {"revision": -1, "at": 0.0, "body": b"", "etag": "",
                          "ttl": float(os.environ.get("TMUX_WEB_HOSTS_MERGED_TTL", "2"))}
    relay_log: deque[dict] = deque(maxlen=100)
    relay_locks: dict[str, asyncio.Lock] = {}
    relay_late_watchers: set[asyncio.Task] = set()

    def get_share(slug: str, *, include_bot=False):
        with share_lock:
            row = share_connection.execute("SELECT * FROM shares WHERE slug = ?", (slug,)).fetchone()
        if row is None or (row["bot_id"] and not include_bot):
            raise HTTPException(status_code=404, detail="share not found")
        if row["revoked_at"] is not None or row["expires_at"] <= time.time():
            raise HTTPException(status_code=410, detail="share expired or revoked")
        return row

    def share_cookie_name(slug: str) -> str:
        return "tmux_share_" + hashlib.sha256(slug.encode()).hexdigest()[:16]

    def share_access_token(row) -> str:
        value = f"{row['id']}:{row['expires_at']}:{row['password_hash'] or ''}"
        return hmac.new(secret.encode(), value.encode(), hashlib.sha256).hexdigest()

    def require_share_access(request: Request, row) -> None:
        if not row["password_hash"]:
            return
        token = request.cookies.get(share_cookie_name(row["slug"]), "")
        if not hmac.compare_digest(token, share_access_token(row)):
            raise HTTPException(status_code=401, detail="share password required")

    def muse_share_info(row):
        """Synthetic pane for a shared Muse chat, or None if not muse/gone.

        Share adaptation (0.130.0): snapshot = the plugin message store,
        input = submit; allow_terminal/allow_model_switch are forced off
        at creation, so no terminal/model surface ever renders."""
        if row["provider"] != "muse" or not str(row["pane_id"]).startswith("muse:"):
            return None
        plugin = manager.loaded.get("muse") if manager.is_enabled("muse") else None
        if plugin is None:
            return None
        return plugin.session_info(str(row["pane_id"])[5:])

    def validate_shared_session(row) -> dict:
        if row["provider"] == "muse":
            info = muse_share_info(row)
            if info is None or info["session_id"] != row["session_id"]:
                raise HTTPException(status_code=409, detail="shared session is unavailable")
            return info
        if not row["session_id"]:
            # screen shares follow the pane itself, not a provider session
            return pane_or_404(row["pane_id"])
        try:
            transport, actual_pane_id = pane_transport(row["pane_id"])
            pane = pane_or_404(row["pane_id"])
            data = transport.transcript(actual_pane_id, 1, pane=pane)
        except (HTTPException, TmuxError, RuntimeError, OSError, ValueError, federation.FederationError) as exc:
            raise HTTPException(status_code=409, detail="shared session is unavailable") from exc
        if str(data.get("session_id")) != row["session_id"]:
            raise HTTPException(status_code=409, detail="shared pane no longer points to the original session")
        return pane

    def login_redirect(request: Request) -> RedirectResponse:
        """Send an anonymous visitor to /login and come back to exactly this page."""
        target = request.url.path + (("?" + request.url.query) if request.url.query else "")
        return RedirectResponse(f"/login?next={quote(target, safe='/')}", status_code=303)

    @app.get("/preview", response_class=HTMLResponse)
    async def preview_page(request: Request):
        """Full chat view for one pane; /home opens it in a drawer (desktop) or directly (mobile)."""
        if not authenticated(request):
            return login_redirect(request)
        return FileResponse(WEB_DIR / "preview.html", media_type="text/html",
                            headers={"Cache-Control": "no-store"})

    @app.get("/home", response_class=HTMLResponse)
    async def home_page(request: Request):
        if not authenticated(request):
            return login_redirect(request)
        return HTMLResponse(sidebar_page("home.html", "/home"),
                            headers={"Cache-Control": "no-store"})

    @app.get("/term", response_class=HTMLResponse)
    async def term_page(request: Request):
        """One bare terminal (xterm + PTY), used as a /grid cell and on its own."""
        if not authenticated(request):
            return login_redirect(request)
        if request.query_params.get("pane", "").startswith(("dsh:", "muse:", "workbuddy:")):
            return RedirectResponse("/?pane=" + urllib.parse.quote(request.query_params["pane"], safe="") + "&mode=chat")
        return FileResponse(WEB_DIR / "term.html", media_type="text/html",
                            headers={"Cache-Control": "no-store"})

    @app.get("/grid", response_class=HTMLResponse)
    async def grid_page(request: Request):
        """Several conversations side by side; each cell is an embedded preview."""
        if not authenticated(request):
            return login_redirect(request)
        return HTMLResponse(sidebar_page("grid.html", "/grid"),
                            headers={"Cache-Control": "no-store"})

    def login_markup(target: str, error: str = "") -> str:
        markup = (WEB_DIR / "login.html").read_text()
        markup = markup.replace("<!--NEXT-->", f'<input type="hidden" name="next" value="{escape(target, quote=True)}">')
        return markup.replace("<!--ERROR-->", f'<p class="error" role="alert">{error}</p>' if error else "")

    @app.get("/login", response_class=HTMLResponse)
    async def login_page(request: Request):
        target = safe_next_url(request.query_params.get("next", "/"))
        if authenticated(request):
            return RedirectResponse(target, status_code=303)
        return HTMLResponse(login_markup(target), headers={"Cache-Control": "no-store"})

    @app.post("/login")
    async def login(request: Request):
        rate_key = login_key(request, "admin")
        login_limiter.check(rate_key)
        body = (await request.body()).decode(errors="replace")
        fields = parse_qs(body)
        supplied = fields.get("password", [""])[0]
        target = safe_next_url(fields.get("next", ["/"])[0])
        if not check_password(supplied):
            login_limiter.fail(rate_key)
            return HTMLResponse(
                login_markup(target, error="密码错误"), status_code=401
            )
        login_limiter.success(rate_key)
        response = RedirectResponse(target, status_code=303)
        response.set_cookie(
            COOKIE_NAME,
            expected_token(),
            httponly=True,
            samesite="strict",
            secure=secure_cookie(request),
            max_age=60 * 60 * 24 * 7,
            path="/",
        )
        theme = home.get_prefs().get("theme", "")
        if theme and allowed_theme(theme):
            # the account's theme travels in a readable cookie so the next page paints in it immediately
            response.set_cookie(THEME_COOKIE, theme, samesite="lax", max_age=60 * 60 * 24 * 365, path="/")
        return response

    @app.get("/api/version")
    async def server_version(request: Request):
        """The deployed server version, for the console's new-version toast.

        Borrowed from Open WebUI (svelte.config.js pollInterval: 60000 +
        src/routes/+layout.svelte:111): the client polls the version and
        notices a redeploy by itself. The response must never be cached —
        Cloudflare included — or the poll keeps seeing the old version:
        no-cache forces revalidation, no-store forbids storing it at all.
        Same-version polls are cheap (a ~30 byte JSON body, no tmux call),
        so the console checks on its existing 20s pane-list rhythm.
        """
        require_auth(request)
        return JSONResponse({"version": SERVER_VERSION, "release": RELEASE_VERSION},
                            headers={"Cache-Control": "no-cache, no-store, must-revalidate"})

    @app.get("/api/pane-projects")
    async def pane_projects(request: Request):
        require_auth(request)
        return await asyncio.to_thread(home.project_snapshot)

    def project_name(value):
        if not isinstance(value, str) or not value.strip() or len(value) > 64 or any(ord(c) < 32 for c in value):
            raise HTTPException(422, "项目名须为 1 到 64 个字符")
        return value.strip()

    @app.post("/api/pane-projects")
    async def create_project(request: Request, payload: dict):
        require_auth(request)
        return await asyncio.to_thread(home.create_project, project_name(payload.get("project")))

    # Rename/delete carry the name in the body, not the path:
    # project names may contain "/" (project_name only bars
    # control chars), which a path segment cannot carry even
    # percent-encoded. The iOS client falls back to member
    # migration when an older server 404s these routes; the
    # 404 detail below ("项目不存在") is how it tells a missing
    # route from a missing project, so keep that wording.
    @app.patch("/api/pane-projects")
    async def rename_project(request: Request, payload: dict):
        require_auth(request)
        old = project_name(payload.get("from"))
        new = project_name(payload.get("to"))
        try:
            return await asyncio.to_thread(home.rename_project, old, new)
        except KeyError as exc:
            raise HTTPException(404, f"项目不存在：{exc.args[0]}") from exc
        except ValueError as exc:
            raise HTTPException(409, str(exc)) from exc

    @app.delete("/api/pane-projects")
    async def delete_project(request: Request, payload: dict):
        require_auth(request)
        name = project_name(payload.get("project"))
        try:
            return await asyncio.to_thread(home.delete_project, name)
        except KeyError as exc:
            raise HTTPException(404, f"项目不存在：{exc.args[0]}") from exc

    async def edit_memberships(target, add, remove):
        if not isinstance(add, list) or not isinstance(remove, list):
            raise HTTPException(422, "add 和 remove 必须是项目名列表")
        add, remove = {project_name(n) for n in add}, {project_name(n) for n in remove}
        if add & remove:
            raise HTTPException(422, "同一项目不能同时加入和移出")
        pane_id = await asyncio.to_thread(resolve_pane_ref, target)
        if add:
            pane = await asyncio.to_thread(pane_or_404, pane_id)
            pane_id = pane["id"]
        else:
            # Removal works even after the pane closes or a host goes offline.
            try:
                split_pane_ref(pane_id)
            except ValueError:
                raise HTTPException(422, "无效的窗格编号")
        try:
            return await asyncio.to_thread(home.update_memberships, pane_id, add, remove)
        except KeyError as exc:
            raise HTTPException(404, f"项目不存在：{exc.args[0]}") from exc

    @app.patch("/api/panes/{pane_id}/projects")
    async def change_pane_projects(request: Request, pane_id: str, payload: dict):
        require_auth(request)
        return await edit_memberships(pane_id, payload.get("add", []), payload.get("remove", []))

    @app.put("/api/panes/{pane_id}/project")
    async def assign_project(request: Request, pane_id: str, payload: dict):
        require_auth(request)
        name = payload.get("project")
        if not isinstance(name, str) or len(name) > 64 or any(ord(c) < 32 for c in name):
            raise HTTPException(422, "项目名最多 64 个字符")
        pane_id = resolve_pane_ref(pane_id)
        pane = await asyncio.to_thread(pane_or_404, pane_id)
        await asyncio.to_thread(home.assign_project, pane["id"], name.strip())
        return {"pane": pane["id"], "project": name.strip()}

    @app.get("/api/workspace/tabs")
    async def read_workspace_tabs(request: Request):
        require_auth(request)
        return await asyncio.to_thread(home.workspace_tabs)

    @app.patch("/api/workspace/tabs")
    async def change_workspace_tabs(request: Request, payload: dict):
        require_auth(request)
        seed, changes = payload.get("seed", []), payload.get("changes", [])
        def pane_id(value):
            return isinstance(value, str) and 0 < len(value) <= 256 and value.isprintable()
        def pane_list(value):
            return isinstance(value, list) and len(value) <= 10 and all(map(pane_id, value))
        if not pane_list(seed) or not isinstance(changes, list) or len(changes)>32:
            raise HTTPException(422, "无效的会话分页")
        for change in changes:
            if not isinstance(change, dict) or not isinstance(change.get("key"), str) or not re.fullmatch(r"[0-9a-f]{32}", change["key"]):
                raise HTTPException(422, "无效的分页操作")
            if not ((set(change)=={"key","visit"} and pane_id(change["visit"])) or
                    (set(change)=={"key","remove"} and pane_list(change["remove"]))):
                raise HTTPException(422, "无效的分页操作")
        return await asyncio.to_thread(home.workspace_tabs, seed, changes)

    @app.get("/api/prefs")
    async def read_prefs(request: Request):
        require_auth(request)
        prefs = home.get_prefs()
        if "prompt_card" in prefs:
            prefs["prompt_card"] = "off"
        if "theme" in prefs and not allowed_theme(prefs["theme"]):
            prefs["theme"] = "orca"
        result = {"prefs": prefs, "harness_catalog": interface_modes.catalog()}
        if owner_session(request) and app.state.extensions is not None:
            result["extensions"] = app.state.extensions.catalog()
        return result

    @app.put("/api/prefs")
    async def write_prefs(request: Request):
        """UI preferences that follow the account (theme today), so every device shows the same console."""
        require_auth(request)
        try:
            payload = await request.json()
        except (ValueError, UnicodeDecodeError):
            raise HTTPException(status_code=400, detail="invalid JSON") from None
        if not isinstance(payload, dict):
            raise HTTPException(status_code=400, detail="expected an object of preferences")
        allowed = {"theme", "layout", "sidebar", "preview", "prompt_card", "transfer", "manual_inspect", "interface_defaults"}
        # preview = 侧栏悬停预览的延迟（off 关闭；1/2/3 秒）
        # Older clients still PUT prompt_card. This legacy screen poll is always off.
        # transfer = 下载文件时要不要把字节改走直连源站（off 就一律走当前页面/CF）
        # layout = 控制台布局；窄屏/宽屏专用的布局在不适用的设备上由页面退回经典
        choices = {"layout": {"auto", "classic", "compact", "workbench"}, "sidebar": {"pane", "none"}, "preview": {"off", "1", "2", "3"},
                   "prompt_card": {"off", "on"}, "transfer": {"off", "on"}, "manual_inspect": {"off", "on"}}
        if "theme" in payload and (not isinstance(payload["theme"],str) or not allowed_theme(payload["theme"])):
            raise HTTPException(400, "未知或已停用的主题")
        saved = home.get_prefs()
        for key, value in payload.items():
            if key not in allowed:
                raise HTTPException(status_code=400, detail=f"unknown preference {key}")
            if not isinstance(value, str) or not value.strip():
                raise HTTPException(status_code=400, detail=f"preference {key} must be a non-empty string")
            if key == "interface_defaults":
                try:
                    value = interface_modes.validate_defaults(value)
                except ValueError as exc:
                    raise HTTPException(status_code=400, detail=str(exc)) from None
            if key in choices and value not in choices[key]:
                raise HTTPException(status_code=400,
                                    detail=f"preference {key} must be one of {sorted(choices[key])}")
            saved = home.set_pref(key, "off" if key == "prompt_card" else value)
        if "prompt_card" in saved:
            saved["prompt_card"] = "off"
        response = JSONResponse({"prefs": saved})
        if "theme" in saved:
            response.set_cookie(THEME_COOKIE, saved["theme"], samesite="lax", max_age=60 * 60 * 24 * 365, path="/")
        return response

    _tailnet_name: dict = {"at": 0.0, "name": ""}

    def tailnet_name() -> str:
        """MagicDNS name for this node (empty when tailscale is absent)."""
        import subprocess as sp
        import time as _time

        cached = _tailnet_name
        if _time.time() - cached["at"] < 600:
            return cached["name"]
        name = ""
        try:
            raw = sp.run(["tailscale", "status", "--json"], capture_output=True, text=True,
                         timeout=5).stdout
            name = (json.loads(raw).get("Self") or {}).get("DNSName") or ""
        except (OSError, sp.SubprocessError, ValueError):
            name = ""
        _tailnet_name.update({"at": _time.time(), "name": name.rstrip(".")})
        return cached["name"] if False else _tailnet_name["name"]

    def tailscale_serve_active() -> bool:
        # 只在 local_addresses 里被调用，而后者已经整段缓存（见 cached_addresses），
        # 所以这里保持无状态：单测各自 mock 的时候不会互相污染。
        import subprocess as sp
        try:
            out = sp.run(["tailscale", "serve", "status"], capture_output=True, text=True,
                         timeout=5).stdout
        except (OSError, sp.SubprocessError):
            return False
        return bool(out.strip()) and "No serve config" not in out

    def local_addresses() -> list[dict]:
        """Ways to reach this console: LAN, tailnet, and the public URL if set.

        A user on the same LAN or tailnet can skip Cloudflare entirely - no
        100 MB body cap, no 100 s request limit, and the file never leaves the
        private network.  We only *list* the entries; picking one is the user's
        decision (see the 直连 block in settings).
        """
        import subprocess as sp

        found: list[dict] = []

        def add(url: str, kind: str, label: str):
            if url and all(item["url"] != url for item in found):
                found.append({"url": url, "kind": kind, "label": label})

        port = os.environ.get("TMUX_WEB_PORT", "8787")
        try:
            listed = sp.run(["ip", "-4", "-o", "addr", "show", "scope", "global"],
                            capture_output=True, text=True, timeout=5).stdout
        except (OSError, sp.SubprocessError):
            listed = ""
        # 只认真实网卡：docker0/br-*/veth/tun 这些地址用户永远连不上，列出来只会误导
        for line in listed.splitlines():
            parts = line.split()
            if len(parts) < 4 or parts[2] != "inet":
                continue
            interface = parts[1].rstrip(":")
            if interface.startswith(("docker", "br-", "veth", "virbr", "tun", "tap", "tailscale", "lo")):
                continue
            address = parts[3].split("/")[0]
            if address.startswith(("169.254.", "172.17.")):
                continue
            # QEMU / VirtualBox 的 user-mode NAT 固定是 10.0.2.0/24（网关 .2，宿主 .1）：
            # 只有虚拟机自己看得见，外面永远连不上，列在「直连地址」里只会让人点进去等超时。
            # 真的把 10.0.2.0/24 当局域网用的，用 TMUX_WEB_ADDRESS_SKIP 覆盖。
            if any(address_in_cidr(address, cidr) for cidr in address_skip_list()):
                continue
            add(f"http://{address}:{port}", "lan", f"局域网 · {address}")
        try:
            tail = sp.run(["tailscale", "ip", "-4"], capture_output=True, text=True, timeout=5).stdout.strip()
        except (OSError, sp.SubprocessError):
            tail = ""
        if tail:
            add(f"http://{tail}:{port}", "tailnet", f"Tailscale · {tail}")
            # 只有真的起了 tailscale serve 才列 HTTPS 那条，否则点进去是连不上的
            name = os.environ.get("TMUX_WEB_TAILNET_NAME", "").strip()
            if not name and tailscale_serve_active():
                name = tailnet_name()
            if name:
                add(f"https://{name}", "tailnet", f"Tailscale HTTPS · {name}")
        public = (os.environ.get("TMUX_WEB_PUBLIC_URL") or "").strip()
        if public:
            add(public.rstrip("/"), "public", "公网（Cloudflare）")
        # 额外中转（aliyun 反代之类）用逗号隔开配进来，前端会自动去探测
        extra = (os.environ.get("TMUX_WEB_TRANSFER_ORIGINS") or "").strip()
        for item in extra.split(","):
            url = item.strip().rstrip("/")
            if url:
                add(url, "transfer", f"中转 · {urllib.parse.urlparse(url).netloc}")
        # 只有 https 的源站能当传输目标：https 页面对 http 的 fetch/下载会被浏览器拦掉
        for item in found:
            item["transfer"] = item["url"].startswith("https://") and item["kind"] != "public"
        return found

    def cached_addresses(force: bool = False) -> list[dict]:
        """本机地址不会经常变，但每次都去跑 ip/tailscale 子进程会拖慢整页（云主机上能到 6 秒）。"""
        if not force and ADDRESS_CACHE["value"] and (time.time() - ADDRESS_CACHE["at"]) < ADDRESS_TTL:
            return copy.deepcopy(ADDRESS_CACHE["value"])
        value = local_addresses()
        ADDRESS_CACHE.update({"at": time.time(), "value": value})
        return copy.deepcopy(value)

    @app.post("/api/client-trace")
    async def client_trace(payload: ClientTraceRequest):
        """前端渲染崩溃时唯一留下的线索：崩之前它画到了哪条消息。

        Chrome 的 STATUS_BREAKPOINT 是整页崩溃，DevTools 里什么也留不下；
        所以每渲染一批就回一条，服务端日志里能看到最后一条是哪条消息。
        """
        # 走 uvicorn 的 logger：service.log 里只配了这个 handler，别的 logger 会被 INFO 过滤掉
        logging.getLogger("uvicorn.error").info(
            "render pane=%s last_id=%s rendered=%s note=%s",
            payload.pane or "-", payload.last_id or "-", payload.rendered, payload.note or "-")
        return {"ok": True}

    @app.post("/api/client-logs")
    async def client_logs(request: Request, payload: ClientLogRequest):
        require_auth(request)
        """One-tap iOS diagnostic log upload (Settings → 日志反馈).

        Sanitized again server-side (credentials redacted),
        capped, stored under client-logs/ next to the server
        code; returns an id the user can quote for analysis.
        """
        text = payload.log[-262144:]
        text = re.sub(r"(?i)bearer\s+[A-Za-z0-9._~+/=-]+",
                      "<redacted>", text)
        text = re.sub(
            r"(?i)(token|password|secret|api[_-]?key|authorization)"
            r"\s*[:=]\s*\S+", r"\1=<redacted>", text)
        log_id = (time.strftime("%Y%m%d-%H%M%S")
                  + "-" + secrets.token_hex(3))
        folder = Path(os.environ.get("TMUX_WEB_CLIENT_LOG_DIR")
                      or BASE_DIR / "client-logs")
        folder.mkdir(exist_ok=True)
        header = (f"app_version={payload.app_version[:32]} "
                  f"platform={payload.platform[:32]}\n")
        (folder / f"{log_id}.log").write_text(
            header + text, encoding="utf-8")
        logging.getLogger("uvicorn.error").info(
            "client-log id=%s bytes=%d", log_id, len(text))
        return {"ok": True, "id": log_id}

    @app.get("/api/media/proxy")
    async def media_proxy(request: Request, url: str = Query(..., min_length=8, max_length=4096)):
        """把第三方视频/音频代取一遍，修好 content-type 并去掉 attachment。

        浏览器对 `application/octet-stream` + `Content-Disposition: attachment` 的
        <video> 会直接判成放不了；签名链接又没法改查询参数（会破坏签名），
        所以只能由服务端代转一次。Range 原样透传，拖动进度条照旧可用。
        """
        if not url_is_fetchable(url):
            raise HTTPException(status_code=400, detail="这个地址不允许代理")
        range_header = media_range_header((request.headers.get("range") or "").strip())
        # 依次试：原地址 → openlist 的 /d/ 形式。
        # openlist 对缺 /d/ 的路径不报错，而是回一张 HTML 首页（200），
        # 那种响应既不能播也不该被当视频转发出去，所以 HTML 也算失败。
        candidates = [url]
        variant = openlist_d_link(url)
        if variant:
            candidates.append(variant)
        upstream = None
        upstream_url = url
        failure = "取不到这个地址"
        for candidate in candidates:
            try:
                attempt = await asyncio.to_thread(open_media, candidate, range_header)
            except urllib.error.HTTPError as error:
                failure = f"上游返回 {error.code}"
                continue
            except (urllib.error.URLError, OSError, RuntimeError, HTTPException) as error:
                failure = f"取不到这个地址：{getattr(error, 'reason', None) or error}"
                continue
            kind_hint = (attempt.headers.get("Content-Type") or "").lower()
            if kind_hint.startswith("text/html") or kind_hint.startswith("application/xhtml"):
                # 这是 openlist 的网页，不是文件本身
                failure = "这个地址不是直链（openlist 要用 /d/ 开头的链接）"
                try:
                    attempt.close()
                except Exception:      # noqa: BLE001
                    pass
                continue
            upstream = attempt
            upstream_url = candidate
            break
        if upstream is None:
            raise HTTPException(status_code=502, detail=failure)

        headers = {
            "Cache-Control": "private, max-age=60",
            "Accept-Ranges": "bytes",
        }
        upstream_type = (upstream.headers.get("Content-Type") or "").split(";")[0].strip()
        kind = (media_type_for(upstream_url) or media_type_for(upstream.geturl() or "")
                or media_type_for(url) or upstream_type)
        if not kind or kind in ("application/octet-stream", "binary/octet-stream", "text/plain"):
            kind = media_type_for(url) or "application/octet-stream"
        for name in ("Content-Range", "Content-Length"):
            value = upstream.headers.get(name)
            if value:
                headers[name] = value
        status = 206 if upstream.status == 206 else 200

        def relay():
            try:
                while True:
                    chunk = upstream.read(65536)
                    if not chunk:
                        break
                    yield chunk
            finally:
                try:
                    upstream.close()
                except Exception:      # noqa: BLE001 - 关流失败不值得炸掉下载
                    pass

        return StreamingResponse(relay(), status_code=status, media_type=kind, headers=headers)

    @app.get("/api/system/addresses")
    async def system_addresses(request: Request):
        """Direct entries for this install; the UI shows them in 设置 › 直连."""
        require_auth(request)
        entries = await asyncio.to_thread(cached_addresses)
        host = request.headers.get("host", "")
        current = next((item for item in entries
                        if urllib.parse.urlparse(item["url"]).netloc == host), None)
        return {"host": host, "current_kind": current["kind"] if current else "public",
                "addresses": entries}

    @app.get("/api/settings")
    async def settings_info(request: Request):
        require_auth(request)
        return {
            "release": RELEASE_VERSION,
            "password_source": "file" if password_store.encoded() else "env",
            "hosts": len(remote_hosts.list_hosts()),
            "api_token": bool(api_token),
        }

    @app.get("/api/settings/export")
    async def export_settings(request: Request):
        """Everything needed to rebuild this console on another machine, credentials included.

        The browser encrypts this before it reaches disk, so the password never reaches us; the
        response is marked no-store so a shared machine does not keep plaintext secrets in cache.
        """
        require_auth(request)
        fields = ("name", "hostname", "port", "username", "auth_type", "identity_file", "credential", "host_key",
                  "fingerprint", "jump_host_id", "jump_spec", "tmux_path", "position", "enabled")
        hosts = []
        names = {}
        for host in remote_hosts.list_hosts():
            full = remote_hosts.get_host(host["id"], include_credential=True) or {}
            names[host["id"]] = full.get("name") or host["id"]
            hosts.append({key: full.get(key, "") for key in fields})
        for entry in hosts:
            # ids are local, names are not: an import relinks the hop by name
            entry["jump_name"] = names.get(entry.get("jump_host_id") or "", "")
        board = {}
        try:
            board = {"favorites": home.favorites()} if hasattr(home, "favorites") else {}
        except Exception:  # a missing board must not block an export
            board = {}
        return JSONResponse(
            {"app": "TmuxWeb", "exported_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"), "hosts": hosts,
             "board": board},
            headers={"Cache-Control": "no-store"},
        )

    @app.post("/api/settings/password")
    async def change_password(request: Request, payload: PasswordChangeRequest):
        """Rotate the console password. Sessions minted from the old one stop working."""
        require_auth(request)
        current = payload.current or ""
        wanted = (payload.new or "").strip()
        if not check_password(current):
            raise HTTPException(status_code=403, detail="当前密码不正确")
        if len(wanted) < 6:
            raise HTTPException(status_code=400, detail="新密码至少 6 位")
        if wanted == current:
            raise HTTPException(status_code=400, detail="新密码不能和当前密码相同")
        password_store.set(wanted)
        response = JSONResponse({"ok": True, "password_source": "file"})
        # keep this browser signed in; other devices have to log in again
        response.set_cookie(
            COOKIE_NAME,
            expected_token(),
            httponly=True,
            samesite="strict",
            secure=secure_cookie(request),
            max_age=60 * 60 * 24 * 7,
            path="/",
        )
        return response

    @app.post("/api/session")
    async def create_session_cookie(request: Request):
        # Token -> cookie exchange for browser clients. A WebSocket
        # handshake cannot carry an Authorization header, and the session
        # cookie is the only WS credential, so a client that logged in with
        # an API token mints the cookie here. Without a valid token (or
        # without a configured api_token) this is 401, like every other
        # API route. An owner-cookie holder refreshes the owner cookie;
        # a generic API-token holder gets only the transport cookie,
        # which is not human-owner authority (see transport_token).
        require_auth(request)
        response = JSONResponse({"ok": True, "owner": owner_session(request)})
        response.set_cookie(
            COOKIE_NAME,
            expected_token() if owner_session(request) else transport_token(),
            httponly=True,
            samesite="strict",
            secure=secure_cookie(request),
            max_age=60 * 60 * 24 * 7,
            path="/",
        )
        return response

    @app.post("/logout")
    async def logout():
        response = RedirectResponse("/login", status_code=303)
        response.delete_cookie(COOKIE_NAME, path="/")
        return response

    @app.get("/")
    async def index(request: Request):
        if not authenticated(request):
            return RedirectResponse(f"/login?next={quote(request.url.path + ('?' + request.url.query if request.url.query else ''))}", status_code=303)
        return HTMLResponse(console_page(), headers={"Cache-Control": "no-store", "X-Console-Page": "1"})

    def console_page() -> str:
        html = sidebar_page("index.html", "/")
        html = html.replace("__CONSOLE_BUNDLE_HASH__", CONSOLE_BUNDLE_HASH)
        html = html.replace("__TERMINAL_BUNDLE_HASH__", TERMINAL_BUNDLE_HASH)
        html = html.replace("__CONSOLE_APP_HASH__", CONSOLE_APP_HASH)
        html = html.replace("__CONSOLE_CSS_HASH__", CONSOLE_CSS_HASH)
        return html.replace("__SERVER_VERSION__", SERVER_VERSION)

    @app.get("/shares")
    async def shares_page(request: Request):
        if not authenticated(request):
            return login_redirect(request)
        return FileResponse(WEB_DIR / "shares.html", headers={"Cache-Control": "no-store"})

    @app.get("/hosts")
    async def hosts_page(request: Request):
        if not authenticated(request):
            return login_redirect(request)
        return FileResponse(WEB_DIR / "hosts.html", headers={"Cache-Control": "no-store"})

    async def run_exec(host_ref: str, command: str, workdir: str, timeout: int,
                       max_output: int) -> dict:
        """跑一条命令并带回收敛后的结果；路由和 MCP 的 run_command 共用。"""
        started = time.monotonic()

        def clip(blob: bytes) -> tuple[str, bool]:
            cut = blob[:max_output]
            return cut.decode("utf-8", "replace"), len(blob) > len(cut)

        if host_ref in ("", "local", "localhost", "self"):
            directory = workdir or str(BASE_DIR)

            def local_run():
                return subprocess.run(["bash", "-lc", command], cwd=directory,
                                      capture_output=True, timeout=timeout)

            try:
                completed = await asyncio.to_thread(local_run)
            except subprocess.TimeoutExpired:
                return {"host": "local", "cwd": directory, "exit": 124, "stdout": "",
                        "stderr": f"timeout after {timeout}s", "truncated": False,
                        "duration": round(time.monotonic() - started, 3)}
            except (OSError, ValueError) as exc:
                raise McpToolError(str(exc)) from exc
            host_label = "local"
        else:
            host = next((item for item in remote_hosts.list_hosts()
                         if host_ref in (item.get("id"), item.get("name"))), None)
            if host is None:
                raise McpToolError(f"没有这个主机：{host_ref}")
            runner = runner_for(host)
            wired = (f"cd {shlex.quote(workdir)} && " if workdir else "") + command
            try:
                completed = await asyncio.to_thread(runner.run, wired, timeout=timeout + 5)
            except (subprocess.TimeoutExpired, OSError, RuntimeError) as exc:
                return {"host": host.get("name") or host.get("id"), "cwd": workdir, "exit": 124,
                        "stdout": "", "stderr": str(exc), "truncated": False,
                        "duration": round(time.monotonic() - started, 3)}
            host_label = host.get("name") or host.get("id")

        stdout, cut_out = clip(completed.stdout or b"")
        stderr, cut_err = clip(completed.stderr or b"")
        return {"host": host_label, "cwd": workdir, "exit": completed.returncode,
                "stdout": stdout, "stderr": stderr, "truncated": cut_out or cut_err,
                "duration": round(time.monotonic() - started, 3)}

    @app.post("/api/exec")
    async def exec_remote_command(request: Request, payload: ExecRequest):
        """跑一条命令、立刻拿到 stdout/stderr/退出码（给远程调试的 agent 用）。"""
        require_auth(request)
        if (os.environ.get("TMUX_WEB_EXEC") or "on").strip().lower() in {"0", "off", "false", "no"}:
            raise HTTPException(status_code=403, detail="exec 已被 TMUX_WEB_EXEC=off 关闭")
        event = journal("exec", (payload.host or "localhost").strip(), "mcp",
                        {"command": payload.command[:600], "cwd": (payload.cwd or "")[:200]})
        try:
            result = await run_exec((payload.host or "").strip(), payload.command,
                                    (payload.cwd or "").strip(), payload.timeout, payload.max_output)
            if event:
                events.finish(event.id, "ok", {"exit": result.get("exit")})
            return result
        except McpToolError as exc:
            if event:
                events.finish(event.id, "error", error=str(exc))
            status = 404 if "没有这个主机" in str(exc) else 400
            raise HTTPException(status_code=status, detail=str(exc)) from exc

    # ---- 联邦（被集成端）：签发令牌、把共享的 pane 只读地给出去 -------------
    def require_fed(request: Request, scope: str) -> dict:
        header = (request.headers.get("authorization") or "").strip()
        token = header[7:].strip() if header.lower().startswith("bearer ") else \
            (request.headers.get("x-tmuxweb-token") or "").strip()
        try:
            grants = fed_grants.verify(token)
        except federation.FederationError as exc:
            raise HTTPException(status_code=401, detail=str(exc)) from exc
        if scope not in grants["scopes"]:
            raise HTTPException(status_code=403,
                                detail=f"这个 auth key 没有 {scope} 权限（现有：{' '.join(grants['scopes'])}）")
        # 钥匙允许 + 本机政策允许，才能真的动手
        if not fed_policy.allows(scope):
            raise HTTPException(status_code=403,
                                detail=f"子节点没有开放「{federation.FedPolicy.FLAGS.get(scope, scope)}」"
                                       "（在对方设置 › 子节点：让别人接入 里打开）")
        return grants

    @app.get("/api/fed/ping")
    async def fed_ping():
        """不鉴权：回答"我是 TmuxWeb"，顺手给出可以直连的地址（内网/tailnet）。

        只列地址，不含任何凭据：父节点拿到之后就优先走直连，绕开 Cloudflare。
        """
        entries = ADDRESS_CACHE["value"]
        if not entries:
            # 冷缓存：先回一句，让后台把地址算好，别让一次探测等 6 秒的子进程
            asyncio.get_running_loop().run_in_executor(None, lambda: cached_addresses(True))
        try:
            entries = entries or []
        except Exception:                                  # 拿不到地址不影响探测
            entries = []
        return {"tmuxweb": True, "host": socket.gethostname(), "version": "1",
                "addresses": [{"url": item["url"], "kind": item["kind"]} for item in entries]}

    @app.get("/api/fed/panes")
    async def fed_panes(request: Request):
        grants = require_fed(request, "view")
        found = []
        snapshot = hosts_snapshot["value"]
        if snapshot:
            # 有快照就用快照，哪怕旧一点：一个联邦读者不该触发整台机的 SSH 探测
            # （7 台主机就是 3 秒多，父节点每个请求都等它）。过期了就在后台刷一次。
            if (time.time() - hosts_snapshot["at"]) >= hosts_snapshot["ttl"]:
                hosts_refresh()
            groups = [(host.get("id"), host.get("name") or host.get("id"), host.get("panes") or [])
                      for host in snapshot.get("hosts") or [] if host.get("kind") != "fed"]
        else:
            groups = [(host_id, host_name, panes) for host_id, host_name, _transport, panes
                      in await asyncio.to_thread(relay_hosts, False)]
        with pane_state_lock:
            fresh_states = pane_state_cache["states"] if time.time() - pane_state_cache["at"] < 45 else []
        turns = {s["id"]: s for s in fresh_states if s.get("status_source") == "session"}
        policy = fed_policy.read()
        can_read_form = "input" in grants["scopes"] and policy["input"]
        can_use_files = "files" in grants["scopes"] and policy["files"]
        for host_id, host_name, panes in groups:
            for pane in panes:
                raw = pane.get("pane_id") or pane.get("id") or ""
                try:
                    pane_id = pane_ref(host_id, raw)
                except ValueError:
                    continue
                if not federation.pane_allowed(grants, pane_id):
                    continue
                # /api/fed/files operates on this node, never on a downstream SSH host.
                local_files = can_use_files and host_id == "localhost"
                found.append({
                    "id": pane_id, "number": None, "host": host_name,
                    "pane_fingerprint": pane_aliases.fingerprint(pane),
                    "session": pane.get("session"), "window": pane.get("window_name") or "",
                    "index": pane.get("index"), "title": pane.get("title"), "custom_name": pane.get("custom_name"),
                    "window_index": pane.get("window"), "window_name": pane.get("window_name") or "",
                    "command": pane.get("command"), "path": pane.get("path"),
                    "active": pane.get("active"), "provider": pane_provider(pane),
                    "capabilities": {"cursor_menu": bool(pane.get("pane_pid")),
                        "files": local_files,
                        "attachments": bool(local_files and can_read_form and pane.get("path")),
                        "position": bool(can_read_form and pane.get("pane_pid")),
                        "native_form": native_form_access(pane_provider(pane), host_id == "localhost", pane.get("pane_pid"))
                        if can_read_form else "view"},
                })
                if pane.get("bot_chat"):
                    # Keep downstream Bot identity visible so a parent
                    # cannot mistake its private chat for an ordinary pane.
                    found[-1]["bot_chat"] = pane["bot_chat"]
                if (host_id == "localhost" and "admin" in grants["scopes"]
                        and policy.get("admin") and grants.get("panes", "all") == "all"):
                    found[-1]["pane_pid"] = pane.get("pane_pid")
                if script_report(pane.get("script_signal"), pane.get("pane_pid")):
                    found[-1].update(script_signal=pane["script_signal"], turn_owner=str(pane["pane_pid"]))
                turn = turns.get(pane_id)
                if turn and pane.get("pane_pid") and turn.get("pane_pid") == pane["pane_pid"]:
                    found[-1].update(turn_status=turn["status"], turn_owner=str(pane["pane_pid"]), turn_record=turn.get("turn"))
        numbers = await asyncio.to_thread(home.ensure_numbers, [item["id"] for item in found])
        for item in found:
            item["number"] = numbers.get(item["id"])
        return {"panes": found, "node": socket.gethostname(),
                "scopes": grants["scopes"]}

    @app.get("/api/fed/panes/{pane_id}/capture")
    async def fed_capture(request: Request, pane_id: str, history: int = 80, prefer_agent: bool = False,
                          color: bool = False, cursor: bool = False):
        grants = require_fed(request, "view")
        actual = resolve_pane_ref(pane_id)
        if not federation.pane_allowed(grants, actual):
            raise HTTPException(status_code=403, detail="这个 pane 没有共享出去")
        transport, actual_id = pane_transport(actual, prefer_agent=prefer_agent)
        try:
            if color and cursor and hasattr(transport, "capture_screen"):
                content, position = await asyncio.to_thread(transport.capture_screen, actual_id, history,
                                                            visible_only=True)
                return {"pane": actual, "content": content, "cursor": position}
            capture = getattr(transport, "capture_ansi", transport.capture) if color else transport.capture
            content = await asyncio.to_thread(capture, actual_id, max(20, min(history, 500)),
                                              visible_only=True)
        except (TmuxError, RuntimeError, OSError) as exc:
            raise HTTPException(status_code=503, detail=str(exc)) from exc
        return {"pane": actual, "content": content}

    @app.get("/api/fed/panes/{pane_id}/terminal-screen")
    async def fed_terminal_screen(request: Request, pane_id: str):
        require_fed(request, "admin")
        return await fed_capture(request, pane_id)

    @app.post("/api/fed/panes/{pane_id}/terminal-input")
    async def fed_terminal_input(request: Request, pane_id: str, payload: InputRequest):
        require_fed(request, "admin")
        return await fed_input(request, pane_id, payload)

    @app.post("/api/fed/panes/{pane_id}/terminal-key")
    async def fed_terminal_key(request: Request, pane_id: str, payload: KeyRequest):
        require_fed(request, "admin")
        return await fed_key(request, pane_id, payload)

    def without_step_previews(data):
        # The same read may be serving a signed-in owner and a share concurrently.
        steps = data.get("tool_steps")
        if not steps:
            return data
        items = [{k: v for k, v in row.items() if k != "preview"} for row in steps["items"]]
        return data | {"tool_steps": steps | {"items": items}}

    @app.get("/api/fed/panes/{pane_id}/transcript")
    async def fed_transcript(request: Request, pane_id: str, limit: int = 200, prefer_agent: bool = False):
        grants = require_fed(request, "view")
        actual = resolve_pane_ref(pane_id)
        if not federation.pane_allowed(grants, actual):
            raise HTTPException(status_code=403, detail="这个 pane 没有共享出去")
        transport, actual_id = pane_transport(actual, prefer_agent=prefer_agent)
        pane = await asyncio.to_thread(pane_or_404, actual, prefer_agent=prefer_agent)
        try:
            chat_attention.visit(actual)
            if transport is tmux and "input" in grants["scopes"] and fed_policy.allows("input"):
                wake_for_chat(pane, transport)
            payload = await read_pane_transcript(actual, pane, max(1, min(limit, 1000)), False,
                                                 target=(transport, actual_id), fed_agent=prefer_agent)
        except (TmuxError, RuntimeError, OSError, ValueError) as exc:
            if str(exc) == "this session has no messages yet":
                raise HTTPException(status_code=409, detail=str(exc)) from exc
            raise HTTPException(status_code=503, detail=str(exc)) from exc
        return PlainJSONResponse(without_step_previews(payload))

    # ---- 子节点的读写：发按键（input 作用域）和文件（files 作用域）-----------
    FED_FILE_LIMIT = 512 * 1024 * 1024

    def fed_abs_path(value: str) -> str:
        try:
            return str(file_browser.resolve_path(value, os.path.expanduser("~")))
        except file_browser.FileBrowserError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc

    def fed_pane_or_403(grants: dict, pane_id: str) -> str:
        actual = resolve_pane_ref(pane_id)
        if not federation.pane_allowed(grants, actual):
            raise HTTPException(status_code=403, detail="这个窗格没有共享出去")
        return actual

    fed_cursor_slots = asyncio.Semaphore(8)

    @app.get("/api/fed/panes/{pane_id}/cursor-menu")
    async def fed_cursor_menu(request: Request, pane_id: str, observed: str = Query(default="", max_length=32)):
        grants = require_fed(request, "view")
        actual = fed_pane_or_403(grants, pane_id)
        allow_navigation = "input" in grants["scopes"] and fed_policy.allows("input")
        def read():
            transport, target = pane_transport(actual, prefer_agent=True)
            if isinstance(transport, federation.FedTransport):
                raise HTTPException(403, "这个窗格不属于此节点")
            pane = pane_or_404(actual, prefer_agent=True)
            return owner_menu(transport, target, pane, actual, allow_navigation)
        try:
            async with fed_cursor_slots:
                if allow_navigation and re.fullmatch(r"[a-f0-9]{32}", observed):
                    # Scope and pane grants have already been checked for this GET. The digest
                    # coalesces observations only. A write always rereads the physical terminal.
                    menu = await asyncio.to_thread(menu_samples.read, (actual, "fed/input", observed), read)
                else:
                    menu = await asyncio.to_thread(read)
        except (TmuxError, RuntimeError, OSError, ValueError, subprocess.SubprocessError) as exc:
            raise HTTPException(503, "暂时无法读取选项") from exc
        return JSONResponse({"pane": actual, "menu": menu}, headers={"Cache-Control":"private, no-store"})

    shell_claims = OrderedDict()

    async def answer_shell(pane_id, payload):
        pane = await asyncio.to_thread(pane_or_404, pane_id)
        transport, actual = pane_transport(pane_id)
        key = (pane_id, payload.observed)
        now = time.monotonic()
        if not hasattr(transport, "answer_shell") or shell_claims.get(key, 0) > now:
            raise HTTPException(409, "提示已处理或已变化，请查看当前画面")
        shell_claims[key] = now + 30
        shell_claims.move_to_end(key)
        if len(shell_claims) > 512:
            shell_claims.popitem(last=False)
        try:
            ok = await asyncio.to_thread(transport.answer_shell, actual, payload.observed, payload.answer, pane)
        except ValueError as exc:
            shell_claims.pop(key, None)
            raise HTTPException(422, "请输入普通文字、数字或路径") from exc
        except federation.FederationAccessError as exc:
            raise HTTPException(403, "子节点未开放输入权限") from exc
        except federation.FederationConflict as exc:
            raise HTTPException(409, "远端提示已变化，请查看当前画面") from exc
        except (TmuxError, RuntimeError, OSError, federation.FederationError, subprocess.TimeoutExpired) as exc:
            raise HTTPException(503, "未能确认提交，请检查终端") from exc
        if not ok:
            raise HTTPException(409, "提示已变化，请查看当前画面")
        return {"status": "sent"}

    @app.post("/api/panes/{pane_id}/shell-answer")
    async def shell_answer(request: Request, pane_id: str, payload: ShellAnswer):
        require_auth(request)
        return await answer_shell(resolve_pane_ref(pane_id), payload)

    @app.post("/api/fed/panes/{pane_id}/shell-answer")
    async def fed_shell_answer(request: Request, pane_id: str, payload: ShellAnswer):
        actual = fed_pane_or_403(require_fed(request, "input"), pane_id)
        return await answer_shell(actual, payload)

    @app.post("/api/fed/panes/{pane_id}/input")
    async def fed_input(request: Request, pane_id: str, payload: InputRequest):
        """往共享出去的窗格里送一段文字（等价于父节点在聊天里发消息）。"""
        grants = require_fed(request, "input")
        actual = fed_pane_or_403(grants, pane_id)
        pane = await asyncio.to_thread(pane_or_404, actual)
        transport, actual_id = pane_transport(actual)
        try:
            submitted = await asyncio.to_thread(
                transport.send, actual_id, payload.text, payload.submit, pane=pane,
                source=payload.source if payload.source in ("web", "ios") else "web",
                client_id=payload.client_id)
        except (TmuxError, RuntimeError, OSError, ValueError) as exc:
            raise HTTPException(status_code=503, detail=str(exc)) from exc
        return {"status": "sent", "pane": actual, "submitted": submitted is not False}

    @app.post("/api/fed/panes/{pane_id}/key")
    async def fed_key(request: Request, pane_id: str, payload: KeyRequest):
        grants = require_fed(request, "input")
        if payload.key not in ALLOWED_KEYS:
            raise HTTPException(status_code=422, detail="unsupported key")
        actual = fed_pane_or_403(grants, pane_id)
        pane = await asyncio.to_thread(pane_or_404, actual)
        transport, actual_id = pane_transport(actual)
        try:
            await asyncio.to_thread(transport.send_key, actual_id, payload.key, pane=pane)
        except (TmuxError, RuntimeError, OSError, ValueError) as exc:
            raise HTTPException(status_code=503, detail=str(exc)) from exc
        return {"status": "sent", "pane": actual, "key": payload.key}

    @app.get("/api/fed/files")
    async def fed_files(request: Request, path: str = "", hidden: int = 0, limit: int = 2000):
        """列一个目录。子节点的文件是主机级的（和 SSH 主机一样），不跟窗格绑定。"""
        require_fed(request, "files")
        directory = fed_abs_path(path or "~")
        try:
            data = await asyncio.to_thread(file_browser.list_directory, directory,
                                           bool(hidden), max(1, min(limit, 5000)))
        except (OSError, ValueError, file_browser.FileBrowserError) as exc:
            raise HTTPException(status_code=503, detail=str(exc)) from exc
        return data

    @app.get("/api/fed/files/stat")
    async def fed_stat(request: Request, path: str):
        require_fed(request, "files")
        target = Path(fed_abs_path(path))
        try:
            info = target.stat()
        except OSError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        return {"path": str(target), "size": info.st_size, "mtime": info.st_mtime,
                "is_dir": target.is_dir()}

    @app.get("/api/fed/files/raw")
    @app.get("/api/fed/files/download")
    async def fed_send_file(request: Request, path: str, inline: int = 0):
        grants = require_fed(request, "files")
        target = Path(fed_abs_path(path))
        if not target.is_file():
            raise HTTPException(status_code=404, detail="没有这个文件")
        size = target.stat().st_size
        if size > FED_FILE_LIMIT:
            raise HTTPException(status_code=413,
                                detail=f"文件 {size} 字节，超过单次 {FED_FILE_LIMIT} 字节的上限")
        disposition = "inline" if (inline or request.url.path.endswith("/raw")) else "attachment"
        name = target.name or "file"
        return FileResponse(
            str(target),
            media_type=mimetypes.guess_type(name)[0] or "application/octet-stream",
            headers={
                "Content-Disposition": f"{disposition}; filename*=UTF-8''" + quote(name, safe=""),
                "X-Content-Type-Options": "nosniff",
                "Cache-Control": "no-store",
                "X-TmuxWeb-Scopes": " ".join(grants["scopes"]),
            })

    @app.put("/api/fed/files/upload")
    async def fed_upload(request: Request, dir: str = "", name: str = "", offset: int = 0,
                         total: int = 0):
        require_fed(request, "files")
        if not name or name in {".", ".."} or "/" in name or "\\" in name or "\x00" in name:
            raise HTTPException(status_code=422, detail="invalid file name")
        body = await request.body()
        if len(body) > 16 * 1024 * 1024:
            raise HTTPException(status_code=413, detail="分块上限 16MB")
        directory = fed_abs_path(dir or "~")
        target = Path(directory) / name
        try:
            Path(directory).mkdir(parents=True, exist_ok=True)
            if offset < 0 or total < 0 or (total and offset + len(body) > total) or (offset and not total):
                raise HTTPException(status_code=422, detail="invalid upload range")
            if total:
                try:
                    written = await asyncio.to_thread(tmux.upload_chunk, str(target), body, offset)
                except UploadOffsetMismatch as exc:
                    return JSONResponse(status_code=409, content={"offset": exc.offset},
                                        headers={"X-Upload-Offset": str(exc.offset)})
                if written < total:
                    return {"status": "partial", "path": str(target), "offset": written,
                            "size": total}
                return {"status": "uploaded", "path": str(target), "size": written}
            target.write_bytes(body)
        except OSError as exc:
            raise HTTPException(status_code=503, detail=str(exc)) from exc
        return {"status": "uploaded", "path": str(target), "size": target.stat().st_size}

    @app.post("/api/fed/files/rename")
    async def fed_rename(request: Request, payload: FedFileRequest):
        require_fed(request, "files")
        try:
            moved = file_browser.rename_path(payload.path, payload.new_name)
        except (OSError, ValueError, file_browser.FileBrowserError) as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        return {"path": str(moved)}

    @app.post("/api/fed/files/delete")
    async def fed_delete(request: Request, payload: FedFileRequest):
        require_fed(request, "files")
        try:
            removed = file_browser.remove_path(payload.path, payload.recursive)
        except (OSError, ValueError, file_browser.FileBrowserError) as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        return {"path": str(removed)}

    @app.get("/api/fed/policy")
    async def get_fed_policy(request: Request):
        require_auth(request)
        return {"allow": await asyncio.to_thread(fed_policy.read),
                "labels": federation.FedPolicy.FLAGS}

    @app.post("/api/fed/policy")
    async def set_fed_policy(request: Request, payload: dict):
        """本机管：允许外部做哪些操作。关掉之后连已经签出去的 key 也立刻失效。"""
        require_auth(request)
        flags = {name: bool(payload.get(name)) for name in federation.FedPolicy.FLAGS
                 if name in payload}
        return {"allow": await asyncio.to_thread(fed_policy.write, flags),
                "labels": federation.FedPolicy.FLAGS}

    @app.post("/api/fed/sessions", status_code=201)
    async def fed_create_session(request: Request, payload: dict):
        """在两个作用域都允许时，替父节点建一个分离的 tmux 会话。"""
        require_fed(request, "admin")
        name = str(payload.get("name") or "").strip()
        if not name:
            raise HTTPException(status_code=422, detail="name is required")
        command = payload.get("command") or None
        if command is not None and not isinstance(command, list):
            raise HTTPException(status_code=422, detail="command must be a list")
        try:
            created = await asyncio.to_thread(
                tmux.create_session, name, str(payload.get("path") or ""), command,
                bool(payload.get("create_dir", True)), bool(payload.get("keep_open", True)))
        except (TmuxError, RuntimeError, OSError, ValueError) as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        return {"created": created, "session": name}

    @app.post("/api/fed/sessions/rename")
    async def fed_rename_session(request: Request, payload: dict):
        require_fed(request, "admin")
        session = str(payload.get("session") or "").strip()
        name = str(payload.get("name") or "").strip()
        if not session or not name:
            raise HTTPException(status_code=422, detail="session and name are required")
        try:
            renamed = await asyncio.to_thread(tmux.rename_session, session, name)
        except (TmuxError, RuntimeError, OSError, ValueError) as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        return {"renamed": renamed, "session": renamed.get("session", name)}

    @app.post("/api/fed/panes/{pane_id}/windows", status_code=201)
    async def fed_new_window(request: Request, pane_id: str, payload: SessionCreateRequest):
        grants = require_fed(request, "admin")
        actual = fed_pane_or_403(grants, pane_id)
        host, _ = split_pane_ref(actual)
        if payload.full_access or payload.trust_workspace or payload.bot_id or payload.bot_name or (await asyncio.to_thread(pane_or_404, actual)).get("bot_chat"):
            full_fed_grant(request, "admin")
        result = await create_session_impl(payload.model_copy(update={"host": host}), actual)
        visible = [p for p in result["panes"] if federation.pane_allowed(grants, p["id"])]
        session = dict(result["session"])
        if not visible:
            session.pop("pane_id", None)
        return {**result, "session": session, "panes": visible}

    @app.post("/api/fed/panes/{pane_id}/name")
    async def fed_name_pane(request: Request, pane_id: str, payload: PaneNameRequest):
        actual = fed_pane_or_403(require_fed(request, "admin"), pane_id)
        return await name_pane_impl(actual, payload)

    @app.post("/api/fed/panes/{pane_id}/rename")
    async def fed_rename_window(request: Request, pane_id: str, payload: dict):
        grants = require_fed(request, "admin")
        actual = fed_pane_or_403(grants, pane_id)
        name = str(payload.get("name") or "").strip()
        if not name:
            raise HTTPException(status_code=422, detail="name is required")
        try:
            renamed = await asyncio.to_thread(tmux.rename_window, actual, name)
        except (TmuxError, RuntimeError, OSError, ValueError) as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        return {"renamed": renamed, "window": renamed.get("window", name)}

    @app.post("/api/fed/sessions/close")
    async def fed_close_session(request: Request, payload: dict):
        require_fed(request, "admin")
        name = str(payload.get("name") or "").strip()
        if not name:
            raise HTTPException(status_code=422, detail="name is required")
        try:
            killed = await asyncio.to_thread(tmux.kill_session, name)
        except (TmuxError, RuntimeError, OSError, ValueError) as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        await refresh_snapshot_after_close("localhost")
        return {"closed": killed, "session": name}

    @app.post("/api/fed/panes/{pane_id}/close")
    async def fed_close_pane(request: Request, pane_id: str):
        grants = require_fed(request, "admin")
        actual = fed_pane_or_403(grants, pane_id)
        try:
            killed = await asyncio.to_thread(tmux.kill_pane, actual)
        except (TmuxError, RuntimeError, OSError, ValueError) as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        await refresh_snapshot_after_close("localhost")
        return {"closed": killed, "pane": actual}

    @app.post("/api/fed/files/zip")
    async def fed_zip(request: Request, payload: dict):
        """打包下载：父节点拿一个 zip 走一次请求。"""
        require_fed(request, "files")
        paths = payload.get("paths") or []
        if not isinstance(paths, list) or not paths:
            raise HTTPException(status_code=422, detail="paths is required")
        if len(paths) > 200:
            raise HTTPException(status_code=422, detail="一次最多打包 200 个文件")
        try:
            resolved = [fed_abs_path(str(item)) for item in paths]
            base = fed_abs_path(str(payload.get("base") or "")) if payload.get("base") else None
            archive = await asyncio.to_thread(
                file_browser.zip_paths, resolved, base,
                federation.ZIP_MAX_BYTES, federation.ZIP_MAX_FILES)
        except (OSError, ValueError, file_browser.FileBrowserError) as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        return Response(content=archive, media_type="application/zip",
                        headers={"Content-Disposition": "attachment; filename*=UTF-8''tmuxweb.zip",
                                 "X-Content-Type-Options": "nosniff"})

    async def open_remote_terminal(host, pane_id, cols, rows):
        # SSH discovery and spawning a PTY may block. Keep ownership of a late
        # result even when the handler is cancelled during the attach.
        opening = asyncio.create_task(asyncio.to_thread(RemoteTerminalSession, host, pane_id, cols, rows))
        try:
            return await asyncio.shield(opening)
        except asyncio.CancelledError:
            async def discard():
                try:
                    session = await opening
                except (RuntimeError, OSError, ValueError):
                    return
                await session.close()
            await asyncio.shield(discard())
            raise

    @app.websocket("/api/fed/ws/terminal/{pane_id}")
    async def fed_terminal_socket(websocket: WebSocket, pane_id: str, token: str = "",
                                  cols: int = 100, rows: int = 30):
        """把某个窗格的终端原样借给父节点（需要 admin，且本机政策要允许）。"""
        try:
            grants = fed_grants.verify(token)
        except federation.FederationError:
            await websocket.close(code=4401)
            return
        if "admin" not in grants["scopes"] or not fed_policy.allows("admin"):
            await websocket.close(code=4403)
            return
        try:
            actual = resolve_pane_ref(pane_id)
            if not federation.pane_allowed(grants, actual):
                await websocket.close(code=4403)
                return
            await asyncio.to_thread(pane_or_404, actual)
        except (HTTPException, ValueError):
            await websocket.close(code=4404)
            return
        await websocket.accept()
        host_id, target = split_pane_ref(actual)
        if host_id == "localhost":
            session = make_terminal(target, cols, rows)
        else:
            try:
                host = remote_hosts.get_host(host_id, include_credential=True)
                session = await open_remote_terminal(host, target, cols, rows)
            except (KeyError, RuntimeError, OSError, ValueError):
                await websocket.close(code=4503)
                return

        async def pump_output():
            while True:
                data = await session.read()
                if not data:
                    return
                await websocket.send_bytes(data)

        async def pump_input():
            try:
                while True:
                    message = json.loads(await websocket.receive_text())
                    if message.get("type") == "input" and isinstance(message.get("data"), str):
                        await session.write(message["data"].encode())
                    elif message.get("type") == "resize":
                        await session.resize(int(message.get("cols", 100)),
                                             int(message.get("rows", 30)))
            except (WebSocketDisconnect, json.JSONDecodeError, ValueError):
                return

        tasks = [asyncio.create_task(pump_output()), asyncio.create_task(pump_input())]
        try:
            done, pending = await asyncio.wait(tasks, timeout=900, return_when=asyncio.FIRST_COMPLETED)
            for task in pending:
                task.cancel()
            await asyncio.gather(*pending, return_exceptions=True)
        except (WebSocketDisconnect, asyncio.CancelledError):
            pass
        finally:
            for task in tasks:
                if not task.done():
                    task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
            await asyncio.shield(session.close())

    @app.post("/api/fed/tokens", status_code=201)
    async def create_fed_token(request: Request, payload: FedTokenRequest):
        """本机登录态才能签发；明文令牌只在这里出现一次。"""
        require_auth(request)
        allowed = await asyncio.to_thread(fed_policy.read)
        blocked = [scope for scope in payload.scopes
                   if scope != "view" and not allowed.get(scope, False)]
        if blocked:
            names = "、".join(federation.FedPolicy.FLAGS.get(scope, scope) for scope in blocked)
            raise HTTPException(status_code=422,
                                detail=f"本机还没开放：{names}（先把政策开关打开）")
        try:
            issued = await asyncio.to_thread(fed_grants.issue, payload.label, payload.scopes,
                                             payload.panes, payload.ttl)
        except federation.FederationError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        return issued

    @app.get("/api/fed/tokens")
    async def list_fed_tokens(request: Request):
        require_auth(request)
        return {"tokens": await asyncio.to_thread(fed_grants.listing)}

    @app.patch("/api/fed/tokens/{token_id}")
    async def update_fed_token(request: Request, token_id: str, payload: FedTokenUpdate):
        """改权限 / 范围 / 到期。政策没开放的能力仍然给不了。"""
        require_auth(request)
        if payload.scopes is not None:
            allowed = await asyncio.to_thread(fed_policy.read)
            blocked = [scope for scope in payload.scopes
                       if scope != "view" and not allowed.get(scope, False)]
            if blocked:
                names = "、".join(federation.FedPolicy.FLAGS.get(scope, scope) for scope in blocked)
                raise HTTPException(status_code=422, detail=f"本机还没开放：{names}")
        try:
            return await asyncio.to_thread(
                fed_grants.update, token_id, payload.scopes, payload.panes, payload.ttl,
                payload.label)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail="no such token") from exc
        except federation.FederationError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc

    @app.delete("/api/fed/tokens/{token_id}")
    async def revoke_fed_token(request: Request, token_id: str, purge: int = 0):
        """默认只是吊销（记录留着）；purge=1 才从列表里删掉。"""
        require_auth(request)
        if purge:
            if not await asyncio.to_thread(fed_grants.purge, token_id):
                raise HTTPException(status_code=404, detail="no such token")
            return {"purged": True, "id": token_id}
        if not await asyncio.to_thread(fed_grants.revoke, token_id):
            raise HTTPException(status_code=404, detail="no such token")
        return {"revoked": True, "id": token_id}

    # ---- 联邦（集成端）：记住要拉哪些节点 ---------------------------------
    @app.get("/api/fed/nodes")
    async def list_fed_nodes(request: Request):
        require_auth(request)
        return {"nodes": await asyncio.to_thread(fed_nodes.listing)}

    @app.post("/api/fed/nodes", status_code=201)
    async def add_fed_node(request: Request, payload: FedNodeRequest):
        require_auth(request)
        token, address = federation.parse_auth_key(payload.token)
        base_url = payload.base_url or address
        # 两边都给地址时都要留着：填了内网地址就走直连，key 里带的（可能是 CF 域名）当备用
        fallback_url = payload.fallback_url or (address if base_url != address else "")
        if not payload.base_url and base_url.startswith("https://"):
            # 只有公网地址：问一句对方有没有内网/tailnet 地址。Cloudflare 会把慢链路和
            # 非浏览器 UA 挡在外面（Error 1010），能直连就别绕。
            try:
                info = await asyncio.to_thread(
                    federation.FedClient(base_url, "", token, timeout=6).ping)
            except (federation.FederationError, RuntimeError, OSError, ValueError):
                info = {}
            # tailnet 优先于局域网：云主机上常有一个连不通的 NAT 内网地址（10.0.2.x），
            # 挑错它会让每次请求都先等一次超时
            candidates = sorted(
                (entry for entry in info.get("addresses") or []
                 if entry.get("url") and entry.get("kind") in ("tailnet", "lan")),
                key=lambda entry: 0 if entry["kind"] == "tailnet" else 1)
            if candidates:
                if payload.prefer == "public":
                    # 想走 CF 就保持 base 是公网地址，但把直连记成备用 —— 大文件传输会优先用它
                    fallback_url = candidates[0]["url"]
                else:
                    base_url, fallback_url = candidates[0]["url"], base_url
        if not token:
            raise HTTPException(status_code=422, detail="还差 auth key")
        try:
            node = await asyncio.to_thread(fed_nodes.add, payload.label, payload.prefix,
                                           base_url, fallback_url, token, payload.prefer, payload.allow_bot_create)
        except federation.FederationError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        return node

    @app.put("/api/fed/nodes/{node_id}/bot-creation")
    async def set_node_bot_creation(request: Request, node_id: str, payload: BotCreationPolicy):
        require_auth(request)
        if not await asyncio.to_thread(fed_nodes.set_bot_creation, node_id, payload.allow_bot_create):
            raise HTTPException(404, "子节点不存在")
        return payload

    @app.post("/api/fed/nodes/{node_id}/prefer")
    async def prefer_fed_node(request: Request, node_id: str, payload: FedPreferRequest):
        """换首选线路：直连（tailnet/局域网） ↔ Cloudflare。只是换两条地址的顺序。"""
        require_auth(request)
        try:
            node = await asyncio.to_thread(fed_nodes.set_prefer, node_id, payload.prefer)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail="no such node") from exc
        return node

    @app.post("/api/fed/nodes/{node_id}/route")
    async def route_fed_node(request: Request, node_id: str, payload: FedRouteRequest):
        require_auth(request)
        try:
            return await asyncio.to_thread(fed_nodes.set_route, node_id, payload.kind)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail="no such node") from exc
        except federation.FederationError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc

    @app.post("/api/fed/nodes/{node_id}/addresses")
    async def set_fed_addresses(request: Request, node_id: str, payload: FedNodeAddresses):
        require_auth(request)
        base = (payload.base_url or "").strip().rstrip("/")
        fallback = (payload.fallback_url or "").strip().rstrip("/")
        if not base and not fallback:
            raise HTTPException(status_code=422, detail="至少给一个地址")
        if not base:
            base, fallback = fallback, ""
        for url in (base, fallback):
            if url and not url.startswith(("http://", "https://")):
                raise HTTPException(status_code=422, detail="地址要以 http:// 或 https:// 开头")
        try:
            return await asyncio.to_thread(fed_nodes.set_addresses, node_id,
                                           [{"url": base}, {"url": fallback}])
        except KeyError as exc:
            raise HTTPException(status_code=404, detail="no such node") from exc
        except federation.FederationError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc

    @app.post("/api/fed/nodes/{node_id}/probe")
    async def probe_fed_node(request: Request, node_id: str):
        """"测试"按钮：现问对方一句，别让用户猜在线状态。"""
        require_auth(request)
        try:
            node = await asyncio.to_thread(fed_nodes.get_node, node_id, True)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail="no such node") from exc
        transport = federation.FedTransport(node)
        try:
            info = await asyncio.to_thread(transport.client.ping)
        except (federation.FederationError, RuntimeError, OSError, ValueError) as exc:
            raise HTTPException(status_code=503, detail=str(exc)) from exc
        # ping 是"通不通"；窗格数量只是附加信息，对方正在等它自己的 SSH 探测时别让按钮转 20 秒
        try:
            count = len(await asyncio.to_thread(lambda: transport.client.panes(timeout=6)))
        except (federation.FederationError, RuntimeError, OSError, ValueError):
            count = None
        # 把对方报上来的地址全记下来（tailnet / 局域网 / 域名各一条），
        # 站点上就能按 TS → 局域网 → CF 排序切换，而不是只留最后一条
        advertised = [{"url": entry.get("url"), "kind": entry.get("kind")}
                      for entry in info.get("addresses") or [] if entry.get("url")]
        known = [{"url": entry["url"], "kind": entry["kind"]}
                 for entry in node.get("addresses") or [] if entry.get("url")]
        merged = federation.order_addresses(known + advertised)
        learned = ""
        if merged and [item["url"] for item in merged] != [item["url"] for item in known]:
            try:
                saved = await asyncio.to_thread(fed_nodes.set_addresses, node_id, merged)
                learned = saved.get("base_url") or ""
            except KeyError:
                pass
        return {"ok": True, "host": info.get("host"), "panes": count,
                "prefix": node.get("prefix"), "learned": learned}

    @app.delete("/api/fed/nodes/{node_id}")
    async def remove_fed_node(request: Request, node_id: str):
        require_auth(request)
        if not await asyncio.to_thread(fed_nodes.remove, node_id):
            raise HTTPException(status_code=404, detail="no such node")
        return {"removed": True, "id": node_id}

    @app.post("/api/shares", status_code=201)
    async def create_share(request: Request, payload: ShareCreateRequest):
        require_auth(request)
        if not SHARE_SLUG_RE.fullmatch(payload.slug):
            raise HTTPException(status_code=422, detail="slug must use lowercase letters, numbers, and hyphens")
        pane_id = resolve_pane_ref(payload.pane_id)
        if chat_ref(pane_id) and pane_id.startswith("muse:"):
            # Muse share: snapshot from the message store, input via
            # submit; terminal/model surfaces do not exist, so both
            # grants are forced off whatever the caller asked for.
            plugin = manager.loaded["muse"]
            pane = plugin.session_info(pane_id[5:])
            if pane is None:
                raise HTTPException(404, "Muse 会话不存在")
            if not pane["capabilities"].get("share"):
                raise HTTPException(409, "此 Muse 对话未开放分享")
            transcript_data = {"provider": "muse",
                               "session_id": pane["session_id"]}
            payload.allow_terminal = False
            payload.allow_model_switch = False
        else:
            pane = await asyncio.to_thread(pane_or_404, pane_id)
            if not (pane.get("capabilities") or {}).get("share", True):
                raise HTTPException(409, "此子节点未提供唯一的分享目标，请升级子节点")
            transport, actual_pane_id = pane_transport(pane_id)
            try:
                transcript_data = (await asyncio.to_thread(transport.transcript, actual_pane_id, 1, pane=pane)
                                   if pane_provider(pane) else {})
            except federation.FederationAccessError as exc:
                raise HTTPException(403, "子节点未授予此操作所需的权限") from exc
            except federation.FederationError as exc:
                raise HTTPException(503, "子节点无法读取会话记录，请检查连接和查看权限") from exc
            except (TmuxError, RuntimeError, ValueError):
                # a plain shell pane has no transcript: the share shows the screen instead
                transcript_data = {}
            if payload.allow_model_switch and not (transcript_data.get("session_id") and agent_models.supported(pane_provider(pane))):
                raise HTTPException(422, "当前会话没有可切换模型的聊天记录")
        now = time.time()
        share_id = secrets.token_hex(16)
        password_hash = hash_share_password(payload.password) if payload.password else None
        try:
            with share_lock, share_connection:
                share_connection.execute(
                    "INSERT INTO shares(id, slug, pane_id, provider, session_id, title, password_hash,"
                    " created_at, expires_at, revoked_at, allow_input, allow_model_switch, allow_terminal)"
                    " VALUES (?,?,?,?,?,?,?,?,?,NULL,?,?,?)",
                    (share_id, payload.slug, pane_id, transcript_data.get("provider") or pane_provider(pane) or "",
                     str(transcript_data.get("session_id") or ""), pane.get("title") or pane.get("target") or "tmux",
                     password_hash, now, now + payload.expires_in, payload.allow_input, payload.allow_model_switch, payload.allow_terminal),
                )
        except sqlite3.IntegrityError as exc:
            raise HTTPException(status_code=409, detail="share slug already exists") from exc
        return {"id": share_id, "slug": payload.slug, "url": f"/share/{payload.slug}",
                "expires_at": now + payload.expires_in, "password_protected": bool(password_hash),
                "allow_input": payload.allow_input, "allow_model_switch": payload.allow_model_switch,
                "allow_terminal": payload.allow_terminal}

    @app.get("/api/shares")
    async def list_shares(request: Request):
        require_auth(request)
        with share_lock:
            rows = share_connection.execute(
                "SELECT id,slug,pane_id,provider,session_id,title,created_at,expires_at,revoked_at,"
                "password_hash,allow_input,allow_model_switch,allow_terminal,bot_id FROM shares ORDER BY created_at DESC"
            ).fetchall()
        now = time.time()
        return {"shares": [{
            "id": row["id"], "slug": row["slug"], "url": f"/share/{row['slug']}",
            "bot_id": row["bot_id"], "pane_id": row["pane_id"], "provider": row["provider"], "session_id": row["session_id"],
            "title": row["title"], "created_at": row["created_at"], "expires_at": row["expires_at"],
            "revoked": row["revoked_at"] is not None, "password_protected": bool(row["password_hash"]),
            "allow_input": bool(row["allow_input"]), "allow_model_switch": bool(row["allow_model_switch"]),
            "allow_terminal": bool(row["allow_terminal"]),
            "status": "stopped" if row["revoked_at"] is not None else ("expired" if row["expires_at"] <= now else "active"),
        } for row in rows]}

    @app.put("/api/shares/{share_id}/permissions")
    async def share_permissions(request: Request, share_id: str, payload: SharePermissionsRequest):
        require_auth(request)
        with share_lock:
            row = share_connection.execute("SELECT * FROM shares WHERE id = ?", (share_id,)).fetchone()
        if row is None:
            raise HTTPException(404, "分享不存在")
        if row["bot_id"] and (payload.allow_terminal or payload.allow_model_switch):
            raise HTTPException(422, "Bot 分享仅支持只读或协作权限")
        if row["provider"] == "muse" and (payload.allow_terminal or payload.allow_model_switch):
            raise HTTPException(422, "Muse 分享没有终端或模型切换")
        if payload.allow_model_switch:
            if not row["session_id"]:
                raise HTTPException(422, "当前分享没有可切换模型的聊天记录")
            pane = await asyncio.to_thread(validate_shared_session, row)
            if not agent_models.supported(pane_provider(pane)):
                raise HTTPException(422, "当前会话不支持模型切换")
        with share_lock, share_connection:
            share_connection.execute("UPDATE shares SET allow_input=?, allow_model_switch=?, allow_terminal=? WHERE id=?",
                                     (payload.allow_input, payload.allow_model_switch, payload.allow_terminal, share_id))
        return payload

    @app.post("/api/shares/{share_id}/extend")
    async def extend_share(request: Request, share_id: str, payload: ShareExtendRequest):
        require_auth(request)
        with share_lock, share_connection:
            row = share_connection.execute("SELECT expires_at,revoked_at FROM shares WHERE id = ?", (share_id,)).fetchone()
            if row is None:
                raise HTTPException(status_code=404, detail="share not found")
            if row["revoked_at"] is not None:
                raise HTTPException(status_code=409, detail="stopped share cannot be extended")
            expires_at = max(time.time(), row["expires_at"]) + payload.seconds
            share_connection.execute("UPDATE shares SET expires_at = ? WHERE id = ?", (expires_at, share_id))
        return {"status": "extended", "id": share_id, "expires_at": expires_at}

    @app.put("/api/shares/{share_id}/password")
    async def reset_share_password(request: Request, share_id: str, payload: SharePasswordRequest):
        require_auth(request)
        password_hash = hash_share_password(payload.password) if payload.password else None
        with share_lock, share_connection:
            cursor = share_connection.execute("UPDATE shares SET password_hash = ? WHERE id = ?", (password_hash, share_id))
        if cursor.rowcount == 0:
            raise HTTPException(status_code=404, detail="share not found")
        return {"status": "password_reset", "id": share_id, "password_protected": bool(password_hash)}

    @app.post("/api/shares/{share_id}/stop")
    async def stop_share(request: Request, share_id: str):
        require_auth(request)
        with share_lock, share_connection:
            cursor = share_connection.execute(
                "UPDATE shares SET revoked_at = ? WHERE id = ? AND revoked_at IS NULL", (time.time(), share_id)
            )
        if cursor.rowcount == 0:
            raise HTTPException(status_code=404, detail="active share not found")
        return {"status": "stopped", "id": share_id}

    @app.delete("/api/shares/{share_id}")
    async def delete_share(request: Request, share_id: str):
        require_auth(request)
        with share_lock, share_connection:
            cursor = share_connection.execute("DELETE FROM shares WHERE id = ?", (share_id,))
        if cursor.rowcount == 0:
            raise HTTPException(status_code=404, detail="share not found")
        return {"status": "deleted", "id": share_id}

    @app.get("/share/{slug}")
    async def share_page(request: Request, slug: str):
        headers = {"Cache-Control": "no-store", "Referrer-Policy": "no-referrer",
                   "Content-Security-Policy": "frame-ancestors 'none'"}
        notice = (WEB_DIR / "share.html").read_text(encoding="utf-8")
        try:
            row = get_share(slug, include_bot=True)
        except HTTPException as exc:
            # A person followed a link: say what happened in words, with the same status for programs.
            state = "expired" if exc.status_code == 410 else "missing"
            return HTMLResponse(notice.replace("__SHARE_STATE__", state), status_code=exc.status_code, headers=headers)
        unlocked = not row["password_hash"] or hmac.compare_digest(
            request.cookies.get(share_cookie_name(slug), ""), share_access_token(row)
        )
        if not unlocked:
            return HTMLResponse(notice.replace("__SHARE_STATE__", "locked"), headers=headers)
        held = share_console.grants(row)
        try:
            # The pane list rides in the page when it is at hand, so the first paint needs no extra round trip.
            listed = await asyncio.wait_for(asyncio.shield(asyncio.ensure_future(share_hosts(row, held))), 0.4)
        except (asyncio.TimeoutError, HTTPException, TmuxError, RuntimeError, OSError, ValueError, KeyError,
                federation.FederationError):
            listed = None
        # The visitor gets the console itself. share-mode.js sends its calls to /share/<slug>/c.
        boot = json.dumps({
            "slug": slug, "page": f"/share/{slug}", "base": f"/share/{slug}/c", "title": row["title"],
            "kind": "bot" if row["bot_id"] else "pane", "grants": sorted(held),
            "relay": bool(row["session_id"]), "pane": row["pane_id"] or "",
            "quiet": share_console.quiet(), "hosts": listed,
        }, ensure_ascii=False).replace("<", "\\u003c")
        head = ("<head><script>window.TmuxShare=" + boot + "</script>"
                f'<script src="/assets/share-mode.js?v={SHARE_MODE_HASHES["js"]}"></script>'
                f'<link rel="stylesheet" href="/assets/share-mode.css?v={SHARE_MODE_HASHES["css"]}">')
        return HTMLResponse(console_page().replace("<head>", head, 1), headers={**headers, "X-Share-Unlocked": "1", "X-Console-Page": "1"})

    @app.get("/assets/share-mode.{kind}")
    async def share_mode_asset(kind: str):
        """What turns the console into a share visitor's view: scoped transport and trimmed chrome."""
        if kind not in SHARE_MODE_ASSETS:
            raise HTTPException(404, "asset not found")
        return Response(SHARE_MODE_ASSETS[kind], media_type="text/css" if kind == "css" else "text/javascript",
                        headers={"Cache-Control": "no-store"})

    @app.get("/share-assets/marked.esm.js")
    async def share_marked_asset():
        return FileResponse(
            WEB_DIR / "vendor" / "marked" / "marked.esm.js",
            media_type="text/javascript",
            headers={"Cache-Control": "public, max-age=86400"},
        )

    @app.post("/share/{slug}/login")
    async def share_login(request: Request, slug: str):
        row = get_share(slug, include_bot=True)
        if not row["password_hash"]:
            return RedirectResponse(f"/share/{slug}", status_code=303)
        rate_key = login_key(request, f"share:{slug}")
        login_limiter.check(rate_key)
        body = (await request.body()).decode(errors="replace")
        supplied = parse_qs(body).get("password", [""])[0]
        if not verify_share_password(supplied, row["password_hash"]):
            login_limiter.fail(rate_key)
            return JSONResponse({"detail": "wrong share password"}, status_code=401)
        login_limiter.success(rate_key)
        response = RedirectResponse(f"/share/{slug}", status_code=303)
        response.set_cookie(share_cookie_name(slug), share_access_token(row), httponly=True,
                            samesite="strict", secure=secure_cookie(request), max_age=max(1, int(row["expires_at"] - time.time())),
                            path=f"/share/{slug}")
        return response

    relay_ask_poll = float(os.environ.get("TMUX_WEB_RELAY_ASK_POLL") or 1.5)

    @app.post("/share/{slug}/api/relay-key")
    async def share_relay_key(request: Request, slug: str):
        row = get_share(slug)
        require_share_access(request, row)
        if not row["session_id"]:
            raise HTTPException(409, "Relay 仅支持有聊天记录的会话")
        scope = "w" if row["allow_input"] else "r"
        return JSONResponse({"key": shared_chats.credential(secret, row, scope)}, headers={"Cache-Control":"no-store"})

    def relay_share(request, slug, *, write=False):
        row = get_share(slug)
        token = request.headers.get("authorization", "").removeprefix("Bearer ")
        if not shared_chats.KEY.fullmatch(token) or not hmac.compare_digest(
                token, shared_chats.credential(secret, row, token[0])):
            raise HTTPException(401, "Relay 凭证无效")
        if not row["session_id"] or write and (token[0] != "w" or not row["allow_input"]):
            raise HTTPException(403, "此分享未开放该操作")
        return row

    @app.get("/share/{slug}/api/relay")
    async def read_shared_chat(request: Request, slug: str):
        row = relay_share(request, slug)
        data = await read_share_transcript(row, 20)
        relay_share(request, slug)
        messages = [{"role": m["role"], "text": str(m.get("text") or "")[:2000]}
                    for m in (data.get("messages") or [])[-20:] if m.get("role") in ("user", "assistant")]
        return JSONResponse({"messages": messages}, headers={"Cache-Control":"no-store"})

    @app.post("/share/{slug}/api/relay")
    async def send_shared_chat(request: Request, slug: str, payload: RelayChatMessage):
        row = relay_share(request, slug, write=True)
        if not payload.text.strip() or any((ord(c) < 32 and c not in "\t\n") or ord(c) == 127 for c in payload.text):
            raise HTTPException(422, "请输入聊天文字")
        lock = relay_locks.setdefault(row["pane_id"], asyncio.Lock())
        if lock.locked():
            raise HTTPException(409, "另一条消息正在提交")
        async with lock:
            pane = await asyncio.to_thread(validate_shared_session, row)
            provider = await asyncio.to_thread(pane_provider, pane)
            if not provider or provider != row["provider"]:
                raise HTTPException(409, "分享的聊天工具已改变")
            relay_share(request, slug, write=True)
            if row["provider"] == "muse":
                # Input = direct submit into the Muse queue (offline
                # queues durably, same as the owner Chat).
                await manager.loaded["muse"].submit(
                    pane["session_id"], payload.text, source="share")
                return {"status": "submitted"}
            transport, actual = pane_transport(row["pane_id"])
            try:
                submitted = await asyncio.to_thread(transport.send, actual, payload.text, True, pane=pane)
            except (TmuxError, RuntimeError, OSError, federation.FederationError) as exc:
                raise HTTPException(502, "分享端未确认发送，请先读取对话再决定是否重试") from exc
        return {"status": "unconfirmed" if submitted is False else "submitted"}

    async def relay_turns(row):
        data = await read_share_transcript(row, 300)
        return [m for m in data.get("messages") or [] if m.get("role") in ("user", "assistant")]

    @app.post("/share/{slug}/api/relay/ask")
    async def ask_shared_chat(request: Request, slug: str, payload: RelayChatAsk):
        """One call for a bot that cannot be called back: send, then hold until the turn is answered."""
        row = relay_share(request, slug, write=True)
        before = len(await relay_turns(row))
        sent = await send_shared_chat(request, slug, RelayChatMessage(text=payload.text))
        deadline = time.monotonic() + payload.wait
        reply = seen = ""
        while time.monotonic() < deadline:
            await asyncio.sleep(relay_ask_poll)
            row = relay_share(request, slug, write=True)
            turns = await relay_turns(row)
            # The window may have slid: then the answer is whatever follows the last thing said to it.
            fresh = turns[before:] if len(turns) > before else []
            if not fresh:
                last = max((i for i, m in enumerate(turns) if m["role"] == "user"), default=-1)
                fresh = turns[last + 1:] if before >= 300 else []
            reply = "\n\n".join(str(m.get("text") or "") for m in fresh if m["role"] == "assistant").strip()
            pane = await asyncio.to_thread(validate_shared_session, row)
            if reply and reply == seen and not await asyncio.to_thread(pane_is_busy, pane):
                return JSONResponse({"status": "answered", "reply": reply[:20000]}, headers={"Cache-Control":"no-store"})
            seen = reply
        return JSONResponse({"status": "pending", "sent": sent["status"], "reply": reply[:20000]},
                            headers={"Cache-Control":"no-store"})

    @app.get("/share/{slug}/api/relay/openapi.json")
    async def shared_chat_openapi(request: Request, slug: str):
        """What a cloud bot imports to talk to this one chat. It names no secret and no content."""
        get_share(slug)
        proxied = trust_proxy and (request.headers.get("x-forwarded-proto") or "").lower() == "https"
        origin = ("https" if proxied else request.url.scheme) + "://" + request.headers.get("host", request.url.netloc)
        text = {"type": "object", "required": ["text"], "properties": {"text": {"type": "string", "maxLength": 20000}}}
        reply = {"type": "object", "properties": {
            "status": {"type": "string", "enum": ["answered", "pending"]}, "reply": {"type": "string"}}}
        return JSONResponse({
            "openapi": "3.1.0",
            "info": {"title": "TmuxWeb shared chat", "version": "1",
                     "description": "Talk to one shared agent chat. Send the share's relay key as a Bearer token."},
            "servers": [{"url": origin + "/share/" + slug + "/api"}],
            "components": {"securitySchemes": {"relayKey": {"type": "http", "scheme": "bearer"}}},
            "security": [{"relayKey": []}],
            "paths": {
                "/relay/ask": {"post": {
                    "operationId": "askAgent",
                    "summary": "Send a message and wait for the agent's answer.",
                    "description": "Returns status=answered with the reply. status=pending means the agent is still "
                                   "working: call readChat later instead of asking again.",
                    "requestBody": {"required": True, "content": {"application/json": {"schema": {
                        **text, "properties": {**text["properties"],
                                               "wait": {"type": "integer", "minimum": 5, "maximum": 120, "default": 45}}}}}},
                    "responses": {"200": {"description": "answer or pending",
                                          "content": {"application/json": {"schema": reply}}}}}},
                "/relay": {
                    "get": {"operationId": "readChat", "summary": "Read the latest messages of the chat.",
                            "responses": {"200": {"description": "latest messages", "content": {"application/json": {
                                "schema": {"type": "object", "properties": {"messages": {"type": "array", "items": {
                                    "type": "object", "properties": {"role": {"type": "string"},
                                                                     "text": {"type": "string"}}}}}}}}}}},
                    "post": {"operationId": "sendMessage", "summary": "Send a message without waiting.",
                             "requestBody": {"required": True, "content": {"application/json": {"schema": text}}},
                             "responses": {"200": {"description": "submitted"}}}}},
        }, headers={"Cache-Control": "no-store"})

    def imported_listing():
        with share_lock:
            rows = share_connection.execute(
                "SELECT id, name, url, substr(credential, 1, 1) AS scope FROM imported_chats ORDER BY name, url").fetchall()
        return {"chats": [dict(r) for r in rows]}

    @app.get("/api/imported-chats")
    async def list_imported_chats(request: Request):
        require_auth(request)
        return imported_listing()

    @app.post("/api/imported-chats")
    async def import_shared_chat(request: Request, payload: ImportChatRequest):
        require_auth(request)
        try:
            url, key = shared_chats.import_link(payload.url.strip())
        except ValueError as exc:
            raise HTTPException(422, "无效分享链接：" + str(exc)) from exc
        name = payload.name.strip() or url.split("/")[-1]
        state = secrets.token_hex(24)
        now = time.time()
        draft = import_cipher.encrypt(json.dumps(["import-v2", state, url, name, key]).encode()).decode()
        with share_lock, share_connection:
            share_connection.execute("DELETE FROM share_import_checks WHERE expires<=?", (now,))
            share_connection.execute("INSERT INTO share_import_checks(state,url,expires) VALUES (?,?,?)",
                                     (state, url, now+shared_chats.IMPORT_TTL))
        return JSONResponse({"verify": url+"/import", "state": state, "draft": draft,
                             "relay_proof": shared_chats.import_proof(key, state) if key else ""},
                            status_code=202, headers={"Cache-Control":"no-store"})

    def import_page(markup, status=200):
        return HTMLResponse((WEB_DIR / "share-import.html").read_text().replace("<!--CONTENT-->", markup),
                            status_code=status, headers={"Cache-Control":"no-store","Referrer-Policy":"strict-origin",
                            "X-Frame-Options":"DENY"})

    def import_fields(**values):
        return "".join(f'<input type="hidden" name="{k}" value="{html_escape(v, quote=True)}">' for k,v in values.items())

    def send_import_confirmation(origin, state, slug):
        return import_page('<form method="post" data-forward action="'+html_escape(origin, quote=True)+
                           '/api/imported-chats/confirm">'+import_fields(state=state, slug=slug)+
                           '<button>返回并完成导入</button></form>')

    async def import_form_values(request):
        # These form posts consist of a short nonce, a sealed challenge or a share password.
        data = bytearray()
        async for chunk in request.stream():
            if len(data)+len(chunk)>8192:
                raise HTTPException(413, "导入请求过大")
            data.extend(chunk)
        return dict(urllib.parse.parse_qsl(data.decode("utf-8", errors="replace")))

    @app.post("/share/{slug}/import")
    async def owner_import(request: Request, slug: str):
        row = get_share(slug)
        fields = await import_form_values(request)
        try:
            origin = shared_chats.web_origin(request.headers.get("origin",""))
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from exc
        state = fields.get("state","")
        if not re.fullmatch(r"[a-f0-9]{48}", state):
            raise HTTPException(422, "无效导入请求")
        relay_proof = fields.get("relay_proof", "")
        if relay_proof:
            if not shared_chats.KEY.fullmatch(relay_proof) or not row["session_id"]:
                raise HTTPException(403, "分享的 Relay 凭证无效，请重新复制")
            key = shared_chats.credential(secret, row, relay_proof[0])
            if not hmac.compare_digest(relay_proof, shared_chats.import_proof(key, state)):
                raise HTTPException(403, "分享的 Relay 凭证无效，请重新复制")
        if relay_proof or not row["password_hash"]:
            return send_import_confirmation(origin, state, slug)
        # Bind the return origin to this initial browser submission, never to a URL supplied at login.
        proof = import_cipher.encrypt(json.dumps(["share-login-v2",row["id"],origin,state]).encode()).decode()
        return import_password_page(slug, origin, state, proof)

    def import_password_page(slug, origin, state, proof, error=""):
        return import_page('<h1>输入分享密码</h1><p>验证后导入到 '+html_escape(origin)+'</p>'
            + ('<p role="alert">'+html_escape(error)+'</p>' if error else '')
            + '<form method="post" action="/share/'+slug+'/import/login">'+import_fields(proof=proof)
            + '<label for="password">分享密码</label><input id="password" name="password" type="password" required '
              'maxlength="256" autocomplete="current-password" autofocus><div><button>验证并导入</button>'
            + '<a href="'+html_escape(origin, quote=True)+'/hosts#cancelShare='+state+'">取消</a></div></form>',
            401 if error else 200)

    @app.post("/share/{slug}/import/login")
    async def owner_import_login(request: Request, slug: str):
        row = get_share(slug)
        fields = await import_form_values(request)
        proof = fields.get("proof","")
        try:
            tag, share_id, origin, state = json.loads(import_cipher.decrypt(proof.encode(),ttl=shared_chats.IMPORT_TTL))
            if tag!="share-login-v2" or row["id"]!=share_id:
                raise ValueError
        except (InvalidToken, ValueError, TypeError) as exc:
            raise HTTPException(409, "导入请求已失效") from exc
        rate = login_key(request, f"share:{slug}")
        login_limiter.check(rate)
        if row["password_hash"] and not await asyncio.to_thread(verify_share_password,fields.get("password",""),row["password_hash"]):
            login_limiter.fail(rate)
            return import_password_page(slug, origin, state, proof, "分享密码错误")
        login_limiter.success(rate)
        current = get_share(slug)
        if current["id"] != row["id"] or current["password_hash"] != row["password_hash"]:
            raise HTTPException(409, "分享已更改，请重新导入")
        response = send_import_confirmation(origin, state, slug)
        response.set_cookie(share_cookie_name(slug), share_access_token(current), httponly=True, samesite="strict",
                            secure=secure_cookie(request), max_age=max(1,int(current["expires_at"]-time.time())),
                            path=f"/share/{slug}")
        return response

    @app.post("/api/imported-chats/confirm")
    async def confirm_share_import(request: Request):
        fields = await import_form_values(request)
        state = fields.get("state", "")
        share_url = request.headers.get("origin", "") + "/share/" + fields.get("slug", "")
        # Cross-site form POST from the owner. No admin session is consumed on this leg.
        with share_lock, share_connection:
            matched = share_connection.execute("UPDATE share_import_checks SET confirmed=1 WHERE state=? AND url=? "
                "AND expires>? AND confirmed=0", (state, share_url, time.time())).rowcount
        if not matched:
            raise HTTPException(409, "导入来源不符或请求已过期")
        return import_page('<a data-continue href="/hosts#verifiedShare='+state+'">完成导入</a>')

    @app.post("/api/imported-chats/finish")
    async def finish_share_import(request: Request, payload: dict):
        require_auth(request)
        try:
            draft = payload.get("draft","")
            if not isinstance(draft,str) or len(draft)>8192:
                raise ValueError
            tag,state,url,name,key = json.loads(import_cipher.decrypt(draft.encode(),ttl=shared_chats.IMPORT_TTL))
            if tag!="import-v2":
                raise ValueError
        except (InvalidToken, ValueError, TypeError) as exc:
            raise HTTPException(409, "请重新验证分享") from exc
        with share_lock, share_connection:
            if not share_connection.execute("DELETE FROM share_import_checks WHERE state=? AND confirmed=1 AND expires>?",
                                            (state,time.time())).rowcount:
                raise HTTPException(409, "分享尚未验证或导入请求已失效")
            share_connection.execute(
                "INSERT INTO imported_chats(id,url,name,credential) VALUES(?,?,?,?) "
                "ON CONFLICT(url) DO UPDATE SET name=excluded.name,"
                "credential=CASE WHEN excluded.credential='' THEN imported_chats.credential ELSE excluded.credential END",
                (secrets.token_hex(12), url, name, shared_chats.seal(import_cipher, url, key)))
        return imported_listing()

    @app.delete("/api/imported-chats/{chat_id}")
    async def remove_imported_chat(request: Request, chat_id: str):
        require_auth(request)
        with share_lock, share_connection:
            share_connection.execute("DELETE FROM imported_chats WHERE id=?", (chat_id,))
        return {"removed": True}

    imported_slots = asyncio.Semaphore(6)

    async def imported_exchange(chat_id, text=None):
        if not isinstance(chat_id, str) or not re.fullmatch(r"[a-f0-9]{24}", chat_id):
            raise HTTPException(422, "无效的分享编号")
        if text is not None and (not isinstance(text, str) or not text.strip() or len(text)>20000):
            raise HTTPException(422, "消息长度应为 1 至 20000 字")
        if imported_slots.locked():
            raise HTTPException(429, "分享 Relay 正忙")
        async with imported_slots:
            with share_lock:
                row = share_connection.execute("SELECT * FROM imported_chats WHERE id=?", (chat_id,)).fetchone()
            if row is None:
                raise HTTPException(404, "分享未导入或已移除")
            trusted = {n.get(k, "").rstrip("/") for n in fed_nodes.listing() for k in ("base_url","fallback_url") if n.get(k)}
            try:
                record = shared_chats.unseal(import_cipher, row)
                return await asyncio.to_thread(shared_chats.request_chat, record, text, trusted_origins=trusted)
            except PermissionError as exc:
                raise HTTPException(403, str(exc)) from exc
            except ValueError as exc:
                raise HTTPException(422, str(exc)) from exc
            except (OSError, shared_chats.http.client.HTTPException) as exc:
                raise HTTPException(502, "分享连接中断；发送结果未知时请先读取对话") from exc

    @app.get("/api/imported-chats/{chat_id}/messages")
    async def read_imported_messages(request: Request, chat_id: str):
        require_auth(request)
        return await imported_exchange(chat_id)

    @app.post("/api/imported-chats/{chat_id}/messages")
    async def send_imported_message(request: Request, chat_id: str, payload: RelayChatMessage):
        require_auth(request)
        return await imported_exchange(chat_id, payload.text)

    @app.get("/share/{slug}/api/meta")
    async def share_meta(request: Request, slug: str):
        """What a native client needs before opening a share."""
        row = get_share(slug)
        require_share_access(request, row)
        return {
            "slug": row["slug"],
            "title": row["title"],
            "provider": row["provider"] or None,
            "mode": "transcript" if row["session_id"] else "screen",
            "allow_input": bool(row["allow_input"]), "allow_model_switch": bool(row["allow_model_switch"]),
            "allow_terminal": bool(row["allow_terminal"]),
            "password_protected": bool(row["password_hash"]),
            "expires_at": row["expires_at"],
        }

    @app.get("/share/{slug}/api/transcript")
    async def share_transcript(request: Request, slug: str, limit: int = 300, sig: str = ""):
        row = get_share(slug)
        require_share_access(request, row)
        return await read_share_transcript(row, limit, sig)

    async def read_share_transcript(row, limit, sig=""):
        if row["provider"] == "muse":
            info = muse_share_info(row)
            if info is None:
                raise HTTPException(409, "共享会话已改变")
            data = manager.loaded["muse"].transcript(
                info["session_id"], max(1, min(limit, 500)))
            grants = share_flags(row)
            items = data.get("messages") or []
            revision = hashlib.sha256(repr(
                (row["session_id"], data.get("mtime"), len(items),
                 items[-1].get("id") if items else "")).encode()
            ).hexdigest()[:24]
            if revision == sig:
                return {"unchanged": True, "permissions": grants}
            return data | {"mode": "transcript", "permissions": grants,
                           "signature": revision,
                           "capabilities": info["capabilities"]}
        pane = await asyncio.to_thread(pane_or_404, row["pane_id"])
        transport, actual_pane_id = pane_transport(row["pane_id"])
        chat_attention.visit(row["pane_id"])
        grants = share_flags(row)
        resend_state = resend_manager.status(row["pane_id"])
        if not row["session_id"]:
            try:
                content = await asyncio.to_thread(transport.capture, actual_pane_id, 2000, pane=pane)
            except federation.FederationAccessError as exc:
                raise HTTPException(403, "子节点未授予此操作所需的权限") from exc
            except federation.FederationError as exc:
                raise HTTPException(503, "子节点无法读取共享窗格") from exc
            digest = hashlib.sha1(content.encode()).hexdigest()
            screen_data = {"mode": "screen", "provider": row["provider"] or None, "session_id": None,
                           "mtime": digest, "messages": [], "content": content}
            if resend_state is not None:
                screen_data["resend"] = resend_state
            return screen_data | {"permissions": grants}
        try:
            data = await read_pane_transcript(row["pane_id"], pane, max(1, min(limit, 500)), False)
        except federation.FederationAccessError as exc:
            raise HTTPException(403, "子节点未授予此操作所需的权限") from exc
        except federation.FederationError as exc:
            raise HTTPException(503, "子节点读取聊天失败") from exc
        if str(data.get("session_id") or "") != row["session_id"]:
            raise HTTPException(409, "共享会话已改变")
        data = without_step_previews(data)
        items = data.get("messages") or []
        revision = ""
        if data.get("mtime") is not None and items:
            stamp = (row["session_id"], data["mtime"], len(items), items[-1].get("id"), data.get("tool_steps"))
            revision = hashlib.sha256(repr(stamp).encode()).hexdigest()[:24]
        if revision and revision == sig and not resend_state:
            return {"unchanged": True, "permissions": grants}
        data = data | {"mode": "transcript", "permissions": grants, "signature": revision}
        if resend_state is not None:
            data["resend"] = resend_state
        return data

    def share_flags(row):
        return {flag: bool(row[flag]) for flag in ("allow_input", "allow_model_switch", "allow_terminal")}

    def share_grant(request, slug, flag, input_required):
        row = get_share(slug)
        require_share_access(request, row)
        if not row[flag] or (input_required and not row["allow_input"]):
            raise HTTPException(403, "此分享未开放该操作")
        return row

    async def shared_target(request, slug, flag, *, input_required=False):
        row = share_grant(request, slug, flag, input_required)
        pane = await asyncio.to_thread(validate_shared_session, row)
        current = share_grant(request, slug, flag, input_required)
        if current["id"] != row["id"]:
            raise HTTPException(409, "分享已变更")
        return current, pane

    async def shared_catalog(row):
        catalog = await model_catalog(row["pane_id"])
        return {k: catalog[k] for k in ("current", "presets", "groups", "picker_only")}

    @app.get("/share/{slug}/api/models")
    async def share_models(request: Request, slug: str):
        row, _ = await shared_target(request, slug, "allow_model_switch")
        return await shared_catalog(row)

    @app.post("/share/{slug}/api/model")
    async def share_model(request: Request, slug: str, payload: ModelSwitchRequest):
        row, _ = await shared_target(request, slug, "allow_model_switch")
        original_id = row["id"]
        if not payload.model:
            if payload.provider or not (row["allow_terminal"] and row["allow_input"]):
                raise HTTPException(403, "原生模型菜单需要开放终端和输入")
            transport, actual = pane_transport(row["pane_id"])
            if isinstance(transport, federation.FedTransport):
                try:
                    await asyncio.to_thread(transport.client.shared_screen, actual)
                except federation.FederationError as exc:
                    raise HTTPException(403, "子节点未开放原生终端菜单") from exc
        else:
            catalog = await shared_catalog(row)
            options = {(route["provider"], model) for route in catalog["groups"] for model in route["models"]}
            chosen = (payload.provider, payload.model)
            if not options:
                # Presets belong to no provider; the console labels the group itself.
                options, chosen = {("", model) for model in catalog["presets"]}, ("", payload.model)
            if catalog["picker_only"] or chosen not in options:
                raise HTTPException(422, "请选择此会话提供的模型")
        # Discovery may involve remote I/O. Check the grant and session again before writing.
        row, pane = await shared_target(request, slug, "allow_model_switch")
        if row["id"] != original_id:
            raise HTTPException(409, "分享已变更")
        if not payload.model and not (row["allow_input"] and row["allow_terminal"]):
            raise HTTPException(403, "原生模型菜单需要开放终端和输入")
        try:
            await apply_pane_model(row["pane_id"], pane, payload)
        except federation.FederationAccessError as exc:
            raise HTTPException(403, "子节点未授予此操作所需的权限") from exc
        except federation.FederationError as exc:
            raise HTTPException(503, "子节点未接受模型切换") from exc
        return {"status": "sent"}

    @app.get("/share/{slug}/api/terminal")
    async def share_terminal(request: Request, slug: str):
        row, pane = await shared_target(request, slug, "allow_terminal")
        transport, actual = pane_transport(row["pane_id"])
        try:
            if isinstance(transport, federation.FedTransport):
                data = await asyncio.to_thread(transport.client.shared_screen, actual)
                content = data["content"]
            else:
                content = await asyncio.to_thread(transport.capture, actual, 100, pane=pane, visible_only=True)
        except federation.FederationAccessError as exc:
            raise HTTPException(403, "子节点未授予此操作所需的权限") from exc
        except (RuntimeError, OSError, ValueError, federation.FederationError) as exc:
            raise HTTPException(503, "无法读取共享终端，请检查连接及子节点的版本和终端权限") from exc
        return {"content": content, "permissions": share_flags(row)}

    @app.post("/share/{slug}/api/terminal/input")
    async def share_terminal_input(request: Request, slug: str, payload: InputRequest):
        row, pane = await shared_target(request, slug, "allow_terminal", input_required=True)
        transport, actual = pane_transport(row["pane_id"])
        try:
            if isinstance(transport, federation.FedTransport):
                data = await asyncio.to_thread(transport.client.shared_input, actual, payload.text, payload.submit)
                submitted = data.get("submitted")
            else:
                submitted = await asyncio.to_thread(transport.send, actual, payload.text, payload.submit, pane=pane)
        except federation.FederationAccessError as exc:
            raise HTTPException(403, "子节点未授予此操作所需的权限") from exc
        except (RuntimeError, OSError, ValueError, federation.FederationError) as exc:
            raise HTTPException(503, "共享终端未接受输入") from exc
        return {"status": "pasted_not_submitted" if submitted is False else "sent"}

    @app.post("/share/{slug}/api/terminal/key")
    async def share_terminal_key(request: Request, slug: str, payload: KeyRequest):
        row, pane = await shared_target(request, slug, "allow_terminal", input_required=True)
        if payload.key not in ALLOWED_KEYS:
            raise HTTPException(422, "不支持此按键")
        transport, actual = pane_transport(row["pane_id"])
        try:
            if isinstance(transport, federation.FedTransport):
                await asyncio.to_thread(transport.client.shared_key, actual, payload.key)
            else:
                await asyncio.to_thread(transport.send_key, actual, payload.key, pane=pane)
        except federation.FederationAccessError as exc:
            raise HTTPException(403, "子节点未授予此操作所需的权限") from exc
        except (RuntimeError, OSError, ValueError, federation.FederationError) as exc:
            raise HTTPException(503, "共享终端未接受按键") from exc
        return {"status": "sent"}

    @app.post("/share/{slug}/api/input")
    async def share_input(request: Request, slug: str, payload: InputRequest):
        row, _ = await shared_target(request, slug, "allow_input")
        resend_manager.cancel(row["pane_id"], "superseded")
        transport, actual_pane_id = pane_transport(row["pane_id"])
        try:
            submitted = await asyncio.to_thread(transport.send, actual_pane_id, payload.text, payload.submit)
        except federation.FederationAccessError as exc:
            raise HTTPException(403, "子节点未授予此操作所需的权限") from exc
        except federation.FederationError as exc:
            raise HTTPException(503, "子节点未接受输入，请检查输入权限或连接") from exc
        if submitted is None:
            submitted = True
        if payload.submit and not submitted:
            # The paste landed but Enter never moved it: hand it to the
            # background retry instead of failing it, and keep the 200 -
            # the text did arrive, so a 503 would be a lie.
            status, retrying = retry_or_fail(resend_manager, row["pane_id"], payload.text)
            return {"status": status, "submit": payload.submit,
                    "submitted": False, "retrying": retrying}
        return {"status": "sent", "submit": payload.submit, "submitted": submitted}

    @app.get("/manifest.webmanifest")
    async def web_manifest() -> FileResponse:
        """Public on purpose: a browser installs the PWA before anyone logs in."""
        return FileResponse(WEB_DIR / "manifest.webmanifest", media_type="application/manifest+json")

    @app.get("/sw.js")
    async def service_worker() -> FileResponse:
        return FileResponse(
            WEB_DIR / "sw.js",
            media_type="text/javascript",
            headers={"Service-Worker-Allowed": "/", "Cache-Control": "no-cache"},
        )

    @app.get("/assets/shell.{kind}")
    async def shell_asset(kind: str):
        """The session sidebar shared by /home and /grid."""
        if kind not in {"css", "js"}:
            raise HTTPException(status_code=404, detail="asset not found")
        media = "text/css" if kind == "css" else "text/javascript"
        return FileResponse(WEB_DIR / "assets" / f"shell.{kind}", media_type=media,
                            headers={"Cache-Control": "no-store"})

    @app.get("/assets/sidebar-toolbar.{kind}")
    async def sidebar_toolbar_asset(kind: str):
        """Scrollable tools shared by the console, board and grid."""
        if kind not in SIDEBAR_ASSETS:
            raise HTTPException(status_code=404, detail="asset not found")
        media = "text/css" if kind == "css" else "text/javascript"
        return Response(SIDEBAR_ASSETS[kind], media_type=media,
                        headers={"Cache-Control": "no-store"})

    @app.get("/assets/theme.css")
    async def theme_stylesheet() -> FileResponse:
        """Theme palettes; they re-point the CSS variables every page already uses."""
        return FileResponse(WEB_DIR / "assets" / "theme.css", media_type="text/css",
                            headers={"Cache-Control": "no-store"})

    @app.get("/assets/theme.js")
    async def theme_script() -> FileResponse:
        """Applies the remembered theme before first paint (no cream flash on a dark theme)."""
        return FileResponse(WEB_DIR / "assets" / "theme.js", media_type="text/javascript",
                            headers={"Cache-Control": "no-store"})

    @app.get("/assets/recents.css")
    async def recents_stylesheet() -> FileResponse:
        """The shared 「最近」 block: one stylesheet for console, board and grid."""
        return FileResponse(WEB_DIR / "assets" / "recents.css", media_type="text/css",
                            headers={"Cache-Control": "no-store"})

    @app.get("/assets/recents.js")
    async def recents_script() -> FileResponse:
        """The shared 「最近」 block: pins, favourites, rename, height and folding in one place."""
        return FileResponse(WEB_DIR / "assets" / "recents.js", media_type="text/javascript",
                            headers={"Cache-Control": "no-store"})

    @app.get("/assets/image-viewer.css")
    async def image_viewer_stylesheet() -> FileResponse:
        """在应用内查看聊天里上传的图片（缩放/返回），不再跳到裸图片页。"""
        return FileResponse(WEB_DIR / "assets" / "image-viewer.css", media_type="text/css",
                            headers={"Cache-Control": "no-store"})

    @app.get("/assets/image-viewer.js")
    async def image_viewer_script() -> FileResponse:
        return FileResponse(WEB_DIR / "assets" / "image-viewer.js", media_type="text/javascript",
                            headers={"Cache-Control": "no-store"})

    @app.get("/assets/path-links.css")
    async def path_links_stylesheet() -> FileResponse:
        """Chat text that mentions a path: dotted-underline link styling."""
        return FileResponse(WEB_DIR / "assets" / "path-links.css", media_type="text/css",
                            headers={"Cache-Control": "no-store"})

    @app.get("/assets/path-links.js")
    async def path_links_script() -> FileResponse:
        """Chat text that mentions a path: detect, then open dir / file / markdown preview."""
        return FileResponse(WEB_DIR / "assets" / "path-links.js", media_type="text/javascript",
                            headers={"Cache-Control": "no-store"})

    @app.get("/assets/room-tools.js")
    async def room_tools_script():
        # Home and Grid load the same composer helpers on first room open.
        require = ("uploads.js", "composer-files.js", "upload-cards.js", "translation.js")
        return Response(b";\n".join((WEB_DIR/"assets"/n).read_bytes() for n in require),
                        media_type="text/javascript", headers={"Cache-Control":"no-cache"})

    @app.get("/assets/composer-files.css")
    async def composer_files_stylesheet() -> FileResponse:
        """Chat attachments: one stylesheet for the console composer and the embedded preview."""
        return FileResponse(WEB_DIR / "assets" / "composer-files.css", media_type="text/css",
                            headers={"Cache-Control": "no-store"})

    @app.get("/assets/uploads.js")
    async def uploads_script() -> FileResponse:
        """分块上传 / 断点续传：聊天附件和文件面板共用一份。"""
        return FileResponse(WEB_DIR / "assets" / "uploads.js", media_type="text/javascript",
                            headers={"Cache-Control": "no-store"})

    @app.get("/assets/composer-files.js")
    async def composer_files_script() -> FileResponse:
        """Chat attachments: upload / thumbnail / delete in one place, shared by both composers."""
        return FileResponse(WEB_DIR / "assets" / "composer-files.js", media_type="text/javascript",
                            headers={"Cache-Control": "no-store"})

    @app.get("/assets/home-card-detail.js")
    async def home_card_detail_script() -> FileResponse:
        return FileResponse(WEB_DIR / "assets" / "home-card-detail.js", media_type="text/javascript",
                            headers={"Cache-Control": "no-store"})

    @app.get("/assets/pane-preview.css")
    async def pane_preview_stylesheet() -> FileResponse:
        """The hover preview panel shared by the home cards and the sidebar rows."""
        return FileResponse(WEB_DIR / "assets" / "pane-preview.css", media_type="text/css",
                            headers={"Cache-Control": "no-store"})

    @app.get("/assets/pane-preview.js")
    async def pane_preview_script() -> FileResponse:
        """TmuxPanePreview — one implementation of "hover a row, see the last message"."""
        return FileResponse(WEB_DIR / "assets" / "pane-preview.js", media_type="text/javascript",
                            headers={"Cache-Control": "no-store"})

    @app.get("/assets/downloads.css")
    async def downloads_stylesheet() -> FileResponse:
        """Download confirmation sheet (mobile must confirm before downloading)."""
        return FileResponse(WEB_DIR / "assets" / "downloads.css", media_type="text/css",
                            headers={"Cache-Control": "no-store"})

    @app.get("/assets/harness-maintenance.js")
    async def harness_asset():
        return FileResponse(WEB_DIR / "assets" / "harness-maintenance.js", media_type="text/javascript", headers={"Cache-Control": "no-cache"})

    @app.get("/assets/downloads.js")
    async def downloads_script() -> FileResponse:
        """TmuxDownload.maybe(href, {name, meta}) — ask on touch devices, download directly on desktop."""
        return FileResponse(WEB_DIR / "assets" / "downloads.js", media_type="text/javascript",
                            headers={"Cache-Control": "no-store"})

    @app.get("/assets/prompt-card.js")
    async def prompt_card_script() -> FileResponse:
        """agent 交互菜单卡片：把 pane 里等着的选择渲染成按钮。"""
        return FileResponse(WEB_DIR / "assets" / "prompt-card.js", media_type="text/javascript",
                            headers={"Cache-Control": "no-store"})

    @app.get("/assets/chat-search.js")
    async def chat_search_script() -> FileResponse:
        """对话内搜索：命中高亮、上下跳、重渲染后自动补盖。"""
        return FileResponse(WEB_DIR / "assets" / "chat-search.js", media_type="text/javascript",
                            headers={"Cache-Control": "no-store"})

    @app.get("/assets/perf-budget.js")
    async def perf_budget_script() -> FileResponse:
        """性能预算采样（?perf=1）：帧时间/长任务/节点数，超标就是 bug。"""
        return FileResponse(WEB_DIR / "assets" / "perf-budget.js", media_type="text/javascript",
                            headers={"Cache-Control": "no-store"})

    @app.get("/assets/agents-panel.js")
    async def agents_panel_script() -> FileResponse:
        """子 agent 调用图：谁问过谁、问到哪一步了。"""
        return FileResponse(WEB_DIR / "assets" / "agents-panel.js", media_type="text/javascript",
                            headers={"Cache-Control": "no-store"})

    @app.get("/assets/needs-you-inbox.js")
    async def needs_you_inbox_script() -> FileResponse:
        """等你回答收件箱：亮灯历史 + 未读数，打开即标已读；也在 console bundle 里。"""
        return FileResponse(WEB_DIR / "assets" / "needs-you-inbox.js", media_type="text/javascript",
                            headers={"Cache-Control": "no-store"})

    @app.get("/assets/markdown-cjk.js")
    async def markdown_cjk_script() -> FileResponse:
        """中文加粗的围栏修正：**任务：**它 这种写法默认不会渲染成粗体。"""
        return FileResponse(WEB_DIR / "assets" / "markdown-cjk.js", media_type="text/javascript",
                            headers={"Cache-Control": "no-store"})

    @app.get("/assets/upload-cards.css")
    async def upload_cards_style() -> FileResponse:
        """聊天气泡里附件的预览样式。"""
        return FileResponse(WEB_DIR / "assets" / "upload-cards.css", media_type="text/css",
                            headers={"Cache-Control": "no-store"})

    @app.get("/assets/upload-cards.js")
    async def upload_cards_script() -> FileResponse:
        """把 `user uploaded file “a.png”` 换成图片预览/文件片。"""
        return FileResponse(WEB_DIR / "assets" / "upload-cards.js", media_type="text/javascript",
                            headers={"Cache-Control": "no-store"})

    @app.get("/assets/video-cards.css")
    async def video_cards_style() -> FileResponse:
        """视频卡片样式：聊天页和看板共用一份。"""
        return FileResponse(WEB_DIR / "assets" / "video-cards.css", media_type="text/css",
                            headers={"Cache-Control": "no-store"})

    @app.get("/assets/video-cards.js")
    async def video_cards_script() -> FileResponse:
        """聊天里把视频链接变成就播放器（preload=metadata，不点不下载）。"""
        return FileResponse(WEB_DIR / "assets" / "video-cards.js", media_type="text/javascript",
                            headers={"Cache-Control": "no-store"})

    @app.get("/assets/transfer.js")
    async def transfer_script() -> FileResponse:
        """直连传输：探测内网/Tailscale 源站、拿票据、把字节搬过去（拿不到就回落 CF）。"""
        return FileResponse(WEB_DIR / "assets" / "transfer.js", media_type="text/javascript",
                            headers={"Cache-Control": "no-store"})

    @app.get("/assets/plugins-ui.js")
    async def plugins_ui_script():
        """Sidebar buttons contributed by plugins; no-store so a plugin edit shows up on reload."""
        return FileResponse(WEB_DIR / "assets" / "plugins-ui.js", media_type="text/javascript",
                            headers={"Cache-Control": "no-store"})

    @app.get("/assets/muse-accounts.js")
    async def muse_accounts_script() -> FileResponse:
        """Muse plugin settings (headless accounts); no-store like settings."""
        return FileResponse(WEB_DIR / "assets" / "muse-accounts.js", media_type="text/javascript",
                            headers={"Cache-Control": "no-store"})

    @app.get("/assets/workbuddy-settings.js")
    async def workbuddy_settings_script() -> FileResponse:
        """WorkBuddy plugin settings (headless login); no-store like settings."""
        return FileResponse(WEB_DIR / "assets" / "workbuddy-settings.js", media_type="text/javascript",
                            headers={"Cache-Control": "no-store"})

    @app.get("/assets/bot-activity.js")
    async def bot_activity_asset() -> FileResponse:
        return FileResponse(WEB_DIR / "assets" / "bot-activity.js", media_type="text/javascript",
                            headers={"Cache-Control": "no-store"})

    @app.get("/assets/settings.js")
    async def settings_asset() -> FileResponse:
        """The settings panel shared by the console and /grid."""
        return FileResponse(WEB_DIR / "assets" / "settings.js", media_type="text/javascript",
                            headers={"Cache-Control": "no-store"})

    @app.get("/assets/console.bundle.js")
    async def console_bundle() -> Response:
        """The console scripts as one bundle, built once at startup.

        Served with no-store unless the request carries the content-hash ?v=
        (injected into index.html at serve time); a versioned URL is immutable
        via the versioned_asset_cache middleware. theme.js is deliberately not
        in the bundle: it must run synchronously before first paint.
        """
        return Response(content=CONSOLE_BUNDLE_BYTES, media_type="application/javascript",
                        headers={"Cache-Control": "no-store"})

    @app.get("/assets/terminal.bundle.js")
    async def terminal_bundle() -> Response:
        """The terminal library, loaded on demand; immutable under its content-hash ?v=."""
        return Response(content=TERMINAL_BUNDLE_BYTES, media_type="application/javascript",
                        headers={"Cache-Control": "no-store"})

    @app.get("/assets/console-app.js")
    async def console_app() -> Response:
        """The console app module (was a 156KB inline script in index.html).

        Same versioning contract as the bundle: unversioned is no-store, the
        ?v=<content hash> URL injected into index.html is immutable.
        """
        return Response(content=CONSOLE_APP_BYTES, media_type="application/javascript",
                        headers={"Cache-Control": "no-store"})

    @app.get("/assets/console.css")
    async def console_styles() -> Response:
        """The console styles as one bundle, built once at startup.

        Same versioning contract as the bundle: unversioned is no-store, the
        ?v=<content hash> URL injected into index.html is immutable.
        """
        return Response(content=CONSOLE_CSS_BYTES, media_type="text/css",
                        headers={"Cache-Control": "no-store"})

    @app.get("/assets/art/{filename}")
    async def workspace_art(filename: str) -> FileResponse:
        if filename not in {"tidal-720.webp", "soundings-360.webp", "soundings-720.webp", "bot-workshop-492.webp"}:
            raise HTTPException(status_code=404, detail="illustration not found")
        return FileResponse(WEB_DIR / "assets" / filename, media_type="image/webp")

    @app.get("/assets/app-icon.svg")
    async def app_icon_svg() -> FileResponse:
        return FileResponse(WEB_DIR / "app-icon.svg", media_type="image/svg+xml")

    @app.get("/assets/app-icon-maskable-{size}.png")
    async def app_icon_maskable_png(size: int):
        if size not in {192, 512}:
            raise HTTPException(status_code=404, detail="icon not found")
        return FileResponse(WEB_DIR / f"app-icon-maskable-{size}.png", media_type="image/png")

    @app.get("/assets/app-icon-{size}.png")
    async def app_icon_png(size: int):
        if size not in {32, 180, 192, 512}:
            raise HTTPException(status_code=404, detail="icon not found")
        return FileResponse(WEB_DIR / f"app-icon-{size}.png", media_type="image/png")

    @app.get("/assets/xterm/{filename}")
    async def xterm_asset(filename: str):
        # The vendored libraries are public like the console's own scripts: a share visitor loads them too.
        if filename not in {"xterm.css", "xterm.js", "addon-fit.js"}:
            raise HTTPException(status_code=404, detail="asset not found")
        return FileResponse(WEB_DIR / "vendor" / "xterm" / filename)

    @app.get("/assets/mermaid/{filename}")
    async def mermaid_asset(filename: str):
        if filename != "mermaid.min.js":
            raise HTTPException(status_code=404, detail="asset not found")
        return FileResponse(WEB_DIR / "vendor" / "mermaid" / filename,
                            media_type="application/javascript",
                            headers={"Cache-Control": "public, max-age=604800"})

    @app.get("/assets/ansi_up.js")
    async def ansi_up_asset():
        return FileResponse(WEB_DIR / "vendor" / "ansi_up" / "ansi_up.js", media_type="text/javascript")

    @app.get("/assets/marked.esm.js")
    async def marked_asset():
        return FileResponse(WEB_DIR / "vendor" / "marked" / "marked.esm.js", media_type="text/javascript")

    @app.get("/api/panes")
    async def list_panes(request: Request):
        require_auth(request)
        try:
            panes = [pane_metadata(pane) for pane in await asyncio.to_thread(tmux.list_panes)]
            numbers = await asyncio.to_thread(home.ensure_numbers, [pane["id"] for pane in panes])
            for pane in panes:
                if pane["id"] in numbers:
                    pane["number"] = numbers[pane["id"]]
            return {"panes": panes}
        except TmuxError as exc:
            raise HTTPException(status_code=503, detail=str(exc)) from exc

    # Accessed only on the app event loop. The full sweep and single-host refresh
    # share the same probe, including when several clients open a cold sidebar.
    host_probes: dict[str, asyncio.Task] = {}

    def probe_host(public: dict, previous: dict) -> dict:
        row = {k: v for k, v in public.items()
               if k not in ("panes", "status", "error", "stale", "listing_state")}
        host_id, kind = row["id"], row["kind"]
        reachable = False
        started = time.monotonic()
        timings = {}
        stage, reason = "setup", ""
        runner, saved = None, {}
        try:
            if kind == "local":
                panes = [pane_metadata(pane) for pane in tmux.list_panes()]
                for pane in panes:
                    pane.setdefault("host_id", "localhost")
                    pane.setdefault("window_name", "")
            elif kind == "fed":
                node = fed_nodes.get_node(host_id, include_token=True)
                runner = federation.FedTransport(node)
                if hasattr(runner, "ping"):
                    runner.ping()
                    reachable = True
                panes = [pane | {"prefix": row["prefix"]} for pane in runner.list_panes()]
            else:
                saved = remote_hosts.get_host(host_id, include_credential=True)
                runner = runner_for(saved)
                if hasattr(runner, "list_timings"):
                    runner.list_timings = timings
                if hasattr(runner, "ping"):
                    ws = saved.get("transport") == "agent" and agent_status_provider and (
                        agent_status_provider(host_id) or {}).get("agent_online")
                    stage = "ws" if ws else ("jump" if getattr(runner, "jump_chain", None) else "tcp")
                    ping_start = time.monotonic()
                    try:
                        runner.ping(timeout=float(os.environ.get("TMUX_WEB_HOSTS_PING_TIMEOUT", "3")))
                    finally:
                        timings[stage + "_ms"] = host_history.elapsed(ping_start)
                    reachable = True
                timeout = int(os.environ.get("TMUX_WEB_HOSTS_LIST_TIMEOUT", "8"))
                stage = "list"
                list_start = time.monotonic()
                try:
                    panes = [pane_metadata(pane) for pane in runner.list_panes(timeout=timeout)]
                finally:
                    duration = host_history.elapsed(list_start)
                    timings["list_ms"] = max(0, duration - timings.get("ssh_ms", 0))
        except Exception as exc:  # Report a transport failure on its own host row.
            reason = host_history.reason_for(exc)
            if stage == "list" and "ssh_ms" not in timings and "ssh" in getattr(runner, "used_transports", ()):
                stage = "ssh"
                timings["ssh_ms"] = timings.pop("list_ms")
            known = previous.get("listing_state") in ("fresh", "cached") or bool(previous.get("panes"))
            row.update(status="online" if reachable else "offline", error=str(exc),
                       panes=previous.get("panes", []), listing_state="cached" if known else "unavailable")
            if known:
                row["stale"] = True
        else:
            stage = "ok"
            try:
                home.apply_bot_titles(host_id, panes)
            except sqlite3.Error:
                LOGGER.warning("Could not read saved Bot chat names for %s", host_id, exc_info=True)
            row.update(status="online", panes=panes, listing_state="fresh", panes_observed_at=time.time())
        if kind == "ssh" and saved:
            used = getattr(runner, "used_transports", ())
            route = "ssh" if "ssh" in used else "ws" if "agent" in used or "ws_ms" in timings else "ssh"
            observations.record(host_id, {
                "at": time.time(), "status": row["status"], "listing": row["listing_state"],
                "route": route, "auth": saved.get("auth_type", "") if route == "ssh" else "",
                "stage": stage, "reason": reason, "total_ms": host_history.elapsed(started),
                "panes": len(row["panes"]), **timings,
            })
        return row

    def host_probe(public: dict, previous: dict) -> asyncio.Task:
        key = public["id"]
        if key not in host_probes:
            async def run():
                try:
                    return await asyncio.to_thread(probe_host, public, previous)
                finally:
                    host_probes.pop(key, None)
            host_probes[key] = asyncio.create_task(run())
        return host_probes[key]

    async def refresh_one_host(host_id: str, payload: dict) -> dict | None:
        target = next((row for row in payload["hosts"] if row["id"] == host_id), None)
        if target is None:
            return None
        row = await asyncio.shield(host_probe(target, target))
        # Another host may have finished while this one was waiting.
        latest = hosts_snapshot["value"] or payload
        if any(h["id"] == host_id and h is not target for h in latest["hosts"]):
            return latest  # A create or another refresh superseded this probe.
        # Number and alias at snapshot-write time: a cache hit must not
        # re-scan every pane (ensure_numbers + fingerprint hashes) per poll.
        fresh = number_panes(
            {"hosts": [row if h["id"] == host_id else h for h in latest["hosts"]]})
        hosts_snapshot["value"] = fresh
        hosts_snapshot["revision"] += 1
        return fresh

    async def refresh_snapshot_after_close(host_id: str) -> None:
        """A close the web itself performed is known at once: re-list that one
        host into the snapshot instead of leaving the favourite card unknown
        until the next snapshot cycle. Best effort — the kill already happened,
        so a refresh failure must never turn the close into an error."""
        cached = hosts_snapshot["value"]
        if cached is None:
            return
        try:
            await refresh_one_host(host_id, cached)
        except Exception:  # noqa: BLE001 - a stale snapshot is harmless
            LOGGER.warning("snapshot refresh after close failed for %s", host_id, exc_info=True)

    def number_panes(payload):
        """给每台的每个 pane 补上短编号（跨主机唯一，首次见到时分配）。

        接受 `[...hosts]` 或 `{"hosts": [...]}`，返回同样的形状 —— 快照里存的是后者。
        """
        hosts = payload.get("hosts") if isinstance(payload, dict) else payload
        pane_ids = [pane.get("id") for host in hosts for pane in (host.get("panes") or [])
                    if pane.get("id") and host.get("kind") != "fed"]
        numbers = home.ensure_numbers(pane_ids)
        for host in hosts:
            for pane in host.get("panes") or []:
                number = numbers.get(pane.get("id"))
                if number:
                    pane["number"] = number
        pane_aliases.annotate(hosts)
        return payload

    def hosts_refresh() -> asyncio.Task:
        if hosts_snapshot["task"] is None:
            async def run():
                try:
                    return await build_hosts_snapshot()
                finally:
                    hosts_snapshot["task"] = None
            task = asyncio.create_task(run())
            def report_failure(done):
                if not done.cancelled() and done.exception():
                    LOGGER.error("hosts snapshot refresh failed", exc_info=done.exception())
            task.add_done_callback(report_failure)
            hosts_snapshot["task"] = task
        return hosts_snapshot["task"]

    async def build_hosts_snapshot() -> dict:
        previous = {r["id"]: r for r in (hosts_snapshot["value"] or {}).get("hosts", [])}
        hosts = [{"id": "localhost", "name": "localhost", "kind": "local"}]
        for remote in remote_hosts.list_hosts():
            public = {k: remote[k] for k in ("id", "name", "hostname", "port", "username", "auth_type", "fingerprint")}
            hosts.append(dict(public, kind="ssh"))
        for node in fed_nodes.listing():
            if node.get("enabled", True):
                hosts.append({"id": node["id"], "name": node.get("label") or node["prefix"],
                              "kind": "fed", "prefix": node["prefix"],
                              "url": node.get("base_url") or node.get("fallback_url")})
        rows = await asyncio.gather(*(host_probe(h, previous.get(h["id"], {})) for h in hosts))
        latest = {r["id"]: r for r in (hosts_snapshot["value"] or {}).get("hosts", [])}
        # Preserve a newer single-host refresh while the sweep was waiting for a peer.
        rows = [latest[r["id"]] if r["id"] in latest and latest[r["id"]] is not previous.get(r["id"])
                else r for r in rows]
        payload = {"hosts": number_panes(rows)}
        hosts_snapshot.update(value=payload, at=time.time(),
                              revision=hosts_snapshot["revision"] + 1)
        return payload

    @app.get("/api/hosts")
    async def list_hosts(request: Request, refresh: int = 0, host: str = "", status_only: bool = False):
        require_auth(request)
        if status_only:
            # Reuse the sidebar probes without fetching harness catalogs or serializing panes.
            data = hosts_snapshot["value"]
            if data and refresh and host:
                data = await refresh_one_host(host, data)
            if data is None or (not (refresh and host) and time.time() - hosts_snapshot["at"] >= hosts_snapshot["ttl"]):
                data = await asyncio.shield(hosts_refresh())
            return PlainJSONResponse({"hosts": [{k: h.get(k) for k in ("id", "status", "listing_state")}
                                                for h in data["hosts"]]})
        return await hosts_response(request, refresh, host)

    async def hosts_source(refresh=0, host=""):
        cached = hosts_snapshot["value"]
        if host and refresh and cached is not None:
            refreshed = await refresh_one_host(host, cached)
            if refreshed is not None:
                return refreshed
        if cached is not None and not refresh:
            # Even a conditional request must schedule an expired sweep.
            if time.time() - hosts_snapshot["at"] >= hosts_snapshot["ttl"]:
                hosts_refresh()
            return cached
        return await asyncio.shield(hosts_refresh())

    async def hosts_payload(refresh=0, host=""):
        return await manager.with_chat_sessions(await hosts_source(refresh, host))

    async def hosts_response(request, refresh, host):
        source = await hosts_source(refresh, host)
        revision = hosts_snapshot["revision"]
        started = time.monotonic()
        offered = request.headers.get("if-none-match", "")
        if (offered and not refresh and hosts_merged["revision"] == revision
                and started - hosts_merged["at"] < hosts_merged["ttl"]):
            body, etag = hosts_merged["body"], hosts_merged["etag"]
        else:
            body = PlainJSONResponse(await manager.with_chat_sessions(source)).body
            # Gzip and identity are equivalent, but not byte-identical.
            etag = 'W/"%s"' % hashlib.sha256(body).hexdigest()[:32]
            # A refresh or a faster provider merge can finish while we await.
            # Never stamp an older result with the new snapshot's revision.
            if (source is hosts_snapshot["value"] and revision == hosts_snapshot["revision"]
                    and started >= hosts_merged["at"]):
                hosts_merged.update(revision=revision, at=started, body=body, etag=etag)
        headers = {"ETag": etag, "Cache-Control": "private, no-cache", "Vary": "Accept-Encoding"}
        tags = [tag.strip().removeprefix("W/") for tag in offered.split(",")]
        if etag.removeprefix("W/") in tags or "*" in tags:
            return Response(status_code=304, headers=headers)
        return Response(body, media_type="application/json", headers=headers)

    def mcp_validation_error(exc: ValidationError) -> McpToolError:
        """Pydantic input errors are tool errors, not 500s."""
        details = "; ".join(
            "%s: %s" % (".".join(str(part) for part in error["loc"]), error["msg"])
            for error in exc.errors())
        return McpToolError(details or str(exc))

    def resolve_mcp_host(value: str) -> str:
        """Accept a host id, a host name or "localhost" - names are friendlier.

        Same resolution RelayTools._resolve_host does over HTTP, but in-process.
        Unknown values pass through untouched so the caller still reports them;
        federated nodes are not in the remote-hosts store, so they pass through
        too and the session helpers' fed_node check still sees them.
        """
        wanted = (value or "").strip()
        if wanted in ("", "localhost"):
            return "localhost"
        try:
            hosts = remote_hosts.list_hosts()
        except (RuntimeError, OSError):
            return wanted
        for host in hosts:
            if wanted in (host.get("id"), (host.get("name") or "")):
                return host.get("id") or wanted
        for host in hosts:
            if (host.get("name") or "").lower() == wanted.lower():
                return host.get("id") or wanted
        return wanted

    def mcp_http_error(exc: HTTPException) -> McpToolError:
        """Keep the REST status in the tool error text.

        JSON-RPC has no status channel, so a bare message would collapse the
        409/422/503 distinction the REST routes make; prefix it instead.
        """
        return McpToolError("%s: %s" % (exc.status_code, exc.detail),
                            tail=getattr(exc, "tail", "") or "")

    async def mcp_send_file_chunked(target: str, file_name: str, directory: str,
                                    data: bytes | Path, tag: str, *, pinned=None) -> dict:
        """Feed bytes through the shared chunked upload, 1MB at a time.

        Same chunk size, token and 409-resume semantics as the browser uploader
        and the stdio relay: a chunk the far side already has is answered with
        its offset, and the loop resumes from there instead of starting over.
        """
        offset = 0
        size = (await asyncio.to_thread(data.stat)).st_size if isinstance(data, Path) else len(data)
        def block(at):
            if isinstance(data, Path):
                with data.open("rb") as f:
                    f.seek(at)
                    return f.read(mcp_relay.SEND_CHUNK)
            return data[at:at + mcp_relay.SEND_CHUNK]
        if not size:
            return await upload_response(target, file_name, directory, 0, 0, "", b"", pinned=pinned)
        conflicts = 0
        result: dict = {}
        while offset < size:
            chunk = await asyncio.to_thread(block, offset) if isinstance(data, Path) else block(offset)
            if not chunk:
                raise HTTPException(409, "source file changed")
            out = await upload_response(target, file_name, directory, offset, size, tag,
                                        chunk, pinned=pinned)
            if isinstance(out, JSONResponse):
                if out.status_code != 409:
                    raise HTTPException(status_code=out.status_code,
                                        detail="upload failed with status %s" % out.status_code)
                conflicts += 1
                try:
                    offset = mcp_relay.resume_offset(json.loads(out.body).get("offset"), size, conflicts)
                except mcp_relay.RelayError as exc:
                    raise HTTPException(status_code=409, detail=str(exc)) from exc
                continue
            result = out
            try:
                offset = mcp_relay.upload_progress(out, offset, len(chunk), size)
            except mcp_relay.RelayError as exc:
                raise HTTPException(status_code=502, detail=str(exc)) from exc
        return result

    async def perform_mcp_tool(name: str, arguments: dict) -> dict:
        """Same semantics as mcp_relay.py, but executed in-process (no python3 on the client)."""
        arguments = arguments or {}
        if name in manager.tools:
            try:
                result = await manager.call_tool(name, arguments)
            except PluginError as exc:
                raise McpToolError(str(exc)) from exc
            except Exception as exc:
                logger.exception("Plugin tool failed: %s", name)
                raise McpToolError("Plugin tool failed") from exc
            else:
                return result if isinstance(result, dict) else {"result": result}
        if name in mcp_relay.SHARE_TOOLS:
            if name == "list_shared_chats":
                return imported_listing()
            if name == "send_shared_chat" and not isinstance(arguments.get("text"), str):
                raise McpToolError("text is required")
            try:
                return await imported_exchange(arguments.get("id"), arguments.get("text") if name == "send_shared_chat" else None)
            except HTTPException as exc:
                raise McpToolError(str(exc.detail)) from exc
        if name == "run_command":
            command = str(arguments.get("command") or "").strip()
            if not command:
                raise McpToolError("command must not be empty")
            if len(command) > 20000:
                raise McpToolError("command is longer than 20000 characters")
            if (os.environ.get("TMUX_WEB_EXEC") or "on").strip().lower() in {"0", "off", "false", "no"}:
                raise McpToolError("exec 已被 TMUX_WEB_EXEC=off 关闭")
            timeout = max(1, min(int(arguments.get("timeout") or 60), 600))
            return await run_exec(str(arguments.get("host") or "").strip(), command,
                                  str(arguments.get("cwd") or "").strip(), timeout,
                                  max(1000, min(int(arguments.get("max_output") or 200000), 2000000)))
        if name == "list_remote_hosts":
            hosts = await asyncio.to_thread(remote_hosts.list_hosts)
            return {"hosts": [
                {"id": host.get("id"), "name": host.get("name"), "hostname": host.get("hostname"),
                 "port": host.get("port"), "username": host.get("username"),
                 "auth_type": host.get("auth_type"), "jump_host_id": host.get("jump_host_id") or "",
                 "jump_path": " -> ".join((hop.get("name") if hop.get("inline")
                                           else hop.get("name") or hop["id"])
                                          for hop in remote_hosts.jump_chain(host, limit=jump_max_depth)),
                 "jump_spec": host.get("jump_spec") or "",
                 "tmux_path": host.get("tmux_path") or "",
                 "fingerprint": host.get("fingerprint") or ""}
                for host in hosts
            ]}
        if name == "add_remote_host":
            auth_type = str(arguments.get("auth_type") or "agent").strip() or "agent"
            if auth_type not in AUTH_TYPES:
                raise McpToolError("auth_type must be agent, password or key")
            try:
                payload = RemoteHostCreateRequest(
                    name=str(arguments.get("name") or "").strip(),
                    hostname=str(arguments.get("hostname") or "").strip(),
                    username=str(arguments.get("username") or "").strip(),
                    port=int(arguments.get("port") or 22),
                    auth_type=auth_type,
                    credential=str(arguments.get("credential") or ""),
                    jump_host_id=str(arguments.get("jump_host") or "").strip(),
                    jump_spec=str(arguments.get("jump") or "").strip(),
                    verify=bool(arguments.get("verify", True)),
                )
            except ValidationError as exc:
                raise mcp_validation_error(exc) from exc
            try:
                created = await store_remote_host(payload)
            except HTTPException as exc:
                raise McpToolError(str(exc.detail)) from exc
            return {"host": {key: created.get(key) for key in
                             ("id", "name", "hostname", "port", "username", "auth_type",
                              "jump_host_id", "jump_spec")},
                    "note": "the console sidebar picks it up on its next refresh"}
        if name == "remove_remote_host":
            host_id = str(arguments.get("id") or "").strip()
            if not host_id:
                raise McpToolError("id is required")
            if not await asyncio.to_thread(remote_hosts.delete_host, host_id):
                raise McpToolError("no such host")
            return {"id": host_id, "removed": True}
        if name == "publish_home_card":
            title = str(arguments.get("title") or "").strip()
            if not title:
                raise McpToolError("title is required")
            try:
                card = await asyncio.to_thread(home.add_card, title, str(arguments.get("body") or ""),
                                               home_ref(str(arguments.get("pane") or "")), str(arguments.get("kind") or "note"))
            except ValueError as exc:
                raise McpToolError(str(exc)) from exc
            return {"card": card, "visible_at": "/home"}
        if name == "list_home":
            limit = max(1, min(int(arguments.get("limit") or 20), 60))
            return await build_home_payload(True, pane=str(arguments.get("pane") or ""), listing=limit)
        if name == "remove_home_card":
            card_id = str(arguments.get("id") or "").strip()
            if not card_id:
                raise McpToolError("id is required")
            if not await asyncio.to_thread(home.delete_card, card_id):
                raise McpToolError("no such card")
            return {"id": card_id, "removed": True}
        if name in mcp_relay.ROOM_TOOLS or name == "room_create_harness":
            # Room identity is a twroom_ grant, never the shared server
            # token / cookie / anonymous credential and never caller.
            # Grant bearers are dispatched in mcp_endpoint before here.
            raise McpToolError(
                "403: room tools require a twroom_ grant bound to the "
                "room and member (Bearer on /mcp, or TMUXWEB_ROOM_GRANT "
                "in the stdio relay environment); the shared token and "
                "caller do not authorize room tools")
        if name in mcp_relay.PROJECT_TOOLS:
            try:
                if name == "list_projects":
                    return mcp_relay.project_listing(await asyncio.to_thread(home.project_snapshot))
                project = project_name(arguments.get("project"))
                if name == "create_project":
                    return await asyncio.to_thread(home.create_project, project)
                target = mcp_relay.project_target(name, arguments)
                return await edit_memberships(target, [project] if name == "join_project" else [],
                                              [] if name == "join_project" else [project])
            except HTTPException as exc:
                raise McpToolError(str(exc.detail)) from exc
            except ValueError as exc:
                raise McpToolError(str(exc)) from exc
        if name == "list_agents":
            peers = await asyncio.to_thread(pane_states_cached, 3.0, 30.0, True)
            peers = peers + await asyncio.to_thread(external_peers)
            if not arguments.get("include_non_agents", False):
                peers = [peer for peer in peers if peer.get("provider")]
            return {"agents": [
                {
                    "target": peer["id"],
                    "number": peer.get("number"),
                    **({"search_aliases": peer["search_aliases"]} if peer.get("search_aliases") else {}),
                    "handle": peer.get("handle") or peer["id"],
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
        if name in ("ask_agent", "task_create", "task_status", "task_heartbeat", "task_finish"):
            try:
                args = dict(arguments)
                if name in ("ask_agent", "task_create"):
                    args.update(caller=mcp_relay.checked_caller(args.get("caller")), require_caller=True)
                    args.setdefault("source", "mcp")
                    if name == "task_create":
                        args["max_wait"] = 0
                    return await durable_ask(RelayAskRequest(**args), jobs_only=name=="task_create")
                rid = args.pop("request_id", "")
                if not isinstance(rid, str) or not re.fullmatch(relay_jobs.ID, rid):
                    raise McpToolError("Invalid request_id")
                if name == "task_status":
                    return relay_jobs.public(jobs.store.lookup(rid))
                model = relay_jobs.Result if name == "task_finish" else relay_jobs.Receipt
                return jobs.finish(rid, model(**args))
            except RelayTimeoutError as exc:
                # Non-pane plugin chats and bot inboxes still use their own wait protocol.
                raise McpToolError(str(exc), exc.tail) from exc
            except (ValueError, TypeError) as exc:
                raise McpToolError(str(exc)) from exc
            except HTTPException as exc:
                raise mcp_http_error(exc) from exc
        if name == "request_file_review":
            try:
                return await create_file_review(FileReviewRequest(**arguments))
            except (HTTPException, ValueError) as exc:
                raise McpToolError(str(exc)) from exc
        if name == "relay_tasks":
            pane = str(arguments.get("pane") or "").strip()
            if not pane:
                raise McpToolError("pane is required")
            if not arguments.get("stage"):
                return {"items": await asyncio.to_thread(calls_store.tasks, resolve_pane_ref(pane))}
            return await update_relay_task(str(arguments.get("id") or ""), TaskUpdate(**arguments))
        if name == "send_agent":
            target = str(arguments.get("target") or "").strip()
            text = str(arguments.get("text") or "").strip()
            if not target or not text:
                raise McpToolError("target and text are required")
            try:
                returning = mcp_relay.wants_result(arguments)
                if returning and len(text) > 20000:
                    raise ValueError("text exceeds 20000 characters")
                result = await perform_relay_message(RelayMessageRequest(
                    target=target, text=text[:20000],
                    **{k: arguments[k] for k in ("chat_id", "in_reply_to") if k in arguments},
                    delegate=returning or arguments.get("delegate") is True,
                    return_result=returning, agent_only=returning, submit=bool(arguments.get("submit", True)),
                    caller=mcp_relay.checked_caller(arguments.get("caller")), require_caller=True), retry=False)
            except ValueError as exc:
                raise McpToolError(str(exc)) from exc
            except HTTPException as exc:
                raise mcp_http_error(exc) from exc
            return dict(result, sent=result["submitted"])
        if name == "read_agent":
            target = str(arguments.get("target") or "").strip()
            if not target:
                raise McpToolError("target is required")
            transport, pane_id = await asyncio.to_thread(pane_transport, target)
            try:
                if arguments.get("transcript"):
                    limit = max(1, min(int(arguments.get("limit") or 50), 300))
                    data = await asyncio.to_thread(transport.transcript, pane_id, limit)
                    return {"target": target, "provider": data.get("provider"),
                            "session": data.get("session_id"), "messages": data.get("messages", [])}
                history = max(10, min(int(arguments.get("lines") or 80), 5000))
                content = await asyncio.to_thread(transport.capture, pane_id, history)
                return {"target": target, "content": content}
            except (TmuxError, RuntimeError, OSError, ValueError) as exc:
                raise McpToolError(str(exc)) from exc
        if name == "create_session":
            if any(arguments.get(field) for field in
                   ("full_access", "trust_workspace", "bot_name")):
                raise McpToolError(
                    "403: full_access/trust_workspace/bot_name are not "
                    "available on the MCP create_session surface (no "
                    "privilege escalation or automatic trust)")
            try:
                payload = SessionCreateRequest(
                    host=resolve_mcp_host(str(arguments.get("host") or "localhost")),
                    name=str(arguments.get("name") or ""),
                    path=str(arguments.get("path") or ""),
                    agent=str(arguments.get("agent") or ""),
                    agent_args=str(arguments.get("agent_args") or ""),
                    bot_id=str(arguments.get("bot_id") or ""),
                    interface_mode=str(arguments.get("interface_mode") or ""),
                    idempotency_key=str(arguments.get("idempotency_key") or ""),
                    create_dir=bool(arguments.get("create_dir", True)),
                    keep_open=bool(arguments.get("keep_open", True)),
                    structured_chat=arguments.get("structured_chat") is True,
                    kimi_chat=arguments.get("kimi_chat") is True,
                )
            except ValidationError as exc:
                raise mcp_validation_error(exc) from exc
            try:
                result = await create_session_idempotent(payload)
            except HTTPException as exc:
                raise mcp_http_error(exc) from exc
            session = result.get("session") or {}
            panes = result.get("panes") or []
            pane_id = panes[0].get("id") if panes else None
            number = panes[0].get("number") if panes else None
            return {"host": result.get("host", payload.host),
                    "session": session.get("session", payload.name),
                    "path": session.get("path", payload.path),
                    "created_dir": session.get("created_dir", False),
                    "command": session.get("command", ""),
                    "pane": pane_id, "number": number,
                    "handle": panes[0].get("handle") if panes else None
                    or (f"#{number}" if number else pane_id),
                    "duplicate": bool(result.get("duplicate"))}
        if name == "kill_session":
            pane = str(arguments.get("pane") or "").strip()
            if pane:
                try:
                    killed = await kill_pane_impl(pane)
                except HTTPException as exc:
                    raise mcp_http_error(exc) from exc
                return {"scope": "pane", "pane": killed.get("pane", pane),
                        "session": killed.get("session", ""),
                        "session_alive": killed.get("session_alive", False), "killed": True}
            session_name = str(arguments.get("session") or "").strip()
            if not session_name:
                raise McpToolError("pane or session is required")
            try:
                killed = await kill_session_impl(
                    session_name, resolve_mcp_host(str(arguments.get("host") or "localhost")))
            except HTTPException as exc:
                raise mcp_http_error(exc) from exc
            return {"scope": "session", "host": killed.get("host", ""),
                    "session": killed.get("session", session_name), "killed": True}
        if name == "send_file":
            target = str(arguments.get("target") or "").strip()
            if not target:
                raise McpToolError("target is required")
            content = arguments.get("content")
            if content is None:
                if arguments.get("path"):
                    raise McpToolError(
                        "server-side /mcp cannot read a file from the caller's machine: "
                        "send base64 `content` instead of `path`")
                raise McpToolError("content is required (base64 file bytes)")
            try:
                data = base64.b64decode(str(content), validate=True)
            except ValueError as exc:
                raise McpToolError("content is not valid base64") from exc
            file_name = str(arguments.get("name") or "").strip()
            if not file_name:
                raise McpToolError("name is required with content")
            limit = int(os.environ.get("TMUXWEB_SEND_FILE_MAX") or 64 * 1024 * 1024)
            if len(data) > limit:
                raise McpToolError("file is %d bytes, over the %d limit" % (len(data), limit))
            if "chat_id" in arguments or "in_reply_to" in arguments:
                async def chunks():
                    for start in range(0, len(data), 1024*1024):
                        yield data[start:start+1024*1024]
                try:
                    return await app.state.publish_bot_file(
                        target, mcp_relay.checked_caller(arguments.get("caller")),
                        arguments.get("chat_id"), arguments.get("in_reply_to"),
                        file_name, chunks(), arguments.get("notify", True))
                except ValueError as exc:
                    raise McpToolError(str(exc)) from exc
                except HTTPException as exc:
                    raise mcp_http_error(exc) from exc
            try:
                _transport, _actual, pane = await file_target(target)
                base = pane.get("path") or ""
                directory = base.rstrip("/") + "/upload_files" if base else ""
            except HTTPException as exc:
                raise mcp_http_error(exc) from exc
            # token 只认字母数字/-/_：取文件身份的哈希，同一份文件重试能找回同一个
            # .part 续传，换了内容就不会错续到旧文件上（和 stdio relay 同一算法）。
            tag = "mc" + hashlib.sha1(
                ("%s:%d:%s" % (file_name, len(data),
                               hashlib.sha256(data).hexdigest())).encode()).hexdigest()[:16]
            try:
                if len(data) == 0:
                    out = await upload_response(target, file_name, directory, 0, 0, "", b"")
                    result = out if isinstance(out, dict) else {"path": None, "size": 0}
                else:
                    result = await mcp_send_file_chunked(target, file_name, directory, data, tag)
            except HTTPException as exc:
                raise mcp_http_error(exc) from exc
            note = str(arguments.get("note") or "").strip()
            sent = False
            if arguments.get("notify", True):
                try:
                    transport, pane_id = await asyncio.to_thread(pane_transport, target)
                    message = mcp_relay.file_notice(result.get("path") or file_name, len(data), note)
                    submitted = await asyncio.to_thread(transport.send, pane_id, message, True)
                    sent = submitted is not False
                except (TmuxError, RuntimeError, OSError, ValueError):
                    sent = False
            return {"target": target, "path": result.get("path"),
                    "size": result.get("size", len(data)), "notified": sent}
        raise McpToolError("unknown tool: %s" % name)

    @app.put("/api/fed/nodes/{node_id}/relay-device")
    async def bind_relay_device(request: Request, node_id: str, payload: RelayDeviceBinding):
        require_auth(request)
        try:
            fed_nodes.bind_relay_device(node_id, payload.public_key)
        except KeyError as exc:
            raise HTTPException(404, "unknown child node") from exc
        except federation.FederationError as exc:
            raise HTTPException(409, str(exc)) from exc
        return {"node": node_id, "public_key": payload.public_key}

    @app.delete("/api/fed/nodes/{node_id}/relay-device")
    async def unbind_relay_device(request: Request, node_id: str):
        require_auth(request)
        if not fed_nodes.unbind_relay_device(node_id):
            raise HTTPException(404, "no device binding")
        return {"removed": True}

    @app.post("/api/relay/grants", status_code=201)
    async def issue_host_relay_grant(request: Request, payload: HostRelayGrantRequest):
        require_auth(request)
        if not mcp_auth_required:
            raise HTTPException(409, "enable MCP authentication before issuing child credentials")
        caller = relay_address(payload.caller)
        local = re.fullmatch(r"#([1-9][0-9]{0,4})", payload.target.strip())
        local_target = None
        if local:
            target = ("localhost", int(local[1]))
            _, local_target = await asyncio.to_thread(local_relay_target, target[1])
        else:
            target = relay_address(payload.target)
        if caller[0] == target[0]:
            raise HTTPException(422, "select two different child nodes")
        try:
            grant = fed_nodes.issue_relay(caller, target, payload.ttl, local_target)
        except federation.FederationError as exc:
            raise HTTPException(409, str(exc)) from exc
        return JSONResponse(grant, status_code=201, headers={"Cache-Control": "no-store"})

    @app.delete("/api/relay/grants/{grant_id}")
    async def revoke_host_relay_grant(request: Request, grant_id: str):
        require_auth(request)
        if not fed_nodes.revoke_relay(grant_id):
            raise HTTPException(404, "unknown relay grant")
        return {"revoked": True}

    receipts = relay_receipts.RelayReceipts(fed_nodes)

    async def submit_scoped_task(grant, args, caller, pane, handle):
        parent, child = caller["id"], pane["id"]
        lock = relay_locks.setdefault(child, asyncio.Lock())
        if lock.locked():
            raise HTTPException(409, "another relay request is using this pane; retry with the same request_id")
        async with lock:
            existing = await asyncio.to_thread(receipts.lookup, grant["id"], args["request_id"], args["text"])
            if existing:
                return relay_receipts.public(existing, handle)
            transport, actual = pane_transport(child)
            try:
                origin, dest = await asyncio.gather(read_pane_transcript(parent, caller, 1, False),
                                                    read_pane_transcript(child, pane, 1, False))
            except (RuntimeError, OSError, federation.FederationError) as exc:
                raise HTTPException(503, "cannot verify the originating and target conversations") from exc
            if not origin.get("session_id") or not dest.get("session_id"):
                raise HTTPException(409, "both agents need a bound conversation")
            prompt, screen = await read_prompt(child)
            if dest.get("waiting") or prompt or relay.classify(screen) == "busy":
                raise HTTPException(409, "target is busy or waiting for user input")
            row, fresh = await asyncio.to_thread(receipts.reserve, grant, args["request_id"], args["text"],
                                                 parent, origin["session_id"], child, dest["session_id"])
            if fresh:
                envelope = relay.build_prompt(args["text"], row["marker"], "host relay · 完成或失败后回报最终结果")
                try:
                    submitted = await asyncio.to_thread(transport.send, actual, envelope, True, pane=pane)
                except federation.FederationAccessError:
                    await asyncio.to_thread(receipts.denied, row["call"])
                    submitted = False
                except (federation.FederationError, RuntimeError, OSError, ValueError):
                    LOGGER.warning("Dispatch outcome unknown for relay call %s", row["call"], exc_info=True)
                    submitted = False
                await asyncio.to_thread(receipts.dispatched, row["call"], submitted is not False)
                row = await asyncio.to_thread(receipts.lookup, grant["id"], args["request_id"])
            return relay_receipts.public(row, handle)

    def scoped_receipt_status(grant, args, handle):
        ident = args.get("request_id")
        if ident is None:
            return {"items":[{"request_id": r["request_id"], "call": r["call"], "delivery": r["delivery"],
                              "pane": split_pane_ref(r["parent"])[1], "session": r["origin_session"]}
                             for r in receipts.inbox(grant["id"])]}
        if args.get("close_tracking"):
            receipts.close(grant["id"], ident)
        if "delivery" in args:
            receipts.ack(grant["id"], ident, args["delivery"])
        row = receipts.lookup(grant["id"], ident)
        if not row:
            raise ValueError("404: unknown receipt on this route")
        return relay_receipts.public(row, handle)

    async def scoped_relay_tool(grant, params):
        if not isinstance(params, dict):
            raise McpToolError("422: invalid tool request")
        name, args = params.get("name"), params.get("arguments", {})
        handle = f"{grant['target_prefix']}#{grant['target_number']}"
        try:
            if not isinstance(name, str):
                raise ValueError("422: invalid tool name")
            if name in mcp_relay.HANDOFF_TOOLS:
                caller = await asyncio.to_thread(numbered_relay_pane, grant["caller_node"], grant["caller_number"])
                if grant["target_node"] == "localhost":
                    source, identity = await asyncio.to_thread(local_relay_target, grant["target_number"])
                    if identity != grant["local_target"]:
                        raise ValueError("交接来源已切换")
                else:
                    source = await asyncio.to_thread(numbered_relay_pane, grant["target_node"], grant["target_number"])
                return await handoff_query(name, args, (caller["id"], source["id"]))
            host_relay.validate(name, args, handle)
            if name == "relay_receipts":
                return await asyncio.to_thread(scoped_receipt_status, grant, args, handle)
            if name == "send_agent" and "request_id" in args:
                existing = await asyncio.to_thread(receipts.lookup, grant["id"], args["request_id"], args["text"])
                if existing:
                    return relay_receipts.public(existing, handle)
            if name != "list_agents":
                caller = await asyncio.to_thread(numbered_relay_pane, grant["caller_node"], grant["caller_number"])
            if grant["target_node"] == "localhost":
                pane, identity = await asyncio.to_thread(local_relay_target, grant["target_number"])
                if identity != grant["local_target"]:
                    raise HTTPException(409, "local pane was replaced; issue a new route")
            else:
                pane = await asyncio.to_thread(numbered_relay_pane, grant["target_node"], grant["target_number"])
            provider = pane.get("provider") or transcript_reader.provider_for_command(pane.get("command"))
            if not provider:
                raise HTTPException(409, "the allowed pane is not running a recognized agent")
            if name == "list_agents":
                return {"agents": [{"handle": handle, "target": handle, "provider": provider}]}
            if name == "send_agent" and "request_id" in args:
                return await submit_scoped_task(grant, args, caller, pane, handle)
            if name == "send_agent" and not args.get("return_result"):
                result = await perform_relay_message(RelayMessageRequest(
                    caller=caller["id"], target=pane["id"], text=args["text"]), retry=False)
                return {"target": handle, "submitted": result["submitted"], "call": result["call"], "return_result": False}
            result = await perform_relay_ask(RelayAskRequest(
                caller=caller["id"], target=pane["id"], question=args["text"] if name == "send_agent" else args["question"],
                source="host relay", timeout=args.get("timeout", 240)))
            receipt = {"target": handle, "reply": result["reply"], "call": result["call"]}
            if name == "send_agent":
                receipt.update(return_result=True, submitted=True, return_state="inline")
            return receipt
        except RelayTimeoutError as exc:
            # Only the reply carrying this call's marker may leave this scoped route.
            raise McpToolError("504: timed out waiting for the target's reply") from exc
        except HTTPException as exc:
            raise mcp_http_error(exc) from exc
        except (federation.FederationError, TmuxError, OSError) as exc:
            raise McpToolError("503: relay node unavailable") from exc
        except ValueError as exc:
            raise McpToolError(str(exc)) from exc

    def require_mcp_auth(request: Request) -> dict | None:
        # LAN-only deployments can skip the bearer header: TMUX_WEB_MCP_AUTH=off
        header = request.headers.get("authorization", "").split(None, 1)
        if len(header) == 2 and header[0].lower() == "bearer" and header[1].startswith("twbot_"):
            return dict(external_routes.authenticate(header[1]), kind="external_bot")
        if len(header) == 2 and header[0].lower() == "bearer" and header[1].startswith("twrelay_"):
            grant = fed_nodes.verify_relay(header[1])
            if not grant or request.method != "POST":
                raise HTTPException(401, "invalid host relay credential or device proof")
            return dict(grant, kind="host_relay")
        if len(header) == 2 and header[0].lower() == "bearer" and header[1].startswith(room_mod.GRANT_PREFIX):
            try:
                return dict(room_store.lookup_grant(header[1]), kind="room_grant")
            except room_mod.RoomError as exc:
                raise HTTPException(exc.status, exc.detail) from exc
        if len(header) == 2 and header[0].lower() == "bearer" and header[1].startswith(mcp_file_grants.PREFIX):
            try:
                return mcp_file_grants.lookup(header[1])
            except ValueError as exc:
                raise HTTPException(401, "invalid file credential") from exc
        if mcp_auth_required or fed_nodes.has_nodes():
            require_auth(request)
        return None

    @app.post("/mcp")
    async def mcp_endpoint(request: Request):
        """Streamable-HTTP MCP endpoint: agents point a URL here instead of spawning python3."""
        grant = require_mcp_auth(request)
        child_relay = grant is not None and grant.get("kind") == "host_relay"
        external = grant is not None and grant.get("kind") == "external_bot"
        room_grant = grant is not None and grant.get("kind") == "room_grant"
        try:
            if grant is None:
                payload = await request.json()
            else:
                body = bytearray()
                limit = min(upload_limit, int(os.environ.get("TMUXWEB_SEND_FILE_MAX") or 64 * 1024 * 1024))
                body_limit = 4 * ((limit + 2) // 3) + 16384
                if child_relay or room_grant:
                    body_limit = 256 * 1024
                async for chunk in request.stream():
                    if len(body) + len(chunk) > body_limit:
                        raise HTTPException(413, "request exceeds size limit")
                    body.extend(chunk)
                if child_relay:
                    token = request.headers["authorization"].split(None, 1)[1]
                    try:
                        nonce, expires = relay_device.verify_proof(grant["public_key"], token, body, request.headers)
                    except ValueError as exc:
                        raise HTTPException(401, "invalid host relay device proof") from exc
                    if not await asyncio.to_thread(fed_nodes.claim_relay_nonce, grant, nonce, expires):
                        raise HTTPException(401, "expired, revoked or reused host relay device proof")
                payload = json.loads(body)
        except (ValueError, UnicodeDecodeError):
            return JSONResponse({"jsonrpc": "2.0", "id": None,
                                 "error": {"code": -32700, "message": "invalid JSON"}}, status_code=400)
        if not isinstance(payload, dict):
            return JSONResponse({"jsonrpc": "2.0", "id": None,
                                 "error": {"code": -32600, "message": "batch requests are not supported"}},
                                status_code=400)
        request_id = payload.get("id")
        method = payload.get("method")
        if request_id is None:
            # notifications (initialized, cancelled, ...) need no body
            return Response(status_code=202)

        def reply(result: dict) -> JSONResponse:
            return JSONResponse({"jsonrpc": "2.0", "id": request_id, "result": result})

        def tool_text(value: object, *, is_error: bool = False) -> dict:
            text = value if isinstance(value, str) else json.dumps(value, ensure_ascii=False)
            return {"content": [{"type": "text", "text": text}], "isError": is_error}

        if method == "initialize":
            instructions = (bot_relay.BOT_INSTRUCTIONS if external else
                            mcp_relay.EXECUTOR_INSTRUCTIONS if grant is None else "")
            return reply({"protocolVersion": MCP_PROTOCOL_VERSION,
                          **({"instructions": instructions} if instructions else {}),
                          "capabilities": {"tools": {"listChanged": False}},
                          "serverInfo": {"name": "tmuxweb-relay", "version": RELEASE_VERSION}})
        if method == "ping":
            return reply({})
        if method == "tools/list":
            if room_grant:
                # Exactly the eight room-specific tools plus the
                # existing create_session (joined owner/coordinator
                # with create_harness only); identity is the grant.
                return reply({"tools": mcp_relay.grant_tool_schemas()})
            if external:
                return reply({"tools": bot_relay.schemas()})
            if child_relay:
                return reply({"tools": host_relay.schemas(f"{grant['target_prefix']}#{grant['target_number']}")})
            if grant is not None:
                return reply({"tools": [mcp_file_grants.schema(grant)]})
            plugin_tools = manager.tool_schemas() if authenticated(request) else []
            return reply({"tools": mcp_relay.tool_schemas(require_project_caller=True, require_relay_caller=True, shared=authenticated(request)) + plugin_tools})
        if method == "tools/call":
            params = payload.get("params") or {}
            try:
                if room_grant:
                    if not isinstance(params, dict) or not isinstance(
                            params.get("arguments", {}), dict):
                        raise McpToolError("422: invalid room tool request")
                    if params.get("name") == "create_session":
                        arguments = params.get("arguments") or {}
                        if any(arguments.get(field) for field in
                               ("agent_args", "full_access",
                                "trust_workspace", "bot_name",
                                "inherit_skills", "inherit_mcp")):
                            raise McpToolError(
                                "403: agent_args/full_access/"
                                "trust_workspace/bot_name/inherit_* are "
                                "refused on grant-scoped create_session")
                        try:
                            payload = SessionCreateRequest(
                                host=resolve_mcp_host(str(
                                    arguments.get("host") or "localhost")),
                                name=str(arguments.get("name") or ""),
                                path=str(arguments.get("path") or ""),
                                agent=str(arguments.get("agent") or ""),
                                bot_id=str(arguments.get("bot_id") or ""),
                                interface_mode=str(
                                    arguments.get("interface_mode") or ""),
                                idempotency_key=str(
                                    arguments.get("idempotency_key") or ""),
                                create_dir=bool(
                                    arguments.get("create_dir", True)),
                                keep_open=bool(
                                    arguments.get("keep_open", True)),
                                structured_chat=arguments.get(
                                    "structured_chat") is True,
                                kimi_chat=arguments.get("kimi_chat") is True)
                        except ValidationError as exc:
                            raise mcp_validation_error(exc) from exc
                        try:
                            created = await create_session_idempotent(
                                payload, grant=grant)
                        except HTTPException as exc:
                            raise mcp_http_error(exc) from exc
                        session = created.get("session") or {}
                        panes = created.get("panes") or []
                        pane_id = panes[0].get("id") if panes else None
                        number = panes[0].get("number") if panes else None
                        result = {
                            "host": created.get("host", payload.host),
                            "session": session.get("session", payload.name),
                            "path": session.get("path", payload.path),
                            "created_dir": session.get("created_dir", False),
                            "command": session.get("command", ""),
                            "pane": pane_id, "number": number,
                            "handle": (panes[0].get("handle") if panes
                                       else None)
                            or (f"#{number}" if number else pane_id),
                            "duplicate": bool(created.get("duplicate")),
                            "idempotency_key":
                                created.get("idempotency_key", "")}
                    elif params.get("name") not in mcp_relay.ROOM_TOOLS:
                        raise McpToolError(
                            "403: room grant credential only permits the "
                            "eight room tools plus create_session")
                    else:
                        try:
                            result = await room_grant_tool(
                                grant, params["name"],
                                params.get("arguments") or {})
                        except HTTPException as exc:
                            raise mcp_http_error(exc) from exc
                elif external:
                    if not isinstance(params, dict):
                        raise McpToolError("422: invalid bot tool request")
                    try:
                        result = await external_tool(grant, params.get("name"), params.get("arguments", {}),
                                                     scope=request.scope, rpc_id=request_id)
                    except HTTPException as exc:
                        raise mcp_http_error(exc) from exc
                elif child_relay:
                    result = await scoped_relay_tool(grant, params)
                elif grant is not None:
                    if not isinstance(params, dict) or params.get("name") != "send_file":
                        raise McpToolError("credential only permits send_file")
                    try:
                        name, data = mcp_file_grants.arguments(grant, params.get("arguments"), limit)
                        transport, _, pane = await file_target(grant["target"])
                        if transport is not tmux and not hasattr(transport, "run"):
                            raise ValueError("unsupported file receiver")
                        result = await asyncio.to_thread(mcp_file_grants.deliver, grant, pane,
                                                         None if transport is tmux else transport, name, data)
                    except (ValueError, RuntimeError, OSError, HTTPException) as exc:
                        raise McpToolError(str(exc)) from exc
                elif isinstance(params, dict) and isinstance(params.get("name"), str) and params["name"] in mcp_relay.HANDOFF_TOOLS:
                    if not authenticated(request):
                        raise McpToolError("authenticated relay required")
                    try:
                        result = await handoff_query(params["name"], params.get("arguments"))
                    except (HTTPException, ValueError, RuntimeError, OSError, federation.FederationError) as exc:
                        raise McpToolError("无法回查，请核对交接授权和接收会话") from exc
                else:
                    if not isinstance(params,dict) or not isinstance(params.get("name"),str) or not isinstance(params.get("arguments",{}),dict):
                        raise McpToolError("invalid tool request")
                    if (params["name"] in mcp_relay.SHARE_TOOLS or params["name"] in manager.tools) and not authenticated(request):
                        raise McpToolError("authenticated relay required")
                    if params["name"] == "send_file" and any(
                            k in params.get("arguments", {}) for k in ("chat_id", "in_reply_to")):
                        if request.scope.get("tmuxweb.share") or not authenticated(request):
                            raise McpToolError("authenticated host required for bot files")
                    result = await perform_mcp_tool(str(params.get("name") or ""), params.get("arguments") or {})
            except McpToolError as exc:
                detail: dict = {"error": str(exc)}
                if exc.tail:
                    detail["pane_tail"] = exc.tail
                return reply(tool_text(detail, is_error=True))
            return reply(tool_text(result))
        return JSONResponse({"jsonrpc": "2.0", "id": request_id,
                             "error": {"code": -32601, "message": "Method not found"}}, status_code=404)

    @app.get("/mcp")
    async def mcp_get(request: Request):
        require_mcp_auth(request)
        raise HTTPException(status_code=405, detail="this MCP endpoint only accepts POST",
                            headers={"Allow": "POST"})

    from tmuxweb.harness_releases import CHANNELS, ReleaseCache
    releases = ReleaseCache()

    @app.get("/api/harness-releases")
    async def harness_releases(request: Request, channels: str = ""):
        require_auth(request)
        names = sorted(set(channels.split(",")) & CHANNELS.keys())
        values = await asyncio.gather(*(releases.get(name) for name in names))
        return dict(zip(names, values))

    harness_cache = {}
    harness_probes = {}
    harness_jobs = {}
    harness_batches = {}
    harness_log_reads = {}
    sampling_harness_logs = set()
    restart_slots = asyncio.Semaphore(3)
    harness_slots = asyncio.Semaphore(4)

    async def harness_worker(transport, *args):
        if transport is tmux:
            return await asyncio.to_thread(harness_maintenance.perform, *args)
        command = shlex.join(["python3", "-I", "-", *args])
        source = Path(harness_maintenance.__file__).read_bytes()
        reply = await asyncio.to_thread(transport.run, command, input_bytes=source,
                                        resolve_tmux=False, timeout=6 if args[:1] == ("read-progress",) else 200 if args else 35)
        if reply.returncode:
            raise RuntimeError("远端版本管理需要 Python 3")
        result = json.loads(reply.stdout)
        if result.get("error"):
            raise ValueError(result["error"])
        return result

    async def harness_versions(host, refresh=False):
        transport, key = host_transport(host)
        if isinstance(transport, federation.FedTransport):
            return await asyncio.to_thread(transport.client.harness_versions, refresh)
        job = harness_jobs.get(key, {})
        if job.get("running") and job.get("phase") != "queued":
            last = harness_log_reads.get(key, 0)
            if key not in sampling_harness_logs and time.monotonic()-last >= (0.8 if transport is tmux else 1.5):
                sampling_harness_logs.add(key)
                harness_log_reads[key] = time.monotonic()
                try:
                    snapshot = await harness_worker(transport, "read-progress", job["ticket"])
                    if job["running"] and snapshot.get("ticket") == job["ticket"]:
                        job.update(output=snapshot["output"], phase=snapshot["phase"])
                except (ValueError, RuntimeError, OSError, subprocess.SubprocessError):
                    pass  # A missed log sample must not change the upgrade result.
                finally:
                    sampling_harness_logs.discard(key)
        previous = harness_cache.get(key)
        async def probe():
            try:
                async with harness_slots:
                    result = await harness_worker(transport)
                ttl = 15 if any(item.get("probe_error") for item in result["items"]) else 300
                harness_cache[key] = (time.monotonic() + ttl, result)
                return result
            finally:
                harness_probes.pop(key, None)
        job = harness_jobs.get(key, {})
        if previous and ((not refresh and time.monotonic() < previous[0]) or job.get("running")):
            result = previous[1]
        else:
            if key not in harness_probes:
                harness_probes[key] = asyncio.create_task(probe())
            result = await asyncio.shield(harness_probes[key])
        return dict(result, job=dict(harness_jobs.get(key, {})), batch=harness_batches.get(key, {}))

    async def harness_upgrade(host, payload):
        if payload.name not in harness_maintenance.NAMES or not harness_maintenance.VERSION.fullmatch(payload.version):
            raise HTTPException(422, "未知工具或版本")
        transport, key = host_transport(host)
        if isinstance(transport, federation.FedTransport):
            return await asyncio.to_thread(transport.client.harness_upgrade, payload.model_dump())
        if (harness_jobs.get(key, {}).get("running") or harness_batches.get(key, {}).get("running")
                or any(split_pane_ref(ref)[0] == key for ref in restarting_panes)):
            raise HTTPException(409, "主机上已有维护任务")
        job = {"name": payload.name, "running": True, "ticket": secrets.token_hex(12),
               "started": time.time(), "phase": "queued"}
        harness_jobs[key] = job
        async def upgrade():
            try:
                async with harness_slots:
                    job["phase"] = "check"
                    job.update(await harness_worker(transport, payload.name, payload.version, job["ticket"]))
            except Exception as exc:
                job["error"] = str(exc)[:350]
                try:
                    snapshot = await harness_worker(transport, "read-progress", job["ticket"])
                    if snapshot.get("ticket") == job["ticket"]:
                        job["output"] = snapshot.get("output", "")
                except (RuntimeError, ValueError, OSError, subprocess.SubprocessError):
                    pass  # Preserve the original upgrade failure.
            finally:
                job["running"] = False
                previous = harness_cache.get(key)
                if previous and job.get("current"):
                    # Version was verified on the host. Return completion promptly even
                    # when another installed CLI is slow to answer --version.
                    items = [dict(item, version=job["current"]) if item["name"] == job["name"] else item
                             for item in previous[1]["items"]]
                    harness_cache[key] = (time.monotonic()+15, dict(previous[1], items=items))
                else:
                    harness_cache.pop(key, None)
                harness_tasks.discard(asyncio.current_task())
        harness_tasks.add(asyncio.create_task(upgrade()))
        return dict(job)

    harness_tasks = set()

    def full_fed_grant(request, scope):
        grants = require_fed(request, scope)
        if grants.get("panes", "all") != "all":
            raise HTTPException(403, "管理整台主机需要全主机授权")
        return grants

    @app.get("/api/fed/harnesses")
    async def fed_harness_versions(request: Request, refresh: bool = False):
        grants = full_fed_grant(request, "view")
        result = await harness_versions("localhost", refresh)
        admin = "admin" in grants["scopes"] and fed_policy.allows("admin")
        return dict(result, can_manage=admin, job=result["job"] if admin else {}, batch=result["batch"] if admin else {})

    @app.post("/api/fed/harnesses")
    async def fed_harness_upgrade(request: Request, payload: HarnessUpgrade):
        full_fed_grant(request, "admin")
        return await harness_upgrade("localhost", payload)

    @app.get("/api/hosts/{host}/harnesses")
    async def host_harness_versions(request: Request, host: str, refresh: bool = False):
        require_auth(request)
        try:
            return await harness_versions(host, refresh)
        except federation.FederationAccessError as exc:
            raise HTTPException(403, "子节点未授予全主机管理权限") from exc
        except (RuntimeError, OSError, ValueError, federation.FederationError) as exc:
            raise HTTPException(503, "无法读取版本：" + str(exc)[:200]) from exc

    @app.post("/api/hosts/{host}/harnesses")
    async def host_harness_upgrade(request: Request, host: str, payload: HarnessUpgrade):
        require_auth(request)
        try:
            return await harness_upgrade(host, payload)
        except federation.FederationAccessError as exc:
            raise HTTPException(403, "子节点未授予全主机管理权限") from exc
        except federation.FederationError as exc:
            raise HTTPException(503, str(exc)[:200]) from exc

    async def start_restart_batch(host, payload):
        transport, key = host_transport(host)
        providers = {item.provider for item in payload.panes}
        if len(providers) != 1:
            raise HTTPException(422, "一次只能重启同一种 CLI 的会话")
        provider = providers.pop()
        targets = {item.pane:item for item in payload.panes}
        if provider not in pane_restart.SUPPORTED_PROVIDERS:
            raise HTTPException(422, "此工具不支持重启续聊")
        if isinstance(transport, federation.FedTransport):
            try:
                return await asyncio.to_thread(transport.client.harness_restart_batch, payload.model_dump(exclude_none=True))
            except federation.FederationAccessError as exc:
                raise HTTPException(403, "子节点未授予全主机管理权限") from exc
            except federation.FederationConflict as exc:
                raise HTTPException(409, "子节点已有维护任务") from exc
            except federation.FederationError as exc:
                raise HTTPException(503, str(exc)[:200]) from exc
        if (harness_jobs.get(key, {}).get("running") or harness_batches.get(key, {}).get("running")
                or any(split_pane_ref(ref)[0] == key for ref in restarting_panes)):
            raise HTTPException(409, "主机上已有维护任务")
        batch = {"provider":provider, "running":True, "total":len(targets), "done":0, "results":[], "active":""}
        harness_batches[key] = batch
        async def run_batch():
            try:
                for item in targets.values():
                    ref = item.pane if key == "localhost" else f"{key}~{item.pane}"
                    batch["active"] = item.pane
                    try:
                        async with restart_slots:
                            resumed = await restart_one(ref, expected=item, full_access=payload.full_access)
                        result = {"status":"resumed"}
                        if resumed.get("room_warning"):
                            result["detail"] = resumed["room_warning"]
                    except HTTPException as exc:
                        status = "skipped" if exc.status_code in (404, 409, 422) else "failed"
                        result = {"status":status, "detail":str(exc.detail)[:240]}
                    except Exception as exc:
                        LOGGER.exception("Batch restart failed for %s", ref)
                        result = {"status":"failed", "detail":str(exc)[:240]}
                    batch["results"].append(dict(result, pane=item.pane))
                    batch["done"] += 1
            finally:
                batch.update(running=False, active="")
                harness_tasks.discard(asyncio.current_task())
        harness_tasks.add(asyncio.create_task(run_batch()))
        return batch

    @app.post("/api/hosts/{host}/harnesses/restart-batch")
    async def host_restart_batch(request: Request, host: str, payload: HarnessBatch):
        require_auth(request)
        return await start_restart_batch(host, payload)

    @app.post("/api/fed/harnesses/restart-batch/access")
    @app.post("/api/fed/harnesses/restart-batch")
    async def fed_restart_batch(request: Request, payload: HarnessBatch):
        full_fed_grant(request, "admin")
        return await start_restart_batch("localhost", payload)

    AGENT_CACHE: dict[str, tuple[float, list]] = {}
    AGENT_CACHE_TTL = 300.0

    async def agents_for(host_id: str, refresh: bool = False) -> list[dict]:
        """What a host can start, cached: probing costs one ssh round trip."""
        key = host_id or "localhost"
        cached = AGENT_CACHE.get(key)
        if cached and not refresh and (time.monotonic() - cached[0]) < AGENT_CACHE_TTL:
            return [dict(item) for item in cached[1]]
        if key in ("", "localhost"):
            found = await asyncio.to_thread(agent_catalog.probe_local)
        else:
            try:
                host = remote_hosts.get_host(key, include_credential=True)
            except KeyError as exc:
                raise HTTPException(status_code=404, detail="remote host not found") from exc
            found = await asyncio.to_thread(lambda: runner_for(host).probe_agents())
        AGENT_CACHE[key] = (time.monotonic(), found)
        return [dict(item) for item in found]

    async def local_bot_catalog(refresh):
        return {"launch_permissions": list(agent_catalog.FULL_ACCESS_FLAGS),
                "agents": await agents_for("localhost", refresh), "bots": await asyncio.to_thread(bot_home.listing),
                "bot_agents": list(bot_home.PROFILES)}

    @app.get("/api/fed/bots")
    async def fed_bot_catalog(request: Request, refresh: bool = False):
        full_fed_grant(request, "admin")
        return await local_bot_catalog(refresh)

    @app.post("/api/fed/harness-sessions", status_code=201)
    async def fed_harness_session(request: Request, payload: SessionCreateRequest, anchor: str = ""):
        full_fed_grant(request, "admin")
        if anchor and not PANE_RE.fullmatch(anchor):
            raise HTTPException(422, "需要本机窗格")
        return await create_session_impl(payload.model_copy(update={"host": "localhost"}), anchor)

    @app.post("/api/fed/bot-chats", status_code=201)
    async def fed_bot_chat(request: Request, payload: SessionCreateRequest, anchor: str = ""):
        full_fed_grant(request, "admin")
        if not (payload.bot_name or payload.bot_id) or (anchor and not PANE_RE.fullmatch(anchor)):
            raise HTTPException(422, "需要本机 Bot 和有效的窗格")
        return await create_session_impl(payload.model_copy(update={"host":"localhost"}), anchor)

    async def bot_document_for(host_id, ident, kind, update=None):
        if not bot_home.ID.fullmatch(ident) or kind not in ("soul", "user", "memory"):
            raise HTTPException(404, "未知 Bot 文档")
        try:
            if host_id == "localhost":
                arguments = (update.content, update.revision) if update else ()
                return await asyncio.to_thread(bot_home.document, ident, kind, *arguments)
            node = fed_node(host_id)
            if not node or not node["enabled"]:
                raise HTTPException(403, "需要已启用的子节点")
            client = federation.FedTransport(node).client
            return await asyncio.to_thread(client.bot_document, ident, kind, update.model_dump() if update else None)
        except (bot_home.DocumentConflict, federation.FederationConflict) as exc:
            raise HTTPException(409, "文档已更新，请保留草稿并重新载入") from exc
        except federation.FederationAccessError as exc:
            raise HTTPException(403, "子节点未授予整机管理权限") from exc
        except federation.FederationError as exc:
            raise HTTPException(503, "子节点 Bot 文档接口不可用") from exc
        except (OSError, ValueError) as exc:
            raise HTTPException(422, "无法访问 Bot 文档，请检查路径、编码和 64 KiB 大小限制") from exc

    async def remove_bot_for(host_id, ident):
        if not bot_home.ID.fullmatch(ident):
            raise HTTPException(404, "未知 Bot")
        try:
            if host_id == "localhost":
                result = await asyncio.to_thread(bot_home.archive, tmux, ident)
            else:
                node = fed_node(host_id)
                if not node or not node["enabled"]:
                    raise HTTPException(403, "需要已启用的子节点")
                transport = federation.FedTransport(node)
                result = await asyncio.to_thread(transport.client.remove_bot, ident)
            if result.get("removed"):
                await asyncio.to_thread(room_store.detach_archived_bot, host_id, ident)
            return result
        except (bot_home.BotInUse, federation.FederationConflict) as exc:
            raise HTTPException(409, "请先关闭这个 Bot 的所有 Chat，再删除 Bot") from exc
        except federation.FederationAccessError as exc:
            raise HTTPException(403, "子节点未授予整机管理权限") from exc
        except (federation.FederationError, RuntimeError) as exc:
            raise HTTPException(503, "暂时无法确认 Bot 状态，请刷新后重试") from exc
        except FileNotFoundError as exc:
            raise HTTPException(404, "Bot 不存在") from exc
        except (OSError, ValueError) as exc:
            raise HTTPException(422, "无法移除 Bot，请检查节点上的目录权限") from exc

    @app.delete("/api/fed/bots/{ident}")
    async def fed_remove_bot(request: Request, ident: str):
        full_fed_grant(request, "admin")
        return await remove_bot_for("localhost", ident)

    @app.delete("/api/hosts/{host_id}/bots/{ident}")
    async def remove_host_bot(request: Request, host_id: str, ident: str):
        require_auth(request)
        return await remove_bot_for(host_id, ident)

    async def import_bot_tools(host_id, ident, payload):
        try:
            if host_id == "localhost":
                return await asyncio.to_thread(bot_home.import_tools, ident, payload.inherit_skills, payload.inherit_mcp)
            transport = fed_transport(host_id)
            if not transport or not transport.node["enabled"]:
                raise HTTPException(403, "需要已启用的子节点")
            return await asyncio.to_thread(transport.client.bot_document, ident, "tools", payload.model_dump())
        except federation.FederationAccessError as exc:
            raise HTTPException(403, "子节点未授予整机管理权限") from exc
        except federation.FederationError as exc:
            raise HTTPException(503, "子节点无法导入工具") from exc
        except (OSError, ValueError, TypeError, AttributeError) as exc:
            raise HTTPException(422, "无法导入，请检查所属主机与 Bot 的工具配置") from exc

    @app.post("/api/fed/bots/{ident}/tools")
    async def fed_bot_tools(request: Request, ident: str, payload: BotToolImport):
        full_fed_grant(request, "admin")
        return await import_bot_tools("localhost", ident, payload)

    @app.post("/api/hosts/{host_id}/bots/{ident}/tools")
    async def host_bot_tools(request: Request, host_id: str, ident: str, payload: BotToolImport):
        require_auth(request)
        return await import_bot_tools(host_id, ident, payload)

    @app.get("/api/fed/bots/{ident}/{kind}")
    async def fed_read_bot_document(request: Request, ident: str, kind: str):
        full_fed_grant(request, "admin")
        return await bot_document_for("localhost", ident, kind)

    @app.post("/api/fed/bots/{ident}/{kind}")
    async def fed_save_bot_document(request: Request, ident: str, kind: str, payload: BotDocumentUpdate):
        full_fed_grant(request, "admin")
        return await bot_document_for("localhost", ident, kind, payload)

    @app.get("/api/hosts/{host_id}/bots/{ident}/{kind}")
    async def read_bot_document(request: Request, host_id: str, ident: str, kind: str):
        require_auth(request)
        return await bot_document_for(host_id, ident, kind)

    async def run_bot_workspace(host, ident, op):
        async def start(bot_id, chat, instance):
            result = await create_session_impl(SessionCreateRequest(
                name="chat", bot_id=bot_id, chat_id=chat, keep_open=False), bot_instance=instance)
            if not result["panes"]:
                raise HTTPException(409, "未确认 Chat 已启动，请用同一请求重试")
        async def manage(action, current):
            target = await asyncio.to_thread(current, action.action not in ("rename", "remove"))
            pid = target["id"]
            if action.action == "remove":
                await kill_pane_impl(pid)
                return {"removed": True}
            if action.action == "rename":
                if len(action.content) > MAX_PANE_NAME or (action.content and not action.content.isprintable()):
                    raise HTTPException(422, "请输入有效的 Chat 名称")
                await name_pane_impl(pid, PaneNameRequest(name=action.content.strip()))
                return {"renamed": True}
            if action.action == "interrupt":
                await asyncio.to_thread(tmux.send_key, pid, interrupt_key(pane_provider(target)), pane=target)
                return {"interrupted": True}
            catalog = await shared_catalog({"pane_id": pid})
            if action.action == "models":
                return catalog
            options = {(r["provider"], m) for r in catalog["groups"] for m in r["models"]}
            chosen = (action.provider, action.model)
            if not options:
                options, chosen = {("", m) for m in catalog["presets"]}, ("", action.model)
            if catalog["picker_only"] or chosen not in options or not action.model:
                raise HTTPException(422, "请选择此 Chat 提供的模型")
            target = await asyncio.to_thread(current)
            await apply_pane_model(pid, target, ModelSwitchRequest(model=action.model, provider=action.provider))
            return {"submitted": True}

        try:
            if host == "localhost":
                return await bot_workspace.perform(ident, op, tmux, start, pane_provider, read_pane_transcript, manage)
            node = fed_node(host)
            if not node or not node["enabled"]:
                raise HTTPException(403, "Bot 所属节点未启用")
            return await asyncio.to_thread(federation.FedTransport(node).client.bot_workspace,
                                           ident, op.model_dump())
        except (bot_home.DocumentConflict, federation.FederationConflict) as exc:
            raise HTTPException(409, "文档或 Chat 已变更，请保留草稿后重新读取") from exc
        except federation.FederationAccessError as exc:
            raise HTTPException(403, "子节点未授予 Bot 管理权限") from exc
        except federation.FederationError as exc:
            raise HTTPException(503, "子节点 Bot 分享接口不可用，请检查版本与连接") from exc
        except (OSError, ValueError, RuntimeError) as exc:
            raise HTTPException(409, "Bot、文档或 Chat 当前不可用") from exc

    @app.post("/api/fed/bot-workspaces/{ident}")
    async def fed_bot_workspace(request: Request, ident: str, payload: bot_workspace.NodeAction):
        full_fed_grant(request, "admin")
        return await run_bot_workspace("localhost", ident, payload)

    @app.post("/api/hosts/{host}/bots/{ident}/share-link", status_code=201)
    async def invite_bot(request: Request, host: str, ident: str, payload: bot_workspace.Invite):
        require_auth(request)
        info = await run_bot_workspace(host, ident, bot_workspace.NodeAction(action="inspect"))
        now = time.time()
        slug = "bot-" + secrets.token_hex(16)
        password_hash = await asyncio.to_thread(hash_share_password, payload.password) if payload.password else None
        with share_lock, share_connection:
            share_connection.execute(
                "INSERT INTO shares(id,slug,pane_id,provider,session_id,title,password_hash,created_at,"
                "expires_at,allow_input,bot_host,bot_id,bot_instance) VALUES(?,?,'','','',?,?,?,?,?,?,?,?)",
                (secrets.token_hex(16), slug, info["title"], password_hash, now, now + payload.expires_in,
                 payload.writable, host, ident, info["instance"]))
        return {"url": f"/share/{slug}"}

    def limit_bot_share_starts(row, chat):
        if not bot_home.ID.fullmatch(chat):
            raise HTTPException(422, "无效的 Chat 编号")
        with share_lock, share_connection:
            now = time.time()
            share_connection.execute("DELETE FROM bot_share_starts WHERE at < ?", (now - 60,))
            prior = share_connection.execute("SELECT chat FROM bot_share_starts WHERE share=?", (row["id"],)).fetchall()
            if chat not in {item["chat"] for item in prior}:
                if len(prior) >= 8:
                    raise HTTPException(429, "新建 Chat 过于频繁，请稍后再试")
                share_connection.execute("INSERT INTO bot_share_starts VALUES(?,?,?)", (row["id"], chat, now))

    @app.post("/share/{slug}/api/bot")
    async def shared_bot_action(request: Request, slug: str, payload: bot_workspace.Action):
        row = get_share(slug, include_bot=True)
        if not row["bot_id"] or payload.action == "inspect":
            raise HTTPException(404, "未知 Bot 分享操作")
        require_share_access(request, row)
        if request.headers.get("sec-fetch-site") == "cross-site" or not request.headers.get(
                "content-type", "").lower().startswith("application/json"):
            raise HTTPException(403, "请从 Bot 分享页操作")
        if payload.action not in ("list", "document", "history", "models") and not row["allow_input"]:
            raise HTTPException(403, "此 Bot 分享为只读")
        if payload.action == "create":
            limit_bot_share_starts(row, payload.chat)
        op = bot_workspace.NodeAction(**payload.model_dump(), instance=row["bot_instance"])
        result = await run_bot_workspace(row["bot_host"], row["bot_id"], op)
        current = get_share(slug, include_bot=True)
        require_share_access(request, current)
        if current["id"] != row["id"]:
            raise HTTPException(410, "原分享已失效")
        return JSONResponse(dict(result, title=row["title"], writable=bool(current["allow_input"])),
                            headers={"Cache-Control": "no-store"})

    # ---------------------------------------------- the console, as a share visitor reaches it
    # /share/<slug> serves the ordinary console. Its requests arrive under /share/<slug>/c and are
    # answered only when share_console lists them, against the panes the share covers.
    share_members: dict[str, tuple[float, dict]] = {}
    share_refreshed: dict[str, float] = {}
    share_sessions: dict[str, float] = {}

    async def share_panes(row, fresh=False) -> dict:
        """Pane reference -> Bot Chat id (empty for a single shared pane)."""
        if not row["bot_id"]:
            return {row["pane_id"]: ""}
        hit = share_members.get(row["id"])
        if hit and not fresh and time.monotonic() - hit[0] < 2:
            return hit[1]
        listed = await run_bot_workspace(row["bot_host"], row["bot_id"], bot_workspace.NodeAction(
            action="list", instance=row["bot_instance"]))
        prefix = "" if row["bot_host"] == "localhost" else row["bot_host"] + "~"
        panes = {prefix + chat["pane"]: chat["chat"] for chat in listed["chats"] if chat.get("pane")}
        if len(share_members) > 256:
            share_members.clear()
        share_members[row["id"]] = (time.monotonic(), panes)
        return panes

    async def share_pane_guard(row, pane_id, fresh=False) -> str:
        members = await share_panes(row, fresh)
        if pane_id not in members:
            raise HTTPException(404, "此分享中没有该会话")
        if not row["bot_id"] and row["session_id"]:
            # Reads poll every second or two; one session check covers them for a moment. Writes always check.
            if fresh or time.monotonic() - share_sessions.get(row["id"], 0) > 3:
                await asyncio.to_thread(validate_shared_session, row)
                if len(share_sessions) > 256:
                    share_sessions.clear()
                share_sessions[row["id"]] = time.monotonic()
        return members[pane_id]

    def bot_op(row, action, **fields):
        return run_bot_workspace(row["bot_host"], row["bot_id"], bot_workspace.NodeAction(
            action=action, instance=row["bot_instance"], **fields))

    async def share_body(request, model):
        try:
            return model(**await request.json())
        except (ValueError, TypeError, ValidationError) as exc:
            raise HTTPException(422, "请求内容无效") from exc

    class ShareForward(Response):
        """Hand an approved call to the console's own route."""

        def __init__(self, path, wake=False):
            super().__init__()
            self.path, self.wake = path, wake

        async def __call__(self, scope, receive, send):
            inner = {key: value for key, value in scope.items() if key not in ("path_params", "route", "endpoint")}
            inner.update({"path": self.path, "raw_path": quote(self.path).encode(), "tmuxweb.share": True,
                          "tmuxweb.share_wake": self.wake})
            await app.router(inner, receive, send)

    async def share_hosts(row, held):
        members = await share_panes(row)
        payload = await hosts_payload()
        listed = {pane["id"] for host in payload.get("hosts", []) for pane in host.get("panes", [])}
        if not members.keys() <= listed and time.monotonic() - share_refreshed.get(row["id"], 0) > 5:
            # A Chat this visitor just opened is not in the cached directory yet.
            if len(share_refreshed) > 256:
                share_refreshed.clear()
            share_refreshed[row["id"]] = time.monotonic()
            host = row["bot_host"] if row["bot_id"] else split_pane_ref(row["pane_id"])[0]
            payload = await hosts_payload(1, host)
        hosts = []
        for host in payload.get("hosts", []):
            panes = [share_console.present(pane, held, "" if row["bot_id"] else row["title"])
                     for pane in host.get("panes", []) if pane["id"] in members]
            if panes or host["id"] == row["bot_host"]:
                # A Bot without Chats still has its host, so the console shows an empty Bot rather than an error.
                hosts.append({"id": host["id"], "name": "共享", "kind": host.get("kind"), "status": "online",
                              "panes": panes, "listing_state": host.get("listing_state"),
                              "panes_observed_at": host.get("panes_observed_at")})
        return {"hosts": hosts}

    async def share_status(row, held):
        members = await share_panes(row)
        states = await asyncio.to_thread(pane_states_cached, 0.5, 30.0, True)
        rows = status_rows([item for item in states if item.get("id") in members])
        for item in rows:
            if "chat" not in held:
                item["provider"] = None
            if "input" not in held:
                item.update(needs_input=False, prompt=None, native_probe=False)
        return {"observed_at": pane_state_cache["at"], "outbound": [], "panes": rows}

    async def share_local(request, slug, row, held, name, params):
        pane_id, bot = params.get("pane"), row["bot_id"]
        if name == "hosts":
            return await share_hosts(row, held)
        if name == "status":
            return await share_status(row, held)
        if name == "relay-history":
            return {"calls": [], "revision": ""}
        if name == "queue":
            await share_pane_guard(row, pane_id)
            return ShareForward(request.url.path.removeprefix(f"/share/{slug}/c")) if "input" in held else {
                "pane": pane_id, "items": []}
        if name == "nodes":
            remote = bot and row["bot_host"] != "localhost"
            return {"nodes": [{"id": row["bot_host"], "enabled": True, "label": "共享节点", "prefix": ""}] if remote else []}
        if name == "agents":
            bots = []
            if bot and params["host"] == row["bot_host"]:
                info = await run_bot_workspace(row["bot_host"], bot, bot_workspace.NodeAction(action="inspect"))
                if info["instance"] != row["bot_instance"]:
                    raise HTTPException(410, "原 Bot 已变更，请联系分享者")
                bots = [{"id": bot, "name": info["title"], "agent": info.get("agent", "")}]
            return {"host": params["host"], "agents": [], "bots": bots, "bot_agents": [],
                    "allow_bot_create": False, "launch_permissions": []}
        if name in ("models", "model"):
            if name not in held:
                raise HTTPException(403, "此分享未开放该操作")
            payload = await share_body(request, ModelSwitchRequest) if name == "model" else None
            chat = await share_pane_guard(row, pane_id, fresh=name == "model")
            if not bot:
                return await (share_model(request, slug, payload) if payload else share_models(request, slug))
            if payload is None:
                return await bot_op(row, "models", chat=chat)
            await bot_op(row, "model", chat=chat, model=payload.model, provider=payload.provider)
            return {"status": "sent", "pane": pane_id, "model": payload.model}
        if not bot or params.get("host", row["bot_host"]) != row["bot_host"] or params.get("bot", bot) != bot:
            raise HTTPException(403, "此分享未开放该操作")
        if name == "document":
            return await bot_op(row, "document", kind=params["kind"])
        if "manage" not in held:
            raise HTTPException(403, "此 Bot 分享为只读")
        if name == "save":
            update = await share_body(request, BotDocumentUpdate)
            return await bot_op(row, "save", kind=params["kind"], content=update.content, revision=update.revision)
        wanted = await share_body(request, SessionCreateRequest)
        if wanted.bot_id != bot or wanted.host != row["bot_host"] or wanted.bot_name:
            raise HTTPException(403, "此分享只能在该 Bot 中新建 Chat")
        limit_bot_share_starts(row, wanted.chat_id)
        await bot_op(row, "create", chat=wanted.chat_id)
        opened = [ref for ref, chat in (await share_panes(row, fresh=True)).items() if chat == wanted.chat_id]
        return JSONResponse({"panes": [{"id": ref} for ref in opened]}, status_code=201)

    @app.api_route("/share/{slug}/c/{path:path}", methods=["GET", "POST", "PUT", "PATCH", "DELETE"])
    async def share_console_call(request: Request, slug: str, path: str):
        row = get_share(slug, include_bot=True)
        require_share_access(request, row)
        if request.method != "GET" and request.headers.get("sec-fetch-site") == "cross-site":
            raise HTTPException(403, "请从分享页操作")
        held = share_console.grants(row)
        # The page reloads itself when the owner changes what this share allows.
        headers = {"Cache-Control": "no-store", "X-Share-Grants": ",".join(sorted(held))}
        quiet = share_console.EMPTY.get((request.method, path))
        if quiet is not None:
            return JSONResponse(quiet, headers=headers)
        found = share_console.route(request.method, path)
        if found is None:
            raise HTTPException(403, "此分享未开放该操作")
        kind, name, params = found
        if kind == "local":
            result = await share_local(request, slug, row, held, name, params)
            current = get_share(slug, include_bot=True)
            require_share_access(request, current)
            if current["id"] != row["id"]:
                raise HTTPException(410, "原分享已失效")
            return result if isinstance(result, Response) else JSONResponse(result, headers=headers)
        if name == "chat" and "chat" not in held and path.endswith("/transcript"):
            # A screen share has no conversation: answer as a plain shell pane does, and the console shows the screen.
            raise HTTPException(409, "structured transcript is not supported for this pane")
        if name and name not in held:
            raise HTTPException(403, "此分享未开放该操作")
        if "pane" in params:
            await share_pane_guard(row, params["pane"], fresh=request.method != "GET")
        # Reading a sleeping conversation shows its history. Only a visitor who may type wakes it.
        return ShareForward("/" + path, wake="input" in held)

    async def share_socket(websocket, slug, pane_id, need):
        """Check a socket against the share before accepting it; None means it was refused."""
        try:
            row = get_share(slug, include_bot=True)
            require_share_access(websocket, row)
            if need not in share_console.grants(row):
                raise HTTPException(403, "此分享未开放该操作")
            await share_pane_guard(row, pane_id)
        except HTTPException as exc:
            await websocket.close(code=4401 if exc.status_code == 401 else 4403)
            return None
        return row

    @app.websocket("/share/{slug}/c/ws/panes/{pane_id}")
    async def share_stream(websocket: WebSocket, slug: str, pane_id: str):
        if await share_socket(websocket, slug, pane_id, "screen"):
            await stream_pane_frames(websocket, pane_id)

    @app.websocket("/share/{slug}/c/ws/terminal/{pane_id}")
    async def share_terminal_socket(websocket: WebSocket, slug: str, pane_id: str, cols: int = 100, rows: int = 30):
        """The console's terminal protocol over this one pane.

        The owner's terminal attaches a tmux client, which can reach every
        session on the host. A visitor gets the pane's screen redrawn from
        captures, and typing is limited to text and the keys a share may press.
        """
        row = await share_socket(websocket, slug, pane_id, "terminal")
        if row is None:
            return
        await websocket.accept()
        transport, actual = pane_transport(pane_id)
        remote = isinstance(transport, federation.FedTransport)
        size = {"rows": max(4, min(rows, 200))}
        wake = asyncio.Event()

        def current(need):
            live = get_share(slug, include_bot=True)
            require_share_access(websocket, live)
            if live["id"] != row["id"] or need not in share_console.grants(live):
                raise HTTPException(403, "此分享未开放该操作")
            return live

        def screen():
            if remote:
                return transport.client.shared_screen(actual)["content"]
            reader = getattr(transport, "capture_ansi", transport.capture)
            return reader(actual, 100, pane=pane_or_404(pane_id), visible_only=True)

        def press(steps):
            pane = None if remote else pane_or_404(pane_id)
            for kind, value in steps:
                if remote and kind == "text":
                    transport.client.shared_input(actual, value, False)
                elif remote:
                    transport.client.shared_key(actual, value)
                elif kind == "text":
                    transport.send(actual, value, False, pane=pane)
                else:
                    transport.send_key(actual, value, pane=pane)

        async def paint():
            shown, rows_shown, checked, misses, idle = None, None, time.monotonic(), 0, 0.5
            while True:
                live = current("terminal")
                if time.monotonic() - checked > 5:
                    await share_pane_guard(live, pane_id, fresh=True)
                    checked = time.monotonic()
                try:
                    content = await asyncio.to_thread(screen)
                    misses = 0
                except (TmuxError, RuntimeError, OSError, ValueError, KeyError, federation.FederationError):
                    misses += 1
                    if misses >= 8:
                        raise
                    content = None
                frame = (content, size["rows"])
                if content is not None and frame != shown:
                    # A resize starts over; otherwise only the changed rows travel.
                    before = rows_shown if shown is not None and shown[1] == size["rows"] else None
                    data = share_console.repaint(content, size["rows"], before)
                    if data:
                        await websocket.send_bytes(data)
                    rows_shown = share_console.screen_rows(content, size["rows"])
                    shown, idle = frame, 0.4
                else:
                    idle = min(2.0, idle * 1.4)     # a still screen is polled less and less often
                wake.clear()
                try:
                    await asyncio.wait_for(wake.wait(), idle if misses == 0 else min(5.0, 0.8 * misses))
                    await asyncio.sleep(0.08)      # let the pane echo the key before the next capture
                    idle = 0.4
                except asyncio.TimeoutError:
                    pass

        async def receive():
            while True:
                message = json.loads(await websocket.receive_text())
                if message.get("type") == "resize":
                    size["rows"] = max(4, min(int(message.get("rows", 30)), 200))
                elif message.get("type") == "input" and isinstance(message.get("data"), str):
                    try:
                        live = current("input")
                    except HTTPException:
                        continue                    # a read-only visitor's keys go nowhere
                    await share_pane_guard(live, pane_id, fresh=True)
                    await asyncio.to_thread(press, share_console.keystrokes(message["data"][:4096]))
                wake.set()

        tasks = [asyncio.create_task(paint()), asyncio.create_task(receive())]
        try:
            done, _ = await asyncio.wait(tasks, timeout=900, return_when=asyncio.FIRST_COMPLETED)
            for task in done:
                task.result()
        except (WebSocketDisconnect, HTTPException, json.JSONDecodeError, TmuxError, RuntimeError, OSError,
                ValueError, KeyError, federation.FederationError):
            pass
        finally:
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
            try:
                await websocket.close()
            except (RuntimeError, OSError, WebSocketDisconnect):
                pass                                # the visitor already left

    @app.post("/api/hosts/{host_id}/bots/{ident}/{kind}")
    async def save_bot_document(request: Request, host_id: str, ident: str, kind: str, payload: BotDocumentUpdate):
        require_auth(request)
        return await bot_document_for(host_id, ident, kind, payload)

    @app.get("/api/hosts/{host_id}/agents")
    async def list_host_agents(request: Request, host_id: str, refresh: bool = False):
        require_auth(request)
        node = fed_node(host_id)
        if node:
            if not node["enabled"]:
                raise HTTPException(403, "该子节点已停用")
            try:
                data = await asyncio.to_thread(federation.FedTransport(node).client.bot_catalog, refresh)
                if data.get("bots"):
                    data = dict(data, bots=await room_op(room_store.bot_icons, host_id, data["bots"]))
                return dict(data, host=host_id, structured_chat=[], allow_bot_create=node["allow_bot_create"])
            except federation.FederationAccessError as exc:
                raise HTTPException(403, "子节点未授予整机管理权限") from exc
            except federation.FederationError as exc:
                raise HTTPException(503, "子节点 Bot 接口不可用") from exc
        agents = await agents_for(host_id, refresh=refresh)
        local_chat = host_id == "localhost" and sys.platform.startswith("linux")
        structured = ["claude", "kimi", "codex"]
        if any(item.get("name") == "agy" for item in agents):
            structured.append("agy")
        return {"host": host_id, "agents": agents, "kimi_chat": local_chat,
                "launch_permissions": list(agent_catalog.FULL_ACCESS_FLAGS),
                **({"bots":await room_op(room_store.bot_icons, host_id, await asyncio.to_thread(bot_home.listing)),
                    "bot_agents":list(bot_home.PROFILES)}
                   if host_id == "localhost" else {}),
                "structured_chat": structured if local_chat else []}

    async def create_session_impl(payload: SessionCreateRequest, window_anchor: str = "", *, bot_instance="") -> dict:
        """Create a detached tmux session on the local host or a remote one.

        ``agent`` is optional: when given (and installed on that host) the session
        starts with the agent instead of a bare shell, with ``agent_args`` passed
        through as extra argv. Shared by the REST route and the MCP tool, so both
        raise the same HTTPExceptions (409 duplicate / 422 agent or path / 503
        transport) and the MCP side can map them the same way.
        """
        if payload.host in ("", "localhost"):
            transport, host_id = tmux, "localhost"
        elif fed_node(payload.host):
            transport, host_id = fed_transport(payload.host), payload.host
        else:
            try:
                host = remote_hosts.get_host(payload.host, include_credential=True)
            except KeyError as exc:
                raise HTTPException(status_code=404, detail="remote host not found") from exc
            transport, host_id = runner_for(host), payload.host
        in_session = ""
        bot_request = bool(payload.bot_name or payload.bot_id)
        if isinstance(transport, federation.FedTransport) and (window_anchor or bot_request or payload.agent):
            if not transport.node["enabled"]:
                raise HTTPException(403, "该子节点已停用")
            if payload.bot_name and not transport.node["allow_bot_create"]:
                raise HTTPException(403, "这台子节点已关闭新建 Bot")
            args = payload.model_dump(exclude={"host"})
            try:
                if payload.full_access or payload.trust_workspace or (payload.agent and not window_anchor and not bot_request):
                    raw = transport.raw_pane(window_anchor) if window_anchor else ""
                    try:
                        child = await asyncio.to_thread(transport.client.harness_session, args, raw)
                    finally:
                        federation.FedTransport._panes_shared.pop(host_id, None)
                elif bot_request:
                    raw_anchor = transport.raw_pane(window_anchor) if window_anchor else ""
                    try:
                        child = await asyncio.to_thread(transport.client.bot_chat, args, raw_anchor)
                    finally:
                        # Joining via a profile just primed the old inventory.
                        # Even an interrupted POST may have created the chat.
                        federation.FedTransport._panes_shared.pop(host_id, None)
                else:
                    child = await asyncio.to_thread(transport.new_window, window_anchor, args)
            except federation.FederationAccessError as exc:
                raise HTTPException(403, str(exc)) from exc
            except federation.FederationError as exc:
                raise HTTPException(503, str(exc)) from exc
            fresh = [dict(p, id=f"{host_id}~{p['id']}", pane_id=p["id"], host_id=host_id,
                          prefix=transport.prefix) for p in child["panes"]]
            publish_created(host_id, fresh)
            return {"session": child["session"], "host": host_id, "panes": fresh}
        if window_anchor:
            pane = await asyncio.to_thread(pane_or_404, window_anchor)
            in_session = pane["session"]
            if bot_request and not pane.get("bot_chat"):
                raise HTTPException(422, "请从主机的加号创建 Bot")
            if pane.get("bot_chat"):
                owner = pane["bot_chat"].split("/")[0]
                if payload.bot_name or payload.bot_id not in ("", owner):
                    raise HTTPException(409, "请在所属 Bot 下创建分 Chat")
                payload = payload.model_copy(update={"bot_id":owner})
                bot_request = True
        bot = None
        if bot_request:
            if transport is not tmux or payload.bot_name and payload.bot_id or payload.agent_args or payload.path:
                raise HTTPException(422, "Bot 使用所属节点分配的目录和启动参数")
            try:
                if payload.bot_id:
                    bot = await asyncio.to_thread(bot_home.get, payload.bot_id)
                    if payload.agent and payload.agent != bot["agent"]:
                        raise ValueError("Bot 已绑定其他 harness")
                    payload = payload.model_copy(update={"agent":bot["agent"]})
                if payload.agent not in bot_home.PROFILES:
                    raise ValueError("请选择已安装的 Bot harness")
                if payload.chat_id and not bot_home.ID.fullmatch(payload.chat_id):
                    raise ValueError("Chat 编号无效")
                normalize_session_name(payload.name)
            except (ValueError, OSError) as exc:
                raise HTTPException(422, str(exc)) from exc
        wanted = payload.agent.strip().lower()
        if (payload.full_access or payload.trust_workspace) and wanted not in agent_catalog.FULL_ACCESS_FLAGS:
            raise HTTPException(422, "这个 harness 不支持启动授权选项")
        if payload.trust_workspace and not bot_request and (not payload.path.strip() or payload.agent_args.strip()):
            raise HTTPException(422, "自动信任需要指定工作目录，并留空自定义启动参数")
        command = None
        # Per-harness default interface (设置页) unless this create
        # overrides it once via interface_mode / legacy structured flag.
        # Defaults only apply where structured can actually start, so a
        # remote/args create never fails because of a preference.
        _defaultable = (transport is tmux and sys.platform.startswith("linux")
                        and wanted in interface_modes.harnesses()
                        and not payload.agent_args.strip())
        _resolved_mode = interface_modes.resolve_new_session_mode(
            wanted, payload.interface_mode,
            payload.structured_chat or payload.kimi_chat,
            home.get_prefs().get("interface_defaults") if _defaultable else None)
        if payload.interface_mode not in ("", "native", "structured"):
            raise HTTPException(422, "interface_mode 必须是 native 或 structured")
        managed = _resolved_mode == "structured" and wanted in ("claude", "kimi", "codex", "agy")
        if managed and (payload.agent not in ("claude", "kimi", "codex", "agy") or payload.kimi_chat and payload.agent != "kimi"
                                  or transport is not tmux or (payload.agent_args.strip() and wanted != "agy")
                                  or not sys.platform.startswith("linux")):
            raise HTTPException(422, "结构化 Chat 需要在所属 Linux 节点新建本机会话，启动参数留空")
        if (payload.agent or "").strip():
            if fed_node(host_id):
                raise HTTPException(status_code=422,
                                    detail="子节点连接已变化，请刷新主机列表")
            installed = {item["name"]: item for item in await agents_for(host_id)}
            wanted = (payload.agent or "").strip().lower()
            if wanted not in installed:
                raise HTTPException(
                    status_code=422,
                    detail="agent not installed on this host: %s" % wanted)
            try:
                # 绝对路径：tmux pane 的 PATH 不一定和 ssh 探测时看到的一样
                command = agent_catalog.command_for(payload.agent, payload.agent_args,
                                                    binary=installed[wanted].get("path", ""),
                                                    full_access=payload.full_access)
                if managed:
                    if wanted == "agy":
                        agy_acp.conversation(command[1:])
                    launcher = {"agy": agy_acp, "claude": claude_chat, "kimi": kimi_acp, "codex": codex_shared}[wanted]
                    command = [sys.executable, str(Path(launcher.__file__).resolve()), *command]
            except ValueError as exc:
                raise HTTPException(status_code=422, detail=str(exc)) from exc
        try:
            if bot_request:
                if bot is None:
                    bot = await asyncio.to_thread(bot_home.create, payload.bot_name, payload.agent,
                                                  payload.inherit_skills, payload.inherit_mcp)
                created = await asyncio.to_thread(bot_home.open_chat, transport, bot, payload.chat_id,
                                                 payload.name, command, payload.keep_open, in_session,
                                                 expected_instance=bot_instance)
            else:
                created = await asyncio.to_thread(
                    transport.create_session, payload.name, payload.path, command,
                    payload.create_dir, payload.keep_open, **({"in_session": in_session} if window_anchor else {}),
                    **({"trust_agent": wanted} if payload.trust_workspace else {}))
            panes = await asyncio.to_thread(transport.list_panes)
        except (TmuxError, RuntimeError, OSError, ValueError) as exc:
            message = str(exc)
            if "already exists" in message or "duplicate" in message:
                status = 409
            elif isinstance(exc, ValueError) or any(marker in message for marker in
                     ("no such directory", "cannot create directory", "not a directory",
                      "session name", "agent")):
                status = 422
            else:
                status = 503
            raise HTTPException(status_code=status, detail=message) from exc
        session = created["session"]
        if wanted == "hermes" and _resolved_mode == "structured" and transport is tmux:
            # Gateway send needs the live Hermes session id, unknown at
            # create time; mark the pane and interface_info/send path
            # applies it once identity is verifiable (terminal stays).
            try:
                await asyncio.to_thread(tmux._run, "set-option", "-p", "-t",
                                        created["pane_id"],
                                        "@tmuxweb_hermes_gateway_default", "1")
            except Exception:
                pass
        fresh = []
        for pane in panes:
            if pane.get("session") != session or ((window_anchor or bot_request) and
                    (pane.get("pane_id") or pane["id"]) != created["pane_id"]):
                continue
            metadata = pane_metadata(pane)
            if host_id != "localhost":
                metadata["id"] = pane_ref(host_id, metadata.get("pane_id") or metadata["id"])
            metadata.setdefault("host_id", host_id)
            fresh.append(metadata)
        if fresh:
            # 新 pane 立刻拿号：侧栏/MCP 都不用等下一次全量刷新
            numbers = await asyncio.to_thread(home.ensure_numbers, [pane["id"] for pane in fresh])
            for pane in fresh:
                number = numbers.get(pane["id"])
                if number:
                    pane["number"] = number
                    pane["handle"] = f"#{number}"
            publish_created(host_id, fresh)
        return {"session": created, "host": host_id, "panes": fresh}

    def publish_created(host_id, fresh):
        # Publish the confirmed panes without waiting for a second remote listing.
        snapshot = hosts_snapshot["value"]
        if snapshot:
            rows = []
            for host in snapshot["hosts"]:
                if host["id"] == host_id:
                    panes = {p["id"]: p for p in host.get("panes", [])}
                    panes.update((p["id"], p) for p in fresh)
                    host = {**host, "panes": list(panes.values())}
                rows.append(host)
            # Keep the snapshot invariant (numbered + aliased) and bump the
            # revision so the merged-body cache misses on the new pane.
            hosts_snapshot["value"] = number_panes({"hosts": rows})
            hosts_snapshot["revision"] += 1

    @app.post("/api/panes/{pane_id}/windows", status_code=201)
    async def new_window(request: Request, pane_id: str, payload: SessionCreateRequest):
        require_auth(request)
        try:
            host, _ = split_pane_ref(pane_id)
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc
        return await create_session_idempotent(
            payload.model_copy(update={"host": host}), pane_id)

    @app.post("/api/sessions", status_code=201)
    async def create_session(request: Request, payload: SessionCreateRequest):
        """Create a detached tmux session on the local host or a remote one.

        ``agent`` is optional: when given (and installed on that host) the session
        starts with the agent instead of a bare shell, with ``agent_args`` passed
        through as extra argv.
        """
        # Coordinator harness path: the twroom_ grant header alone is
        # a complete credential for this creation (stdio must not need
        # the broad owner token, #413); the grant bounds it (op, role,
        # joined state, room limits, no arbitrary args).  A present
        # but invalid grant errors -- it never downgrades to the
        # general route.  Without the header this is the owner's
        # general authenticated route.
        grant = await room_grant_from_header(request)
        if grant is None:
            require_auth(request)
        return await create_session_idempotent(payload, grant=grant)

    async def kill_pane_impl(pane_id: str) -> dict:
        """Close one pane only - the session stays if it has other panes.

        Shared by the REST route and the MCP kill_session tool.
        """
        try:
            transport, actual = pane_transport(pane_id)
        except HTTPException:
            raise
        # resolved from the same reference the kill just used, before the kill
        # removes the pane from the number map
        host_id, _ = split_pane_ref(resolve_pane_ref(pane_id))
        try:
            killed = await asyncio.to_thread(transport.kill_pane, actual)
        except (TmuxError, RuntimeError, OSError, ValueError) as exc:
            message = str(exc)
            raise HTTPException(status_code=404 if "no such pane" in message else 503,
                                detail=message) from exc
        await refresh_snapshot_after_close(host_id)
        return killed

    @app.delete("/api/panes/{pane_id}")
    async def delete_pane(request: Request, pane_id: str):
        """Close one pane only - the session stays if it has other panes."""
        require_auth(request)
        return await kill_pane_impl(pane_id)

    def host_transport(host: str):
        """按 host 取 transport：本机 / 子节点 / SSH 主机。"""
        if host in ("", "localhost"):
            return tmux, "localhost"
        if fed_node(host):
            return fed_transport(host), host
        try:
            record = remote_hosts.get_host(host, include_credential=True)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail="remote host not found") from exc
        return runner_for(record), host

    async def snapshot_operation(host, payload):
        from tmuxweb import snapshot_transport
        transport, _ = host_transport(host)
        try:
            if isinstance(transport, federation.FedTransport):
                return await asyncio.to_thread(transport.client.snapshots, payload.model_dump(exclude_none=True))
            runner = None if transport is tmux else transport
            return await asyncio.to_thread(snapshot_transport.run, runner, payload.model_dump())
        except federation.FederationAccessError as exc:
            raise HTTPException(403, "子节点未授予全主机管理权限") from exc
        except ValueError as exc:
            raise HTTPException(409, str(exc)[:160]) from exc
        except (RuntimeError, OSError, subprocess.SubprocessError, federation.FederationError) as exc:
            raise HTTPException(503, "快照操作未确认，请检查主机连接、Python 和 tmux，刷新后核对状态") from exc

    @app.post("/api/hosts/{host}/snapshots")
    async def host_snapshots(request: Request, host: str, payload: SnapshotRequest):
        require_auth(request)
        if request.scope.get("tmuxweb.share"):
            raise HTTPException(403, "需要主机管理权限")
        return await snapshot_operation(host, payload)

    @app.post("/api/fed/snapshots")
    async def fed_snapshots(request: Request, payload: SnapshotRequest):
        full_fed_grant(request, "admin")
        return await snapshot_operation("localhost", payload)

    @app.post("/api/sessions/rename")
    async def rename_session(request: Request, payload: SessionRenameRequest):
        """改 tmux 会话名。子节点需要它那边开放 admin。"""
        require_auth(request)
        transport, host_id = host_transport(payload.host)
        try:
            renamed = await asyncio.to_thread(transport.rename_session, payload.session, payload.name)
        except (TmuxError, RuntimeError, OSError, ValueError, federation.FederationError) as exc:
            message = str(exc)
            status = 404 if "no such session" in message else 422
            raise HTTPException(status_code=status, detail=message) from exc
        return {"host": host_id, "session": renamed.get("session", payload.name),
                "old": renamed.get("old", payload.session)}

    async def kill_session_impl(name: str, host: str = "localhost") -> dict:
        """Close one tmux session (all of its windows and panes).

        Shared by the REST route and the MCP kill_session tool.
        """
        if host in ("", "localhost"):
            transport, host_id = tmux, "localhost"
        elif fed_node(host):
            transport, host_id = fed_transport(host), host
        else:
            try:
                record = remote_hosts.get_host(host, include_credential=True)
            except KeyError as exc:
                raise HTTPException(status_code=404, detail="remote host not found") from exc
            transport, host_id = runner_for(record), host
        event = journal("session.kill", name, "ui", {"session": name, "host": host_id})
        try:
            killed = await asyncio.to_thread(transport.kill_session, name)
            if event:
                events.finish(event.id, "ok", {"session": name})
        except (TmuxError, RuntimeError, OSError, ValueError) as exc:
            if event:
                events.finish(event.id, "error", error=str(exc))
            message = str(exc)
            status = 404 if "no such session" in message else 422
            if status == 422 and "session name" not in message:
                status = 503
            raise HTTPException(status_code=status, detail=message) from exc
        await refresh_snapshot_after_close(host_id)
        return {"session": killed.get("session", name), "host": host_id, "killed": True}

    @app.delete("/api/sessions/{name}")
    async def delete_session(request: Request, name: str, host: str = "localhost"):
        """Close one tmux session (all of its windows and panes)."""
        require_auth(request)
        return await kill_session_impl(name, host)

    @app.get("/api/remote-hosts/identities")
    async def remote_identities(request: Request):
        require_auth(request)
        return JSONResponse({"files": await asyncio.to_thread(local_identity_files)},
                            headers={"Cache-Control": "no-store"})

    @app.post("/api/remote-hosts/scan-key")
    async def scan_remote_key(request: Request):
        require_auth(request)
        body = await request.json()
        hostname = str(body.get("hostname", "")).strip()
        port = int(body.get("port", 22))
        if not hostname or not 1 <= port <= 65535:
            raise HTTPException(status_code=422, detail="invalid hostname or port")
        try:
            return await asyncio.to_thread(scan_host_key, hostname, port)
        except (RuntimeError, OSError, subprocess.TimeoutExpired, ValueError) as exc:
            raise HTTPException(status_code=424, detail=str(exc)) from exc

    async def store_remote_host(payload: RemoteHostCreateRequest) -> dict:
        """Validate and persist a host; shared by the HTTP route and the MCP tool."""
        if payload.auth_type not in AUTH_TYPES:
            raise HTTPException(status_code=422, detail="auth_type must be password, key or agent")
        if payload.auth_type == "key":
            try:
                validate_private_key_text(payload.credential)
            except ValueError as exc:
                raise HTTPException(status_code=422, detail=str(exc)) from exc
        if payload.auth_type in {"password", "key"} and not payload.credential:
            raise HTTPException(status_code=422, detail="password or private key is required")
        if payload.transport not in {"ssh", "agent"}:
            raise HTTPException(status_code=422, detail="transport must be ssh or agent")
        if payload.verify and not (payload.host_key and payload.fingerprint):
            raise HTTPException(status_code=422, detail="SSH host key is required unless verification is skipped")
        if payload.host_key or payload.fingerprint:
            if not payload.host_key or not payload.fingerprint:
                raise HTTPException(status_code=422, detail="host_key and fingerprint must be provided together")
            try:
                computed = host_key_fingerprint(payload.host_key)
            except ValueError as exc:
                raise HTTPException(status_code=422, detail=str(exc)) from exc
            if not hmac.compare_digest(computed, payload.fingerprint) or (
                payload.verify and not hmac.compare_digest(payload.fingerprint, payload.confirm_fingerprint)
            ):
                raise HTTPException(status_code=409, detail="SSH host key fingerprint was not confirmed")
        try:
            host = remote_hosts.add_host(
                name=payload.name, hostname=payload.hostname, port=payload.port, username=payload.username,
                auth_type=payload.auth_type, credential=payload.credential, host_key=payload.host_key,
                fingerprint=payload.fingerprint, jump_host_id=payload.jump_host_id,
                jump_spec=payload.jump_spec, transport=payload.transport, identity_file=payload.identity_file,
            )
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        if payload.verify:
            try:
                credentialed = remote_hosts.get_host(host["id"], include_credential=True)
                await asyncio.to_thread(runner_for(credentialed).check)
            except (RuntimeError, OSError) as exc:
                remote_hosts.delete_host(host["id"])
                raise HTTPException(status_code=424, detail=str(exc)) from exc
        return host

    @app.post("/api/remote-hosts", status_code=201)
    async def create_remote_host(request: Request, payload: RemoteHostCreateRequest):
        require_auth(request)
        return await store_remote_host(payload)

    @app.post("/api/remote-hosts/test")
    async def test_remote_host(request: Request, payload: RemoteHostCreateRequest):
        require_auth(request)
        if payload.auth_type not in AUTH_TYPES:
            raise HTTPException(status_code=422, detail="auth_type must be password, key or agent")
        if payload.auth_type == "key":
            try:
                validate_private_key_text(payload.credential)
            except ValueError as exc:
                raise HTTPException(status_code=422, detail=str(exc)) from exc
        if payload.auth_type in {"password", "key"} and not payload.credential:
            raise HTTPException(status_code=422, detail="password or private key is required")
        try:
            computed = host_key_fingerprint(payload.host_key)
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        if not hmac.compare_digest(computed, payload.fingerprint) or not hmac.compare_digest(
            payload.fingerprint, payload.confirm_fingerprint
        ):
            raise HTTPException(status_code=409, detail="SSH host key fingerprint was not confirmed")
        temporary_host = {
            "id": "0000000000000000", "name": payload.name, "hostname": payload.hostname,
            "port": payload.port, "username": payload.username, "auth_type": payload.auth_type,
            "credential": payload.credential, "host_key": payload.host_key,
            "jump_host_id": payload.jump_host_id, "jump_spec": payload.jump_spec,
            "fingerprint": payload.fingerprint, "enabled": True,
        }
        if payload.auth_type == "agent" and payload.identity_file:
            try:
                temporary_host["identity_file"] = identity_name(payload.identity_file)
            except ValueError as exc:
                raise HTTPException(status_code=422, detail=str(exc)) from exc
        try:
            temporary_host["jump_chain"] = remote_hosts.jump_chain(temporary_host, limit=jump_max_depth)
            runner = make_remote_runner(temporary_host)
            # check + list_panes 曾经各按自己的超时串行等：两台跳板机都慢时一次
            # 验证能拖 27s 以上，Cloudflare 100s 上限内再叠加别的慢步骤就 502。
            # 给整次验证一个总预算，剩多少时间 list_panes 就用多少，绝不超支。
            budget = float(os.environ.get("TMUX_WEB_HOST_TEST_BUDGET", "25"))
            started = time.monotonic()
            banner = await asyncio.to_thread(runner.check, timeout=max(1, min(12, int(budget))))
            remaining = budget - (time.monotonic() - started)
            panes = await asyncio.to_thread(runner.list_panes, timeout=max(1, int(remaining)))
        except (RuntimeError, OSError, subprocess.TimeoutExpired, ValueError) as exc:
            raise HTTPException(status_code=424, detail=str(exc)) from exc
        return {"ssh_ok": "TMUX_REMOTE_OK" in banner, "tmux_ok": True,
                "pane_count": len(panes), "sessions": sorted({pane["session"] for pane in panes})}

    @app.put("/api/remote-hosts/{host_id}")
    async def update_remote_host(request: Request, host_id: str, payload: RemoteHostUpdateRequest):
        require_auth(request)
        try:
            previous = remote_hosts.get_host(host_id, include_credential=True)
        except KeyError:
            raise HTTPException(status_code=404, detail="remote host not found") from None
        if payload.auth_type is not None and payload.auth_type not in AUTH_TYPES:
            raise HTTPException(status_code=422, detail="auth_type must be password, key or agent")
        if payload.transport is not None and payload.transport not in {"ssh", "agent"}:
            raise HTTPException(status_code=422, detail="transport must be ssh or agent")
        host_key = payload.host_key
        fingerprint = payload.fingerprint
        if host_key or fingerprint:
            if not host_key or not fingerprint:
                raise HTTPException(status_code=422, detail="host_key and fingerprint must be provided together")
            try:
                computed = host_key_fingerprint(host_key)
            except ValueError as exc:
                raise HTTPException(status_code=422, detail=str(exc)) from exc
            if not hmac.compare_digest(computed, fingerprint):
                raise HTTPException(status_code=409, detail="SSH host key fingerprint does not match the key")
        try:
            host = remote_hosts.update_host(
                host_id,
                name=payload.name, hostname=payload.hostname, port=payload.port,
                username=payload.username, auth_type=payload.auth_type,
                identity_file=payload.identity_file,
                credential=payload.credential, host_key=host_key, fingerprint=fingerprint,
                jump_host_id=payload.jump_host_id, jump_spec=payload.jump_spec,
                transport=payload.transport,
            )
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc

        if payload.verify is False:
            return host
        try:
            credentialed = remote_hosts.get_host(host_id, include_credential=True)
            await asyncio.to_thread(runner_for(credentialed).check)
        except (RuntimeError, OSError) as exc:
            # keep what was working: an edit should never silently break a host
            remote_hosts.update_host(
                host_id, name=previous["name"], hostname=previous["hostname"], port=previous["port"],
                username=previous["username"], auth_type=previous["auth_type"],
                identity_file=previous.get("identity_file", ""),
                credential=previous["credential"], host_key=previous["host_key"],
                fingerprint=previous["fingerprint"], jump_host_id=previous.get("jump_host_id", ""),
                jump_spec=previous.get("jump_spec", ""), tmux_path=previous.get("tmux_path", ""),
                transport=previous.get("transport", "ssh"),
            )
            raise HTTPException(status_code=424, detail=str(exc)) from exc
        return host

    @app.post("/api/remote-hosts/reorder")
    async def reorder_remote_hosts(request: Request, payload: RemoteHostReorderRequest):
        require_auth(request)
        try:
            hosts = remote_hosts.reorder_hosts(payload.ids)
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        return {"hosts": hosts}

    async def observe_one(host):
        host_id = host["id"]
        cached = hosts_snapshot["value"]
        if cached is None or await refresh_one_host(host_id, cached) is None:
            # A cold settings page doesn't need a full federation sweep.
            await asyncio.shield(host_probe({"kind": "ssh", "id": host_id, "name": host["name"]}, {}))

    @app.get("/api/remote-hosts/{host_id}/history")
    async def remote_host_history(request: Request, host_id: str, refresh: bool = False):
        require_auth(request)
        try:
            host = remote_hosts.get_host(host_id)
        except KeyError:
            raise HTTPException(status_code=404, detail="remote host not found") from None
        if refresh:
            await observe_one(host)
        return {"history": await asyncio.to_thread(observations.read, host_id)}

    @app.get("/api/remote-hosts")
    async def list_remote_hosts(request: Request, observe: bool = False):
        require_auth(request)
        stored = remote_hosts.list_hosts()
        summaries = await asyncio.to_thread(observations.summaries)
        if observe:
            cutoff = time.time() - max(30, hosts_snapshot["ttl"])
            expired = [h for h in stored if h.get("enabled", True)
                       and summaries.get(h["id"], {}).get("at", 0) < cutoff]
            if expired:
                await asyncio.gather(*(observe_one(h) for h in expired))
                summaries = await asyncio.to_thread(observations.summaries)
        names = {host["id"]: host.get("name") or host["id"] for host in stored}
        result = []
        for host in stored:
            item = {key: host.get(key, "") for key in (
                "id", "name", "hostname", "port", "username", "auth_type", "fingerprint", "created_at",
                "enabled", "position", "jump_host_id", "jump_spec", "tmux_path", "transport", "identity_file",
            )}
            item["transport"] = item.get("transport") or "ssh"   # hosts stored before the column existed
            status = agent_status_provider(host["id"]) if agent_status_provider else {}
            item["agent_online"] = bool(status.get("agent_online", False))
            item["connection"] = summaries.get(host["id"])
            item["agent_last_seen"] = status.get("agent_last_seen")
            if status.get("skill_sync"):
                item["skill_sync"] = status["skill_sync"]
            item["last_transport"] = status.get("last_transport")
            item["last_transport_at"] = status.get("last_transport_at")
            chain = remote_hosts.jump_chain(host, limit=jump_max_depth)
            item["jump_chain"] = [{"id": hop["id"], "name": hop.get("name") or hop["id"],
                                   "hostname": hop.get("hostname")}
                                  for hop in chain]
            item["jump_path"] = " -> ".join((hop.get("name") if hop.get("inline")
                                             else names.get(hop["id"], hop.get("name") or hop["id"]))
                                            for hop in chain)
            result.append(item)
        return {"hosts": result}

    @app.delete("/api/remote-hosts/{host_id}")
    async def delete_remote_host(request: Request, host_id: str):
        require_auth(request)
        if not remote_hosts.delete_host(host_id):
            raise HTTPException(status_code=404, detail="remote host not found")
        pending = host_probes.get(host_id)
        if pending:
            await asyncio.shield(pending)
        await asyncio.to_thread(observations.remove, host_id)
        return {"status": "deleted", "id": host_id}

    @app.get("/api/panes/{pane_id}/capture")
    async def capture(request: Request, pane_id: str, history: int = 500):
        require_auth(request)
        transport, actual_pane_id = pane_transport(pane_id)
        batched = getattr(transport, "capture_with_pane", None)
        try:
            if batched is not None:
                # One agent round trip: list + capture in a single batch.
                # Anything without the batched path keeps the two-step flow.
                _, content = await asyncio.to_thread(
                    batched, actual_pane_id, history)
            else:
                pane = await asyncio.to_thread(pane_or_404, pane_id)
                content = await asyncio.to_thread(
                    transport.capture, actual_pane_id, history, pane=pane)
            return {"pane": pane_id, "content": content}
        except KeyError:
            raise HTTPException(status_code=404, detail="remote pane not found") from None
        except (TmuxError, RuntimeError, OSError, ValueError) as exc:
            raise HTTPException(status_code=503, detail=str(exc)) from exc

    # Last full transcript read per local pane: the session file the messages
    # came from, its stat, and the signature the client already holds. Lets an
    # unchanged poll skip the read+parse entirely (see transcript()).
    transcript_sig_cache: dict[str, dict] = {}

    def transcript_binding(pane):
        # A wrapper shell may outlive the agent, a Bot chat or its working directory.
        return tuple(pane.get(k) for k in ("pane_pid", "provider", "command", "path",
                                          "bot_chat", "sleep_owner", "sleep_session", "hermes_gateway"))

    def transcript_file_stamp(stat):
        return stat.st_dev, stat.st_ino, stat.st_mtime_ns, stat.st_size


    def waiting_facts(messages):
        """(last role, last user timestamp) — what the waiting verdict is built on."""
        last = messages[-1] if messages else {}
        last_user_ts = None
        for message in reversed(messages):
            if message.get("role") == "user":
                last_user_ts = message.get("timestamp")
                break
        return (last.get("role") or "", last_user_ts)

    def agent_busy(provider: str, pane: dict | None) -> bool:
        """True when the pane's own session file says its turn is still running.

        One tail read (<=64KB) plus the session-file lookup, no tmux capture
        and no shell out — the same probe the state sweep already makes.
        Remote panes never reach here: their session files are not local.
        """
        if not pane or pane.get("host_id") not in (None, "localhost") or not provider:
            return False
        try:
            return agent_status.status_for_pane(
                provider, pane.get("path", ""), pane.get("title", ""), **bot_home.status_options(pane)) == agent_status.BUSY
        except Exception:  # noqa: BLE001 - a failed probe must not fail the transcript
            return False

    def with_waiting_hint(data: dict, pane: dict | None = None) -> dict:
        """Tell the UI whether the agent is still working on the last message.

        A trailing user message means the turn has not been answered yet. But
        the first assistant reply does not end the turn: a long task keeps
        streaming after it, so when the last message is an assistant one the
        session file gets the final say — BUSY there means still waiting.
        ``waiting_since`` is the turn's start (the last user message), so the
        progress clock does not restart on every partial reply.
        """
        messages = data.get("messages") or []
        last_role, last_user_ts = waiting_facts(messages)
        if data.get("provider") == "agy":
            data["waiting_since"] = last_user_ts if data.get("waiting") else None
            return data
        waiting = data.get("waiting") is True or (last_role == "user" and not data.get("shared_codex"))
        if not waiting and pane is not None and not data.get("shared_codex"):
            provider = (data.get("provider") or pane.get("provider")
                        or transcript_reader.provider_for_command(pane.get("command")) or "")
            waiting = agent_busy(provider, pane)
        data["waiting"] = bool(waiting)
        data["waiting_since"] = last_user_ts if waiting else None
        return data

    def fresh_waiting_for_hit(pane: dict, hit: dict) -> tuple[bool, object]:
        """Re-judge waiting for a stat-unchanged stub.

        The messages are the same as when the cache entry was written, so the
        last-role rule still holds — but the agent may have started (or
        finished) since, which only the session file knows. A cached waiting
        must never be served stale, or the poll interval decays to 10s while
        a long task is still silently running.

        The verdict is read from the very file whose stat gates this stub
        (``hit["path"]``), not re-resolved from cwd/title: resolution scans
        every session in the project dir (title search reads candidate
        files) and can even land on a sibling session in the same cwd,
        while the tail classify on the known file is one bounded read and
        still applies the stale-busy flip.
        """
        if hit.get("shared_codex") or hit.get("provider") == "agy":
            return hit["waiting"], hit.get("waiting_since")
        waiting = (hit.get("last_role") == "user")
        if not waiting:
            provider = hit.get("provider") or pane.get("provider") or transcript_reader.provider_for_command(pane.get("command"))
            try:
                waiting = bool(provider) and agent_status.status_for_file(
                    provider, hit["path"]) == agent_status.BUSY
            except (OSError, ValueError):
                LOGGER.debug("Transcript status unavailable for %s", provider, exc_info=True)
                waiting = hit["waiting"]
        return bool(waiting), (hit.get("last_user_ts") if waiting else None)

    async def unchanged_stub(pane: dict, hit: dict, signature: str, long_poll: bool = False,
                       resend: dict | None = None) -> dict:
        """The tiny unchanged reply, with waiting re-judged and the cache updated."""
        waiting, since = await asyncio.to_thread(fresh_waiting_for_hit, pane, hit)
        hit["waiting"] = waiting
        hit["waiting_since"] = since
        stub: dict = {"unchanged": True, "signature": signature, "waiting": waiting,
                      "waiting_since": since, "has_more": hit["has_more"]}
        if resend is not None:
            stub["resend"] = resend
        if long_poll:
            stub["long_poll"] = True
        return stub

    async def await_transcript_change(pane: dict, hit: dict, wait_seconds: float) -> str:
        """Hang until the session file moves, waiting flips, or the deadline.

        Returns "changed", "waiting_flipped" or "timeout". The caller already
        checked that the client's baseline matches this cache entry. Only
        stat() and the cheap session-file status probe run here; the transcript
        itself is never re-read inside the loop, and the loop only ever sleeps
        with asyncio.sleep, so the event loop stays free for other requests.
        """
        loop = asyncio.get_running_loop()
        deadline = loop.time() + wait_seconds
        last_waiting_check = 0.0
        while True:
            try:
                stat = os.stat(hit["path"])
            except OSError:
                return "changed"
            if time.monotonic() >= hit["expires"]:
                return "changed"
            if transcript_file_stamp(stat) != hit["stamp"]:
                return "changed"
            now = loop.time()
            if now - last_waiting_check >= LONG_POLL_WAITING_CHECK_SECONDS:
                last_waiting_check = now
                waiting, _since = await asyncio.to_thread(fresh_waiting_for_hit, pane, hit)
                if waiting != hit["waiting"]:
                    return "waiting_flipped"
            if now >= deadline:
                return "timeout"
            await asyncio.sleep(min(LONG_POLL_CHECK_SECONDS, max(0.0, deadline - now)))

    public_tunnel = tunnel_mod.QuickTunnel(
        int(os.environ.get("TMUX_WEB_PORT") or os.environ.get("PORT") or 8787))

    @app.get("/api/tunnel")
    async def tunnel_status(request: Request):
        """公网地址状态。零配置：cloudflared 起来就有一个随机 trycloudflare 域名。"""
        require_auth(request)
        return await asyncio.to_thread(public_tunnel.status)

    @app.post("/api/tunnel/start")
    async def tunnel_start(request: Request):
        """开一个临时公网地址。范围只到"能连上"——登录照旧要密码。"""
        require_auth(request)
        try:
            return await asyncio.to_thread(public_tunnel.start)
        except tunnel_mod.TunnelError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc

    @app.post("/api/tunnel/stop")
    async def tunnel_stop(request: Request):
        require_auth(request)
        return await asyncio.to_thread(public_tunnel.stop)

    transcript_waits: dict[tuple[str, int, float], asyncio.Task] = {}

    async def wait_for_pane_transcript(pane_id: str, pane: dict, hit: dict, seconds: float) -> str:
        key = (pane_id, id(hit), seconds)
        task = transcript_waits.get(key)
        if task is None:
            async def wait():
                try:
                    return await await_transcript_change(pane, hit, seconds)
                finally:
                    transcript_waits.pop(key, None)

            task = transcript_waits[key] = asyncio.create_task(wait())
            task.add_done_callback(lambda done: None if done.cancelled() else done.exception())
        return await asyncio.shield(task)

    transcript_reads: dict[tuple, asyncio.Task] = {}
    transcript_read_slots = asyncio.Semaphore(8)

    async def read_pane_transcript(pane_id: str, pane: dict, limit: int, refresh: bool, *, target=None,
                                   fed_agent: bool | None = None) -> dict:
        async def read():
            def load():
                transport, actual = target or pane_transport(pane_id)
                args = (actual, limit, True) if refresh else (actual, limit)
                data = transport.transcript(*args, pane=pane)
                if fed_agent is not None:
                    return data  # Keep the child API free of local waiting hints.
                return with_waiting_hint(data, pane if pane.get("host_id") in (None, "localhost") else None)

            async with transcript_read_slots:
                return await asyncio.to_thread(load)

        if refresh:
            return await read()
        # A federated viewer must pass its own grants check first. Never join
        # another transport, a previous pane incarnation or an owner request.
        key = (pane_id, limit, transcript_binding(pane), fed_agent, pane.get("_history_id"))
        task = transcript_reads.get(key)
        if task is None:
            async def shared_read():
                try:
                    return await read()
                finally:
                    transcript_reads.pop(key, None)

            task = transcript_reads[key] = asyncio.create_task(shared_read())
            task.add_done_callback(lambda done: None if done.cancelled() else done.exception())
        return dict(await asyncio.shield(task))

    bot_topics = OrderedDict()

    @app.get("/api/panes/{pane_id}/bot-topic")
    async def bot_topic(request: Request, pane_id: str):
        require_auth(request)
        pane = await asyncio.to_thread(pane_or_404, pane_id)
        if not pane.get("bot_chat"):
            raise HTTPException(404, "不是 Bot 分 Chat")
        host, _ = split_pane_ref(pane_id)
        key = (host, pane["bot_chat"])
        previous = bot_topics.get(key)
        if previous and previous[0] > time.monotonic():
            return {"title": previous[1]}
        # Only expanded Bot lists request topics; use the same bounded and
        # coalesced transcript reader as Chat without another pane sweep.
        try:
            tx = await read_pane_transcript(pane_id, pane, 16, False)
        except (TmuxError, RuntimeError, ValueError, OSError, federation.FederationError) as exc:
            raise HTTPException(503, "暂时无法读取对话标题") from exc
        title = bot_home.conversation_title(tx.get("messages") or [])
        if not title and previous and previous[2] == tx.get("session_id"):
            title = previous[1]
        if title:
            await asyncio.to_thread(home.remember_bot_title, host, pane["bot_chat"], title, automatic=True)
        bot_topics[key] = (time.monotonic() + 45, title, tx.get("session_id"))
        bot_topics.move_to_end(key)
        if len(bot_topics) > 512:
            bot_topics.popitem(last=False)
        return {"title": title}

    handoffs = handoff_context.Grants()
    compression_slots = asyncio.Semaphore(2)

    def handoff_owner(ref, pane):
        if split_pane_ref(ref)[0] != "localhost":
            return None
        providers = ("kimi","claude") if pane.get("provider") == "kimi" else ("claude","kimi")
        for provider in (*providers, "agy"):
            pid = pane.get("pane_pid")
            if chat_ipc.available(pid, provider):
                binding = chat_ipc.query(pid, ref, {"binding":True}, provider)
                if not binding.get("session"):
                    raise ValueError("目标正在切换原生会话")
                return provider, binding
        return None

    async def handoff_snapshot(ref, count):
        if chat_ref(ref) and ref.startswith("muse:"):
            # Handoff source/target adaptation: history is the plugin
            # message store; the target receives via direct submit.
            plugin = manager.loaded["muse"]
            info = plugin.session_info(ref[5:])
            if info is None:
                raise HTTPException(404, "Muse 会话不存在")
            return info, plugin.transcript(ref[5:], count), None
        pane = await asyncio.to_thread(pane_or_404, ref)
        owner = await asyncio.to_thread(handoff_owner, ref, pane)
        try:
            tx = await read_pane_transcript(ref, pane, count, True)
        except TmuxError:
            if not owner:
                raise
            tx = {}
        if owner and (tx.get("provider"), tx.get("session_id")) != (owner[0], owner[1]["session"]):
            tx = {"provider":owner[0], "session_id":owner[1]["session"], "messages":[]}
        return pane, tx, owner

    @app.get("/api/chat/handoff/options")
    async def handoff_options(request: Request, source: str):
        require_auth(request)
        models = [{"id": key, "host": cfg["host"], "model": cfg["model"]}
                  for key, cfg in (await asyncio.to_thread(handoff_context.options)).items()]
        return JSONResponse({"models": models, "grants": handoffs.listing(resolve_pane_ref(source))},
                            headers={"Cache-Control":"private, no-store"})

    @app.delete("/api/chat/handoff/grants/{revision}")
    async def revoke_handoff(request: Request, revision: str):
        require_auth(request)
        handoffs.revoke(revision)
        return {"revoked":True}

    async def handoff_query(name, args, route=None):
        if not isinstance(name, str) or name not in mcp_relay.HANDOFF_TOOLS or not isinstance(args, dict):
            raise ValueError("交接工具参数无效")
        schema = next(t["inputSchema"] for t in mcp_relay.handoff_schemas(
            None if route else {"type":"string"}, True) if t["name"] == name)
        if args.keys() - schema["properties"].keys() or set(schema["required"]) - args.keys():
            raise ValueError("交接工具参数无效")
        item = handoffs.access(args["grant"])
        if route:
            if route != (item.target, item.source):
                raise ValueError("当前设备路由与交接不匹配")
        else:
            caller = await asyncio.to_thread(mcp_caller_ref, args["caller"])
            if caller != item.target:
                raise ValueError("只有接收会话可以回查")
        # A typed pane number alone is never an access credential. Check the
        # confirmed grant, its native session, and revocation after awaiting I/O.
        _, current, _ = await handoff_snapshot(item.target, 1)
        if chat_handoff.identity(item.target, current) != item.plan["bound"]:
            raise ValueError("接收会话已切换")
        result = await asyncio.to_thread(handoff_context.query, item, name, args)
        handoffs.access(args["grant"])
        return result

    @app.post("/api/chat/handoff/query")
    async def query_handoff(request: Request, payload: dict):
        require_auth(request)
        try:
            result = await handoff_query(payload.get("name"), payload.get("arguments"))
            return JSONResponse(result, headers={"Cache-Control":"private, no-store"})
        except (ValueError, RuntimeError, OSError, federation.FederationError) as exc:
            raise HTTPException(403, "无法回查，请核对交接授权和接收会话") from exc

    async def translation_worker(worker, *, binding=None, source="", session="", question=""):
        """Pin the chosen chat, even if tmux later reuses its pane number."""
        if not isinstance(worker, str) or not 0 < len(worker) <= 64:
            raise HTTPException(422, "请选择一个已打开的翻译会话")
        try:
            worker = await asyncio.to_thread(resolve_pane_ref, worker)
            pane, tx, _ = await handoff_snapshot(worker, 1)
            identity = chat_handoff.identity(worker, tx)
        except (HTTPException, TmuxError, OSError, RuntimeError, ValueError, federation.FederationError):
            raise HTTPException(409, "无法确认翻译会话，请检查其连接和原生会话") from None
        if (not pane.get("pane_pid") or pane.get("sleep_session") or pane.get("pane_dead") in (True, "1")
                or not (pane.get("provider") or transcript_reader.provider_for_command(pane.get("command")))):
            raise HTTPException(409, "请选择运行中的 Harness 或 Bot Chat")
        current = chat_handoff.digest([identity, pane["pane_pid"], pane.get("bot_chat")])
        if not question:
            return worker, current
        if current != binding or source == worker or session == tx.get("session_id"):
            raise HTTPException(409, "翻译会话已变化或与来源相同，请重新选择")
        try:
            answer = await perform_relay_ask(RelayAskRequest(
                target=worker, source="translate", question=question, timeout=90), bound_pane=pane, translating=True)
        except RelayTimeoutError:
            raise HTTPException(504, "等待译文超时，请检查翻译会话") from None
        except HTTPException as exc:
            if exc.status_code == 409:
                raise HTTPException(409, "翻译会话正忙、等待输入或已变化") from None
            raise HTTPException(502, "翻译请求未确认，请先检查翻译会话") from None
        return answer.get("reply")

    async def compress_with_harness(worker, original, incoming, records, tools):
        pane, tx, _ = await handoff_snapshot(worker, 1)
        chat_handoff.identity(worker, tx)
        if any((tx["provider"], tx["session_id"]) == (t.get("provider"), t.get("session_id"))
               for t in (original, incoming)):
            raise HTTPException(422, "压缩会话不能与来源或目标使用同一原生会话")
        if not pane.get("pane_pid") or pane.get("sleep_session") or pane.get("pane_dead") in (True, "1"):
            raise HTTPException(409, "请先打开一个空闲的压缩会话")
        prompt = handoff_context.SUMMARY_INSTRUCTION + "\n" + handoff_context.summary_data(records, tools)
        if len(prompt.encode()) > 95000:
            raise HTTPException(422, "节选过长，请使用摘要模型")
        try:
            result = await perform_relay_ask(RelayAskRequest(
                target=worker, source="handover.md", question=prompt, timeout=90),
                bound_pane=pane)
        except RelayTimeoutError:
            raise HTTPException(504, "等待摘要超时，请查看压缩会话，未提交交接") from None
        except HTTPException as exc:
            if exc.status_code == 409:
                raise HTTPException(409, "压缩会话正忙、等待输入或已变化，请检查后再试") from None
            raise HTTPException(exc.status_code, "压缩未确认，请先检查压缩会话") from None
        return handoff_context.checked_summary(result.get("reply"))

    @app.post("/api/chat/handoff")
    async def handoff(request: Request, payload: HandoffRequest):
        require_auth(request)
        src, dst = (resolve_pane_ref(value) for value in (payload.source, payload.target))
        if src == dst:
            raise HTTPException(422, "请选择另一个目标会话")
        config = None
        worker = ""
        if payload.mode in ("smart", "harness"):
            if request.headers.get("content-type","").split(";")[0].strip() != "application/json":
                raise HTTPException(415, "请通过交接窗口确认发送")
            if not payload.consent:
                raise HTTPException(422, "请同意发送对话节选")
            if payload.mode == "smart":
                models = await asyncio.to_thread(handoff_context.options)
                config = models.get(payload.model or handoff_context.DEFAULT_ALIAS)
                if not config or payload.compressor:
                    raise HTTPException(422, "请选择已配置的摘要模型")
            else:
                worker = resolve_pane_ref(payload.compressor)
                if (not worker or worker in (src, dst) or worker != payload.compressor or
                        payload.model or len(worker) > 64):
                    raise HTTPException(422, "请指定独立的压缩会话")
        try:
            limit = 500 if payload.mode == "quick" else 3000
            (_, original, _), (dest, incoming, owner) = await asyncio.gather(
                handoff_snapshot(src, limit), handoff_snapshot(dst, 500))
            provider = incoming["provider"]
            pid = dest.get("pane_pid")
            # A Muse target has no draft box: delivery is always direct.
            direct = bool(owner and owner[1].get("handoff") == 1) \
                or dst.startswith("muse:")
            tools = handoff_context.evidence(original)

            async def prepare(**options):
                return await asyncio.to_thread(chat_handoff.prepare, secret.encode(), src, dst, original,
                                               incoming, payload.request, tools=tools,
                                               sanitize=handoff_context.clean, **options)

            basic = await prepare()
            preview = payload.delivery == "preview"
            if payload.mode == "quick":
                plan = basic
            else:
                records, limited = await asyncio.to_thread(handoff_context.history, secret.encode(), original)
                signature = await asyncio.to_thread(chat_handoff.digest, [
                    basic["revision"], payload.mode, payload.model, worker, config, records, limited, tools, pid])
                if preview:
                    summary = grant = ""
                    if config or worker:
                        if compression_slots.locked():
                            raise HTTPException(429, "摘要任务较多，请稍后重试")
                        async with compression_slots:
                            if worker:
                                summary = await compress_with_harness(worker, original, incoming, records, tools)
                            else:
                                summary = await handoff_context.compress(config, records, tools)
                    else:
                        grant = "thx_" + secrets.token_hex(24)
                    plan = await prepare(summary=summary, grant=grant)
                    plan.update(grant=grant, request=payload.request, bound=chat_handoff.identity(dst,incoming),
                                snapshot_count=len(records), snapshot_limited=limited)
                    item = handoff_context.Snapshot(src, dst, signature, plan, records if grant else [],
                                                    tools, time.monotonic()+600)
                    handoffs.put(item)
                else:
                    try:
                        item = handoffs.get(payload.revision)
                    except ValueError as exc:
                        raise HTTPException(409, str(exc)) from exc
                    if (item.source, item.target, item.signature) != (src, dst, signature):
                        raise HTTPException(409, "交接内容已变化，请重新预览")
                    plan = item.plan
                plan = {k:v for k,v in plan.items() if k not in ("grant","request","bound")}
                if config or worker:
                    plan.update(incremental=False, limited=True)
            plan.update(direct=direct, mode=payload.mode)
            if not preview:
                if direct != (payload.delivery == "direct") or payload.revision != plan["revision"]:
                    raise HTTPException(409, "会话或对话记录已变化，请重新预览")
                if payload.mode == "demand":
                    handoffs.confirm(plan["revision"])
                if direct and dst.startswith("muse:"):
                    await manager.loaded["muse"].submit(
                        dst[5:], plan["text"], source="handoff")
                    plan["submitted"] = True
                    handoffs.activate(plan["revision"])
                elif direct:
                    reply = await asyncio.to_thread(chat_ipc.query, pid, dst, {
                        "handoff":plan["revision"], "session":plan["target_session"], "text":plan["text"]
                    }, provider)
                    if reply.get("status") != "submitted":
                        raise HTTPException(409, "目标正忙、会话已切换或接收未确认，请检查目标 Chat")
                    plan["submitted"] = True
                    handoffs.activate(plan["revision"])
            return JSONResponse(plan, headers={"Cache-Control":"private, no-store"})
        except (TmuxError, OSError, RuntimeError, ValueError, federation.FederationError) as exc:
            raise HTTPException(422, "无法读取交接会话：" + str(exc)) from exc

    @app.get("/api/transcript/adapters")
    async def transcript_adapters(request: Request):
        """有哪些 transcript 适配器、各自怎么认进程、远端要不要反转行序。

        纯数据：新增一个 CLI 之后这里立刻能看到它，不用先去翻代码。
        """
        require_auth(request)
        return {"adapters": [adapter.summary() for adapter in transcript_reader.adapters()]}

    @app.get("/api/panes/{pane_id}/transcript")
    async def transcript(request: Request, pane_id: str, limit: int = 200, refresh: int = 0,
                         sig: str = "", since: str = "", wait: float = 0, sent_relay: str = "", cached_session: str = "",
                         windowed: bool = False, before: str = ""):
        """Structured messages; ``sig`` lets an unchanged poll return a stub.

        The console polls this while a turn runs.  Sending 300 messages of JSON
        every 2s is the single biggest waste in the chat view, so the client
        echoes the signature it already has and gets ``{"unchanged": true}``
        (a few dozen bytes) when nothing moved.  When the session file's stat
        is unchanged since the last full read, the stub is answered without
        re-reading or re-parsing anything at all.

        ``since`` (last message id, or a full signature) asks for only the
        messages after that point; an unknown anchor falls back to the full
        list. ``wait`` (seconds, clamped to 0..25) long-polls instead: while
        the baseline still matches, the request hangs until the session file
        moves, the agent's running state flips, or the deadline passes.
        ``refresh=1`` never hangs — a manual refresh answers immediately.
        windowed=1 limits live reads to 40 messages. For older rows pass
        before_cursor as before together with cached_session. A 409 requires
        a new baseline for that pane.

        Remote panes keep the old behaviour for waiting (no local session
        file to probe, no stat to wait on); ``since`` still slices their
        already-read messages.
        """
        require_auth(request)
        depth, cursor, history_id = 0, "", None
        if before:
            match = re.fullmatch(r"([1-9][0-9]{0,2})\.([0-9a-f]{32})(?:\.([1-9][0-9]{0,17}))?", before)
            if (not match or not cached_session or int(match[1]) >= CHAT_HISTORY_ROWS
                    or sig or since or wait or refresh or sent_relay):
                raise HTTPException(422, "invalid_transcript_cursor")
            depth, cursor = int(match[1]), match[2]
            history_id = int(match[3]) if match[3] else None
            windowed = True
        if windowed:
            limit = max(1, min(limit, CHAT_PAGE_ROWS, CHAT_HISTORY_ROWS - depth))
            if "page-" not in sig:
                sig = since = ""
        transport, actual, pane = await lookup_chat_target(pane_id)
        if (pane.get("sleep_session") and hasattr(transport, "wake_sleeping")
                and request.scope.get("tmuxweb.share_wake", True)):
            wake_for_chat(pane, transport)
        # The background retry state rides the same poll the console already
        # makes.  The field is only attached while a record exists for this
        # pane, so an idle pane's responses stay byte-identical.
        resend_state = resend_manager.status(pane_id)
        is_local = pane.get("host_id") in (None, "localhost")
        wait_seconds = 0.0 if refresh else clamp_long_poll_wait(wait)
        waited = False      # an answer is a long poll only if this request really was held
        if not refresh and is_local and not cached_session:
            hit = transcript_sig_cache.get(pane_id)
            if hit and hit["binding"] == transcript_binding(pane) and time.monotonic() < hit["expires"]:
                try:
                    stat = os.stat(hit["path"])
                except OSError:
                    stat = None
                if stat is not None and transcript_file_stamp(stat) == hit["stamp"]:
                    baseline = False
                    if sig and sig == hit["signature"]:
                        baseline = True
                    if since and not sig:
                        anchor = since.rsplit("|", 1)[-1] if "|" in since else since
                        if anchor and ("|" not in since or since == hit["signature"]) and anchor == hit["signature"].rsplit("|", 1)[-1]:
                            baseline = True
                    if baseline:
                        if wait_seconds > 0:
                            outcome = await wait_for_pane_transcript(pane_id, pane, hit, wait_seconds)
                            waited = True
                            # A parked request may wake after a different pane generation took over.
                            transport, actual, pane = await lookup_chat_target(pane_id)
                            if (outcome in ("waiting_flipped", "timeout")
                                    and transcript_sig_cache.get(pane_id) is hit
                                    and hit["binding"] == transcript_binding(pane)
                                    and time.monotonic() < hit["expires"]):
                                return PlainJSONResponse(await unchanged_stub(
                                    pane, hit, hit["signature"], long_poll=True, resend=resend_state))
                            # "changed": fall through to the full read below
                        else:
                            return PlainJSONResponse(await unchanged_stub(
                                pane, hit, sig or hit["signature"], resend=resend_state))
        try:
            # SQLite can seek directly to the previous page. Include the boundary
            # row for identity validation. Other transports use a bounded suffix.
            direct = (history_id and type(transport) in (TmuxBackend, SSHRunner)
                      and not pane.get("sleep_session"))
            source = dict(pane, _history_id=history_id) if direct else pane
            size = limit + (1 if direct else depth)
            data = await read_pane_transcript(pane_id, source, size, bool(refresh), target=(transport, actual))
            if request.scope.get("tmuxweb.share"):
                data = without_step_previews(data)
            if cached_session and cached_session != data.get("session_id"):
                sig = since = ""
            messages = data.get("messages") or []
            routes = await asyncio.to_thread(calls_store.match_receipts, pane["id"], data)
            # Only this console's call ledger can supply a return link in its own namespace.
            returned = await asyncio.to_thread(calls_store.return_routes, pane["id"], data)
            if routes or returned or any("relay_receipt" in m or "relay_return" in m for m in messages):
                annotated = []
                for m in messages:
                    if "relay_receipt" in m or "relay_return" in m:
                        m = {k: v for k, v in m.items() if k not in ("relay_receipt","relay_return")}
                    if str(m.get("id")) in returned:
                        m=dict(m,relay_return=returned[str(m["id"])])
                    route = routes.get(str(m.get("id")))
                    if route and m.get("role") == "user":
                        m = dict(m, relay_receipt=route)
                    annotated.append(m)
                data = dict(data, messages=annotated)
            if windowed:
                data = await asyncio.to_thread(transcript_window, data, pane_id, limit, cursor,
                                               cached_session, depth if direct else 0)
                if cursor:
                    return PlainJSONResponse(data)
                messages = data["messages"]
            signature = transcript_signature(data.get("mtime"), messages)
            route_tag = ""
            if routes or returned:
                route_tag = "relay-" + hashlib.sha256(
                    json.dumps([routes,returned], sort_keys=True).encode()).hexdigest()[:16] + ";"
            if data.get("provider") == "claude" and data.get("session_id"):
                # /clear and /resume can preserve the PID, mtime and tail message ID.
                # A legacy bare message ID remains a valid incremental anchor.
                route_tag += "claude-" + hashlib.sha256(str(data["session_id"]).encode()).hexdigest()[:24] + ";"
                if not sig and "|" in since:
                    sig = since
            elif data.get("provider") in ("kimi", "agy", "codex") and data.get("session_id"):
                # A recovered session can contain the very same message IDs.
                # Never append a new session's tail to another history.
                route_tag += data["provider"] + "-" + str(data["session_id"]) + ";"
                if not sig.startswith(route_tag):
                    since = ""
            # A tool can return without appending a text message. Keep a separate
            # revision so these polls transfer only the bounded activity list.
            steps = data.get("tool_steps")
            same_text = False
            if steps:
                digest = hashlib.sha256()
                digest.update(str(data.get("session_id")).encode())
                for message in messages:
                    digest.update(repr((message.get("id"), message.get("role"), message.get("timestamp"))).encode())
                    digest.update(str(message.get("text")).encode(errors="replace"))
                prefix = "steps-" + digest.hexdigest()[:24] + "-"
                same_text = sig.startswith(route_tag + prefix)
                signature = prefix + hashlib.sha256(repr(steps).encode()).hexdigest()[:16] + ";" + signature
            if windowed:
                # Separate page signatures from legacy windows and reused pane IDs.
                route_tag += "page-" + hashlib.sha256(str(data.get("session_id")).encode()).hexdigest()[:20] + ";"
            signature = route_tag + signature
            last_role, last_user_ts = waiting_facts(messages)
            source_path = data.get("path")
            if source_path and is_local:
                try:
                    stat = os.stat(source_path)
                except OSError:
                    stat = None
                if stat is not None:
                    transcript_sig_cache[pane_id] = {
                        "binding": transcript_binding(pane), "provider": data.get("provider"),
                        "shared_codex": data.get("shared_codex", False),
                        "expires": time.monotonic() + (3 if data.get("shared_codex") else TRANSCRIPT_BINDING_TTL),
                        "path": source_path, "stamp": transcript_file_stamp(stat),
                        "signature": signature, "waiting": data.get("waiting"),
                        "waiting_since": data.get("waiting_since"), "has_more": data.get("has_more"),
                        "last_role": last_role, "last_user_ts": last_user_ts}
                    if len(transcript_sig_cache) > 512:
                        transcript_sig_cache.clear()
                else:
                    transcript_sig_cache.pop(pane_id, None)
            elif is_local:
                transcript_sig_cache.pop(pane_id, None)
            held = bool(wait_seconds > 0 and is_local)
            if sig and sig == signature:
                stub: dict = {"unchanged": True, "signature": signature, "waiting": data.get("waiting"),
                              "waiting_since": data.get("waiting_since"), "has_more": data.get("has_more")}
                if resend_state is not None:
                    stub["resend"] = resend_state
                # Nothing changed and nothing was held (no file to watch): "long_poll" here
                # would make the browser ask again at once, in a tight loop.
                if held and waited:
                    stub["long_poll"] = True
                return PlainJSONResponse(stub)
            same_routes = sig.startswith(route_tag) if route_tag else not sig.startswith(("relay-", "claude-"))
            if not sig and route_tag.startswith("claude-"):
                same_routes = True  # legacy since=<message id>
            # Widgets changed on an existing row: an incremental
            # slice after the anchor would not carry the updated
            # row, so answer in full (0.176).
            widgets_changed = bool(sig) and (
                signature_widget_digest(sig)
                != transcript_widget_digest(messages))
            if since and not refresh and same_routes and not widgets_changed:
                anchor = since.rsplit("|", 1)[-1] if "|" in since else since
                ids = [str(item.get("id")) for item in messages]
                if anchor in ids:
                    index = ids.index(anchor)
                    if index < len(ids) - 1 or same_text:
                        incremental = dict(data)
                        incremental["messages"] = messages[index + 1:]
                        incremental["signature"] = signature
                        incremental["incremental"] = True
                        if resend_state is not None:
                            incremental["resend"] = resend_state
                        if held:
                            incremental["long_poll"] = True
                        return PlainJSONResponse(incremental)
                    if not sig:
                        stub = {key: data.get(key) for key in ("waiting", "waiting_since", "has_more")}
                        for field in ("open_questions", "async_question_record"):
                            if field in data:
                                stub[field] = data[field]
                        stub.update(unchanged=True, signature=signature)
                        if resend_state is not None:
                            stub["resend"] = resend_state
                        if held and waited:
                            stub["long_poll"] = True
                        return PlainJSONResponse(stub)
                # anchor not in the current window (rotation, or older than the
                # limit): fall through to the full list below
            # The sender receipt is local to this console, including for federated panes.
            data.pop("relay_sender", None)
            if sent_relay and re.fullmatch(r"[0-9a-f]{12}", sent_relay):
                call = await asyncio.to_thread(calls_store.get, sent_relay)
                if call and (call.source == "message" or call.wire_hash) and call.parent == pane["id"]:
                    slot = agent_calls.context_start(call, "sent", data)
                    if slot is not None:
                        data["relay_sender"] = {"call": call.as_dict(full=True), "index": slot}
            data["signature"] = signature
            if resend_state is not None:
                data["resend"] = resend_state
            if held:
                data["long_poll"] = True
            return PlainJSONResponse(data)
        except HTTPException:
            raise
        except (TmuxError, RuntimeError, ValueError) as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        except federation.FederationAccessError as exc:
            raise HTTPException(403, "子节点未授权读取对话") from exc
        except federation.FederationError as exc:
            raise HTTPException(503, "子节点暂时无法读取对话，请稍后重试") from exc

    @app.post("/api/panes/{pane_id}/name")
    async def set_pane_name(request: Request, pane_id: str, payload: PaneNameRequest):
        """改这段对话显示的名字。

        和 ``/rename``（tmux 窗口名，侧栏共用）分开：``pane_title`` 会被里面的
        程序不断改写，所以要给"对话叫什么"单独一份存储 —— tmux 的 pane option。
        """
        require_auth(request)
        return await name_pane_impl(pane_id, payload)

    async def name_pane_impl(pane_id, payload):
        transport, actual = pane_transport(pane_id)
        setter = getattr(transport, "set_pane_name", None)
        if setter is None:
            raise HTTPException(status_code=501, detail="这台主机不支持单独命名 pane")
        # validate here, not only in the tmux client: every transport (ssh, agent)
        # has to agree on what a legal name is
        clean = (payload.name or "").strip()
        if len(clean) > MAX_PANE_NAME:
            raise HTTPException(status_code=422, detail=f"名字太长（最多 {MAX_PANE_NAME} 字）")
        try:
            named = await asyncio.to_thread(setter, actual, clean)
        except (TmuxError, RuntimeError, OSError, ValueError, federation.FederationError) as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        name = (named.get("name") if isinstance(named, dict) else "") or clean
        host, _ = split_pane_ref(pane_id)
        token = named.get("bot_chat") if isinstance(named, dict) else None
        snapshot = hosts_snapshot["value"] or {}
        for row in snapshot.get("hosts", []):
            if row["id"] == host:
                changed = [dict(p, custom_name=name) for p in row.get("panes", []) if p["id"] == pane_id]
                if changed:
                    token = token or changed[0].get("bot_chat")
                    publish_created(host, changed)
                break
        if token:
            await asyncio.to_thread(home.remember_bot_title, host, token, name)
        return {"pane": actual, "name": name, "custom_name": name}

    @app.post("/api/panes/{pane_id}/rename")
    async def rename_pane_window(request: Request, pane_id: str, payload: WindowRenameRequest):
        """改这个 pane 所在窗口的名字（tmux 的窗口名就是侧栏显示的那个）。"""
        require_auth(request)
        transport, actual = pane_transport(pane_id)
        try:
            renamed = await asyncio.to_thread(transport.rename_window, actual, payload.name)
        except (TmuxError, RuntimeError, OSError, ValueError, federation.FederationError) as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        return {"pane": actual, "window": renamed.get("window", payload.name)}

    @app.post("/api/panes/{pane_id}/input")
    async def send_input(request: Request, pane_id: str, payload: InputRequest):
        require_auth(request)
        pane = await asyncio.to_thread(pane_or_404, pane_id)
        handoff_draft = payload.text.startswith(chat_handoff.PREFIX)
        if handoff_draft:
            receipt = chat_handoff.unpack(secret.encode(), payload.text)
            if receipt is None:
                raise HTTPException(409, "交接草稿已编辑，请重新预览交接")
            try:
                current = await read_pane_transcript(pane_id, pane, 1, True)
                if chat_handoff.identity(resolve_pane_ref(pane_id), current) != receipt[1]:
                    raise ValueError("目标会话已切换")
                revision = chat_handoff.digest(payload.text)
                if chat_handoff.requires_grant(payload.text):
                    if not payload.submit or handoffs.get(revision).stage != "draft":
                        raise ValueError("无效的交接草稿")
                if not await asyncio.to_thread(calls_store.claim_handoff, revision):
                    raise HTTPException(409, "这次交接已经发送或正在发送，请先查看目标 Chat")
            except (ValueError, RuntimeError, OSError, federation.FederationError) as exc:
                raise HTTPException(409, "无法核对交接目标，请重新预览") from exc
        event = journal("send", pane_id, "ui",
                        {"text": "[交接对话]" if handoff_draft else payload.text[:600], "submit": bool(payload.submit)})
        try:
            # A new send supersedes any background retry still running for
            # this pane, so its Enter can never land in this paste.
            resend_manager.cancel(pane_id, "superseded")
            transport, actual_pane_id = pane_transport(pane_id)
            submitted = await asyncio.to_thread(
                transport.send, actual_pane_id, payload.text, payload.submit, pane=pane,
                source=payload.source if payload.source in ("web", "ios") else "web",
                client_id=payload.client_id)
            if submitted is None:
                submitted = True
            if payload.submit and not submitted:
                # The paste landed but Enter never moved it: hand it to the
                # background retry instead of failing it, and keep the 200 -
                # the text did arrive, so a 503 would be a lie.
                status, retrying = retry_or_fail(None if handoff_draft else resend_manager, pane_id, payload.text)
                if event:
                    events.finish(event.id, "retrying", {"status": status, "retrying": retrying})
                return {"status": status, "pane": pane_id, "submit": payload.submit,
                        "submitted": False, "retrying": retrying}
            if handoff_draft and payload.submit and submitted:
                handoffs.activate(revision)
            if event:
                events.finish(event.id, "ok", {"submitted": submitted})
            return {"status": "sent", "pane": pane_id, "submit": payload.submit, "submitted": submitted}
        except federation.FederationAccessError as exc:
            if event:
                events.finish(event.id, "error", error=str(exc))
            raise HTTPException(403, "目标节点未开放此窗格的输入权限") from exc
        except (TmuxError, RuntimeError, OSError, ValueError, federation.FederationError) as exc:
            if event:
                events.finish(event.id, "error", error=str(exc))
            raise HTTPException(status_code=503, detail=str(exc)) from exc

    skill_cache = OrderedDict()
    skill_reads = {}
    skill_slots = asyncio.Semaphore(8)

    def skill_context(pane_ref):
        transport, actual = pane_transport(pane_ref, prefer_agent=True)
        if isinstance(transport, federation.FedTransport):
            return transport, actual, "", "", None
        pane = None
        if transport is not tmux:
            host_id, _ = split_pane_ref(pane_ref)
            for row in (hosts_snapshot["value"] or {}).get("hosts", []):
                if (row["id"] == host_id and row.get("listing_state") == "fresh"
                        and time.time() - row.get("panes_observed_at", 0) < 30):
                    pane = next((p for p in row["panes"] if p.get("pane_id") == actual), None)
                    break
        if pane is None:
            pane = pane_or_404(pane_ref, prefer_agent=True)
        provider = pane_provider(pane) if transport is tmux else (
            pane.get("provider") or transcript_reader.provider_for_command(pane.get("command")))
        return transport, actual, provider, pane.get("path") or "", bot_home.status_options(pane).get("home") if transport is tmux else None

    def read_skills(transport, provider, cwd, profile_home=None):
        if transport is tmux:
            return (agent_skills.suggestions(provider, cwd, profile_home) if profile_home
                    else agent_skills.suggestions(provider, cwd))
        data = remote_skill_names(transport, provider, cwd)
        return data if isinstance(data, dict) else {"provider": provider, "skills": data}

    async def skills_for(pane_ref):
        pane_ref = resolve_pane_ref(pane_ref)
        async with skill_slots:
            transport, actual, provider, cwd, profile_home = await asyncio.to_thread(skill_context, pane_ref)
        if isinstance(transport, federation.FedTransport):
            try:
                return await asyncio.to_thread(transport.client.skills, actual)
            except federation.FederationAccessError as exc:
                raise HTTPException(403, "无权读取子节点窗格技能") from exc
            except federation.FederationError as exc:
                raise HTTPException(503, "子节点暂时无法提供技能目录") from exc
        if provider not in agent_skills.PROVIDERS:
            return {"provider": provider, "skills": []}
        key = (split_pane_ref(pane_ref)[0], provider, cwd, profile_home)
        cached = skill_cache.get(key)
        if cached and time.monotonic() < cached[0]:
            return cached[1]

        async def load():
            try:
                async with skill_slots:
                    data = await asyncio.to_thread(read_skills, transport, provider, cwd, profile_home)
                skill_cache[key] = (time.monotonic() + 15, data)
                skill_cache.move_to_end(key)
                if len(skill_cache) > 256:
                    skill_cache.popitem(last=False)
                return data
            except (RuntimeError, OSError, ValueError, subprocess.TimeoutExpired, federation.FederationError) as exc:
                raise HTTPException(503, "无法读取此主机的技能目录") from exc
            finally:
                skill_reads.pop(key, None)

        if key not in skill_reads:
            skill_reads[key] = asyncio.create_task(load())
        return await asyncio.shield(skill_reads[key])

    @app.get("/api/panes/{pane_id}/skills")
    async def pane_skills(request: Request, pane_id: str):
        require_auth(request)
        return await skills_for(pane_id)

    @app.get("/api/fed/panes/{pane_id}/skills")
    async def fed_skills(request: Request, pane_id: str):
        return await skills_for(fed_pane_or_403(require_fed(request, "view"), pane_id))

    @app.get("/api/panes/{pane_id}/models")
    async def pane_models(request: Request, pane_id: str):
        """Which model this pane runs now, and what a switch would send."""
        require_auth(request)
        return await model_catalog(pane_id)

    @app.get("/api/fed/panes/{pane_id}/models")
    async def fed_models(request: Request, pane_id: str):
        return await model_catalog(fed_pane_or_403(require_fed(request, "view"), pane_id))

    async def model_catalog(pane_id: str):
        transport, actual = pane_transport(pane_id)
        if isinstance(transport, federation.FedTransport):
            try:
                catalog = await asyncio.to_thread(transport.client.models, actual)
            except federation.FederationAccessError as exc:
                raise HTTPException(403, "无权读取目标窗格的模型目录") from exc
            except federation.FederationError as exc:
                raise HTTPException(503, "子节点模型目录暂时不可用") from exc
            return dict(catalog, pane=pane_id)
        pane = await asyncio.to_thread(pane_or_404, pane_id)
        provider = pane_provider(pane)
        if provider == "agy" and transport is tmux:
            info = await asyncio.to_thread(chat_ipc.query, pane["pane_pid"], actual, {"models":True}, "agy")
            if info.get("provider") != "agy":
                raise HTTPException(409, "Antigravity 模型列表尚未就绪")
            return dict(info, pane=pane_id)
        if not agent_models.supported(provider):
            raise HTTPException(status_code=422, detail="this pane is not an agent with a model picker")
        current, current_data = "", {}
        try:
            current_data = await read_pane_transcript(pane_id, pane, 1, False) or {}
            current = current_data.get("model") or ""
        except (HTTPException, TmuxError, RuntimeError, OSError, ValueError, federation.FederationError):
            current = ""
        configured = (current_data.get("model_provider") or "") if isinstance(current_data, dict) else ""
        remote = split_pane_ref(resolve_pane_ref(pane_id))[0] != "localhost"
        profile_home = bot_home.status_options(pane).get("home") if not remote else None
        if not configured and provider == "hermes" and not remote:
            configured = agent_models.hermes_route(str(profile_home)) if profile_home else agent_models.hermes_route()
        presets = agent_models.preset_for(provider)
        groups, efforts = [], {}
        if provider == "codex":
            if remote:
                runner, actual = pane_transport(pane_id)
                catalog = getattr(runner, "codex_catalog", None)
                if catalog and current_data.get("provider") == "codex":
                    presets = await asyncio.to_thread(catalog, actual)
            else:
                # A session with no turn yet has no rollout to find the catalog by: use the CLI's own.
                cache = agent_models.codex_cache(current_data.get("path"), profile_home)
                if cache is not None:
                    presets = await asyncio.to_thread(agent_models.codex_catalog_file, cache)
                    efforts = await asyncio.to_thread(agent_models.codex_efforts, cache)
        current_effort = ""
        if not remote:
            # The transcript names the model of the last reply. A switch made since then, the
            # command line and the CLI's saved default say what the next reply will use.
            chosen = pane_models.get(resolve_pane_ref(pane_id))
            # It stands until a reply names a model other than the one seen when it was made.
            if chosen and chosen["pid"] == str(pane.get("pane_pid")) and current == chosen["seen"]:
                current, current_effort = chosen["model"], chosen["effort"]
            if not current or (provider == "codex" and not current_effort):
                saved = await asyncio.to_thread(agent_models.configured_model, provider, profile_home)
                if not current:
                    try:
                        argv = (await asyncio.to_thread(tmux.restart_info, split_pane_ref(resolve_pane_ref(pane_id))[1],
                                                        pane=dict(pane, provider=provider))).get("argv")
                    except (TmuxError, RuntimeError, OSError, ValueError, AttributeError):
                        argv = None
                    current = agent_models.launch_model(provider, argv) or saved.get("model", "")
                current_effort = current_effort or saved.get("effort", "")
            if provider == "claude" and current and not agent_models.alias_of(provider, current, presets):
                presets = [current, *presets]
        if provider == "hermes":
            # Hermes 的"可选模型"就是各 provider 的 /v1/models；config 里通常不止一组
            try:
                runner = None
                if remote:
                    runner, _ = pane_transport(pane_id)
                if not remote or hasattr(runner, "run"):
                    groups = await asyncio.to_thread(agent_models.hermes_groups, profile_home, runner, configured)
            except (HTTPException, RuntimeError, OSError, ValueError):
                groups = []
            if groups:
                presets = list(groups[0]["models"])
        return {"pane": pane_id, "provider": provider, "current": current,
                "provider_label": agent_models.provider_label(provider, configured),
                "current_provider": configured,
                "presets": presets,
                "groups": groups,
                # the short name the current model answers to, so the list can mark it
                "current_preset": agent_models.alias_of(provider, current, presets),
                "current_effort": current_effort,
                "efforts": efforts,
                "catalog_source": ("host_cache" if presets else "native") if provider == "codex"
                                  else ("provider" if groups else "aliases" if provider == "claude" else "native"),
                "native_picker": True,
                "picker_only": agent_models.picker_only(provider) or (provider == "codex" and not presets),
                "template": agent_models.switch_command(provider, "MODEL").replace("MODEL", "{model}")}

    @app.post("/api/panes/{pane_id}/model")
    async def switch_pane_model(request: Request, pane_id: str, payload: ModelSwitchRequest):
        """Type the agent's own model command into the pane."""
        require_auth(request)
        pane = await asyncio.to_thread(pane_or_404, pane_id)
        return await apply_pane_model(pane_id, pane, payload)

    # The model each pane was last switched to from here, until its transcript shows a newer reply.
    pane_models: OrderedDict[str, dict] = OrderedDict()

    async def apply_pane_model(pane_id, pane, payload):
        provider = pane_provider(pane)
        effort = getattr(payload, "effort", "") or ""
        if provider == "agy":
            transport, actual = pane_transport(pane_id)
            if transport is not tmux or effort:
                raise HTTPException(422, "请在 Antigravity 所属主机选择模型")
            result = await asyncio.to_thread(chat_ipc.query, pane["pane_pid"], actual, {"set_model":payload.model}, "agy")
            if result.get("status") != "applied":
                raise HTTPException(409, "请等本轮结束，刷新后选择当前 Antigravity 会话提供的模型")
            return dict(result, pane=pane_id, provider=provider)
        try:
            command = agent_models.switch_command(
                provider, payload.model,
                payload.provider if provider == "hermes" else "", effort)
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        checked = bool(payload.model) and provider in agent_models.SWITCH_APPLIED

        async def screen(transport, actual):
            try:
                return await asyncio.to_thread(transport.capture, actual, 60, pane=pane, visible_only=True)
            except (TmuxError, RuntimeError, OSError, ValueError, TypeError, federation.FederationError):
                return None
        try:
            transport, actual = pane_transport(pane_id)
            before = await screen(transport, actual) if checked else None
            submitted = await asyncio.to_thread(transport.send, actual, command, True, pane=pane)
            if submitted is False:
                raise HTTPException(status_code=409, detail="命令已粘贴，终端尚未确认提交")
        except (TmuxError, RuntimeError, OSError, ValueError) as exc:
            raise HTTPException(status_code=503, detail=str(exc)) from exc
        ref = resolve_pane_ref(pane_id)
        invalidate_prompt(ref)
        result = {"status": "sent", "pane": pane_id, "provider": provider, "model": payload.model,
                  "command": command}
        # Read the CLI's own answer, so "sent" is not reported as "switched".
        outcome, confirmed = None, False
        for _ in range(agent_models.SWITCH_READS if before is not None else 0):
            await asyncio.sleep(agent_models.SWITCH_POLL)
            after = await screen(transport, actual)
            outcome = agent_models.switch_outcome(provider, before, after) if after is not None else None
            if outcome:
                break
            if not confirmed and agent_models.asks_to_confirm(provider, after):
                # The person already chose this model in the menu; answer the CLI's "are you sure".
                confirmed = True
                try:
                    await asyncio.to_thread(transport.send_key, actual, "Enter", pane=pane)
                except (TmuxError, RuntimeError, OSError, ValueError, federation.FederationError):
                    break
        if outcome and outcome[0] == "refused":
            raise HTTPException(status_code=409, detail=f"{provider} 没有切换：{outcome[1]}")
        if outcome:
            # Claude Code also writes the choice to its settings as the default for new sessions.
            result.update(status="applied", reply=outcome[1], effort=outcome[2] or effort,
                          saved_default="saved as your default" in outcome[1])
            try:
                seen = (await read_pane_transcript(pane_id, pane, 1, False) or {}).get("model") or ""
            except (HTTPException, TmuxError, RuntimeError, OSError, ValueError, federation.FederationError):
                seen = ""
            pane_models[ref] = {"pid": str(pane.get("pane_pid")), "model": payload.model,
                                "effort": outcome[2] or effort, "seen": seen}
            pane_models.move_to_end(ref)
            while len(pane_models) > 512:
                pane_models.popitem(last=False)
        return result

    @app.post("/api/panes/{pane_id}/interrupt")
    async def interrupt_pane(request: Request, pane_id: str):
        """Stop the turn that is running in this pane, using the key its CLI expects."""
        require_auth(request)
        pane = await asyncio.to_thread(pane_or_404, pane_id)
        provider = pane.get("provider") or transcript_reader.provider_for_command(pane.get("command"))
        key = interrupt_key(provider)
        try:
            if pane.get("host_id") in (None, "localhost") and chat_ipc.available(pane.get("pane_pid"), "claude"):
                result = await asyncio.to_thread(
                    chat_ipc.query, pane["pane_pid"], pane_id,
                    {"cancel": True, "source": "web"}, "claude")
                if result.get("status") == "cancelled":
                    return {"status": "sent", "pane": pane_id, "key": "cancel", "provider": provider}
            transport, actual_pane_id = pane_transport(pane_id)
            await asyncio.to_thread(transport.send_key, actual_pane_id, key, pane=pane)
            return {"status": "sent", "pane": pane_id, "key": key, "provider": provider}
        except (TmuxError, RuntimeError, OSError, ValueError) as exc:
            raise HTTPException(status_code=503, detail=str(exc)) from exc

    @app.post("/api/panes/{pane_id}/key")
    async def send_key(request: Request, pane_id: str, payload: KeyRequest):
        """Send one named key (Escape interrupts a running agent turn)."""
        require_auth(request)
        pane = await asyncio.to_thread(pane_or_404, pane_id)
        if payload.key not in ALLOWED_KEYS:
            raise HTTPException(status_code=422, detail="unsupported key")
        event = journal("key", pane_id, "ui", {"key": payload.key})
        try:
            transport, actual_pane_id = pane_transport(pane_id)
            await asyncio.to_thread(transport.send_key, actual_pane_id, payload.key, pane=pane)
            if event:
                events.finish(event.id, "ok", {"key": payload.key})
            return {"status": "sent", "pane": pane_id, "key": payload.key}
        except (TmuxError, RuntimeError, OSError, ValueError) as exc:
            if event:
                events.finish(event.id, "error", error=str(exc))
            raise HTTPException(status_code=503, detail=str(exc)) from exc

    # 上一次解析出来的提示（GET /prompt 会填）：点按钮时直接用，省一次抓屏。
    # 远端 pane 一次抓屏就是一个 SSH 往返，省掉它点击才不卡。
    prompt_cache: OrderedDict[str, tuple[float, tuple]] = OrderedDict()
    prompt_reads: dict[str, asyncio.Task] = {}
    prompt_actions: WeakValueDictionary = WeakValueDictionary()
    prompt_sent: OrderedDict[str, tuple[str, float]] = OrderedDict()
    prompt_capture_slots = asyncio.Semaphore(8)

    def command_card(prompt, notice):
        """Offer guarded keys only for the same physical menu, never from a text match alone."""
        nav = (notice or {}).get("navigation")
        if (not nav or not prompt or prompt.get("source") != "codex_command_approval"
                or not nav.get("command_revision") or nav["command_revision"] != prompt.get("screen_revision")
                or notice["selected"] != prompt["selected"]
                or notice["choices"] != [o["label"] for o in prompt["options"]]):
            return None
        card = dict(prompt, position=nav, read_only=False,
                    hint="选好后确认。记住前缀将允许今后匹配的命令。"
                    if len(prompt["options"]) == 3 else "选好后确认，提交时会重新核对终端。")
        if not prompt.get("verified"):
            card["revision"] = "command-" + nav["state"]
        return card

    async def capture_prompt(pane_id: str, *, inspect_position=False) -> tuple:
        def capture():
            pane = pane_or_404(pane_id)
            transport, actual = pane_transport(pane_id)
            descriptor = _pane_needs_input_descriptor(dict(pane, provider=pane_provider(pane)))
            notices = pane_hook_notices(transport, descriptor, timeout=5)
            text = transport.capture(actual, 80, pane=pane, visible_only=True)
            found = native_interaction(dict(pane, id=pane_id, provider=descriptor["provider"]),
                                       text, notices or [], inspect_screen=True)
            if inspect_position and (found or {}).get("source") == "codex_command_approval":
                found = command_card(found, cursor_notice(transport, actual, pane, text, pane_id)) or found
            elif inspect_position and not (found or {}).get("verified"):
                live = cursor_notice(transport, actual, pane, text, pane_id)
                if (live or {}).get("navigation", {}).get("confirm_cache") and not live["navigation"].get("command_revision"):
                    found = live
            if notices is None and descriptor["provider"] == "codex" and not (
                    (found or {}).get("position") or (found or {}).get("navigation")):
                raise HTTPException(status_code=503, detail="暂时无法核对 Codex 审批请求，请重新核对")
            return found, text, pane, transport, actual

        async with prompt_capture_slots:
            return await asyncio.to_thread(capture)

    async def read_prompt(pane_id: str) -> tuple:
        hit = prompt_cache.get(pane_id)
        if hit and time.monotonic() - hit[0] < 1.25:
            prompt_cache.move_to_end(pane_id)
            return hit[1]
        task = prompt_reads.get(pane_id)
        if task is None:
            async def refresh():
                try:
                    found, text, *_ = await capture_prompt(pane_id, inspect_position=True)
                    result = (found, text)
                    # An action invalidates a read started before its capture.
                    if prompt_reads.get(pane_id) is asyncio.current_task():
                        prompt_cache[pane_id] = (time.monotonic(), result)
                        prompt_cache.move_to_end(pane_id)
                        if len(prompt_cache) > 256:
                            prompt_cache.popitem(last=False)
                    return result
                finally:
                    if prompt_reads.get(pane_id) is asyncio.current_task():
                        prompt_reads.pop(pane_id, None)

            task = prompt_reads[pane_id] = asyncio.create_task(refresh())
            # A disconnected waiter must neither cancel the shared read nor
            # leave an unobserved exception if nobody is still waiting.
            task.add_done_callback(lambda done: None if done.cancelled() else done.exception())
        return await asyncio.shield(task)

    def invalidate_prompt(pane_id: str) -> None:
        prompt_cache.pop(pane_id, None)
        prompt_reads.pop(pane_id, None)

    def keys_are_safe(keys: list[str]) -> bool:
        for key in keys:
            if key in ALLOWED_KEYS:
                continue
            if len(key) == 1 and (key.isalnum() or key in "\r"):
                continue
            return False
        return True

    form_cache = OrderedDict()
    form_seen = OrderedDict()
    form_reads = {}
    form_slots = asyncio.Semaphore(6)

    def native_form_on_host(pane_id, submission):
        transport, actual = pane_transport(pane_id, prefer_agent=True)
        if isinstance(transport, federation.FedTransport):
            path = "/api/fed/panes/" + quote(actual, safe="") + "/native-form"
            # Allow for the owner's 8s Codex exchange plus network latency.
            # Resolve failover before submitting, never resend an uncertain write.
            if submission is None:
                return transport.client._get(path, timeout=13)
            return transport.client._post_once(path, json.dumps(submission).encode(), 15)
        pane = pane_or_404(pane_id, prefer_agent=True)
        pid = str(pane.get("pane_pid") or "")
        provider = pane_provider(pane)
        if provider == "agy" and transport is tmux and pid.isdigit():
            return chat_ipc.query(pid, actual, submission, "agy")
        adapter = providers.get(provider)
        if not pid.isdigit() or not adapter or not adapter.native_form:
            return {"status": "closed"}
        if transport is tmux and adapter.name == "claude" and chat_ipc.available(pid, "claude_hook"):
            return chat_ipc.query(pid, actual, submission, "claude_hook")
        options = bot_home.status_options(pane) if transport is tmux and adapter.name in ("codex","hermes") else {}
        result = adapter.native_form(transport, tmux, actual, pid, pane_provider, submission, **options)
        form = result.get("form") if isinstance(result, dict) else None
        if (submission is None and form and form.get("approval_type") == "command"
                and form.get("screen_revision") and len(result.get("forms") or [form]) == 1):
            # Native approvals can represent accept/decline but the displayed prefix belongs to the TUI.
            try:
                evidence = owner_menu(transport, actual, pane, pane_id, True)
                notice = terminal_selection.from_evidence(evidence, True)
                nav = (notice or {}).get("navigation") or {}
                descriptions = (notice or {}).get("descriptions") or []
                if (nav.get("command_revision") == form["screen_revision"] and len(descriptions) == 3
                        and descriptions[1]):
                    form["prefix_choice"] = {"prefix": descriptions[1], "position": nav}
            except (RuntimeError, OSError, ValueError, subprocess.SubprocessError, federation.FederationError):
                LOGGER.debug("No guarded prefix selection for %s", pane_id, exc_info=True)
        return result

    async def native_form_for(pane_id, submission=None):
        pane_id = resolve_pane_ref(pane_id)

        async def load():
            async with form_slots:
                try:
                    return await asyncio.to_thread(native_form_on_host, pane_id, submission)
                except (RuntimeError, ValueError, OSError, subprocess.SubprocessError, federation.FederationError):
                    return {"status": "unconfirmed" if submission is not None else "unavailable"}

        def invalidate():
            form_cache.pop(pane_id, None)
            form_reads.pop(pane_id, None)

        if submission is not None:
            invalidate()
            try:
                return await load()
            finally:
                invalidate()
        cached = form_cache.get(pane_id)
        if cached and time.monotonic() < cached[0]:
            return cached[1]
        # Browsers viewing the same pane can share an in-flight snapshot. Writes
        # always read and validate against the live owner, never this GET result.
        task = form_reads.get(pane_id)
        if task is None:
            task = form_reads[pane_id] = asyncio.create_task(load())
            def cache_if_current(done):
                if form_reads.get(pane_id) is done:
                    form_reads.pop(pane_id, None)
                    if (not done.cancelled() and done.exception() is None
                            and isinstance(done.result(), dict) and done.result().get("status") in ("open", "closed")):
                        for form in done.result().get("forms") or ():
                            token = (pane_id, form.get("request_id"), form.get("revision"))
                            form_seen.setdefault(token, time.time())
                            form_seen.move_to_end(token)
                            if len(form_seen) > 1024:
                                form_seen.popitem(last=False)
                        form_cache[pane_id] = (time.monotonic()+3, done.result())
                        form_cache.move_to_end(pane_id)
                        if len(form_cache) > 128:
                            form_cache.popitem(last=False)
            task.add_done_callback(cache_if_current)
        return await asyncio.shield(task)

    @app.get("/api/panes/{pane_id}/native-form")
    async def native_form_get(request: Request, pane_id: str):
        require_auth(request)
        return JSONResponse(await native_form_for(pane_id), headers={"Cache-Control":"private, no-store"})

    @app.post("/api/panes/{pane_id}/native-form")
    async def native_form_submit(request: Request, pane_id: str, payload: NativeFormSubmit):
        require_auth(request)
        return await native_form_for(pane_id, payload.model_dump(exclude_none=True))

    @app.get("/api/fed/panes/{pane_id}/native-form")
    async def fed_native_form_get(request: Request, pane_id: str):
        actual = fed_pane_or_403(require_fed(request, "input"), pane_id)
        return JSONResponse(await native_form_for(actual), headers={"Cache-Control":"private, no-store"})

    @app.post("/api/fed/panes/{pane_id}/native-form")
    async def fed_native_form_submit(request: Request, pane_id: str, payload: NativeFormSubmit):
        return await native_form_for(fed_pane_or_403(require_fed(request, "input"), pane_id),
                                     payload.model_dump(exclude_none=True))

    @app.get("/api/panes/{pane_id}/prompt")
    async def pane_prompt(request: Request, pane_id: str, turn: str = "", inspect: bool = False, fresh: bool = False):
        """Manual inspection. Automatic notices arrive in the shared pane status."""
        require_auth(request)
        if not inspect:
            return {"pane": pane_id, "prompt": None, "screen": [], "disabled": True}
        try:
            pane_id = resolve_pane_ref(pane_id)
            if fresh:
                found, text, *_ = await capture_prompt(pane_id, inspect_position=True)
            else:
                found, text = await read_prompt(pane_id)
        except (TmuxError, RuntimeError, OSError, ValueError) as exc:
            raise HTTPException(status_code=503, detail=str(exc)) from exc
        lines = (text or "").splitlines()
        while lines and not lines[-1].strip():      # TUI 下方常留空白，别把它当"屏幕原文"
            lines.pop()
        return {"pane": pane_id, "prompt": found, "screen": lines[-24:]}

    @app.get("/api/panes/{pane_id}/approvals")
    async def pane_approvals(request: Request, pane_id: str, turn: str = ""):
        """这个窗格还在生效的授权（本轮 / 一直）。"""
        require_auth(request)
        items = [item.as_dict() for item in approvals_store.list(pane_id)]
        if turn:
            items = [item for item in items
                     if item["scope"] == "always" or item["turn"] == turn]
        return {"pane": pane_id, "items": items}

    @app.post("/api/panes/{pane_id}/approvals")
    async def pane_remember_approval(request: Request, pane_id: str, payload: dict):
        """记住"这道题这么答"。没有指纹一律拒绝 —— 否则会把别的菜单当成这道题。"""
        require_auth(request)
        signature = str(payload.get("signature") or "")
        action = payload.get("action")
        if not isinstance(action, dict) or not action:
            raise HTTPException(status_code=422, detail="缺少 action")
        try:
            grant = approvals_store.remember(
                pane_id, signature, action,
                scope=str(payload.get("scope") or "turn"),
                turn=str(payload.get("turn") or ""),
                label=str(payload.get("label") or "")[:200])
        except ValueError as error:
            raise HTTPException(status_code=422, detail=str(error))
        return grant.as_dict()

    @app.delete("/api/panes/{pane_id}/approvals/{grant_id}")
    async def pane_forget_approval(request: Request, pane_id: str, grant_id: str):
        require_auth(request)
        if not approvals_store.forget(grant_id):
            raise HTTPException(status_code=404, detail="没有这条授权")
        return {"forgotten": True, "id": grant_id}

    @app.post("/api/panes/{pane_id}/approvals/{grant_id}/used")
    async def pane_approval_used(request: Request, pane_id: str, grant_id: str):
        """自动答了一次就记一笔，事后能看出"它替我点了多少次"。"""
        require_auth(request)
        approvals_store.mark_used(grant_id)
        return {"counted": True, "id": grant_id}

    @app.post("/api/panes/{pane_id}/prompt/choose")
    async def pane_prompt_choose(request: Request, pane_id: str, payload: PromptChoiceRequest):
        """Check the current menu and apply a single selection on its pane."""
        require_auth(request)
        if not payload.revision:
            raise HTTPException(status_code=409, detail="请重新查看当前交互")
        pane_id = resolve_pane_ref(pane_id)
        lock = prompt_actions.setdefault(pane_id, asyncio.Lock())
        async with lock:
            try:
                found, _text, pane, transport, actual = await capture_prompt(pane_id)
                if not found or not found.get("verified") or found["revision"] != payload.revision:
                    raise HTTPException(status_code=409, detail="当前题目已变化或缺少原生请求，请重新查看交互")
                previous = prompt_sent.get(pane_id)
                if previous and previous[0] == payload.revision and (
                        found.get("source") == "codex_command_approval" or time.monotonic() - previous[1] < 1.5):
                    raise HTTPException(status_code=409, detail="这份选项刚刚已操作，请等待屏幕刷新")
                if payload.toggle is not None or payload.value is not None:
                    raise HTTPException(status_code=422, detail="请选择当前问题中的一项")
                if payload.index is not None and not payload.key:
                    keys = agent_prompts.choice_keys(found, payload.index)
                elif payload.index is None and payload.key in ("Tab", "BTab") and found.get("question_count", 1) > 1:
                    keys = [payload.key]
                else:
                    raise HTTPException(status_code=422, detail="请选择当前问题中的一项")
                if not keys or not keys_are_safe(keys):
                    raise HTTPException(status_code=422, detail="unsupported key")
                invalidate_prompt(pane_id)
                send_many = getattr(transport, "send_keys", None)
                prompt_sent[pane_id] = (payload.revision, time.monotonic())
                prompt_sent.move_to_end(pane_id)
                if len(prompt_sent) > 256:
                    prompt_sent.popitem(last=False)
                try:
                    if send_many is not None:
                        await asyncio.to_thread(send_many, actual, keys, pane=pane)
                    else:
                        for key in keys:
                            await asyncio.to_thread(transport.send_key, actual, key, pane=pane)
                            await asyncio.sleep(0.06)
                finally:
                    invalidate_prompt(pane_id)
                return {"ok": True, "sent": keys, "pending": True, "prompt": found}
            except ValueError as exc:
                raise HTTPException(status_code=422, detail=str(exc)) from exc
            except (TmuxError, RuntimeError, OSError) as exc:
                raise HTTPException(status_code=503, detail=str(exc)) from exc

    async def file_target(pane_ref: str) -> tuple[object, str, dict]:
        # blocking pane lookup stays off the event loop; the transport itself
        # does no I/O, so only the lookup moves to a thread
        pane = await asyncio.to_thread(pane_or_404, pane_ref)
        transport, actual_pane_id = pane_transport(pane_ref)
        return transport, actual_pane_id, pane

    # ---- 持久排队：忙碌时先存下来，等这一轮结束再发 ------------------------
    approvals_store = approvals.ApprovalStore(
        approvals_db or os.environ.get("TMUX_WEB_APPROVALS_DB") or str(BASE_DIR / "approvals.db"))
    events = event_log.EventLog(
        events_db or os.environ.get("TMUX_WEB_EVENTS_DB") or str(BASE_DIR / "events.db"))
    # 日志写不进去也不能把手上的操作卡死：记不住的代价小于发不出去。
    def journal(kind: str, pane: str = "", actor: str = "ui", request: dict | None = None):
        try:
            return events.begin(kind, pane, actor, request)
        except (sqlite3.Error, OSError, ValueError):
            return None
    calls_store = agent_calls.AgentCallStore(
        calls_db or os.environ.get("TMUX_WEB_CALLS_DB") or str(BASE_DIR / "agent_calls.db"))

    async def task_parent_session(parent):
        pane = await asyncio.to_thread(pane_or_404,parent)
        if not pane_provider(pane):
            raise HTTPException(409,"发送方没有可续聊的 agent 会话")
        try:
            data = await read_pane_transcript(parent,pane,1,False)
        except (RuntimeError,OSError,ValueError) as exc:
            raise HTTPException(409,"无法绑定发送方的原对话，请待会话就绪后重试") from exc
        session=data.get("session_id")
        if not session:
            raise HTTPException(409,"发送方会话尚未就绪，请稍后委派")
        return session

    @app.post("/api/relay/tasks/{ident}/enable-return")
    async def enable_task_return(request: Request, ident: str, caller: str):
        require_auth(request)
        if "application/json" not in request.headers.get("content-type",""):
            raise HTTPException(415,"需要 JSON")
        call=await asyncio.to_thread(calls_store.get,ident)
        parent=await asyncio.to_thread(relay_ref,caller)
        if not call or call.source!="message" or call.parent!=parent or not call.task_stage:
            raise HTTPException(404,"没有此委派")
        session=await task_parent_session(parent)
        await asyncio.to_thread(calls_store.enable_return,ident,parent,session)
        return (await asyncio.to_thread(calls_store.get,ident)).as_dict()

    async def forward_task_result(call):
        # Claim immediately before I/O. A lost acknowledgement must never cause a second paste.
        parent=call.parent
        pane=await asyncio.to_thread(pane_or_404,parent)
        transport,actual=pane_transport(parent)
        if pane.get("sleep_session"):
            if pane["sleep_session"] != call.return_session:
                calls_store.return_transition(call.id,"ready","session_changed")
            elif hasattr(transport, "wake_sleeping"):
                wake_for_chat(pane, transport)
            return
        if not pane_provider(pane):
            return
        data=await read_pane_transcript(parent,pane,8,True)
        if not data.get("session_id"):
            return
        if data.get("session_id")!=call.return_session:
            calls_store.return_transition(call.id,"ready","session_changed")
            return
        if data.get("waiting") or (await read_prompt(parent))[0]:
            return
        latest = await asyncio.to_thread(pane_or_404, parent)
        if (latest.get("pane_pid") != pane.get("pane_pid") or latest.get("sleep_session")
                or pane_provider(latest) != pane_provider(pane)):
            return
        if data.get("shared_codex"):
            pane = dict(latest, shared_session=call.return_session)
        if not calls_store.return_transition(call.id,"ready","sending"):
            return
        try:
            submitted=await asyncio.to_thread(transport.send,actual,call.return_text(),True,pane=pane)
        except Exception:
            calls_store.return_transition(call.id,"sending","uncertain")
            raise
        calls_store.return_transition(call.id,"sending","uncertain" if submitted is False else "submitted")
        transcript_sig_cache.pop(parent,None)

    async def task_return_worker():
        checked={}
        while True:
            try:
                rows=await asyncio.to_thread(calls_store.ready_return_ids)
                active=set(rows)
                checked={k:v for k,v in checked.items() if k in active}
                now=time.monotonic()
                due=sorted((ident for ident in rows if now-checked.get(ident,0)>=12),key=lambda ident:checked.get(ident,0))
                for ident in due[:3]:
                    checked[ident]=now
                    call=await asyncio.to_thread(calls_store.get,ident)
                    try:
                        await forward_task_result(call)
                    except (HTTPException, RuntimeError, OSError, ValueError):
                        LOGGER.debug("Unable to deliver task result %s",call.id,exc_info=True)
            except Exception:
                LOGGER.exception("Unable to reconcile task replies")
            await asyncio.sleep(4)

    async def check_recipient(child, limit):
        try:
            pane = await asyncio.to_thread(pane_or_404, child)
            data = await read_pane_transcript(child, pane, limit, False)
            await asyncio.to_thread(calls_store.return_routes, child, data)
            routes=await asyncio.to_thread(calls_store.match_receipts, child, data)
            if routes:
                await asyncio.to_thread(calls_store.observe_answers,child,data,routes)
                transcript_sig_cache.pop(child, None)
        except (HTTPException, TmuxError, RuntimeError, OSError, ValueError, federation.FederationError):
            LOGGER.debug("Unable to check relay receipt for %s", child, exc_info=True)

    async def check_scoped_receipts():
        # One bounded transcript read per target, shared by its due receipts.
        groups = defaultdict(list)
        for row in await asyncio.to_thread(receipts.due):
            groups[row["child"]].append(row)
        for row in await asyncio.to_thread(external_routes.due):
            groups[row["child"]].append(row)
        slots = asyncio.Semaphore(3)
        async def reconcile(child, rows):
            try:
                async with slots:
                    pane = await asyncio.to_thread(pane_or_404, child)
                    data = await read_pane_transcript(child, pane, 300, False)
                for row in rows:
                    if "bot" in row:
                        if await asyncio.to_thread(external_routes.observe, row, data):
                            signal_mailbox(row["bot"])
                    else:
                        await asyncio.to_thread(receipts.observe, row, data)
            except (HTTPException, RuntimeError, OSError, ValueError, federation.FederationError):
                LOGGER.debug("Async receipt target unavailable", exc_info=True)
        await asyncio.gather(*(reconcile(child, rows) for child, rows in groups.items()))

    async def scoped_receipt_worker():
        cleanup = 0
        while True:
            try:
                if time.monotonic() >= cleanup:
                    await asyncio.to_thread(receipts.purge)
                    await asyncio.to_thread(external_routes.purge)
                    cleanup = time.monotonic() + 600
                await check_scoped_receipts()
            except Exception:
                LOGGER.exception("Unable to reconcile scoped relay receipts")
            await asyncio.sleep(2)

    app.state.check_scoped_receipts = check_scoped_receipts

    async def receipt_worker():
        # Group concurrent sends to the same pane. Old undelivered calls back off,
        # while a new send to that pane makes it eligible again immediately.
        checked = {}
        while True:
            try:
                pending = await asyncio.to_thread(calls_store.pending_recipients)
                now = time.time()
                checked = {child: at for child, at in checked.items() if child in pending}
                due = []
                for child, created in pending.items():
                    last = checked.get(child, 0)
                    interval = 10 if now-created < 180 else 300
                    if last < created or now-last >= interval:
                        due.append((last, child, 64 if now-created < 180 else 300))
                batch = sorted(due)[:3]
                for _, child, _ in batch:
                    checked[child] = now
                await asyncio.gather(*(check_recipient(child, limit) for _, child, limit in batch))
            except Exception:
                LOGGER.exception("Unable to reconcile pending relay receipts")
            await asyncio.sleep(5)
    queue_store = message_queue.QueueStore(queue_db or os.environ.get("TMUX_WEB_QUEUE_DB", "")
                                           or str(BASE_DIR / "message_queue.db"))

    async def deliver_queued(item) -> bool | None:
        """Pin the destination and commit the dispatch boundary before sending."""
        pane = await asyncio.to_thread(pane_or_404, item.pane)
        transport, actual_pane_id = pane_transport(item.pane)
        shared = transport is tmux and shared_codex(pane)
        if (item.pane_pid and item.pane_pid != str(pane.get("pane_pid"))
                or shared != bool(item.session) or shared and item.mode == "steer" and not item.turn):
            await asyncio.to_thread(queue_store.finish, item.id, "failed", "目标已变化，请重新发送", item.attempts)
            return None
        if shared:
            pane = dict(pane, shared_session=item.session, shared_turn=item.turn)
        if not await asyncio.to_thread(queue_store.begin_dispatch, item):
            return None
        if item.mode == "steer" and not shared:
            provider = pane.get("provider") or pane.get("command") or ""
            if provider == "kimi" and item.submit and not (transport is tmux and kimi_acp.available(pane.get("pane_pid"))):
                # Kimi steers without stopping the turn: Ctrl+S sends what is in its input box
                # into the running turn. When the turn has just ended Ctrl+S does nothing and
                # the text stays in the box, so the Enter that follows submits it normally.
                await asyncio.to_thread(transport.send, actual_pane_id, item.text, False, pane=pane)
                await asyncio.sleep(0.3)
                await asyncio.to_thread(transport.send_key, actual_pane_id, "C-s", pane)
                await asyncio.sleep(0.6)
                await asyncio.to_thread(transport.send_key, actual_pane_id, "Enter", pane)
                return True
            await asyncio.to_thread(transport.send_key, actual_pane_id,
                                    interrupt_key(provider), pane)
            await asyncio.sleep(0.5)
        submitted = await asyncio.to_thread(transport.send, actual_pane_id, item.text,
                                            item.submit, pane=pane)
        return not item.submit or submitted is not False

    def pane_is_busy(pane: dict) -> bool:
        provider = (pane.get("provider") or pane.get("command") or "")
        try:
            if provider == "agy" and pane.get("host_id") in (None, "localhost"):
                status = chat_ipc.query(pane.get("pane_pid"),pane["id"],{"mode_status":True},"agy")
                return status.get("status") != "idle"
            if shared_codex(pane):
                return False  # The App Server owns native queue scheduling.
            if provider and pane.get("host_id") in (None, "localhost"):
                return agent_status.status_for_pane(
                    provider, pane.get("path", ""), pane.get("title", ""),
                    **bot_home.status_options(pane)) == agent_status.BUSY
            return False
        except Exception:
            LOGGER.warning("Queue status unavailable, deferring dispatch", exc_info=True)
            return True

    async def queue_worker_loop() -> None:
        """每 2 秒扫一遍：某 pane 空闲了就发它队首那条。"""
        while True:
            try:
                panes = await asyncio.to_thread(queue_store.panes_with_pending)
                for pane_id in panes:
                    try:
                        pane = await asyncio.to_thread(pane_or_404, pane_id)
                    except HTTPException:
                        continue                       # 窗格没了：留给用户自己取消
                    head = await asyncio.to_thread(lambda ref=pane_id: next((i for i in queue_store.list(ref) if i.state == "pending"), None))
                    if not head:
                        continue
                    if head.mode == "queue" and await asyncio.to_thread(pane_is_busy, pane):
                        continue                       # 还在跑：下一轮再说，不消耗尝试次数
                    claimed = await asyncio.to_thread(queue_store.claim_next, pane_id, head.id, head.mode)
                    if claimed is None:
                        continue
                    try:
                        delivered = await deliver_queued(claimed)
                        if delivered is None:
                            continue
                        if delivered:
                            await asyncio.to_thread(queue_store.finish, claimed.id, "sent", "", claimed.attempts)
                        else:
                            await asyncio.to_thread(queue_store.finish, claimed.id, "failed",
                                                    "文字已粘贴，未确认回车提交，请检查目标输入框", claimed.attempts)
                    except Exception as exc:           # noqa: BLE001
                        LOGGER.warning("queued send failed pane=%s: %s", pane_id, exc)
                        await asyncio.to_thread(queue_store.retry_later, claimed.id, str(exc), claimed.attempts)
            except asyncio.CancelledError:
                raise
            except Exception:                          # noqa: BLE001 - worker 不能死
                LOGGER.exception("queue worker round failed")
            await asyncio.sleep(2)

    @app.get("/api/panes/{pane_id}/queue")
    async def list_queue(request: Request, pane_id: str):
        require_auth(request)
        items = await asyncio.to_thread(queue_store.list, resolve_pane_ref(pane_id))
        answer = {"pane": pane_id, "items": [item.as_dict() for item in items]}
        native = await native_queue(pane_id)
        if native:
            answer["native"] = native
        return answer

    async def native_queue(pane_id: str, *, kimi_only=False):
        """Use the Codex owner protocol or the bounded Kimi screen parser."""
        try:
            pane = await asyncio.to_thread(pane_or_404, pane_id)
            if not kimi_only and split_pane_ref(resolve_pane_ref(pane_id))[0] == "localhost" and shared_codex(pane):
                data = await asyncio.to_thread(chat_ipc.query, pane["pane_pid"], resolve_pane_ref(pane_id),
                                               {"runtime": True}, "codex")
                return data if data.get("provider") == "codex" else None
            if (pane.get("provider") or pane.get("command") or "") != "kimi":
                return None
            transport, actual = pane_transport(pane_id)
            screen = await asyncio.to_thread(transport.capture, actual, 0, pane, True)
        except (HTTPException, TmuxError, RuntimeError, ValueError, OSError):
            return None
        from providers import kimi_screen
        return kimi_screen.native_queue(screen or "")

    @app.post("/api/panes/{pane_id}/queue/native/steer")
    async def steer_native_queue(request: Request, pane_id: str):
        """Kimi's Ctrl+S: send what waits in its own queue into the running turn, without stopping it."""
        require_auth(request)
        native = await native_queue(pane_id, kimi_only=True)
        if not native or not native["steer"]:
            raise HTTPException(status_code=409, detail="Kimi 现在没有可以立刻送出的排队消息")
        pane = await asyncio.to_thread(pane_or_404, pane_id)
        transport, actual = pane_transport(pane_id)
        await asyncio.to_thread(transport.send_key, actual, "C-s", pane)
        return {"sent": len(native["items"])}

    async def queue_target(ref, mode, submit=True):
        pane = await asyncio.to_thread(pane_or_404, ref)
        target = {"pane_pid": str(pane.get("pane_pid") or "")}
        if split_pane_ref(ref)[0] == "localhost" and shared_codex(pane):
            info = await asyncio.to_thread(chat_ipc.query, target["pane_pid"], ref,
                                           {"binding": True, "steer": mode == "steer"}, "codex")
            if not submit or not info.get("session") or mode == "steer" and not info.get("turn"):
                raise HTTPException(409, "Codex 没有可投递的会话或当前回合已变化")
            target.update(session=info["session"], turn=info.get("turn") or "")
        return target

    @app.post("/api/panes/{pane_id}/queue")
    async def add_to_queue(request: Request, pane_id: str, payload: QueueAddRequest):
        require_auth(request)
        if payload.mode not in message_queue.MODES:
            raise HTTPException(status_code=422,
                                detail=f"mode 只能是 {' / '.join(message_queue.MODES)}")
        try:
            ref = resolve_pane_ref(pane_id)
            target = await queue_target(ref, payload.mode, payload.submit)
            item = await asyncio.to_thread(queue_store.add, ref, payload.text, payload.submit, payload.mode, **target)
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        pending = await asyncio.to_thread(queue_store.list, item.pane)
        return {"item": item.as_dict(), "pending": len(pending)}

    @app.post("/api/panes/{pane_id}/queue/{item_id}/mode")
    async def set_queued_mode(request: Request, pane_id: str, item_id: str, payload: QueueAddRequest):
        """把一条还没发的排队消息改成"打断并立刻发"（或改回来）。"""
        require_auth(request)
        try:
            ref = resolve_pane_ref(pane_id)
            target = await queue_target(ref, payload.mode)
            changed = await asyncio.to_thread(queue_store.set_mode, item_id, payload.mode, ref, target.get("turn", ""))
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        if not changed:
            raise HTTPException(status_code=404, detail="这条排队消息已经开始发送了")
        return {"id": item_id, "mode": payload.mode}

    @app.delete("/api/panes/{pane_id}/queue/{item_id}")
    async def cancel_queued(request: Request, pane_id: str, item_id: str):
        require_auth(request)
        cancelled = await asyncio.to_thread(queue_store.cancel, item_id, resolve_pane_ref(pane_id))
        if not cancelled:
            raise HTTPException(status_code=404, detail="当前会话中没有可移除的这条排队消息")
        return {"cancelled": True, "id": item_id}

    # ---- git：工作树状态、检查点、回滚、diff、worktree ----------------------
    async def git_target(pane_ref: str) -> tuple[str, str]:
        """pane → (run_exec 用的主机标识, 目录)。联邦窗格没有 shell，直接说清楚。"""
        pane = await asyncio.to_thread(pane_or_404, pane_ref)
        resolved = resolve_pane_ref(pane_ref)
        host_id, _pane_id = split_pane_ref(resolved)
        cwd = str(pane.get("path") or "")
        if not cwd:
            raise HTTPException(status_code=400, detail="这个窗格不知道自己的工作目录")
        if host_id == "localhost":
            return "local", cwd
        if fed_node(host_id) is not None:
            raise HTTPException(status_code=501,
                                detail="子节点窗格只有 HTTP 接口、没有 shell，git 功能在本地/SSH 主机上才可用")
        return host_id, cwd

    async def run_git(pane_ref: str, command: str, timeout: int = 30) -> dict:
        host_ref, _cwd = await git_target(pane_ref)
        try:
            return await run_exec(host_ref, command, "", timeout, 400_000)
        except McpToolError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.get("/api/panes/{pane_id}/git")
    async def pane_git(request: Request, pane_id: str):
        """一次给全：是不是仓库、当前分支、脏文件、worktree、检查点。"""
        require_auth(request)
        _host, cwd = await git_target(pane_id)
        status = await run_git(pane_id, git_tools.build_status(cwd))
        if status.get("exit") in (1, 2):
            return {"repo": False, "pane": pane_id}
        parsed = git_tools.parse_status(status.get("stdout") or "")
        if not parsed["root"]:
            return {"repo": False, "pane": pane_id}
        trees, checkpoints = await asyncio.gather(
            run_git(pane_id, git_tools.build_list_worktrees(parsed["root"])),
            run_git(pane_id, git_tools.build_list_checkpoints(parsed["root"])),
        )
        return {
            "repo": True,
            "pane": pane_id,
            "suggested_message": git_tools.suggest_commit_message(parsed["changes"]),
            "root": parsed["root"],
            "branch": parsed["branch"],
            "clean": not parsed["changes"],
            "changes": parsed["changes"],
            "worktrees": git_tools.parse_worktrees(trees.get("stdout") or ""),
            "checkpoints": git_tools.parse_checkpoints(checkpoints.get("stdout") or ""),
        }

    restarting_panes = set()
    mode_ledger = interface_modes.LEDGER

    @app.post("/api/panes/{pane_id}/restart-resume")
    async def restart_resume_pane(request: Request, pane_id: str, payload: RestartOptions | None = None):
        require_auth(request)
        if request.headers.get("sec-fetch-site") == "cross-site":
            raise HTTPException(403, "需要在本机控制台发起重启")
        return await restart_one(resolve_pane_ref(pane_id), full_access=payload.full_access if payload else None)

    @app.post("/api/fed/panes/{pane_id}/restart-resume/access")
    async def fed_restart_access(request: Request, pane_id: str, payload: RestartOptions):
        full_fed_grant(request, "admin")
        if not PANE_RE.fullmatch(pane_id) or payload.full_access is None:
            raise HTTPException(422, "请选择子节点本机窗格和启动权限")
        return await restart_one(pane_id, full_access=payload.full_access)

    @app.post("/api/fed/panes/{pane_id}/restart-resume")
    async def fed_restart_resume(request: Request, pane_id: str):
        actual = fed_pane_or_403(require_fed(request, "admin"), pane_id)
        return await restart_one(actual)

    def interface_info(ref, provider):
        if not PANE_RE.fullmatch(ref):
            raise HTTPException(409, "请在所属主机切换界面")
        pane = pane_or_404(ref)
        if provider == "hermes":
            try:
                sid, child, profile = hermes_identity(pane)
            except (OSError, ValueError, TmuxError):
                raise HTTPException(409, "当前 Hermes 终端尚未就绪") from None
            if not pane.get("hermes_gateway"):
                # Default-interface preference marked at create time:
                # apply gateway send now identity is verifiable; the
                # terminal stays open either way (background owner).
                try:
                    pending = tmux._run("show-options", "-p", "-v", "-t", ref,
                                        "@tmuxweb_hermes_gateway_default").strip()
                except Exception:
                    pending = ""
                if pending == "1":
                    try:
                        gateway_delivery(pane, profile, sid)
                        tmux._run("set-option", "-p", "-t", ref,
                                  "@tmuxweb_hermes_gateway", gateway_key(sid))
                        tmux._run("set-option", "-p", "-t", ref,
                                  "@tmuxweb_hermes_gateway_default", "")
                        pane["hermes_gateway"] = gateway_key(sid)
                        mode_ledger.finish_switch(ref, "structured", True, provider)
                    except Exception:
                        pass  # stay native; user can switch manually
            mode = "structured" if pane.get("hermes_gateway") else "native"
            return pane, {"session":sid, "mode":mode, "child":child}
        if pane.get("sleep_owner") != provider or pane.get("sleep_session"):
            raise HTTPException(409, "需要已唤醒的本机托管会话")
        try:
            info = sleep_owner.exchange(pane, provider+"-mode")
        except (OSError, ValueError):
            raise HTTPException(409, "暂时无法确认当前会话") from None
        if (info.get("phase") != "awake" or info.get(provider+"_mode") not in ("native", "structured")
                or not info.get("session")):
            raise HTTPException(409, "当前启动方式不支持切换")
        return pane, {"session":info["session"], "mode":info[provider+"_mode"], "child":info["child"]}

    def mode_blockers(ref, pane):
        return {
            "queue": sum(1 for i in queue_store.list(ref)
                         if i.state in ("pending", "sending")),
            "pending_calls": bool(calls_store.unsettled_for(ref)),
            "resend": (resend_manager.status(ref) or {}).get("status") == "retrying",
            "hook_approval": bool(chat_ipc.available(pane.get("pane_pid"), "claude_hook")),
        }

    @app.get("/api/interface-events")
    async def interface_events(request: Request, since: int = 0):
        require_auth(request)
        return {"events": mode_ledger.events(since)}

    @app.get("/api/panes/{pane_id}/hermes-mode")
    @app.get("/api/panes/{pane_id}/kimi-mode")
    @app.get("/api/panes/{pane_id}/claude-mode")
    @app.get("/api/panes/{pane_id}/agy-mode")
    async def get_interface_mode(request: Request, pane_id: str):
        require_auth(request)
        provider = request.scope["route"].path.rsplit("/", 1)[-1].removesuffix("-mode")
        ref = resolve_pane_ref(pane_id)
        if not PANE_RE.fullmatch(ref):
            raise HTTPException(409, "请在所属主机切换界面")
        # Never silently hide the switch: ineligible sessions still
        # report current mode + the concrete reason (old managed
        # process, non-local, busy, draft...) for the model sheet.
        try:
            pane = await asyncio.to_thread(pane_or_404, ref)
        except HTTPException:
            raise
        if provider == "agy":
            mode = "structured" if chat_ipc.available(
                pane.get("pane_pid"), "agy") else "native"
            state = mode_ledger.state(ref, mode)
            return {"mode": mode, "session": "", "child": 0,
                    "eligible": False,
                    "reason": "agy 运行中不能切换界面：结束会话后新建结构化 Chat 填 --conversation ID，或终端 agy --conversation ID",
                    "revision": state["revision"],
                    "switching": state["switching"],
                    "blockers": await asyncio.to_thread(mode_blockers, ref, pane)}
        try:
            pane, info = await asyncio.to_thread(interface_info, ref, provider)
        except HTTPException as exc:
            mode = "structured" if chat_ipc.available(
                pane.get("pane_pid"), provider) else "native"
            state = mode_ledger.state(ref, mode)
            return {"mode": mode, "session": "", "child": 0,
                    "eligible": False, "reason": str(exc.detail),
                    "revision": state["revision"],
                    "switching": state["switching"],
                    "blockers": await asyncio.to_thread(mode_blockers, ref, pane)}
        state = mode_ledger.state(ref, info["mode"])
        return {**info, "eligible": True, "reason": "",
                "revision": state["revision"],
                "switching": state["switching"],
                "blockers": await asyncio.to_thread(mode_blockers, ref, pane)}

    @app.post("/api/panes/{pane_id}/hermes-mode")
    @app.post("/api/panes/{pane_id}/kimi-mode")
    @app.post("/api/panes/{pane_id}/claude-mode")
    async def switch_interface_mode(request: Request, pane_id: str, payload: InterfaceModeRequest):
        require_auth(request)
        provider = request.scope["route"].path.rsplit("/", 1)[-1].removesuffix("-mode")
        if request.headers.get("sec-fetch-site") == "cross-site" or request.scope.get("tmuxweb.share"):
            raise HTTPException(403, "需要在本机控制台发起切换")
        ref = resolve_pane_ref(pane_id)
        if payload.on_busy not in ("reject", "wait", "cancel"):
            raise HTTPException(422, "on_busy 必须是 reject/wait/cancel")
        if ref in restarting_panes or harness_jobs.get("localhost", {}).get("running"):
            raise HTTPException(409, "会话正在重启或升级（另一端可能正在切换）")
        # Server-authoritative switch lock + revision: multi-device
        # simultaneous switches serialize, loser gets 409.
        if mode_ledger.begin_switch(ref, payload.revision) is None:
            raise HTTPException(409, "模式已被其他端切换或正在切换，请刷新后重试")
        restarting_panes.add(ref)
        before = None
        try:
            pane, before = await asyncio.to_thread(interface_info, ref, provider)
            if (payload.mode not in ("native", "structured") or payload.mode == before["mode"]
                    or before["session"] != payload.session or before["child"] != payload.child):
                raise HTTPException(409, "会话已变化，请重新打开模型菜单")
            # Busy handling is explicit, never silent: reject lists the
            # blockers, wait lets queue/approvals finish, cancel drops
            # queued messages only because the user chose it.
            for _ in range(240 if payload.on_busy == "wait" else 1):
                blockers = await asyncio.to_thread(mode_blockers, ref, pane)
                if not any(blockers.values()):
                    break
                if payload.on_busy == "cancel" and blockers["queue"] and not (
                        blockers["pending_calls"] or blockers["resend"]
                        or blockers["hook_approval"]):
                    for item in queue_store.list(ref):
                        if item.state == "pending":
                            await asyncio.to_thread(queue_store.cancel, item.id, ref)
                    blockers = await asyncio.to_thread(mode_blockers, ref, pane)
                    if not any(blockers.values()):
                        break
                if payload.on_busy != "wait":
                    break
                await asyncio.sleep(.5)
            if any(blockers.values()):
                raise HTTPException(409, "切换被阻止：" + "、".join(
                    f"{k}={v}" for k, v in blockers.items() if v)
                    + "。可选等待排队完成或取消队列后重试")
            if provider == "hermes":
                enable = payload.mode == "structured"
                try:
                    if enable:
                        _, _, profile = await asyncio.to_thread(hermes_identity, pane)
                        await asyncio.to_thread(gateway_delivery, pane, profile, payload.session)
                    _now = (await asyncio.to_thread(interface_info, ref, provider))[1]
                    if (_now["session"], _now["mode"], _now["child"]) != (
                            before["session"], before["mode"], before["child"]):
                        raise HTTPException(409, "Hermes 会话已变化")
                    await asyncio.to_thread(tmux._run, "set-option", "-p", "-t", ref,
                                            "@tmuxweb_hermes_gateway", gateway_key(payload.session) if enable else "")
                except TmuxError as exc:
                    raise HTTPException(409, str(exc)) from None
                event = mode_ledger.finish_switch(ref, payload.mode, True, provider)
                return {"mode":payload.mode, "session":payload.session,
                        "revision":event["revision"], "event":"mode_changed"}
            result = await asyncio.to_thread(sleep_owner.exchange, pane, "to-"+payload.mode,
                                             session=payload.session, child=payload.child)
            if result.get("phase") != "parking" or result.get(provider+"_mode") != payload.mode:
                raise HTTPException(409, "仅能切换已有记录、空闲且没有草稿的对话")
            transcript_sig_cache.pop(ref, None)
            form_cache.pop(ref, None)
            for _ in range(50):
                await asyncio.sleep(.25)
                state = await asyncio.to_thread(sleep_owner.exchange, pane, "status")
                if state.get("session") != payload.session or state.get(provider+"_mode") != payload.mode:
                    break
                check = kimi_interface_ready if provider == "kimi" else claude_interface_ready
                if state["phase"] == "restoring" and await asyncio.to_thread(check, pane, state, tmux):
                    state = await asyncio.to_thread(sleep_owner.exchange, pane, "ready",
                                                     session=payload.session, child=state["child"])
                if state["phase"] == "awake" and state["child"] != before["child"]:
                    invalidate_process_table()
                    event = mode_ledger.finish_switch(ref, payload.mode, True, provider)
                    return {"mode":payload.mode, "session":payload.session,
                            "revision":event["revision"], "event":"mode_changed"}
            # Rollback: ask the owner to resume the original mode with
            # the same session; ledger records ok=False either way so
            # every face refreshes to the authoritative mode.
            try:
                await asyncio.to_thread(sleep_owner.exchange, pane,
                                        "to-" + before["mode"],
                                        session=payload.session,
                                        child=before["child"])
            except Exception:
                pass
            raise HTTPException(409, "切换未确认，已尝试回滚原模式续接，请检查终端")
        except HTTPException:
            mode_ledger.finish_switch(
                ref, before["mode"] if before else payload.mode, False, provider)
            raise
        except (OSError, ValueError, TmuxError):
            mode_ledger.finish_switch(
                ref, before["mode"] if before else payload.mode, False, provider)
            raise HTTPException(409, "无法确认切换结果，请检查终端") from None
        finally:
            restarting_panes.discard(ref)

    async def restart_one(pane_id, expected=None, *, full_access=None):
        try:
            key = split_pane_ref(pane_id)[0]
        except ValueError as exc:
            raise HTTPException(404, "无效的窗格") from exc
        if harness_jobs.get(key, {}).get("running") or (expected is None and harness_batches.get(key, {}).get("running")):
            raise HTTPException(409, "主机上已有维护任务")
        if pane_id in restarting_panes:
            raise HTTPException(409, "正在重启这个窗格")
        restarting_panes.add(pane_id)
        try:
            result = await do_restart(pane_id, expected, full_access)
            if result.get("verified"):
                federation.FedTransport._panes_shared.pop(key, None)
                # No extra transcript requests for non-room sessions. Never
                # retry a completed restart if room reconciliation fails.
                try:
                    if await room_op(room_store.has_live_member, pane_id):
                        live = await room_descriptor(pane_id, with_conversation=True)
                        if live["member_ref"] == pane_id:
                            result["rooms_resumed"] = await room_op(
                                room_store.resume_member, pane_id, result, live["binding"])
                        if not result.get("rooms_resumed"):
                            result["room_warning"] = "请核对聊天室成员身份和授权"
                except Exception:
                    LOGGER.warning("Could not reconcile room access after restart of %s", pane_id)
                    result["room_warning"] = "请核对聊天室成员身份和授权"
            return result
        finally:
            restarting_panes.discard(pane_id)

    async def do_restart(pane_id, expected, full_access):
        pane = await asyncio.to_thread(pane_or_404, pane_id)
        provider = pane_provider(pane)
        if expected and (expected.provider != provider or
                         (expected.pid and str(pane.get("pane_pid") or "") != expected.pid)):
            raise HTTPException(409, "窗格进程已变化")
        if provider not in pane_restart.SUPPORTED_PROVIDERS:
            raise HTTPException(
                status_code=422,
                detail="this pane cannot be restarted with its session")
        transport, actual = pane_transport(pane_id)
        if isinstance(transport, federation.FedTransport):
            try:
                return await asyncio.to_thread(transport.client.restart_resume, actual,
                                               **({"full_access": full_access} if full_access is not None else {}))
            except federation.FederationAccessError as exc:
                raise HTTPException(403, "子节点没有授予此窗格的管理权限") from exc
            except federation.FederationConflict as exc:
                raise HTTPException(409, "子节点无法确认窗格空闲或原会话身份") from exc
            except federation.FederationError as exc:
                raise HTTPException(503, str(exc)[:200]) from exc
        if not hasattr(transport, "restart_resume"):
            raise HTTPException(
                status_code=422,
                detail="this pane cannot be restarted from here")
        try:
            result = await asyncio.to_thread(
                pane_restart.restart_and_resume, transport, actual, pane, provider,
                **({"full_access": full_access} if full_access is not None else {}),
                **({"expected_pid":expected.pid} if expected and expected.pid else {}))
        except pane_restart.ResumeUnverified as exc:
            raise HTTPException(502, str(exc)) from exc
        except pane_restart.RestartResumeError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        except (TmuxError, RuntimeError, OSError) as exc:
            raise HTTPException(status_code=503, detail=str(exc)) from exc
        return result

    hibernation_checks = {}
    hibernation_slots = asyncio.Semaphore(2)

    def inspect_hibernation(ref, actual):
        pane = pane_or_404(ref)
        provider = pane_provider(pane)
        if not pane.get("sleep_owner") and provider in ("hermes", "kimi"):
            reasons, plan = adoption_probe(ref, pane, provider)
            # The checks agree with the adoption panel. This is never permission to park.
            return dict(provider=provider, managed=False, eligible=False, candidate=bool(plan),
                        status="unmanaged", reasons=reasons, idle_seconds=hibernation.IDLE_SECONDS), pane, None
        now = time.time()
        recent = home.last_visit(ref)
        queued = any(item.state in ("pending", "sending") for item in queue_store.list(ref))
        delegated = calls_store.unsettled_for(ref)
        waiting = True if inbox_store.has_open_request(ref) else None
        startup_cache = False
        session = completed = attached = draft = children = None
        failure = None
        spec = providers.get(provider)
        if (provider in ("claude", "kimi") and pane.get("sleep_owner") == provider
                and chat_ipc.available(pane.get("pane_pid"), provider)):
            try:
                owner = sleep_owner.exchange(pane, "status")
                sample = tmux._run("display-message", "-p", "-t", actual,
                                   "#{pane_pid} #{session_attached}", timeout=2).strip().split()
                if (len(sample) == 2 and sample[0] == str(pane["pane_pid"]) and sample[1].isdigit()
                        and owner.get(provider+"_mode") == "structured" and owner["phase"] == "awake"
                        and chat_ipc.is_owner_process(sample[0], owner["child"], provider)):
                    attached = bool(int(sample[1]))
                    current = chat_ipc.query(sample[0], actual, {"mode_status":True}, provider)
                    if current.get("status") == "idle":
                        data = tmux.transcript(actual, 1, refresh=True, pane=pane)
                        if data.get("path") and current.get("session") == data.get("session_id"):
                            session, completed = current["session"], current.get("completed")
                            draft = children = False
                            waiting = bool(waiting)
                    else:
                        waiting = True
            except (OSError, ValueError, KeyError, TmuxError, subprocess.SubprocessError):
                failure = "probe_failed"
        elif provider=="hermes" and pane.get("sleep_owner")=="hermes":
            try:
                owner = sleep_owner.exchange(pane,"status")
                sample = tmux._run("display-message","-p","-t",actual,
                                   "#{pane_pid} #{session_attached}",timeout=2).strip().split()
                if len(sample)==2 and sample[0]==str(pane.get("pane_pid")) and sample[1].isdigit():
                    attached = bool(int(sample[1]))
                facts = hermes_sleep.inspect(pane, owner, lambda *args: tmux._run(*args, timeout=3))
                session,completed = facts.get("session"),facts.get("completed")
                children,draft = facts.get("children"),facts.get("draft")
                waiting = waiting or facts.get("waiting")
                failure = facts.get("reason")
            except (OSError,TmuxError,ValueError,subprocess.SubprocessError):
                failure = "probe_failed"
        elif spec:
            try:
                sample = tmux._run("display-message", "-p", "-t", actual,
                                   "#{pane_pid} #{session_attached}", timeout=2).strip().split()
                same_pid = len(sample) == 2 and sample[0] == str(pane.get("pane_pid"))
                if same_pid and sample[1].isdigit():
                    attached = bool(int(sample[1]))
                screen = tmux.capture(actual, 120, pane=pane)
                styled = (tmux.capture_ansi(actual, pane=pane, visible_only=True)
                          if provider in ("claude", "codex") and hasattr(tmux, "capture_ansi") else "")
                draft = hibernation.visible_draft(provider, screen, styled)
                info = tmux.restart_info(actual, pane=dict(pane, provider=provider))
                live, table = None, None
                source, identity_screen = pane, screen
                if provider == "kimi":
                    profile = bot_home.sleep_profile(pane, "kimi")
                    try:
                        registration = kimi_presence.locate(profile.parent, pane.get("path"), pane.get("pane_pid"))
                    except kimi_presence.NotReady:
                        registration = None
                        failure = "kimi_connecting"
                    except ValueError:
                        registration = None
                        failure = "session_unverified"
                    if registration and draft is None and pane.get("sleep_owner") == "kimi":
                        startup_cache = hibernation.kimi_startup_cache(
                            pane, sleep_owner.exchange(pane, "status"), registration, lambda: tmux.cursor_frame(actual))
                        if startup_cache:
                            draft = False
                            waiting = inbox_store.has_open_request(ref, allow_kimi_cache=True)
                    if registration:
                        info = dict(info, live_session=registration[0])
                        live = registration[2]
                    elif pane.get("sleep_owner") and "Welcome to Kimi Code!" not in screen:
                        identity_screen = tmux.capture(actual, 5000, pane=pane)
                    sid = hibernation.kimi_identity(info, pane, identity_screen)
                    if not registration and not info.get("session_id") and re.search(
                            r"(?m)^ *│ +Session: +│ *$", identity_screen) and failure != "session_unverified":
                        failure = "kimi_no_session"
                    elif not sid:
                        failure = failure or "session_unverified"
                    elif pane.get("bot_chat") and pane.get("sleep_owner"):
                        owner = sleep_owner.exchange(pane, "status")
                        if not owner.get("profile_id") or owner["profile_id"] != sleep_owner.profile_identity(profile):
                            failure = "profile_mismatch"
                    if not failure:
                        source = dict(pane, sleep_owner=provider, sleep_session=sid)
                data = {}
                if not failure:
                    try:
                        data = tmux.transcript(actual, 2, refresh=True, pane=source)
                    except (OSError, TmuxError, RuntimeError, ValueError, subprocess.SubprocessError):
                        failure = "transcript_unavailable"
                if provider in ("claude", "codex"):
                    # Their start arguments do not follow "/clear", "/new" or "/resume",
                    # so the conversation is taken from what the live process reports.
                    table = local_process_table(ttl=0)
                    agent_pid = hibernation.agent_process(pane.get("pane_pid"), provider, table)
                    bound = bot_home.binding(pane)
                    harness_home = bot_home.directory(bound[0]["id"]) if bound else Path.home()
                    if provider == "claude":
                        registry = hibernation.claude_registry(harness_home, agent_pid)
                        if registry:
                            live = registry["status"]
                            info = dict(info, live_session=registry["session"])
                            if data.get("session_id") != registry["session"]:
                                data = tmux.transcript(actual, 2, pane=dict(pane, sleep_owner=provider,
                                                                            sleep_session=registry["session"]))
                                failure = None
                    elif agent_pid:
                        live = hibernation.codex_children(agent_pid, table, harness_home, styled)
                        named = info.get("session_id")
                        newest = providers.get("codex").resolve_session_file(
                            harness_home, str(bound[1]) if bound else pane.get("path", ""), "")
                        alone = not any(other.get("id") != pane.get("id") and other.get("path") == pane.get("path")
                                        and other.get("provider") == "codex" for other in tmux.list_panes())
                        if (data.get("path") and newest and Path(newest) == Path(data["path"]) and alone
                                and named in (None, "", data.get("session_id"))
                                and hibernation.reply_on_screen(data.get("messages") or [], screen)):
                            info = dict(info, live_session=data.get("session_id"))
                session = hibernation.live_session(provider, info, data, pane, identity_screen)
                notices = tmux.needs_input_many([dict(_pane_needs_input_descriptor(pane), provider=provider)])
                notice = notices.get(actual, {})
                if (notice.get("waiting") or notice.get("notices") or
                        native_interaction(dict(pane, provider=provider), screen, [], inspect_screen=True)
                        or (not startup_cache and terminal_selection.possible(screen))):
                    waiting = True
                elif waiting is None and (actual in notices or (provider in ("kimi", "claude", "codex") and draft is False)):
                    # The empty composer is on screen: a dialog would have taken its place.
                    waiting = False
                if session and same_pid:
                    children = hibernation.child_evidence(provider, data, session, pane["pane_pid"],
                                                          table or local_process_table(ttl=0), live=live)
                    if provider == "hermes":
                        messages = data.get("messages") or []
                        if (not pane.get("bot_chat") and messages and messages[-1].get("turn_final")
                                and harness_maintenance.hermes_finished(session)):
                            completed = messages[-1].get("timestamp")
                    else:
                        completed = hibernation.last_clean_completion(provider, data.get("path"))
                if tmux.pane_pid(actual) != str(pane.get("pane_pid")):
                    session = completed = attached = None
                    failure = "pane_changed"
            except (OSError, TmuxError, RuntimeError, ValueError, subprocess.SubprocessError):
                session = completed = None
                failure = failure or "probe_failed"
        # Direct native clients do not export a complete draft / live-subagent census.
        # Missing owner telemetry must remain distinguishable from an empty roster.
        result = hibernation.assess(provider, now=now, completed=completed,
            last_activity=pane.get("activity"), last_visit=recent, waiting=waiting,
            queued=queued, delegated=delegated, session=session, attached=attached,
            foreground=chat_attention.active(ref), children=children, draft=draft)
        result["managed"] = bool(pane.get("sleep_owner"))
        if failure and failure not in result["reasons"]:
            result["reasons"].insert(0, failure)
            result.update(eligible=False, candidate=False, status="blocked")
        return result, pane, session

    adoption_key = secrets.token_bytes(32)

    def adoption_probe(ref, pane, provider):
        try:
            return sleep_adoption.probe(
                tmux, pane, provider, now=time.time(), last_visit=home.last_visit(ref),
                foreground=chat_attention.active(ref), delegated=calls_store.unsettled_for(ref),
                waiting=inbox_store.has_open_request(ref),
                queued=any(item.state in ("pending", "sending") for item in queue_store.list(ref)))
        except pane_restart.RestartResumeError:
            return ["launch_unknown"], None
        except (*hermes_sleep.ERRORS, RuntimeError):
            LOGGER.debug("cannot inspect unmanaged pane %s", ref, exc_info=True)
            return ["probe_failed"], None

    def adoption_check(ref, confirm, token):
        pane = tmux.validate_pane(ref)
        reasons, plan = adoption_probe(ref, pane, pane_provider(pane))
        if not plan:
            return {"reasons": reasons}
        if not confirm:
            return {"reasons": [], "revision": sleep_adoption.revision(adoption_key, plan, int(time.time()))}
        if not sleep_adoption.matches(adoption_key, plan, token, time.time()):
            return {"reasons": ["stale_preview"]}
        # Recheck controller-side vetoes after native probes and before the guarded tmux command.
        veto = sleep_veto(ref, restarting=True)
        if veto:
            return {"reasons": [veto]}
        current = sleep_adoption.execute(tmux, plan)
        invalidate_process_table()
        sleep_log.record(current, "awake")
        sleep_inventory.clear()
        return {"adopted": True}

    @app.post("/api/hibernation/adopt")
    async def adopt_sleep_owner(request: Request, payload: SleepAdoptionRequest):
        require_auth(request)
        if request.scope.get("tmuxweb.share") or request.headers.get("sec-fetch-site") == "cross-site":
            raise HTTPException(403, "请在所属主机的管理员页面操作")
        if payload.confirm != bool(payload.revision):
            raise HTTPException(422, "需先预检，再确认接管")
        ref = payload.pane
        if (ref in restarting_panes or harness_jobs.get("localhost", {}).get("running")
                or harness_batches.get("localhost", {}).get("running")):
            raise HTTPException(409, "已有维护任务，请稍后重试")
        if hibernation_slots.locked():
            raise HTTPException(429, "休眠检查繁忙，请稍后重试")
        if payload.confirm:
            restarting_panes.add(ref)

        async def run():
            try:
                async with hibernation_slots:
                    return await asyncio.to_thread(adoption_check, ref, payload.confirm, payload.revision)
            except pane_restart.RestartResumeError as exc:
                raise HTTPException(409, str(exc)) from exc
            except (*hermes_sleep.ERRORS, RuntimeError) as exc:
                raise HTTPException(503, "无法核对窗格状态，请刷新检查") from exc
            finally:
                if payload.confirm:
                    restarting_panes.discard(ref)

        task = asyncio.create_task(run())
        task.add_done_callback(lambda done: None if done.cancelled() else done.exception())
        return await asyncio.shield(task)

    def sleep_report():
        now = time.time()
        enabled = hibernation.enabled()
        report = sleep_log.snapshot()
        latest = report.pop("latest")
        numbers = home.pane_numbers()
        inventory = sleep_inventory.copy()
        panes = list(inventory.get("panes", ()))
        if not inventory or now - inventory["at"] > 180:
            panes = tmux.list_panes()
        rows = []
        for pane in panes:
            ref = pane["id"]
            if not (pane.get("provider") or pane.get("sleep_owner")):
                continue
            row = sleep_history.describe(pane, latest.get(ref), now=now, enabled=enabled,
                    active=chat_attention.active(ref), idle_seconds=hibernation.IDLE_SECONDS)
            rows.append(row)
        for row in rows + report["events"]:
            row["number"] = numbers.get(row["id"])
            row["host"] = row["id"].split("~")[0] if "~" in row["id"] else "localhost"
            row.pop("pid", None)
        worker = getattr(app.state, "sleep_worker", None)
        return dict(report, enabled=enabled, running=bool(worker and not worker.done()),
                    idle_seconds=hibernation.IDLE_SECONDS, panes=rows,
                    managed=sum(row["managed"] for row in rows),
                    asleep=sum(row["state"] == "asleep" for row in rows))

    @app.get("/api/hibernation")
    async def sleep_diagnostics(request: Request):
        require_auth(request)
        if request.scope.get("tmuxweb.share"):
            raise HTTPException(403, "仅服务器管理员可查看休眠记录")
        return await asyncio.to_thread(sleep_report)

    @app.get("/api/panes/{pane_id}/hibernation")
    async def hibernation_assessment(request: Request, pane_id: str):
        require_auth(request)
        ref = resolve_pane_ref(pane_id)
        try:
            host, actual = split_pane_ref(ref)
        except ValueError as exc:
            raise HTTPException(404, "无效的窗格") from exc
        if host != "localhost":
            raise HTTPException(422, "请在窗格所属服务器检查休眠条件")

        async def run_check():
            try:
                async with hibernation_slots:
                    return (await asyncio.to_thread(inspect_hibernation, ref, actual))[0]
            finally:
                hibernation_checks.pop(actual, None)

        task = hibernation_checks.get(actual)
        if task is None:
            if len(hibernation_checks) >= 64:
                raise HTTPException(429, "休眠检查繁忙，请稍后重试")
            task = hibernation_checks[actual] = asyncio.create_task(run_check())
            task.add_done_callback(lambda done: None if done.cancelled() else done.exception())
        return await asyncio.shield(task)

    @app.post("/api/panes/{pane_id}/git/checkpoint")
    async def create_git_checkpoint(request: Request, pane_id: str,
                                    payload: GitCheckpointRequest | None = None):
        """把当前的改动快照成一个 ref（不动分支、不动 index、不动 stash 列表）。"""
        require_auth(request)
        _host, cwd = await git_target(pane_id)
        label = (payload.label if payload else "") or time.strftime("%m-%d %H:%M")
        result = await run_git(pane_id, git_tools.build_create_checkpoint(cwd, label))
        out = (result.get("stdout") or "").strip()
        if result.get("exit") or not out:
            detail = (result.get("stderr") or "").strip() or "git 没能建立检查点"
            raise HTTPException(status_code=400, detail=detail)
        if out.startswith("CLEAN"):
            return {"created": False, "detail": "工作区是干净的，没有需要快照的改动"}
        ref, _tab, sha = out.partition("\t")
        return {"created": True, "ref": ref.strip(), "sha": sha.strip(), "label": label}

    @app.post("/api/panes/{pane_id}/git/restore")
    async def restore_git_checkpoint(request: Request, pane_id: str, payload: GitRestoreRequest):
        require_auth(request)
        _host, cwd = await git_target(pane_id)
        result = await run_git(pane_id, git_tools.build_restore(cwd, payload.ref))
        if result.get("exit"):
            detail = (result.get("stderr") or result.get("stdout") or "").strip()
            raise HTTPException(status_code=400, detail=detail or "回滚失败")
        parsed = git_tools.parse_restore(result.get("stdout") or "")
        data = {"ref": payload.ref, **parsed}
        return data

    @app.get("/api/panes/{pane_id}/git/branch")
    async def pane_git_branch(request: Request, pane_id: str):
        """要推到哪个远端、领先几个提交、gh 有没有登录 —— 提交前先问清楚。"""
        require_auth(request)
        _host, cwd = await git_target(pane_id)
        result = await run_git(pane_id, git_tools.build_branch_info(cwd))
        if result.get("exit"):
            raise HTTPException(status_code=400, detail="这个目录不是 git 仓库")
        return {"pane": pane_id, **git_tools.parse_branch_info(result.get("stdout") or "")}

    @app.post("/api/panes/{pane_id}/git/commit")
    async def pane_git_commit(request: Request, pane_id: str, payload: GitCommitRequest):
        """暂存 → 提交 → 推送 → 开 PR，一步一步来，哪步失败就停在哪步。"""
        require_auth(request)
        _host, cwd = await git_target(pane_id)
        command = git_tools.build_commit_and_push(cwd, payload.message, payload.push,
                                                  payload.pr, payload.paths or None)
        result = await run_git(pane_id, command, timeout=120)
        parsed = git_tools.parse_commit_result(result.get("stdout") or "", result.get("exit") or 0)
        parsed["exit"] = result.get("exit")
        parsed["pane"] = pane_id
        if parsed["needs_gh"] and not parsed["pr_url"]:
            parsed["detail"] = (parsed["detail"] + "\n没找到 gh（或没登录）：分支已经推上去了，"
                                "PR 需要自己在网页上开").strip()
        return parsed

    @app.get("/api/panes/{pane_id}/git/diff")
    async def pane_git_diff(request: Request, pane_id: str, base: str = "", path: str = ""):
        require_auth(request)
        _host, cwd = await git_target(pane_id)
        if base.startswith("-") or len(base) > 256:
            raise HTTPException(422, "无效的 Git 引用")
        result = await run_git(pane_id, git_tools.build_diff(cwd, base, path=path), timeout=45)
        if result.get("exit"):
            raise HTTPException(400, "无法读取当前 diff")
        text = result.get("stdout") or ""
        stat, _, patch = text.partition("--PATCH--\n")
        truncated = bool(result.get("truncated")) or len(patch.encode()) > 200_000
        return {"pane": pane_id, "base": base,
                "stat": stat.replace("--STAT--", "", 1).strip(),
                "patch": patch, "truncated": truncated,
                "revision": "" if truncated else hashlib.sha256(json.dumps([cwd, base, path, patch]).encode()).hexdigest()}

    @app.post("/api/panes/{pane_id}/git/worktree")
    async def create_git_worktree(request: Request, pane_id: str, payload: GitWorktreeRequest):
        """给这条会话开一份独立的 working tree（每个任务一个，互不踩文件）。"""
        require_auth(request)
        _host, cwd = await git_target(pane_id)
        result = await run_git(pane_id, git_tools.build_worktree(cwd, payload.name, payload.branch),
                               timeout=60)
        lines = [line for line in (result.get("stdout") or "").splitlines() if line.strip()]
        if result.get("exit") or not lines:
            detail = (result.get("stderr") or "").strip() or "worktree 创建失败"
            raise HTTPException(status_code=400, detail=detail)
        return {"path": lines[-1].strip(), "branch": payload.branch or f"wt/{payload.name}",
                "pane": pane_id}

    tail_reads: dict[tuple[str, int, bool], asyncio.Task] = {}
    tail_slots = asyncio.Semaphore(8)

    def capture_tail(pane_id, pane, transport, actual, lines, color, *, visible_only=False, inspect_cursor=False):
        grab = getattr(transport, "capture_ansi", transport.capture) if color else transport.capture
        raw = (grab(actual, lines, pane=pane, visible_only=True) if visible_only else grab(actual, lines, pane=pane)) or ""
        result = terminal_fragment(raw, lines)
        text = result["text"]
        menu_text = text
        footer = text.rsplit("\n", 1)[-1].strip()
        if footer and agent_prompts.RULE_RE.fullmatch(footer):
            menu_text = text.rpartition("\n")[0]
            footer = menu_text.rsplit("\n", 1)[-1].strip()
        if box := agent_prompts.BOX_ROW_RE.fullmatch(footer):
            footer = box[1].strip()
        menu = None
        if footer.lower() == "press enter to confirm or esc to cancel" and pane_provider(pane) == "codex":
            plain = ANSI_RE.sub("", raw)
            menu = agent_prompts.codex_command_approval(plain)
            if menu:
                notice = codex_screen_notice(plain, menu)
                if notice:
                    result["codex_screen_notice"] = notice
                if inspect_cursor and pane.get("pane_pid"):
                    descriptor = _pane_needs_input_descriptor(dict(pane, provider="codex"))
                    notices = pane_hook_notices(transport, descriptor, timeout=2)
                    result["codex_hook_checked"] = notices is not None
                    if notices is None:
                        result["codex_hook_unavailable"] = True
                    if notices:
                        verified = native_interaction(dict(pane, id=pane_id, provider="codex"), plain, notices)
                        if verified and verified.get("verified"):
                            result["codex_verified_approval"] = verified
                result["codex_command_approval"] = True
                result["codex_screen_revision"] = menu["revision"]
        elif (agent_prompts.HINT_RE.search(footer) and ("enter" in footer.lower() or "回车" in footer)
              and pane_provider(pane) in {"claude", "codex", "hermes", "kimi", "opencode", "gemini"}):
            candidate = agent_prompts.parse_screen(menu_text)
            if (candidate and candidate["kind"] in {"menu", "multi"} and candidate["hint"] == footer
                    and sum(bool(option.get("selected")) for option in candidate["options"]) == 1):
                menu = candidate
        if menu:
            result["screen_menu"] = {"revision": menu["revision"], "selected": menu["selected"],
                                     "labels": [option["label"] for option in menu["options"]]}
            # Federated capture currently includes scrollback even in visible-only mode.
            if pane.get("pane_pid") and not isinstance(transport, federation.FedTransport):
                identity = [pane_id, pane["pane_pid"], result["digest"], menu["revision"], menu["selected"]]
                result["screen_menu"]["snapshot"] = hashlib.sha256(json.dumps(identity).encode()).hexdigest()
        if ("Queued follow-up inputs" in text or "esc to cancel" in footer.lower()) and pane_provider(pane) == "codex":
            notice = codex_native_notice(ANSI_RE.sub("", raw))
            if notice:
                result[notice["source"]] = notice
        if inspect_cursor:
            notice = cursor_notice(transport, actual, pane, raw[-32768:], pane_id)
            if notice and result.get("codex_screen_revision"):
                prompt = result.get("codex_verified_approval") or dict(menu, screen_revision=menu["revision"])
                card = command_card(prompt, notice)
                if card:
                    result["codex_position_approval"] = card
            if notice and "codex_verified_approval" not in result and "codex_position_approval" not in result:
                # A stale tail must not expose an alternate submission path for a different command.
                if (notice.get("navigation") or {}).get("command_revision"):
                    notice = dict(notice)
                    notice.pop("navigation")
                result["cursor_menu_notice"] = notice
        return result

    position_slots = asyncio.Semaphore(4)
    active_positions = set()

    async def run_position(pane_id, payload, *, child=False):
        # A disconnected viewer must not cancel the worker or release its admission slot early.
        task = asyncio.create_task(position_menu(pane_id, payload, child=child))
        active_positions.add(task)

        def finished(done):
            active_positions.discard(done)
            if not done.cancelled():
                done.exception()

        task.add_done_callback(finished)
        return await asyncio.shield(task)

    async def position_menu(pane_id, payload, *, child=False):
        pane_id = resolve_pane_ref(pane_id)
        lock = prompt_actions.setdefault(pane_id, asyncio.Lock())
        if lock.locked():
            raise HTTPException(409, "这个窗格正在处理另一个选择")
        if position_slots.locked():
            raise HTTPException(429, "正在定位的窗格较多，请稍后再试")
        async with lock, position_slots:
            menu_samples.invalidate(pane_id)
            try:
                transport, actual = pane_transport(pane_id, prefer_agent=True)
                if isinstance(transport, federation.FedTransport):
                    if child:
                        raise HTTPException(403, "这个窗格不属于此节点")
                    reply = await asyncio.to_thread(transport.client.position_menu, actual,
                                                    payload.model_dump(exclude_none=True))
                    if not isinstance(reply, dict) or reply.get("pane") != actual:
                        raise HTTPException(502, "子节点返回了其他窗格的状态")
                    if payload.confirm_cache:
                        if reply.get("confirmed") is not True:
                            raise HTTPException(502, "未收到子节点确认，请查看实时终端")
                        return {"pane": pane_id, "confirmed": True}
                    notice = terminal_selection.from_evidence(reply.get("menu"), True)
                    if not notice or not notice.get("navigation"):
                        raise HTTPException(502, "无法核对子节点的定位结果")
                    return {"pane":pane_id, "notice":notice}
                if not terminal_selection.accepts(position_secret, pane_id, payload.state, payload.snapshot):
                    raise HTTPException(409, "这张菜单已过期，请按当前画面重新选择")
                pane = await asyncio.to_thread(pane_or_404, pane_id, prefer_agent=True)
                pid, provider = pane.get("pane_pid"), await asyncio.to_thread(screen_provider, pane)
                if not pid or not provider:
                    raise HTTPException(409, "请在实时终端操作当前菜单")
                operation = terminal_selection.digest([payload.snapshot, payload.target, payload.checked, payload.request_id])
                confirm = payload.confirm_cache is True
                if confirm:
                    operation = terminal_selection.digest(["confirm-cache", pane_id, payload.state])
                if hasattr(transport, "position_menu"):
                    evidence = await asyncio.to_thread(transport.position_menu, actual, pid, provider,
                                                       payload.state, payload.target, payload.checked, operation,
                                                       **({"confirm_cache": True} if confirm else {}))
                    if confirm and (not isinstance(evidence, dict) or evidence.get("confirmed") is not True):
                        raise HTTPException(503, "未收到主机确认，请查看实时终端")
                elif hasattr(transport, "position_key"):
                    def read():
                        return terminal_selection.inspect(transport.cursor_frame(actual), actual, pid, provider, owner=True)

                    menu, _ = await asyncio.to_thread(terminal_selection.locked_reconcile, actual+"/"+str(pid),
                                                      read, transport.position_key, payload.state, payload.target,
                                                      payload.checked, operation=operation, confirm_cache=confirm,
                                                      capture=lambda: transport.cursor_frame(actual))
                    evidence = menu.evidence()
                else:
                    raise HTTPException(409, "请在实时终端操作当前菜单")
                if confirm:
                    return {"pane": pane_id, "confirmed": True}
                verified = terminal_selection.from_evidence(evidence, True)
                if not verified or not verified.get("navigation"):
                    raise HTTPException(503, "无法核对定位结果")
                state = verified["navigation"]["state"]
                evidence["navigation"]["snapshot"] = terminal_selection.ticket(position_secret, pane_id, state)
                if child:
                    return {"pane": pane_id, "menu": evidence}
                return {"pane": pane_id, "notice": terminal_selection.from_evidence(evidence, True)}
            except (terminal_selection.Changed, federation.FederationConflict) as exc:
                raise HTTPException(409, str(exc)) from exc
            except federation.FederationAccessError as exc:
                raise HTTPException(403, "目标节点没有开放这个窗格的输入权限") from exc
            except ValueError as exc:
                raise HTTPException(422, str(exc)) from exc
            except (TmuxError, RuntimeError, OSError, subprocess.SubprocessError, federation.FederationError) as exc:
                LOGGER.warning("terminal navigation interrupted for %s", pane_id, exc_info=True)
                raise HTTPException(503, "无法核对终端状态，请查看实时终端") from exc
            finally:
                menu_samples.invalidate(pane_id)

    @app.post("/api/panes/{pane_id}/position")
    async def owner_position(request: Request, pane_id: str, payload: TerminalPosition):
        require_auth(request)
        return JSONResponse(await run_position(pane_id, payload), headers={"Cache-Control":"private, no-store"})

    @app.post("/api/fed/panes/{pane_id}/position")
    async def fed_position(request: Request, pane_id: str, payload: TerminalPosition):
        actual = fed_pane_or_403(require_fed(request, "input"), pane_id)
        return JSONResponse(await run_position(actual, payload, child=True), headers={"Cache-Control":"private, no-store"})

    tail_moves: OrderedDict[str, tuple[str, float]] = OrderedDict()

    @app.post("/api/panes/{pane_id}/tail/navigate")
    async def navigate_tail(request: Request, pane_id: str, payload: TailNavigationRequest):
        require_auth(request)
        if payload.key not in ("Up", "Down"):
            raise HTTPException(status_code=422, detail="屏幕菜单仅支持上下移动")
        pane_id = resolve_pane_ref(pane_id)
        lock = prompt_actions.setdefault(pane_id, asyncio.Lock())
        async with lock:
            try:
                transport, actual, pane = await file_target(pane_id)
                async with tail_slots:
                    frame = await asyncio.to_thread(capture_tail, pane_id, pane, transport, actual, 12, True, visible_only=True)
                if frame.get("screen_menu", {}).get("snapshot") != payload.snapshot:
                    raise HTTPException(status_code=409, detail="终端菜单已变化，请查看当前选项")
                last = tail_moves.get(pane_id)
                if last and last[0] == payload.snapshot and time.monotonic() - last[1] < 1:
                    raise HTTPException(status_code=409, detail="请等待终端更新选项")
                tail_moves[pane_id] = (payload.snapshot, time.monotonic())
                tail_moves.move_to_end(pane_id)
                if len(tail_moves) > 256:
                    tail_moves.popitem(last=False)
                await asyncio.to_thread(transport.send_key, actual, payload.key, pane=pane)
                return {"ok": True}
            except (TmuxError, RuntimeError, OSError, ValueError) as exc:
                raise HTTPException(status_code=503, detail=str(exc)) from exc

    def read_chat_tail(pane_id, pane, transport, actual, lines, color):
        started = time.monotonic()
        fragment = capture_tail(pane_id, pane, transport, actual, lines, color, inspect_cursor=True)
        notice = fragment.get("codex_tool_permission") or fragment.get("codex_screen_notice") or fragment.get("cursor_menu_notice") or fragment.get("codex_followup")
        # A clipped frame can show the footer without its header.
        if notice or not fragment["text"].rstrip().lower().endswith(
                "press enter to confirm or esc to cancel"):
            host, _ = split_pane_ref(pane_id)
            key = actual if host == "localhost" else pane_id
            observe_inbox([{"id": key, "host_id": host, "title": pane.get("title"),
                            "needs_input": bool(notice), "prompt": notice}], started, tail=True)
        return fragment

    @app.get("/api/panes/{pane_id}/tail")
    async def pane_tail(request: Request, pane_id: str, lines: int = 10, color: bool = False):
        """Share concurrent reads of the same terminal fragment across Chat viewers."""
        require_auth(request)
        lines = max(3, min(lines, 40))
        pane_id = resolve_pane_ref(pane_id)
        key = (pane_id, lines, color)

        async def read():
            try:
                async with tail_slots:
                    transport, actual, pane = await lookup_chat_target(pane_id)
                    return await asyncio.to_thread(read_chat_tail, pane_id, pane, transport, actual, lines, color)
            except federation.FederationAccessError as exc:
                raise HTTPException(403, "子节点未授权读取画面") from exc
            except federation.FederationError as exc:
                raise HTTPException(503, "子节点暂时无法读取画面，请稍后重试") from exc
            except (TmuxError, RuntimeError, OSError, ValueError) as exc:
                raise HTTPException(status_code=503, detail=str(exc)) from exc
            finally:
                tail_reads.pop(key, None)

        task = tail_reads.get(key)
        if task is None:
            task = tail_reads[key] = asyncio.create_task(read())
            task.add_done_callback(lambda done: None if done.cancelled() else done.exception())
        return JSONResponse(await asyncio.shield(task), headers={"Cache-Control":"private, no-store"})

    @app.get("/api/panes/{pane_id}/files")
    async def list_pane_files(request: Request, pane_id: str, path: str = "", hidden: int = 0,
                              limit: int = 2000):
        require_auth(request)
        try:
            transport, _actual, pane = await file_target(pane_id)
            directory = path or pane.get("path") or "."
            data = await asyncio.to_thread(transport.list_files, directory, bool(hidden),
                                           max(1, min(limit, 5000)))
        except HTTPException:
            raise
        except (TmuxError, RuntimeError, OSError, ValueError, file_browser.FileBrowserError) as exc:
            raise HTTPException(status_code=503, detail=str(exc)) from exc
        data["pane"] = pane_id
        return data

    STAT_CACHE: dict[tuple, tuple[float, dict]] = {}
    STAT_CACHE_TTL = 60.0
    STAT_CACHE_MAX = 512

    def remember_stat(key: tuple, answer: dict) -> None:
        """记住一次 stat 结果：悬停/点击不该每次都付一次 SSH 往返，深层搜索尤其贵。"""
        if len(STAT_CACHE) >= STAT_CACHE_MAX:
            oldest = min(STAT_CACHE, key=lambda item: STAT_CACHE[item][0])
            STAT_CACHE.pop(oldest, None)
        STAT_CACHE[key] = (time.monotonic(), copy.deepcopy(answer))

    @app.get("/api/panes/{pane_id}/files/stat")
    async def stat_pane_path(request: Request, pane_id: str, path: str = ""):
        """Is this path a file or a directory? Used by chat text that mentions paths.

        Agents often print paths relative to *their* cwd, e.g. ``reports/sample/note.md``
        while the pane sits one or two levels elsewhere. So a relative path is
        probed against several bases (pane cwd → its parent → home) and the first
        hit wins; the answer always carries the absolute ``path`` plus
        ``offset`` (which base matched, 0 = as typed).
        """
        require_auth(request)
        if not path.strip():
            raise HTTPException(status_code=422, detail="path is required")
        try:
            transport, _actual, pane = await file_target(pane_id)
            base = (pane.get("path") or "").strip()
            cache_key = (pane_id, base, path.strip())
            hit_cache = STAT_CACHE.get(cache_key)
            if hit_cache and time.monotonic() - hit_cache[0] < STAT_CACHE_TTL:
                return copy.deepcopy(hit_cache[1])
            # 远端 pane 的 home 从 pane 路径推（/home/<user>/…、/Users/<user>/…），
            # 不能用服务端自己的 expanduser——那是另一台机器的家目录。
            home_match = re.search(r"/(?:home|Users)/[^/]+", base)
            remote_home = base[:home_match.end()] if home_match else os.path.expanduser("~")
            typed = path.strip()
            if typed == "~" or typed.startswith("~/"):
                raw = remote_home + typed[1:]
            else:
                raw = os.path.expanduser(typed)
            if os.path.isabs(raw):
                candidates = [os.path.normpath(raw)]
            else:
                bases = [base or ".", os.path.dirname(base.rstrip("/")) if base else "",
                         remote_home]
                candidates = []
                for directory in bases:
                    if not directory:
                        continue
                    candidate = os.path.normpath(os.path.join(directory, raw))
                    if candidate not in candidates:
                        candidates.append(candidate)
            found = None
            parent = ""
            for index, candidate in enumerate(candidates[:4]):
                folder = os.path.dirname(candidate.rstrip("/")) or candidate
                try:
                    listing = await asyncio.to_thread(transport.list_files, folder, True, 5000)
                except (TmuxError, RuntimeError, OSError, ValueError, file_browser.FileBrowserError):
                    continue        # 这一层的父目录都不存在，换下一个基准
                name = os.path.basename(candidate.rstrip("/"))
                for entry in listing.get("entries") or []:
                    if entry.get("name") == name:
                        found = (candidate, folder, entry, index)
                        break
                if found:
                    break
            # 更鲁棒的一步：agent 报的路径可能相对它自己的子目录（cwd=runs/001 时说
            # reports/sample/x.md），前端也可能已经把它拼成了「旧 cwd + 相对路径」的绝对路径。
            # 两种都归一成 (从哪里找, 找什么后缀) 再搜。
            searches: list[tuple[str, str]] = []
            if os.path.isabs(raw):
                base_dir = base or os.path.dirname(raw)
                prefix = base_dir.rstrip("/") + "/"
                if base_dir and raw.startswith(prefix):
                    searches.append((base_dir, os.path.relpath(raw, base_dir)))
                else:
                    tail = "/".join([part for part in raw.split("/") if part][-3:])
                    if tail.count("/") >= 1:
                        searches.append((base_dir or "/", tail))
                        if remote_home and remote_home != base_dir:
                            searches.append((remote_home, tail))
            else:
                searches = [(item, raw) for item in bases if item][:2]
                if remote_home and remote_home not in [a for a, _ in searches]:
                    searches.append((remote_home, raw))
            if not found and any(suffix.count("/") >= 1 for _anchor, suffix in searches):
                for anchor, suffix in searches:
                    if suffix.count("/") < 1:
                        continue
                    hits = await asyncio.to_thread(transport.find_suffix, anchor, suffix, 8 if anchor == remote_home else 4)
                    if not hits:
                        continue
                    best = hits[0]
                    folder = os.path.dirname(best) or "."
                    kind = "dir" if os.path.isdir(best) else "file"
                    try:
                        stat = await asyncio.to_thread(transport.list_files, folder, True, 5000)
                        entry = next((e for e in (stat.get("entries") or [])
                                      if e.get("name") == os.path.basename(best)), None)
                    except (TmuxError, RuntimeError, OSError, ValueError,
                            file_browser.FileBrowserError):
                        entry = None
                    answer = {"path": best, "name": os.path.basename(best.rstrip("/")), "exists": True,
                            "kind": (entry or {}).get("type") or kind,
                            "size": (entry or {}).get("size") or 0,
                            "mtime": (entry or {}).get("mtime") or 0,
                            "parent": folder, "offset": 0, "via": "search",
                            "relative": os.path.relpath(best, base or ".")}
                    remember_stat(cache_key, answer)
                    return answer
            if not found:
                wanted = candidates[0]
                name = os.path.basename(wanted.rstrip("/"))
                answer = {"path": wanted, "name": name, "exists": False, "kind": None,
                          "size": 0, "mtime": 0,
                          "parent": os.path.dirname(wanted.rstrip("/")) or wanted, "offset": 0,
                          "via": "none"}
                remember_stat(cache_key, answer)
                return answer
            wanted, parent, entry, index = found
        except HTTPException:
            raise
        except (TmuxError, RuntimeError, OSError, ValueError, file_browser.FileBrowserError) as exc:
            raise HTTPException(status_code=503, detail=str(exc)) from exc
        answer = {"path": wanted, "name": os.path.basename(wanted.rstrip("/")), "exists": True,
                  "kind": entry.get("type"), "size": entry.get("size") or 0,
                  "mtime": entry.get("mtime") or 0, "parent": parent, "offset": index,
                  "via": "direct" if index == 0 else "base"}
        remember_stat(cache_key, answer)
        return answer

    thumb_pending: set[str] = set()

    def thumb_cache_path(path: str, size: int) -> Path:
        import hashlib
        key = hashlib.sha1(f"{path}|{size}".encode()).hexdigest()[:20]
        return Path(os.path.expanduser("~/.cache/tmuxweb/thumbs")) / f"{key}.jpg"

    def queue_remote_thumb(transport, path: str, size: int, name: str) -> None:
        """后台缩一张，别让第一张预览等几十秒（先把原图给浏览器，下次就快了）。"""
        target = thumb_cache_path(path, size)
        if target.is_file() or str(target) in thumb_pending:
            return
        thumb_pending.add(str(target))

        def work():
            try:
                remote_thumb(transport, path, size, name)
            finally:
                thumb_pending.discard(str(target))

        threading.Thread(target=work, daemon=True).start()

    # ---- 远端媒体代理 -------------------------------------------------------
    # 第三方视频链接（openlist/alist、对象存储签名链接）经常是
    # `Content-Type: application/octet-stream` + `Content-Disposition: attachment`，
    # 浏览器直接拿 <video> 播会报 MEDIA_ERR_SRC_NOT_SUPPORTED —— 看着就是"预览框空着"。
    # 这里代取一次，把类型改对、去掉 attachment、原样转发 Range，浏览器才能拖进度条。
    MEDIA_TYPES = {
        ".mp4": "video/mp4", ".m4v": "video/x-m4v", ".mov": "video/quicktime",
        ".webm": "video/webm", ".mkv": "video/x-matroska", ".ogv": "video/ogg",
        ".ogg": "video/ogg", ".mp3": "audio/mpeg", ".m4a": "audio/mp4",
        ".wav": "audio/wav", ".aac": "audio/aac",
    }

    class _NoRedirect(urllib.request.HTTPRedirectHandler):
        def redirect_request(self, req, fp, code, msg, headers, newurl):
            return None

    MEDIA_OPENER = urllib.request.build_opener(_NoRedirect())

    def media_type_for(url: str) -> str:
        path = urllib.parse.urlsplit(url).path.lower()
        for suffix, kind in MEDIA_TYPES.items():
            if path.endswith(suffix):
                return kind
        return ""

    def url_is_fetchable(url: str) -> bool:
        """只放行公网 http(s)：代理不能变成打内网/读本地文件的后门。"""
        try:
            parts = urllib.parse.urlsplit(url)
        except ValueError:
            return False
        if parts.scheme not in ("http", "https") or not parts.hostname:
            return False
        if parts.username or parts.password:
            return False
        host = parts.hostname
        try:
            infos = socket.getaddrinfo(host, None)
        except socket.gaierror:
            return False
        for info in infos:
            try:
                address = ipaddress.ip_address(info[4][0])
            except ValueError:
                return False
            if (address.is_private or address.is_loopback or address.is_link_local
                    or address.is_multicast or address.is_reserved or address.is_unspecified):
                return False
        return True

    MEDIA_CHUNK = 1048576          # 一次最多代取 1MB，metadata + 首帧够了

    def media_range_header(header: str) -> str:
        """把开放式 Range（`bytes=0-`）收成有界的一段，别为了取一帧把整段视频拉下来。"""
        match = re.match(r"^bytes=(\d+)-$", header.strip())
        if not match:
            return header
        start = int(match.group(1))
        return f"bytes={start}-{start + MEDIA_CHUNK - 1}"

    def open_media(url: str, range_header: str):
        """跟着重定向走，但每一跳都重新校验，最多三跳。"""
        seen = url
        for _hop in range(4):
            if not url_is_fetchable(seen):
                raise RuntimeError("这个地址不允许代理")
            request_headers = {"User-Agent": "TmuxWeb-Media/1.0", "Accept": "*/*"}
            if range_header:
                request_headers["Range"] = range_header
            request = urllib.request.Request(seen, headers=request_headers)
            try:
                return MEDIA_OPENER.open(request, timeout=20)
            except urllib.error.HTTPError as error:
                if error.code in (301, 302, 303, 307, 308):
                    target = (error.headers or {}).get("Location")
                    if not target:
                        raise RuntimeError("重定向没有目标地址") from error
                    seen = urllib.parse.urljoin(seen, target)
                    continue
                raise
        raise RuntimeError("重定向太多次")

    def parse_byte_range(header: str, size: int | None):
        """`bytes=start-end` → (first, last)；不满意就返回 None（当作整份处理）。"""
        match = re.match(r"^bytes=(\d*)-(\d*)$", header)
        if not match or size is None or size <= 0:
            return None
        start, end = match.group(1), match.group(2)
        if not start and not end:
            return None
        if not start:                     # 末尾 N 字节
            length = min(int(end), size)
            return size - length, size - 1
        first = int(start)
        last = int(end) if end else size - 1
        if first >= size:
            return None
        return first, min(last, size - 1)

    def remote_thumb(transport, path: str, size: int, name: str) -> str | None:
        """给远端图片在本地缩一张 320px 的缓存图；做不到就返回 None（照旧发原图）。"""
        if size <= 0 or size > 30 * 1024 * 1024:
            return None
        import subprocess as sp
        import tempfile
        target = thumb_cache_path(path, size)
        cache_dir = target.parent
        if target.is_file():
            return str(target)
        try:
            cache_dir.mkdir(parents=True, exist_ok=True)
            with tempfile.NamedTemporaryFile(suffix=os.path.splitext(name)[1] or ".img", delete=False) as handle:
                source = handle.name
                for chunk in transport.stream_file(path, size, 65536):
                    handle.write(chunk)
            try:
                sp.run(["ffmpeg", "-y", "-loglevel", "error", "-i", source,
                        "-vf", "scale='min(320,iw)':-2", "-frames:v", "1", str(target)],
                       capture_output=True, timeout=60, check=True)
            finally:
                try:
                    os.unlink(source)
                except OSError:
                    pass
            return str(target) if target.is_file() else None
        except (OSError, ValueError, sp.SubprocessError, RuntimeError):
            return None

    @app.get("/api/panes/{pane_id}/uploads/{name}")
    async def pane_upload_file(request: Request, pane_id: str, name: str, thumb: int = 0):
        """Serve a file that was uploaded through the composer.

        Chat bubbles only carry the file name (``user uploaded file “a.png”``), and
        the path at send time is not known any more, so look in the places an
        upload can land: ``<pane cwd>/upload_files/<name>`` first, then the cwd
        itself. Names are single segments, so ``..`` cannot escape.
        """
        require_auth(request)
        if not name or "/" in name or "\\" in name or name.startswith("."):
            raise HTTPException(status_code=404, detail="not found")
        try:
            pane = await asyncio.to_thread(pane_or_404, pane_id)
        except HTTPException:
            raise
        base = (pane.get("path") or "").rstrip("/")
        shots = os.path.join(base, "upload_files") if base else ""
        candidates = []
        if thumb:
            # 气泡里的预览只要一张 320px 的小图：原图动辄几 MB、解码几十 MB，
            # 十几张就能把浏览器拖垮。composer 上传时顺手存了一份 sidecar。
            stem = os.path.splitext(name)[0]
            if shots:
                candidates.append(os.path.join(shots, ".thumbs", stem + ".jpg"))
        if shots:
            candidates.append(os.path.join(shots, name))
        if base:
            candidates.append(os.path.join(base, name))

        # 远端 pane（SSH / 子节点）的文件不在本机磁盘上：必须通过它的 transport 去看，
        # 以前这里用 os.path.isfile 只查了服务器本地，远端预览一律 404「图片已不在这里」。
        transport, _actual, _pane = await file_target(pane_id)
        remote = getattr(transport, "stream_file", None) is not None
        headers = {"Cache-Control": "private, max-age=86400",
                   "X-Content-Type-Options": "nosniff"}
        for candidate in candidates:
            media_type = mimetypes.guess_type(candidate)[0] or "application/octet-stream"
            if not remote:
                if os.path.isfile(candidate):
                    return FileResponse(candidate, media_type=media_type, headers=headers)
                continue
            try:
                size = await asyncio.to_thread(transport.file_size, candidate)
            except (RuntimeError, OSError, ValueError):
                size = None
            if size is None:
                continue
            if thumb and name.lower().endswith((".png", ".jpeg", ".jpg", ".webp", ".gif", ".bmp")):
                # 远端没有 sidecar（对端不一定装了 ffmpeg）：这边缩一次并缓存。
                # 命中的话立刻给小图；没命中就先把原图发过去、后台慢慢缩，
                # 不让第一张预览卡几十秒。
                cache_file = thumb_cache_path(candidate, size)
                if cache_file.is_file():
                    return FileResponse(str(cache_file), media_type="image/jpeg", headers=headers)
                queue_remote_thumb(transport, candidate, size, name)

            def relay(path=candidate, limit=size):
                for chunk in transport.stream_file(path, limit, 65536):
                    yield chunk
            return StreamingResponse(relay(), media_type=media_type, headers=headers)
        raise HTTPException(status_code=404, detail="not found")

    @app.get("/api/panes/{pane_id}/files/raw")
    async def raw_pane_file(request: Request, pane_id: str, path: str):
        """Serve a file inline so markdown links to local paths can be opened.

        Only text/images/PDF are previewed; anything else is still safe to show
        because the response is inert (no scripts run from this origin).
        """
        require_auth(request)
        if not path:
            raise HTTPException(status_code=422, detail="path is required")
        try:
            transport, _actual, _pane = await file_target(pane_id)
        except HTTPException:
            raise
        except (TmuxError, RuntimeError, OSError, ValueError) as exc:
            raise HTTPException(status_code=503, detail=str(exc)) from exc
        name = os.path.basename(path.rstrip("/")) or "file"
        media_type = mimetypes.guess_type(name)[0] or "application/octet-stream"
        inline_types = ("text/", "image/", "video/", "audio/", "application/pdf", "application/json")
        inline = media_type.startswith(inline_types)
        headers = {
            "Cache-Control": "no-store",
            "X-Content-Type-Options": "nosniff",
            "Content-Security-Policy": "sandbox; default-src 'none'; img-src data:; style-src 'unsafe-inline'",
        }
        if inline:
            headers["Content-Disposition"] = "inline; filename*=UTF-8''" + quote(name, safe="")
        else:
            headers["Content-Disposition"] = "attachment; filename*=UTF-8''" + quote(name, safe="")
        # 和 /files/download 一样走流式：本地和远端都不再整包读进内存，慢链路
        # 上浏览器可以边下边看，而不是等整个文件读完才开始。先在线程里预取
        # 一块：文件不存在之类的错误要在返回响应前抛出来（404/503），而不是
        # 在流式回传中途变成一次无从映射的 500。
        stream_file = getattr(transport, "stream_file", None)
        if stream_file is not None:
            try:
                size = await asyncio.to_thread(transport.file_size, path)
            except (RuntimeError, OSError, ValueError):
                size = None
            # 视频拖动进度条要 Range：远端按区间读，别让浏览器先下完整个文件
            stream_range = getattr(transport, "stream_range", None)
            parsed = parse_byte_range((request.headers.get("range") or "").strip(), size) \
                if (stream_range and size) else None
            if parsed and size:
                first, last = parsed
                headers["Content-Range"] = f"bytes {first}-{last}/{size}"
                headers["Accept-Ranges"] = "bytes"
                headers["Content-Length"] = str(last - first + 1)

                def relay_slice(start=first, length=last - first + 1):
                    for chunk in stream_range(path, start, length):
                        yield chunk
                return StreamingResponse(relay_slice(), status_code=206,
                                         media_type=media_type, headers=headers)
            if size:
                headers["Content-Length"] = str(size)
            chunks = stream_file(path, download_limit, idle_timeout=download_idle)

            def _prime():
                iterator = iter(chunks)
                try:
                    return iterator, next(iterator)
                except StopIteration:
                    return iterator, None

            try:
                stream, head = await asyncio.to_thread(_prime)
            except (TmuxError, RuntimeError, OSError, ValueError) as exc:
                close = getattr(chunks, "close", None)
                if close:
                    close()
                message = str(exc)
                if "not a file" in message or "no such file" in message.lower():
                    raise HTTPException(status_code=404, detail=message) from exc
                raise HTTPException(status_code=503, detail=message) from exc

            def relay():
                try:
                    if head is not None:
                        yield head
                    yield from stream
                finally:
                    close = getattr(chunks, "close", None)
                    if close:
                        close()

            return StreamingResponse(relay(), media_type=media_type, headers=headers)
        try:
            payload = await asyncio.to_thread(transport.download_file, path, download_limit)
        except HTTPException:
            raise
        except (TmuxError, RuntimeError, OSError, ValueError) as exc:
            message = str(exc)
            if "not a file" in message or "no such file" in message.lower():
                raise HTTPException(status_code=404, detail=message) from exc
            raise HTTPException(status_code=503, detail=message) from exc
        headers["Content-Length"] = str(len(payload))
        return Response(content=payload, media_type=media_type, headers=headers)

    async def download_response(pane_id: str, path: str):
        """下载一个 pane 文件；普通路由和票据路由 (/t/download) 共用。"""
        if not path:
            raise HTTPException(status_code=422, detail="path is required")
        try:
            transport, _actual, _pane = await file_target(pane_id)
        except HTTPException:
            raise
        except (TmuxError, RuntimeError, OSError, ValueError) as exc:
            raise HTTPException(status_code=503, detail=str(exc)) from exc
        name = os.path.basename(path.rstrip("/")) or "download"
        media_type = mimetypes.guess_type(name)[0] or "application/octet-stream"
        headers = {
            "Content-Disposition": "attachment; filename*=UTF-8''" + quote(name, safe=""),
            "Cache-Control": "no-store",
        }
        # 远端主机（尤其家用上行只有几十 KB/s）走流式：固定超时会把"慢"误判成失败
        stream_file = getattr(transport, "stream_file", None)
        if stream_file is not None:
            try:
                size = await asyncio.to_thread(transport.file_size, path)
            except (RuntimeError, OSError, ValueError):
                size = None
            if size:
                headers["Content-Length"] = str(size)
            chunks = stream_file(path, download_limit, idle_timeout=download_idle)

            def _prime():
                iterator = iter(chunks)
                try:
                    return iterator, next(iterator)
                except StopIteration:
                    return iterator, None

            try:
                stream, head = await asyncio.to_thread(_prime)
            except (TmuxError, RuntimeError, OSError, ValueError) as exc:
                close = getattr(chunks, "close", None)
                if close:
                    close()
                raise HTTPException(status_code=503, detail=str(exc)) from exc

            def relay():
                try:
                    if head is not None:
                        yield head
                    yield from stream
                finally:
                    close = getattr(chunks, "close", None)
                    if close:
                        close()

            return StreamingResponse(relay(), media_type=media_type, headers=headers)
        try:
            payload = await asyncio.to_thread(transport.download_file, path, download_limit)
        except (TmuxError, RuntimeError, OSError, ValueError) as exc:
            raise HTTPException(status_code=503, detail=str(exc)) from exc
        headers["Content-Length"] = str(len(payload))
        return Response(content=payload, media_type=media_type, headers=headers)

    @app.get("/api/panes/{pane_id}/files/download")
    async def download_pane_file(request: Request, pane_id: str, path: str):
        require_auth(request)
        if not path:
            raise HTTPException(status_code=422, detail="path is required")
        return await download_response(pane_id, path)

    async def zip_response(pane_id: str, wanted: list[str], base: str = "") -> Response:
        """把选中的路径打成一个 zip；普通路由和票据路由 (/t/zip) 共用。"""
        wanted = [item for item in wanted if item and item.strip()]
        if not wanted:
            raise HTTPException(status_code=422, detail="select at least one file")
        if len(wanted) > 1000:
            raise HTTPException(status_code=422, detail="too many paths selected")
        try:
            transport, _actual, pane = await file_target(pane_id)
            directory = base or pane.get("path") or "."
            blob = await asyncio.to_thread(transport.zip_files, wanted, directory, zip_limit, zip_max_files)
        except HTTPException:
            raise
        except (TmuxError, RuntimeError, OSError, ValueError, file_browser.FileBrowserError) as exc:
            raise HTTPException(status_code=503, detail=str(exc)) from exc
        name = (os.path.basename(str(directory).rstrip("/")) or "files") + ".zip"
        return Response(
            content=blob,
            media_type="application/zip",
            headers={
                "Content-Disposition": "attachment; filename*=UTF-8''" + quote(name, safe=""),
                "Content-Length": str(len(blob)),
                "Cache-Control": "no-store",
            },
        )

    @app.post("/api/panes/{pane_id}/files/zip")
    async def zip_pane_files(request: Request, pane_id: str, payload: ZipRequest):
        require_auth(request)
        return await zip_response(pane_id, list(payload.paths or []), payload.base or "")

    async def upload_response(pane_id: str, name: str, dir: str, offset: int, total: int,
                            token: str, body: bytes, *, pinned=None):
        """写一个 pane 文件（可分块）；普通路由和票据路由 (/t/upload) 共用。"""
        """Write a file, optionally one chunk at a time.

        Chunked mode (``total`` > 0) appends into a ``.part`` file and renames it
        when the last byte lands, so a dropped connection loses one chunk instead
        of the whole upload - and no request is ever large enough for Cloudflare's
        100 MB body limit.  ``offset`` may come back as 409 with the size the far
        side actually has, which is how a resumed upload finds its place.
        """
        if not name or name in {".", ".."} or "/" in name or "\\" in name or "\x00" in name:
            raise HTTPException(status_code=422, detail="invalid file name")
        if token and (len(token) > 64 or not all(ch.isalnum() or ch in "-_" for ch in token)):
            raise HTTPException(status_code=422, detail="invalid upload token")
        try:
            transport, _actual, pane = pinned or await file_target(pane_id)
            directory = dir or pane.get("path") or "."
            if len(body) > upload_limit:
                raise HTTPException(status_code=413,
                                    detail=f"file exceeds the upload limit of {upload_limit} bytes")
            if total == 0 and len(body) > single_shot_upload_max:
                raise HTTPException(status_code=413,
                                    detail="use chunked upload (total/offset/token) for files over 4 MB")
            target = os.path.join(directory, name)
            if total > 0:
                if total > upload_limit:
                    raise HTTPException(status_code=413,
                                        detail=f"file exceeds the upload limit of {upload_limit} bytes")
                part = os.path.join(directory, f".{token or 'upload'}-{name}.part")
                try:
                    if isinstance(transport, federation.FedTransport):
                        written = await asyncio.to_thread(transport.upload_chunk, part, body, offset, total)
                    else:
                        written = await asyncio.to_thread(transport.upload_chunk, part, body, offset)
                except UploadOffsetMismatch as exc:
                    # 头部 + body 都给：客户端从哪边读都行
                    return JSONResponse(status_code=409,
                                        content={"detail": "upload offset mismatch", "offset": exc.offset},
                                        headers={"X-Upload-Offset": str(exc.offset)})
                if written >= total:
                    await asyncio.to_thread(transport.finish_upload, part, target)
                    return {"status": "uploaded", "path": target, "size": written}
                return {"status": "partial", "path": target, "offset": written, "size": total}
            await asyncio.to_thread(transport.upload_file, target, body)
        except federation.FederationAccessError as exc:
            raise HTTPException(403, "子节点未授权文件上传") from exc
        except federation.FederationError as exc:
            raise HTTPException(503, "子节点文件上传失败") from exc
        except HTTPException:
            raise
        except (TmuxError, RuntimeError, OSError, ValueError) as exc:
            raise HTTPException(status_code=503, detail=str(exc)) from exc
        return {"status": "uploaded", "path": target, "size": len(body)}

    @app.put("/api/panes/{pane_id}/files/upload")
    async def upload_pane_file(request: Request, pane_id: str, name: str, dir: str = "",
                               offset: int = 0, total: int = 0, token: str = ""):
        require_auth(request)
        return await upload_response(pane_id, name, dir, offset, total, token, await request.body())

    # ---- 直连传输（票据代替 cookie）-----------------------------------------
    #
    # 用户永远只记得住公网那一个域名，所以页面照旧从 Cloudflare 加载；只有文件
    # 字节在"用户在局域网/tailnet 里"时改走直连源站。直连源站是另一个 host，
    # 读不到会话 cookie，于是用一枚短命票据作为凭据 —— 票据绑定 pane/路径/方向/
    # 大小上限，10 分钟过期，用量也记账。

    def ticket_or_403(token: str, direction: str) -> dict:
        try:
            payload = transfer_tickets.peek(transfer_secret, token)
            if payload.get("d") != direction:
                raise transfer_tickets.TicketError("ticket is for another direction")
            transfer_ledger.spent(payload)
        except transfer_tickets.TicketError as exc:
            raise HTTPException(status_code=403, detail=str(exc)) from exc
        return payload

    @app.get("/t/ping")
    async def transfer_ping():
        """探测用：只回答"这里是不是 TmuxWeb"，不带任何用户信息、不需要鉴权。"""
        return Response(content='{"tmuxweb":true}', media_type="application/json",
                        headers={"Cache-Control": "no-store"})

    @app.post("/api/transfer/ticket")
    async def mint_transfer_ticket(request: Request, payload: TransferTicketRequest):
        """给直连源站签一张传输票据；只有已登录的控制台会话能签。"""
        require_auth(request)
        direction = (payload.direction or "down").strip().lower()
        if direction not in {"down", "up", "zip"}:
            raise HTTPException(status_code=422, detail="direction must be down, up or zip")
        if not payload.pane or (direction != "zip" and not payload.path):
            raise HTTPException(status_code=422, detail="pane and path are required")
        if direction == "zip" and not (payload.paths or []):
            raise HTTPException(status_code=422, detail="paths is required for a zip")
        if direction == "up" and payload.size <= 0:
            raise HTTPException(status_code=422, detail="size is required for an upload")
        if payload.size > upload_limit:
            raise HTTPException(status_code=413,
                                detail=f"file exceeds the upload limit of {upload_limit} bytes")
        ticket = transfer_tickets.mint(
            transfer_secret, pane=payload.pane, path=payload.path or "", direction=direction,
            max_bytes=int(payload.size), name=payload.name,
            # 上传不限次数：块大小是自适应的，事先估出来的块数一定不准
            uses=-1 if direction == "up" else 0,
            paths=list(payload.paths or []),
        )
        return ticket

    @app.get("/t/zip")
    async def transfer_zip(t: str = ""):
        """打包下载走直连源站：票据里带着 pane / 基准目录 / 选中列表。"""
        payload = ticket_or_403(t, "zip")
        return await zip_response(payload["p"], list(payload.get("z") or []), payload.get("f") or "")

    @app.get("/t/download")
    async def transfer_download(t: str = ""):
        payload = ticket_or_403(t, "down")
        return await download_response(payload["p"], payload["f"])

    @app.put("/t/upload")
    async def transfer_upload(request: Request, t: str = "", name: str = "", dir: str = "",
                              offset: int = 0, total: int = 0, token: str = ""):
        payload = ticket_or_403(t, "up")
        if name and name != payload.get("n"):
            raise HTTPException(status_code=403, detail="ticket is for another file")
        if total and payload.get("m") and int(total) > int(payload["m"]):
            raise HTTPException(status_code=403, detail="ticket is for a smaller file")
        return await upload_response(payload["p"], payload.get("n") or name, dir, offset, total,
                                     token, await request.body())

    @app.delete("/api/panes/{pane_id}/files/upload")
    async def delete_pane_upload(request: Request, pane_id: str, name: str, dir: str = ""):
        """删掉聊天里刚上传的附件（只允许 upload_files 目录下的单层文件名）。"""
        require_auth(request)
        if not name or name in {".", ".."} or "/" in name or "\\" in name or "\x00" in name:
            raise HTTPException(status_code=422, detail="invalid file name")
        if os.path.basename(dir.rstrip("/")) != "upload_files":
            raise HTTPException(status_code=422, detail="only files in upload_files can be removed here")
        try:
            transport, _actual, _pane = await file_target(pane_id)
            target = os.path.join(dir, name)
            await asyncio.to_thread(transport.delete_file, target)
        except HTTPException:
            raise
        except (TmuxError, RuntimeError, OSError, ValueError) as exc:
            raise HTTPException(status_code=503, detail=str(exc)) from exc
        return {"status": "deleted", "path": target}

    @app.post("/api/panes/{pane_id}/files/rename")
    async def rename_pane_file(request: Request, pane_id: str, payload: FileRenameRequest):
        """Rename one entry inside its own directory (no moves, never overwrites)."""
        require_auth(request)
        try:
            source = guard_panel_path(payload.path)
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        name = payload.name.strip()
        if not name or name in {".", ".."} or "/" in name or "\\" in name or "\x00" in name:
            raise HTTPException(status_code=422, detail="invalid file name")
        try:
            transport, _actual, _pane = await file_target(pane_id)
            target = await asyncio.to_thread(transport.rename_path, source, name)
        except HTTPException:
            raise
        except (TmuxError, RuntimeError, OSError, ValueError) as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        return {"status": "renamed", "path": target, "name": name}

    @app.post("/api/panes/{pane_id}/files/delete")
    async def delete_pane_files(request: Request, pane_id: str, payload: FileDeleteRequest):
        """Delete selected entries; a non-empty directory needs ``recursive``."""
        require_auth(request)
        wanted: list[str] = []
        for raw in payload.paths:
            try:
                wanted.append(guard_panel_path(raw))
            except ValueError as exc:
                raise HTTPException(status_code=422, detail=str(exc)) from exc
        try:
            transport, _actual, _pane = await file_target(pane_id)
        except HTTPException:
            raise
        except (TmuxError, RuntimeError, OSError, ValueError) as exc:
            raise HTTPException(status_code=503, detail=str(exc)) from exc
        deleted: list[str] = []
        failed: list[dict] = []
        for target in wanted:
            try:
                await asyncio.to_thread(transport.delete_path, target, payload.recursive)
                deleted.append(target)
            except (TmuxError, RuntimeError, OSError, ValueError) as exc:
                failed.append({"path": target, "error": str(exc)})
        if not deleted and failed:
            raise HTTPException(status_code=409, detail=failed[0]["error"])
        return {"status": "deleted" if not failed else "partial",
                "deleted": deleted, "failed": failed}

    def host_label(pane_id: str) -> str:
        try:
            host_id, _ = split_pane_ref(pane_id)
        except ValueError:
            return ""
        if host_id == "localhost":
            return "localhost"
        try:
            return remote_hosts.get_host(host_id).get("name") or host_id
        except KeyError:
            return host_id

    def default_card_title(pane: dict, host_name: str) -> str:
        """session · window:name · host — the pane title is often just the hostname."""
        session = pane.get("session") or ""
        window = pane.get("window") or ""
        window_name = pane.get("window_name") or ""
        window_label = f"{window}: {window_name}" if window and window_name else (window or window_name)
        parts = [part for part in (session, window_label, host_name) if part]
        return " · ".join(parts)

    def home_entry_skeleton(row: dict) -> dict:
        """What a card can say before any live read: no tmux, no SSH, no I/O."""
        pane_id = str(row.get("pane_id") or "")
        host_id = pane_id.split("~", 1)[0] if "~" in pane_id else "localhost"
        custom_title = row.get("title") or ""
        try:
            host_name = host_id if host_id == "localhost" else (remote_hosts.get_host(host_id)["name"] or host_id)
        except (KeyError, RuntimeError, OSError, ValueError):
            host_name = host_id
        return {"pane": pane_id, "note": row.get("note") or "", "status": "unknown", "provider": None,
                "title": custom_title, "default_title": custom_title or pane_id,
                "custom_title": custom_title != "", "pane_title": "", "path": "", "session": "",
                "window": "", "host": host_name, "command": "", "preview": None, "agent_preview": None,
                "waiting": False, "favorite": True, "pending": True}

    def home_entry(pane_id: str, note: str = "", custom_title: str = "",
                   snapshot_pane: dict | None = None, snapshot_says_gone: bool = False) -> dict:
        """Everything a Home card needs about one pane; failures degrade to offline.

        The pane's existence comes from the /api/hosts snapshot, not a live
        ``list_panes`` per card (one SSH round trip each, 15s timeout on a hung
        host): ``snapshot_pane`` carries the metadata, and only the screen
        (``relay.inspect``) and the transcript are still read live. When the
        snapshot lists the host but not the pane, ``snapshot_says_gone`` answers
        offline at once — no thread, no SSH — and the caller restores the last
        preview from the entry cache. A pane the snapshot still lists but whose
        live read fails reads ``unknown`` with no preview until the snapshot
        refreshes and drops it. With no snapshot at all (cold start) or an
        unlisted host, ``snapshot_pane`` is None and the old live ``pane_or_404``
        path still runs. Localhost is the exception: a local list_panes is
        milliseconds, so localhost favourites always take the live path and
        read offline at once when the pane closes.
        """
        entry: dict = {"pane": pane_id, "note": note, "status": "offline", "provider": None,
                       "title": custom_title, "default_title": "", "custom_title": custom_title != "",
                       "pane_title": "", "path": "", "session": "", "window": "", "host": "",
                       "command": "", "preview": None, "agent_preview": None,
                       "waiting": False, "favorite": True}
        if snapshot_says_gone:
            return entry
        try:
            if snapshot_pane is not None:
                # a copy: the snapshot dict is shared with /api/hosts readers
                pane = dict(snapshot_pane)
            else:
                pane = pane_or_404(pane_id)
            transport, actual_pane_id = pane_transport(pane_id)
        except HTTPException:
            return entry
        provider = pane.get("provider") or transcript_reader.provider_for_command(pane.get("command"))
        host_name = host_label(pane_id)
        entry.update({"provider": provider, "pane_title": pane.get("title") or "",
                      "path": pane.get("path") or "", "session": pane.get("session") or "",
                      "window": pane.get("target") or "", "command": pane.get("command") or "",
                      "host": host_name})
        entry["default_title"] = default_card_title(pane, host_name) or (pane.get("title") or pane_id)
        if not custom_title:
            entry["title"] = entry["default_title"]
        try:
            entry["status"] = relay.inspect(transport, actual_pane_id, provider, lines=30, pane=pane)["status"]
        except (RuntimeError, OSError, ValueError):
            entry["status"] = "unknown"
        if not provider:
            return entry
        try:
            data = transport.transcript(actual_pane_id, 4, pane=pane)
        except (RuntimeError, OSError, ValueError, transcript_reader.TranscriptError):
            return entry
        messages = data.get("messages") or []
        for message in reversed(messages):
            text = " ".join((message.get("text") or "").split())
            if text:
                entry["preview"] = {"role": message.get("role") or "", "text": text[:400],
                                    "timestamp": message.get("timestamp")}
                break
        # the hover card shows the last *agent* turn, so a trailing user prompt
        # (or a queued one) does not hide what the agent actually said
        for message in reversed(messages):
            role = (message.get("role") or "").lower()
            text = (message.get("text") or "").strip()
            if role == "user" or not text:
                continue
            entry["agent_preview"] = {
                "role": role,
                "text": text[:AGENT_PREVIEW_CHARS],
                "truncated": len(text) > AGENT_PREVIEW_CHARS,
                "timestamp": message.get("timestamp"),
            }
            break
        try:
            entry["waiting"] = bool(with_waiting_hint(
                data, pane if "~" not in pane_id else None).get("waiting"))
        except (RuntimeError, ValueError):
            entry["waiting"] = False
        # the provider's own transcript knows whether a turn is running; the screen
        # heuristic can be fooled by status bars ("K3.1 Pro thinking: high")
        entry["status"] = "busy" if entry["waiting"] else "idle"
        entry["status_source"] = "transcript"
        # ...and the sweep already asked each session file directly: that verdict wins
        # over a transcript read that may be a page behind
        with pane_state_lock:
            swept = list(pane_state_cache["states"])
        for state in swept:
            if state.get("id") == pane_id and state.get("status_source") == "session" \
                    and state.get("status") in ("busy", "idle"):
                entry["status"] = state["status"]
                entry["status_source"] = "session"
                break
        return entry

    # A card's live half (status + last message) costs one SSH round trip per pane,
    # which is seconds on a remote host. Entries are cached and the request waits at
    # most HOME_ENTRY_BUDGET before answering with placeholders; the slow thread
    # keeps running and fills the cache for the next poll.
    HOME_ENTRY_CACHE: dict[str, tuple[float, dict]] = {}
    HOME_ENTRY_TTL = float(os.environ.get("TMUX_WEB_HOME_ENTRY_SECONDS", "25"))
    HOME_ENTRY_BUDGET = float(os.environ.get("TMUX_WEB_HOME_BUDGET_SECONDS", "1.2"))

    def remember_home_entry(pane_id: str, entry: dict) -> None:
        # a failed read (unknown/offline, no preview) is retried soon instead of
        # being trusted for the full TTL — except an unknown entry never enters
        # the cache at all: it is not a last known answer, and remembering it
        # would overwrite the previous good entry's preview, so a pane that
        # closes (unknown while the snapshot still lists it, offline once the
        # snapshot drops it) would come back offline with no preview to restore
        if entry.get("status") == "unknown":
            return
        ttl = HOME_ENTRY_TTL if (entry.get("preview") or entry.get("status") in ("busy", "idle")) else 5.0
        HOME_ENTRY_CACHE[pane_id] = (time.time(), entry, ttl)
        if len(HOME_ENTRY_CACHE) > 200:  # bounded
            oldest = min(HOME_ENTRY_CACHE, key=lambda key: HOME_ENTRY_CACHE[key][0])
            HOME_ENTRY_CACHE.pop(oldest, None)

    def collect_home_entry(future, pane_id: str) -> None:
        try:
            entry = future.result()
        except Exception:  # noqa: BLE001 - a failed read just leaves the placeholder
            return
        remember_home_entry(pane_id, entry)

    def with_cached_preview(pane_id: str, entry: dict) -> dict:
        """A pane that cannot be read still has a last known answer: keep showing it.

        The cache holds the previous entry (and when it was taken) so a dropped host does not blank
        the card; the client marks it offline and shows how old the cached text is.
        """
        if entry.get("preview") or entry.get("agent_preview"):
            return entry
        hit = HOME_ENTRY_CACHE.get(pane_id)
        if not hit:
            return entry
        previous = hit[1] or {}
        if not (previous.get("preview") or previous.get("agent_preview")):
            return entry
        merged = dict(entry)
        for key in ("preview", "agent_preview", "waiting", "provider"):
            if previous.get(key):
                merged[key] = previous[key]
        merged["cached"] = True
        merged["cached_at"] = hit[0]
        if not merged.get("status"):
            merged["status"] = "offline"
        return merged

    def home_ref(pane):
        # Resolve only existing short handles. Keep historical references readable.
        try:
            return resolve_pane_ref(pane.strip()) if pane.strip() else ""
        except (HTTPException, ValueError, OverflowError):
            return pane.strip()

    async def build_home_payload(activity=False, *, pane="", listing=0) -> dict:
        started = time.time()
        phases: dict[str, float] = {}
        scope = home_ref(pane)
        favorites = await asyncio.to_thread(home.favorites)
        if scope:
            favorites = [r for r in favorites if r["pane_id"] == scope]
        phases["fav"] = time.time() - started
        # The /api/hosts snapshot is the existence check for favourites (see
        # home_entry): titles/hosts come from it too, so build it once here and
        # reuse it for the recent rows below instead of building it twice.
        known: dict[str, dict] = {}
        snapshot_host_ids: set[str] = set()
        for host in (hosts_snapshot["value"] or {}).get("hosts") or []:
            snapshot_host_ids.add(str(host.get("id") or ""))
            for pane in host.get("panes") or []:
                known[pane.get("id")] = {**pane, "host_name": host.get("name") or host.get("id")}
        snapshot_ready = hosts_snapshot["value"] is not None
        loop = asyncio.get_running_loop()
        slots: list = [None] * len(favorites)
        futures: dict = {}
        for index, row in enumerate(favorites):
            pane_id = row["pane_id"]
            hit = HOME_ENTRY_CACHE.get(pane_id)
            if hit and (time.time() - hit[0]) < (hit[2] if len(hit) > 2 else HOME_ENTRY_TTL):
                slots[index] = hit[1]
                continue
            host_id = pane_id.split("~", 1)[0] if "~" in pane_id else "localhost"
            snapshot_pane = known.get(pane_id)
            if host_id == "localhost":
                # A local list_panes is milliseconds: never make a favourite
                # wait out the 30s snapshot TTL for a pane that just closed —
                # the live pane_or_404 check answers at once.
                snapshot_pane = None
            elif snapshot_pane is None and snapshot_ready and host_id in snapshot_host_ids:
                # the snapshot lists the host but not the pane: it is gone.
                # No thread, no SSH — offline at once, last preview restored.
                entry = with_cached_preview(
                    pane_id, home_entry(pane_id, row.get("note") or "", row.get("title") or "",
                                        snapshot_says_gone=True))
                remember_home_entry(pane_id, entry)
                slots[index] = entry
                continue
            future = loop.run_in_executor(None, home_entry, pane_id,
                                          row.get("note") or "", row.get("title") or "",
                                          snapshot_pane)
            futures[future] = index
        wait_t0 = time.time()
        if futures:
            done, _ = await asyncio.wait(futures, timeout=HOME_ENTRY_BUDGET)
            for future in done:
                row = favorites[futures[future]]
                try:
                    entry = future.result()
                except Exception:  # noqa: BLE001
                    entry = None
                if isinstance(entry, dict):
                    if entry.get("status") == "offline":
                        entry = with_cached_preview(row["pane_id"], entry)
                    remember_home_entry(row["pane_id"], entry)
                    slots[futures[future]] = entry
                else:
                    slots[futures[future]] = with_cached_preview(row["pane_id"], home_entry_skeleton(row))
            for future in set(futures) - done:
                row = favorites[futures[future]]
                slots[futures[future]] = with_cached_preview(row["pane_id"], home_entry_skeleton(row))
                future.add_done_callback(lambda fut, pane=row["pane_id"]: collect_home_entry(fut, pane))
        phases["wait"] = time.time() - wait_t0
        cards = await asyncio.to_thread(home.cards, MAX_CARDS if activity else 60)
        phases["cards"] = time.time() - started - sum(phases.values())
        # counters may lag a few seconds; the favourites above are always live
        states = await asyncio.to_thread(pane_states_cached, 0.4, 30.0)
        phases["states"] = time.time() - started - sum(phases.values())
        elapsed = time.time() - started
        (LOGGER.warning if elapsed > 2 else LOGGER.info)(
            "home payload in %.2fs (%d favourites, %d pending; fav %.2fs, wait %.2fs, "
            "cards %.2fs, states %.2fs)", elapsed, len(favorites),
            sum(1 for entry in slots if entry and entry.get("pending")),
            phases["fav"], phases["wait"], phases["cards"], phases["states"])
        busy = sum(1 for state in states if state.get("status") == "busy")
        recent_rows = await asyncio.to_thread(home.recent, 4)
        by_id = {state["id"]: state for state in states}
        recent = []
        for row in recent_rows:
            pane_id = row["pane_id"]
            state = by_id.get(pane_id) or {}
            pane = known.get(pane_id) or {}
            host_id = pane_id.split("~", 1)[0] if "~" in pane_id else "localhost"
            recent.append({
                "pane": pane_id,
                "visited_at": row["visited_at"],
                "title": state.get("title") or pane.get("title") or pane_id,
                "host": state.get("host_name") or pane.get("host_name") or host_id,
                "session": state.get("session") or pane.get("session") or "",
                "window": state.get("window") or pane.get("target") or "",
                "provider": state.get("provider") or "",
                # a visit whose pane is gone should read as offline, not "unknown"
                "status": state.get("status") or ("unknown" if pane else "offline"),
                "online": bool(state or pane),
            })
        extra = {}
        if activity:
            if scope:
                cards = [c for c in cards if home_ref(c["pane_id"]) == scope]
                recent = [r for r in recent if r["pane"] == scope]
            if listing:
                cards = cards[:listing]
                slots = slots[:listing]
            projects = await asyncio.to_thread(home.project_snapshot)
            extra["activity"] = await asyncio.to_thread(
                home_activity.build, cards, projects, by_id, known, favorites, truncate=not listing,
                dismissed=await asyncio.to_thread(home.card_dismissals))
            extra["mcp_calls"] = await asyncio.to_thread(
                home_activity.calls, app.state.relay_jobs.store, external_routes, by_id, scope, listing or 40)
        return {
            **extra,
            "favorites": [entry for entry in slots if isinstance(entry, dict)],
            "recent": recent,
            "cards": cards,
            "stats": {
                "panes": len(states),
                "busy": busy,
                "idle": sum(1 for state in states if state.get("status") == "idle"),
                "favorites": len(favorites),
                "cards": len(cards),
            },
            "generated_at": time.time(),
        }

    @app.get("/api/home")
    async def home_board(request: Request, activity: bool = False, pane: str = "", listing: int = 0):
        require_auth(request)
        return await build_home_payload(activity or bool(listing or pane), pane=pane, listing=max(0, min(listing, 60)))

    @app.get("/api/home/recent")
    async def home_recent(request: Request, limit: int = 8):
        """Recent pane visits plus the pinned ones, for the sidebar's 最近 block.

        Pinned panes come first (newest pin first) and are left out of the recent
        tail so a row never shows up twice; ``favorite`` lets the row render its
        star without a second request.
        """
        require_auth(request)
        rows = await asyncio.to_thread(home.recent, max(1, min(int(limit), 20)))
        pins = await asyncio.to_thread(home.pins)
        favorite_rows = await asyncio.to_thread(home.favorites)
        favorites = {row["pane_id"] for row in favorite_rows}
        titles = {row["pane_id"]: (row.get("title") or "") for row in favorite_rows}
        seen: set[str] = set()
        entries: list[dict] = []
        visits = {row["pane_id"]: row["visited_at"] for row in rows}
        for pin in pins:
            pane = pin["pane_id"]
            seen.add(pane)
            entries.append({
                "pane": pane,
                "label": pin.get("label", ""),
                "pinned": True,
                "favorite": pane in favorites,
                "title": titles.get(pane, ""),
                "visited_at": visits.get(pane, 0),
            })
        for row in rows:
            if row["pane_id"] in seen:
                continue
            entries.append({
                "pane": row["pane_id"],
                "label": "",
                "pinned": False,
                "favorite": row["pane_id"] in favorites,
                "title": titles.get(row["pane_id"], ""),
                "visited_at": row["visited_at"],
            })
        # 侧栏的每一行都带 #N：和会话树、MCP relay 用的是同一套编号
        numbers = await asyncio.to_thread(home.ensure_numbers, [entry["pane"] for entry in entries])
        for entry in entries:
            entry["number"] = numbers.get(entry["pane"])
        return {"recent": entries, "pinned": [pin["pane_id"] for pin in pins]}

    @app.post("/api/home/recent/pin")
    async def pin_home_recent(request: Request, payload: HomePinRequest):
        """Nail a pane to the top of 最近 (or let it go again)."""
        require_auth(request)
        try:
            chat_ref(payload.pane) or split_pane_ref(payload.pane)
        except ValueError as exc:
            raise HTTPException(status_code=422, detail="invalid pane reference") from exc
        if payload.pinned:
            row = await asyncio.to_thread(home.pin, payload.pane, payload.label)
            return {"pane": row["pane_id"], "pinned": True, "label": row["label"]}
        removed = await asyncio.to_thread(home.unpin, payload.pane)
        return {"pane": payload.pane, "pinned": False, "removed": removed}

    @app.patch("/api/home/recent/pin/{pane_id}")
    async def rename_home_pin(request: Request, pane_id: str, payload: HomePinRenameRequest):
        """Give a pinned pane its own name (empty restores the generated one).

        A pane has one name: when it is also on the board the card title is updated
        in the same step, so renaming from the sidebar or from the board stays in step.
        """
        require_auth(request)
        try:
            row = await asyncio.to_thread(home.rename_pin, pane_id, payload.label)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail="pane is not pinned") from exc
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        forget_home_entry(pane_id)
        return {"pane": row["pane_id"], "label": row["label"], "pinned": True}

    @app.post("/api/home/recent", status_code=202)
    async def touch_home_recent(request: Request, payload: HomeRecentRequest):
        """Remember that a pane was opened (called by the console on selection)."""
        require_auth(request)
        try:
            chat_ref(payload.pane) or split_pane_ref(payload.pane)
        except ValueError as exc:
            raise HTTPException(status_code=422, detail="invalid pane reference") from exc
        await asyncio.to_thread(home.touch_recent, payload.pane)
        return {"pane": payload.pane, "status": "recorded"}

    @app.delete("/api/home/recent/{pane_id}")
    async def delete_home_recent(request: Request, pane_id: str):
        require_auth(request)
        await asyncio.to_thread(home.forget_recent, pane_id)
        return {"status": "deleted", "pane": pane_id}

    @app.get("/api/home/favorites")
    async def home_favorites(request: Request):
        require_auth(request)
        rows = await asyncio.to_thread(home.favorites)
        return {"favorites": [row["pane_id"] for row in rows], "notes": {row["pane_id"]: row["note"] for row in rows}}

    def forget_home_entry(pane_id: str) -> None:
        HOME_ENTRY_CACHE.pop(pane_id, None)

    @app.post("/api/home/favorites", status_code=201)
    async def add_home_favorite(request: Request, payload: HomeFavoriteRequest):
        require_auth(request)
        # a well-formed reference is enough: a host that is momentarily
        # unreachable must not stop you from bookmarking its pane
        try:
            split_pane_ref(payload.pane)
        except ValueError as exc:
            raise HTTPException(status_code=422, detail="invalid pane reference") from exc
        try:
            row = await asyncio.to_thread(home.add_favorite, payload.pane, payload.note, payload.title)
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        forget_home_entry(payload.pane)
        return {"pane": row["pane_id"], "note": row["note"], "title": row.get("title", ""), "favorite": True}

    @app.patch("/api/home/favorites/{pane_id}")
    async def rename_home_favorite(request: Request, pane_id: str, payload: HomeFavoriteTitleRequest):
        """Rename a card; an empty title restores the generated one."""
        require_auth(request)
        try:
            row = await asyncio.to_thread(home.set_favorite_title, pane_id, payload.title)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail="pane is not on the board") from exc
        forget_home_entry(pane_id)
        return {"pane": row["pane_id"], "title": row.get("title", ""), "favorite": True}

    @app.delete("/api/home/favorites/{pane_id}")
    async def remove_home_favorite(request: Request, pane_id: str):
        require_auth(request)
        removed = await asyncio.to_thread(home.remove_favorite, pane_id)
        return {"pane": pane_id, "favorite": False, "removed": removed}

    # Conversations are the slow half of a search (one transcript read per agent
    # pane), so parsed messages are cached briefly and the scan has a deadline.
    SEARCH_MESSAGE_CACHE: dict[str, tuple[float, list[dict]]] = {}
    SEARCH_MESSAGE_TTL = float(os.environ.get("TMUX_WEB_SEARCH_CACHE_SECONDS", "25"))
    SEARCH_BUDGET = float(os.environ.get("TMUX_WEB_SEARCH_BUDGET_SECONDS", "4"))
    def search_transport(host_id: str):
        """A transport for one host without listing every pane on every host."""
        if host_id in ("", "localhost"):
            return tmux
        try:
            host = remote_hosts.get_host(host_id, include_credential=True)
        except KeyError:
            return None
        return runner_for(host)

    # Conversations are the slow half of a search (one transcript read per agent
    # pane), so parsed messages are cached briefly and the scan has a deadline.
    SEARCH_MESSAGE_CACHE: dict[str, tuple[float, list[dict]]] = {}
    SEARCH_MESSAGE_TTL = float(os.environ.get("TMUX_WEB_SEARCH_CACHE_SECONDS", "25"))
    SEARCH_BUDGET = float(os.environ.get("TMUX_WEB_SEARCH_BUDGET_SECONDS", "4"))
    def cached_transcript_messages(state: dict, transport, deadline: float) -> list[dict] | None:
        pane_id = state["id"]
        now = time.time()
        hit = SEARCH_MESSAGE_CACHE.get(pane_id)
        if hit and (now - hit[0]) < SEARCH_MESSAGE_TTL:
            return hit[1]
        if now > deadline or transport is None:
            return None
        try:
            data = transport.transcript(state.get("pane_id") or pane_id, 120)
        except (RuntimeError, OSError, ValueError, transcript_reader.TranscriptError):
            return None
        messages = data.get("messages") or []
        SEARCH_MESSAGE_CACHE[pane_id] = (now, messages)
        if len(SEARCH_MESSAGE_CACHE) > 80:  # bounded: drop the oldest entry
            oldest = min(SEARCH_MESSAGE_CACHE, key=lambda key: SEARCH_MESSAGE_CACHE[key][0])
            SEARCH_MESSAGE_CACHE.pop(oldest, None)
        return messages

    # Sidebar searches page through the actual tree, including federated panes.
    # Share cold reads across users and cache only short-lived, size-bounded documents.
    sidebar_docs = OrderedDict()
    sidebar_bytes = 0
    sidebar_reads = {}
    sidebar_slots = asyncio.Semaphore(4)
    sidebar_cache_budget = 16 * 1024 * 1024

    def load_sidebar_text(pane):
        transport, actual = pane_transport(pane["id"], prefer_agent=True)
        options = {"prefer_agent": True} if isinstance(transport, federation.FedTransport) else {}
        provider = pane.get("provider") or transcript_reader.provider_for_command(pane.get("command"))
        rows = []
        source = "transcript"
        unavailable = False
        if provider:
            try:
                data = transport.transcript(actual, 500, pane=pane, **options)
                rows = [m["text"] for m in data.get("messages", [])[-500:] if isinstance(m.get("text"), str) and m["text"]]
            except (RuntimeError, OSError, ValueError, federation.FederationError, subprocess.TimeoutExpired):
                unavailable = True
        if not rows:
            source = "screen"
            try:
                rows = transport.capture(actual, 200, pane=pane, **options).splitlines()[-200:]
            except (RuntimeError, OSError, ValueError, federation.FederationError, subprocess.TimeoutExpired):
                unavailable = True
        size = sum(sys.getsizeof(row) for row in rows) + sys.getsizeof(rows)
        if transport is tmux:
            routes = ["local"]
        elif isinstance(transport, federation.FedTransport):
            routes = ["federation"]
        else:
            # A transport's own short-lived transcript cache can satisfy this read without a call.
            routes = sorted(getattr(transport, "used_transports", {"ssh"})) or ["server_cache"]
        return source, rows, size, unavailable, routes

    def sidebar_key(pane):
        return tuple(pane.get(k) for k in ("id", "pane_pid", "provider", "command", "path", "title"))

    def cached_sidebar_document(key):
        hit = sidebar_docs.get(key)
        if hit and time.monotonic() < hit[0]:
            sidebar_docs.move_to_end(key)
            return hit[1]
        return None

    async def sidebar_document(pane, key):
        task = sidebar_reads.get(key)
        if task is None:
            async def read():
                nonlocal sidebar_bytes
                try:
                    async with sidebar_slots:
                        doc = await asyncio.to_thread(load_sidebar_text, pane)
                    old = sidebar_docs.pop(key, None)
                    if old:
                        sidebar_bytes -= old[1][2]
                    if not doc[3] and doc[2] <= sidebar_cache_budget:
                        sidebar_docs[key] = (time.monotonic() + SEARCH_MESSAGE_TTL, doc)
                        sidebar_bytes += doc[2]
                        while len(sidebar_docs) > 256 or sidebar_bytes > sidebar_cache_budget:
                            sidebar_bytes -= sidebar_docs.popitem(last=False)[1][1][2]
                    return doc
                finally:
                    sidebar_reads.pop(key, None)
            task = sidebar_reads[key] = asyncio.create_task(read())
            task.add_done_callback(lambda done: None if done.cancelled() else done.exception())
            return await asyncio.shield(task), None
        return await asyncio.shield(task), ["shared"]

    def matching_excerpt(rows, terms):
        groups = search_query.compile_groups(terms)
        for row in reversed(rows):
            spans = search_query.positions(row, groups)
            if spans:
                return search_query.excerpt(row, spans, 160)
        return None

    @app.post("/api/search/pane-content")
    async def search_pane_content(request: Request, queries: list[PaneContentQuery], cached_only: bool = False):
        require_auth(request)
        limit = 32 if cached_only else 8
        if len(queries) > limit:
            raise HTTPException(status_code=422, detail=f"每批最多查询 {limit} 个会话")
        snapshot = hosts_snapshot["value"]
        if not snapshot and not cached_only:
            snapshot = await hosts_payload()
        hosts = (snapshot or {}).get("hosts", [])
        panes = {p["id"]: (p, host) for host in hosts for p in host.get("panes", [])}
        next_routes = {}

        async def find(query):
            pane, host = panes.get(query.pane, (None, None))
            if pane is None:
                if cached_only:
                    return {"pane": query.pane, "next": "online"}
                return {"pane": query.pane, "unavailable": True}
            try:
                key = sidebar_key(pane)
                doc = cached_sidebar_document(key)
                routes = ["server_cache"]
                if doc is None:
                    if cached_only:
                        host_id = host["id"]
                        if host_id not in next_routes:
                            if host_id == "localhost":
                                route = "local"
                            elif host.get("kind") == "fed":
                                route = "federation"
                            elif agent_status_provider and agent_status_provider(host_id).get("agent_online"):
                                route = "agent"
                            else:
                                route = "ssh"
                            next_routes[host_id] = route
                        return {"pane": query.pane, "next": next_routes[host_id]}
                    doc, shared = await sidebar_document(pane, key)
                    routes = shared or doc[4]
                source, rows, _, partial, _ = doc
                async with sidebar_slots:
                    snippet = await asyncio.to_thread(matching_excerpt, rows, query.terms)
                return {"pane": query.pane, "source": source, "snippet": snippet, "unavailable": partial, "routes": routes}
            except (RuntimeError, OSError, ValueError, HTTPException, federation.FederationError, subprocess.TimeoutExpired):
                return {"pane": query.pane, "unavailable": True}

        return {"results": await asyncio.gather(*(find(q) for q in queries))}

    @app.get("/api/home/search")
    async def home_search(request: Request, q: str = "", limit: int = 20, messages: int = 1, syntax: str = ""):
        """Search hosts, sessions and panes first, then the cached conversations.

        Shared syntax uses whitespace, quotes and ordered wildcards. Home also accepts re: patterns.
        """
        require_auth(request)
        query = q.strip()
        limit = max(1, min(int(limit), 60))
        if not query:
            return {"query": query, "mode": "empty", "hosts": [], "sessions": [],
                    "panes": [], "messages": [], "cards": []}

        if len(query) > 256:
            raise HTTPException(422, "搜索词最多 256 个字符")
        matcher = search_query.HomeMatcher(query, shared=syntax == "shared")
        mode = matcher.mode
        scan_messages = bool(messages)

        def scan() -> dict:
            # the board polls the sweep every 15s; wait only a moment on a cold start
            states = pane_states_cached(2.5, 60.0)
            host_names = {host["id"]: host.get("name") or host["id"]
                          for host in remote_hosts.list_hosts()}
            # 1) servers: name, hostname, id
            hosts_hit = []
            for host in remote_hosts.list_hosts():
                haystack = " ".join(str(host.get(key) or "") for key in ("name", "hostname", "id", "username"))
                if matcher(haystack):
                    hosts_hit.append({"id": host["id"], "name": host.get("name") or host["id"],
                                      "hostname": host.get("hostname") or "",
                                      "port": host.get("port"), "username": host.get("username") or "",
                                      "panes": 0})
            counts = {}
            for state in states:
                counts[state.get("host_id")] = counts.get(state.get("host_id"), 0) + 1
            for host in hosts_hit:
                host["panes"] = counts.get(host["id"], 0)
            if matcher("localhost") and not any(host["id"] == "localhost" for host in hosts_hit):
                hosts_hit.append({"id": "localhost", "name": "localhost", "hostname": "localhost",
                                  "port": 22, "username": "", "panes": counts.get("localhost", 0)})

            # 2) tmux sessions, then 3) panes
            sessions: list[dict] = []
            seen_sessions: set[tuple[str, str]] = set()
            panes: list[dict] = []
            for state in states:
                session = str(state.get("session") or "")
                host_name = state.get("host_name") or host_names.get(state.get("host_id"), "")
                key = (str(state.get("host_id") or ""), session)
                if session and key not in seen_sessions and matcher(session):
                    seen_sessions.add(key)
                    sessions.append({"host": host_name, "host_id": state.get("host_id"),
                                     "session": session,
                                     "panes": sum(1 for other in states
                                                  if other.get("session") == session
                                                  and other.get("host_id") == state.get("host_id"))})
                # 编号也要进匹配：id 是 host~%143 这种形式，搜 39 / #39 都命中不了；
                # number / handle（#39）才是 pane 的编号
                name_hit = matcher(" ".join(str(state.get(key_) or "") for key_ in
                                            ("title", "target", "provider", "id", "window",
                                             "number", "handle")))
                path_hit = matcher(str(state.get("path") or ""))
                combined = " ".join(str(state.get(k) or "") for k in (
                    "title", "target", "provider", "id", "window", "number", "handle", "session", "path", "host_name"))
                if name_hit or path_hit or (not matcher.regex and matcher(combined)):
                    panes.append({**{key_: state.get(key_) for key_ in
                                     ("id", "host_id", "host_name", "target", "session", "provider",
                                      "status", "title", "path", "window", "number")},
                                  "match": "path" if path_hit and not name_hit else "name"})

            # 4) conversations, from the message cache where possible. Transcript
            # reads are the slow part (one SSH round trip per agent pane), so they
            # run concurrently under one deadline and return whatever finished.
            messages: list[dict] = []
            partial = False
            deadline = time.time() + SEARCH_BUDGET
            if not scan_messages:
                # the UI asks for names first (instant) and for messages second
                return {"hosts": hosts_hit[:limit], "sessions": sessions[:limit],
                        "panes": panes[:limit], "messages": [], "cards": [],
                        "messages_partial": True, "messages_pending": True,
                        "indexed": len(states), "indexing": len(states) == 0,
                        "mode": mode}
            transports: dict[str, object] = {}
            candidates = [state for state in states if state.get("provider")][:16]
            for state in candidates:
                host_id = str(state.get("host_id") or "")
                if host_id not in transports:
                    transports[host_id] = search_transport(host_id)
            collected: list[tuple[dict, list[dict]]] = []
            if candidates:
                # no context manager: it would wait for a slow SSH read to finish.
                # Whatever is still running is abandoned and reported as partial.
                pool = ThreadPoolExecutor(max_workers=8)
                futures = {pool.submit(cached_transcript_messages, state,
                                       transports.get(str(state.get("host_id") or "")), deadline): state
                           for state in candidates}
                try:
                    for future in as_completed(futures, timeout=max(0.2, deadline - time.time())):
                        state = futures[future]
                        try:
                            data = future.result()
                        except Exception:  # noqa: BLE001 - one pane must not fail the search
                            continue
                        if data:
                            collected.append((state, data))
                        if len(collected) >= len(candidates):
                            break
                except FuturesTimeout:
                    partial = True
                for future in futures:
                    if not future.done():
                        partial = True
                    future.cancel()
                pool.shutdown(wait=False, cancel_futures=True)
            for state, cached_messages in collected:
                if len(messages) >= limit:
                    break
                for message in reversed(cached_messages):
                    text = message.get("text") or ""
                    if not isinstance(text, str):
                        continue
                    if matcher.regex:
                        text = " ".join(text.split())
                    found = matcher.find(text)
                    if not found:
                        continue
                    snippet = search_query.excerpt(text, found, 220)
                    messages.append({
                        "pane": state["id"], "title": state.get("title") or "",
                        "session": state.get("session") or "",
                        "host": state.get("host_name") or "",
                        "provider": state.get("provider"), "role": message.get("role"),
                        "snippet": snippet,
                        "timestamp": message.get("timestamp"),
                    })
                    if len(messages) >= limit:
                        break

            # 5) board cards
            cards = [card for card in home.cards(200)
                     if matcher(f"{card['title']} {card['body']}")]
            return {"hosts": hosts_hit[:limit], "sessions": sessions[:limit],
                    "panes": panes[:limit], "messages": messages, "cards": cards[:limit],
                    "messages_partial": partial, "indexed": len(states),
                    "indexing": len(states) == 0}

        found = await asyncio.to_thread(scan)
        return {"query": query, "mode": mode, **found}

    @app.get("/api/home/cards")
    async def list_home_cards(request: Request, limit: int = 60):
        require_auth(request)
        return {"cards": await asyncio.to_thread(home.cards, limit)}

    @app.post("/api/home/cards", status_code=201)
    async def create_home_card(request: Request, payload: HomeCardRequest):
        require_auth(request)
        try:
            card = await asyncio.to_thread(home.add_card, payload.title, payload.body, home_ref(payload.pane), payload.kind)
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        return card

    @app.get("/api/home/cards/{card_id}")
    async def read_home_card(request: Request, card_id: str):
        require_auth(request)
        card = await asyncio.to_thread(home.card, card_id)
        if not card:
            raise HTTPException(404, "卡片已被删除")
        return card

    @app.post("/api/home/cards/clear")
    async def clear_home_cards(request: Request, payload: HomeClearRequest):
        require_auth(request)
        result = await asyncio.to_thread(home.clear_cards, payload.ids, payload.project, home_ref)
        if result.get("undo"):
            asyncio.get_running_loop().call_later(20, home.forget_clear, result["undo"])
        return result

    @app.post("/api/home/cards/undo")
    async def restore_home_cards(request: Request, payload: HomeUndoRequest):
        require_auth(request)
        try:
            return await asyncio.to_thread(home.undo_clear, payload.undo)
        except ValueError as exc:
            raise HTTPException(409, str(exc)) from exc

    @app.delete("/api/home/cards/{card_id}")
    async def delete_home_card(request: Request, card_id: str):
        require_auth(request)
        removed = await asyncio.to_thread(home.delete_card, card_id)
        if not removed:
            raise HTTPException(status_code=404, detail="card not found")
        return {"id": card_id, "removed": True}

    @app.get("/api/panes/{pane_id}/relay-history")
    async def relay_history(request: Request, pane_id: str, session: str, first: float = 0,
                            has_more: bool = False, revision: str = ""):
        require_auth(request)
        if not session or len(session)>1024:
            raise HTTPException(422, "无效的对话")
        return await asyncio.to_thread(calls_store.sender_history, resolve_pane_ref(pane_id),
                                       session, first, has_more, revision)

    @app.get("/api/panes/status")
    async def pane_states(request: Request, sender: str = ""):
        require_auth(request)
        # Never wait out a whole sweep here: answer from the cache at once when
        # it holds anything, and only a cold cache waits, briefly.
        states = await asyncio.to_thread(pane_states_cached, 0.5, 30.0, True)
        receipts = await asyncio.to_thread(calls_store.outbound, resolve_pane_ref(sender)) if sender else []
        return {"observed_at": pane_state_cache["at"], "outbound": receipts, "panes": status_rows(states)}

    def status_rows(states):
        return [{key: item.get(key) for key in ("id", "provider", "status", "status_source", "needs_input", "prompt",
                                                "native_probe", "title", "completion_id", "finished_at")}
                for item in states]

    # Needs-you inbox (borrow item 7, Open WebUI routers/notifications.py):
    # history of every lighting, newest first, id-cursor pages of 20.
    # pane_alive comes from the pane-state cache and never triggers a sweep:
    # a closed pane answers in place ("该 pane 已关闭") instead of a 404.
    @app.get("/api/needs-you/inbox")
    async def needs_you_inbox_list(request: Request, limit: int = 20, before: int | None = None,
                                   open: bool = False, history: bool = False):
        """默认只列还开着的（真的在等）；history=1 才连历史一起给。

        这个抽屉给人的第一印象必须是"现在"，不是 138 条坟场。
        """
        require_auth(request)
        open_only = bool(open) or not history
        try:
            page = await asyncio.to_thread(inbox_store.list_items, limit=limit, before=before,
                                           open_only=open_only)
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        states = await asyncio.to_thread(pane_states_cached, 0, 30.0, True)
        alive = {state.get("id") for state in states}
        def recent_screen_panes():
            cutoff = time.monotonic() - 30
            with inbox_lock:
                return {key for key in inbox_screen if inbox_observed[key] > cutoff}

        alive.update(await asyncio.to_thread(recent_screen_panes))
        for item in page["items"]:
            item["pane_alive"] = item["pane_id"] in alive
        if open_only:
            # Only inspect signalled panes from this page. Simultaneous Chat and
            # drawer reads use the same single-flight owner snapshot.
            known = {s["id"]: s for s in states if s.get("provider") in ("hermes", "claude", "codex")}
            candidates = list(dict.fromkeys(row["pane_id"] for row in page["items"]
                                            if row["pane_id"] in known and row["pane_alive"]))[:6]
            if candidates:
                batch = asyncio.gather(*(native_form_for(key) for key in candidates), return_exceptions=True)
                # A slow node must not hold the entire drawer open. The shared
                # fetch completes in the background and the next read reuses it.
                _, pending = await asyncio.wait([batch], timeout=.45)
                if pending:
                    page["refresh_requests"] = True
            now = time.monotonic()
            for row in page["items"]:
                cached = form_cache.get(row["pane_id"])
                if row["pane_alive"] and cached and cached[0] > now:
                    row["requests"] = [{"revision": f["revision"], "request_id": f["request_id"],
                                        "title": f["questions"][0]["title"]}
                                       for f in cached[1].get("forms", []) if f.get("request_id")]
            # A structured callback can precede the status sweep or have no
            # corresponding hook. Include fresh locally owned sessions too.
            if before is None:
                shown = {row["pane_id"] for row in page["items"]}
                for key, (expires, result) in form_cache.items():
                    if expires <= now or key in shown or not key.startswith("%") or not result.get("forms"):
                        continue
                    for f in result["forms"]:
                        if f.get("request_id"):
                            page["items"].append({"id": 0, "pane_id": key, "pane_alive": True,
                                                  "title": f["questions"][0]["title"], "revision": f["revision"],
                                                  "request_id": f["request_id"], "observed": True,
                                                  "created_at": form_seen.get((key, f["request_id"], f["revision"]))})
        return page

    async def pending_inbox_count():
        now = time.monotonic()
        live = {key: len(result["forms"]) for key, (expires, result) in form_cache.items()
                if expires > now and key.startswith("%") and result.get("forms")}
        return await asyncio.to_thread(lambda: inbox_store.open_count(live) + calls_store.review_count())

    @app.get("/api/needs-you/inbox/count")
    async def needs_you_inbox_count(request: Request):
        """铃铛上的数字 = 还开着的（真的在等），不是"没点过的历史"。"""
        require_auth(request)
        open_count = await pending_inbox_count()
        unread = await asyncio.to_thread(inbox_store.unread_count)
        return {"count": open_count, "open": open_count, "unread": unread}

    @app.post("/api/needs-you/completions/{completion_id}/read")
    async def read_turn_completion(request: Request, completion_id: int):
        require_auth(request)
        await asyncio.to_thread(inbox_store.read_completion, completion_id)
        return {"ok": True}

    @app.post("/api/needs-you/inbox/open")
    async def needs_you_inbox_open(request: Request):
        require_auth(request)
        marked = await asyncio.to_thread(inbox_store.mark_all_read)
        return {"acknowledged_count": marked,
                "count": await pending_inbox_count()}

    @app.patch("/api/needs-you/inbox/{item_id}")
    async def needs_you_inbox_read(request: Request, item_id: int):
        require_auth(request)
        item = await asyncio.to_thread(inbox_store.mark_read, item_id)
        if item is None:
            raise HTTPException(status_code=404, detail="inbox item not found")
        return item

    # APNs device registry for the native iOS client. Registration
    # works before APNS_* env is configured (sender no-ops), so the
    # phone can enroll first and start receiving once the operator
    # adds the .p8 key.
    @app.post("/api/devices/push-token")
    async def register_push_token(request: Request, payload: PushTokenRequest):
        require_auth(request)
        try:
            device = await asyncio.to_thread(
                push_store.register, token=payload.token,
                platform=payload.platform, bundle_id=payload.bundle_id)
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        return {"ok": True, "platform": device["platform"],
                "bundle_id": device["bundle_id"],
                "push_configured": push_notifier.enabled}

    @app.delete("/api/devices/push-token")
    async def unregister_push_token(request: Request, payload: PushTokenRequest):
        require_auth(request)
        removed = await asyncio.to_thread(push_store.unregister, payload.token)
        return {"ok": True, "removed": removed}

    @app.get("/api/devices")
    async def list_push_devices(request: Request):
        require_auth(request)
        return {"devices": await asyncio.to_thread(push_store.list_devices),
                "push_configured": push_notifier.enabled}

    async def create_file_review(payload):
        target = resolve_pane_ref(payload.target)
        if not re.fullmatch(r"%[0-9]+", target):
            raise HTTPException(400, "请连接文件所属节点的 TmuxWeb，选择其本机 pane")
        await asyncio.to_thread(pane_or_404, target)
        if not payload.path.strip() or any(ord(ch)<32 for ch in payload.path + payload.requester):
            raise HTTPException(422, "无效的路径或申请来源")
        return await asyncio.to_thread(calls_store.file_review, target, payload.requester, payload.operation, payload.path)

    @app.post("/api/relay/file-reviews")
    async def request_file_review(request: Request, payload: FileReviewRequest):
        require_auth(request)
        return await create_file_review(payload)

    @app.post("/api/relay/file-reviews/{ident}/{stage}")
    async def decide_file_review(request: Request, ident: str, stage: str):
        token = request.cookies.get(COOKIE_NAME, "")
        if not token or not hmac.compare_digest(token, expected_token()):
            raise HTTPException(403, "需要文件所属节点的浏览器登录")
        origin = request.headers.get("origin")
        if origin and urllib.parse.urlsplit(origin).netloc != request.headers.get("host"):
            raise HTTPException(403, "需要同源浏览器")
        if request.headers.get("content-type", "").split(";")[0] != "application/json":
            raise HTTPException(415, "需要 JSON")
        try:
            return await asyncio.to_thread(calls_store.decide_file_review, ident, stage)
        except KeyError as exc:
            raise HTTPException(404, "没有此申请") from exc
        except ValueError as exc:
            raise HTTPException(409, str(exc)) from exc

    @app.get("/api/relay/tasks")
    async def relay_tasks(request: Request, pane: str = ""):
        require_auth(request)
        if not pane:
            return {"items": await asyncio.to_thread(calls_store.pending_tasks)}
        return {"items": await asyncio.to_thread(calls_store.tasks, resolve_pane_ref(pane))}

    @app.get("/api/relay/results")
    async def relay_results(request: Request, after: int | None = Query(default=None, ge=0, le=2**63-1)):
        require_auth(request)
        return await asyncio.to_thread(calls_store.results, after)

    async def update_relay_task(call_id, payload):
        try:
            return await asyncio.to_thread(calls_store.update_task, call_id, resolve_pane_ref(payload.pane),
                                           payload.stage, payload.result.strip())
        except KeyError as exc:
            raise HTTPException(404, "该接收方没有此任务") from exc
        except ValueError as exc:
            raise HTTPException(409, str(exc)) from exc

    @app.post("/api/relay/tasks/{call_id}")
    async def relay_task_update(request: Request, call_id: str, payload: TaskUpdate):
        require_auth(request)
        return await update_relay_task(call_id, payload)

    def relay_federation_error(exc):
        if isinstance(exc, federation.FederationAccessError):
            return HTTPException(403, "child denied relay access")
        return HTTPException(503, "child relay unavailable")

    def mailbox_sender(caller):
        """How the bot is told who asked: the asker's #N, when it has one."""
        if not caller:
            return ""
        with suppress(Exception):
            return "#%d" % home.ensure_numbers([caller])[caller]
        return ""

    async def mailbox_post(name, text, *, caller="", needs_reply=True, waiter=None, chat_id="", request_id=""):
        sender = await asyncio.to_thread(mailbox_sender, caller)
        grant = await jobs.external.return_grant(name, caller, request_id, chat_id) if chat_id else ""
        try:
            ident = await asyncio.to_thread(mailbox.add, name, text, caller=caller, sender=sender,
                                            needs_reply=needs_reply, chat_id=chat_id, request_id=request_id,
                                            grant_id=grant)
        except bot_mailbox.Stale:
            raise HTTPException(409, "External bot grant changed") from None
        if waiter is not None:
            mailbox_waiters[ident] = waiter
        signal_mailbox(name)
        bot = await asyncio.to_thread(mailbox.get, name)
        if bot and not chat_id and slack.get(name):
            mailbox_spawn(slack.flush(signal_mailbox))
        if bot and bot["notify_email"]:
            # The notice was stored with the request; sending it is not this caller's wait.
            mailbox_spawn(mailbox_flush())
        if bot and bot["webhook_url"]:
            event = {"id": ident, "bot": name, "from": sender, "text": text, "needs_reply": needs_reply}

            if chat_id:
                event.update(chat_id=chat_id, request_id=request_id)

            async def push():
                try:
                    reply = await asyncio.to_thread(bot_mailbox.post_webhook, bot["webhook_url"],
                                                    bot["webhook_secret"], event)
                except (OSError, ValueError) as exc:
                    relay_log.appendleft({"at": time.time(), "target": bot_mailbox.ref(name), "source": "webhook",
                                          "status": "error", "question": str(exc)[:400], "elapsed": 0})
                    return
                if reply and needs_reply:
                    with suppress(KeyError, ValueError):
                        await mailbox_reply(name, ident, reply)   # result recorded with the request
            mailbox_spawn(push())
        return ident

    def mailbox_spawn(job):
        task = asyncio.create_task(job)
        mailbox_tasks.add(task)
        task.add_done_callback(mailbox_tasks.discard)

    def mailbox_mail():
        """The saved SMTP account with its password, or None while it is incomplete."""
        try:
            config = json.loads(mailbox.setting("mail") or "{}")
            secret_text = mailbox.setting("mail_password")
            if not config.get("host") or not secret_text:
                return None
            return dict(config, password=import_cipher.decrypt(secret_text.encode()).decode())
        except (ValueError, InvalidToken):
            return None

    def mailbox_mail_view():
        try:
            config = json.loads(mailbox.setting("mail") or "{}")
        except ValueError:
            config = {}
        return {"host": config.get("host", ""), "port": config.get("port", 465), "user": config.get("user", ""),
                "password_set": bool(mailbox.setting("mail_password")), "ready": mailbox_mail() is not None}

    async def mailbox_send(row, kind="request"):
        """Hand one notice to the mail server. Returns "" when it was accepted, else why not."""
        config = await asyncio.to_thread(mailbox_mail)
        if config is None:
            return "还没有设置发信邮箱"
        subject, body = bot_mailbox.notice(row["bot"], row["id"], created=row["created"],
                                           notification_id=row["notification_id"], kind=kind,
                                           server=mailbox_server)
        try:
            await asyncio.to_thread(bot_mailbox.send_mail, config, row["notify_email"], subject, body,
                                    request=row["id"], notification_id=row["notification_id"])
        except (OSError, smtplib.SMTPException) as exc:
            return "发信失败：" + (str(exc) or type(exc).__name__)[:200]
        return ""

    async def mailbox_flush():
        """Send the notices that are due. A refused one is kept and tried again later with the same id."""
        if mailbox_flushing.locked():
            return
        async with mailbox_flushing:
            for row in await asyncio.to_thread(mailbox.due):
                if not await asyncio.to_thread(mailbox.still_due, row):
                    continue
                error = await mailbox_send(row)
                await asyncio.to_thread(mailbox.noticed, row["id"], error)
                if error:
                    relay_log.appendleft({"at": time.time(), "target": bot_mailbox.ref(row["bot"]), "source": "mail",
                                          "status": "error", "question": error, "elapsed": 0})

    async def mailbox_outbox_loop():
        """Notices left over from a restart, and retries, go out from here."""
        while True:
            try:
                await slack.flush(signal_mailbox)
                await mailbox_flush()
            except Exception:                              # noqa: BLE001
                LOGGER.exception("bot mailbox: sending notices failed")
            await asyncio.sleep(mailbox_outbox_poll)

    async def mailbox_reply(name, ident, text, token=None, chat_id=""):
        """Record a reply and hand it to whoever asked. Returns (duplicate, handoff).

        handoff: `returned` to an ask that was still waiting, `sent` to the asker's session as a message,
        `failed` when that message could not be sent, `none` when nobody is to be told.
        """
        row = await asyncio.to_thread(mailbox.answer, name, ident, text, token, chat_id)
        if row["duplicate"]:
            return True, row["handoff"]
        how = "none"
        waiter = mailbox_waiters.pop(ident, None)
        if waiter is not None and not waiter.done():
            waiter.set_result(text)
            how = "returned"
        elif row["caller"]:
            # Nobody is holding the line any more (a notice, or an ask that timed out): hand it to the asker.
            note = f"[外部机器人 {name} 对请求 {ident} 的答复]\n{text}"
            try:
                await perform_relay_message(RelayMessageRequest(target=row["caller"], text=note[:100_000]))
                how = "sent"
            except (HTTPException, RelayTimeoutError):
                how = "failed"
        await asyncio.to_thread(mailbox.handed, ident, how)
        return False, how

    slack.install(app, owner_session, mailbox_reply, mailbox_spawn, signal_mailbox)

    def external_peers():
        bots = mailbox.listing()
        numbers = home.ensure_numbers([bot_mailbox.ref(bot["name"]) for bot in bots])
        return [dict(id=bot_mailbox.ref(bot["name"]), number=numbers[bot_mailbox.ref(bot["name"])],
                     handle="#%d" % numbers[bot_mailbox.ref(bot["name"])], host_name="external", target="external",
                     provider="bot", status="idle", path="", title=bot["display_name"] or bot["name"]) for bot in bots]

    def bot_caller(request, name):
        header = request.headers.get("authorization", "").split(None, 1)
        bot = external_routes.authenticate(header[1]) if len(header) == 2 and header[0].lower() == "bearer" else None
        if not bot or bot["name"] != name:
            raise HTTPException(401, "机器人凭证无效")
        return bot

    def request_origin(request):
        proxied = trust_proxy and (request.headers.get("x-forwarded-proto") or "").lower() == "https"
        return ("https" if proxied else request.url.scheme) + "://" + request.headers.get("host", request.url.netloc)

    @app.get("/api/ext-bots")
    async def list_external_bots(request: Request):
        require_auth(request)
        return {"bots": await asyncio.to_thread(external_peer_rows), "mail": await asyncio.to_thread(mailbox_mail_view),
                "server": mailbox_server}

    @app.put("/api/ext-bots/mail")
    async def set_external_bot_mail(request: Request, payload: ExternalBotMail):
        """The account notices are sent from. The password is kept encrypted and never returned."""
        require_auth(request)
        try:
            config = bot_mailbox.checked_mail(payload.host, payload.port, payload.user)
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc

        def save():
            mailbox.set_setting("mail", json.dumps(config))
            if payload.password.strip():
                mailbox.set_setting("mail_password", import_cipher.encrypt(payload.password.strip().encode()).decode())
            return mailbox_mail_view()
        return JSONResponse(await asyncio.to_thread(save), headers={"Cache-Control": "no-store"})

    @app.patch("/api/ext-bots/{name}/display-name")
    async def rename_external_bot(request: Request, name: str, payload: ExternalBotRename):
        require_auth(request)
        try:
            return await asyncio.to_thread(mailbox.rename, name, payload.display_name)
        except KeyError as exc:
            raise HTTPException(404, "没有这个外部机器人") from exc
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc

    @app.patch("/api/ext-bots/{name}")
    async def update_external_bot(request: Request, name: str, payload: ExternalBotNotify):
        require_auth(request)
        try:
            saved = await asyncio.to_thread(mailbox.set_notify, name, payload.notify_email, pause=payload.pause)
        except KeyError as exc:
            raise HTTPException(404, "没有这个外部机器人") from exc
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc
        return {"name": name, "notify_email": saved}

    @app.post("/api/ext-bots/{name}/notify-test")
    async def test_external_bot_notice(request: Request, name: str):
        """Send the bot's notice address one test mail and say whether the server accepted it."""
        require_auth(request)
        bot = await asyncio.to_thread(mailbox.get, name)
        if bot is None:
            raise HTTPException(404, "没有这个外部机器人")
        if not bot["notify_email"]:
            raise HTTPException(409, "这个机器人还没有设置通知邮箱")
        row = dict(id="test-" + secrets.token_hex(4), bot=name, created=time.time(),
                   notification_id=secrets.token_hex(8), notify_email=bot["notify_email"])
        error = await mailbox_send(row, kind="test")
        if error:
            raise HTTPException(502, error)
        return {"sent": True, "to": bot["notify_email"], "id": row["id"],
                "accepted": bot_mailbox.stamp(time.time())}

    @app.post("/api/ext-bots/{name}/renotify")
    async def resend_external_bot_notice(request: Request, name: str, id: str = ""):
        """Send a request's notice once more, unchanged: same request, same notification id.

        For checking that a bot woken twice for one request works on it once. Without `id`, the latest notice.
        """
        require_auth(request)
        bot = await asyncio.to_thread(mailbox.get, name)
        if bot is None:
            raise HTTPException(404, "没有这个外部机器人")
        if not bot["notify_email"]:
            raise HTTPException(409, "这个机器人还没有设置通知邮箱")
        row = await asyncio.to_thread(mailbox.notified_request, name, id)
        if row is None:
            raise HTTPException(404, "没有可重发的通知")
        error = await mailbox_send(row)
        if error:
            raise HTTPException(502, error)
        return {"sent": True, "to": bot["notify_email"], "id": row["id"], "notification_id": row["notification_id"],
                "accepted": bot_mailbox.stamp(time.time())}

    @app.post("/api/ext-bots/{name}/requests/{ident}/release")
    async def release_external_bot_claim(request: Request, name: str, ident: str):
        """Hand a claimed, unanswered request back to pending (a claimant that died)."""
        require_auth(request)
        try:
            released = await asyncio.to_thread(mailbox.release, name, ident)
            if released:
                signal_mailbox(name)
            return {"released": released}
        except KeyError as exc:
            raise HTTPException(404, "没有这条请求") from exc

    @app.post("/api/ext-bots/{name}/archive-notices")
    async def archive_external_notices(request: Request, name: str, payload: ExternalNoticeArchive):
        require_auth(request)
        if not owner_session(request):
            raise HTTPException(403, "仅限宿主归档")
        if ((payload.chat_id and not re.fullmatch(bot_mailbox.CHAT_PATTERN, payload.chat_id))
                or any(not re.fullmatch(r"[a-f0-9]{16}", ident) for ident in payload.ids)):
            raise HTTPException(422, "请提供完整会话和通知编号")
        try:
            return await asyncio.to_thread(mailbox.archive_notices, name, payload.chat_id, payload.ids)
        except bot_mailbox.Stale:
            raise HTTPException(409, "通知已变化或不属于该信箱，请刷新后重试") from None
        except ValueError:
            raise HTTPException(422, "通知编号不能重复") from None

    @app.post("/api/ext-bots/{name}/activity")
    async def external_bot_activity(request: Request, name: str, payload: bot_activity.Query):
        require_auth(request)
        if not owner_session(request):
            raise HTTPException(403, "仅限宿主查看")
        data = await asyncio.to_thread(bot_activity.activity, mailbox, jobs.store, name, payload)
        return JSONResponse(data, headers={"Cache-Control": "no-store"})

    @app.get("/api/ext-bots/{name}/requests")
    async def external_bot_timeline(request: Request, name: str, limit: int = 20):
        """When each recent request was stored, announced by mail, claimed and answered. No task text."""
        require_auth(request)
        if await asyncio.to_thread(mailbox.get, name) is None:
            raise HTTPException(404, "没有这个外部机器人")
        return JSONResponse({"requests": await asyncio.to_thread(mailbox.timeline, name, limit)},
                            headers={"Cache-Control": "no-store"})

    def external_peer_rows():
        numbers = {peer["id"][4:]: peer["number"] for peer in external_peers()}
        return [dict(bot, number=numbers.get(bot["name"])) for bot in mailbox.listing()]

    @app.post("/api/ext-bots", status_code=201)
    async def add_external_bot(request: Request, payload: ExternalBotRequest):
        require_auth(request)
        try:
            made = await asyncio.to_thread(mailbox.create, payload.name.strip(), payload.webhook_url,
                                           payload.notify_email)
        except KeyError as exc:
            raise HTTPException(409, "已有同名的外部机器人") from exc
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc
        number = (await asyncio.to_thread(external_peers) and
                  home.ensure_numbers([bot_mailbox.ref(made["name"])])[bot_mailbox.ref(made["name"])])
        # The token and signing secret are shown this once; only a hash of the token is kept.
        return JSONResponse(dict(made, number=number, base=request_origin(request) + "/bot/" + made["name"] + "/api"),
                            status_code=201, headers={"Cache-Control": "no-store"})

    @app.delete("/api/ext-bots/{name}")
    async def remove_external_bot(request: Request, name: str):
        require_auth(request)
        if not await asyncio.to_thread(mailbox.remove, name):
            raise HTTPException(404, "没有这个外部机器人")
        signal_mailbox(name)
        for ident in [key for key, waiter in mailbox_waiters.items() if waiter.done()]:
            mailbox_waiters.pop(ident, None)
        return {"removed": True}

    def inbox_chat(request):
        return bot_relay.inbox_chat(request.query_params)

    @app.get("/bot/{name}/api/inbox")
    async def external_bot_inbox(request: Request, name: str, wait: int = 0):
        """What agents here have asked this bot. With wait, holds until something arrives."""
        bot_caller(request, name)
        deadline = time.monotonic() + max(0, min(wait, 50))
        while True:
            news = mailbox_news.setdefault(name, asyncio.Event())
            items = await asyncio.to_thread(mailbox.take, name, inbox_chat(request))
            left = deadline - time.monotonic()
            if items or left <= 0:
                return JSONResponse({"requests": items}, headers={"Cache-Control": "no-store"})
            with suppress(TimeoutError):
                await asyncio.wait_for(news.wait(), left)
            bot_caller(request, name)

    # ---- chat rooms: server-held roster/log/outbox (tmuxweb/rooms.py) ----
    # Phase 1: authenticated human owner (REST) + live harness panes with
    # a revocable twroom_ grant bound to room+member+ops.  Caller strings
    # only name targets; shared/anonymous/ext-bot/Muse/DSH/child-relay
    # credentials cannot call room tools (deferred, explicit 403).
    # Same rule as the password file: an app built with an explicit password
    # (the tests) must not adopt the deployment's rooms.db.
    room_store = room_mod.RoomStore(
        rooms_db or os.environ.get("TMUX_WEB_ROOMS_DB")
        or (":memory:" if password is not None else str(BASE_DIR / "rooms.db")))
    app.state.rooms = room_store
    room_create_lock = asyncio.Lock()

    def require_room_owner(request: Request) -> None:
        """Explicit human-owner authentication for room REST routes.

        Only the password-login owner cookie counts (Web, iOS password
        login).  The general API token -- bearer header or the
        transport cookie minted from it -- is a generic relay
        credential held by agent panes and is *not* the human owner:
        it cannot issue/revoke grants, pause, change settings, set
        roles or act as human:owner (#413)."""
        if request.scope.get("tmuxweb.share"):
            raise HTTPException(403, "分享会话不能访问聊天室")
        if owner_session(request):
            return
        if authenticated(request):
            raise HTTPException(
                403, "聊天室需要宿主登录会话（owner cookie）；通用 API "
                     "token 不是房间 owner，请用登录密码登录 Web/iOS")
        raise HTTPException(401, "authentication required")

    def room_public(value):
        if isinstance(value, dict):
            return {key: room_public(item) for key, item in value.items()
                    if key not in ("binding", "roster_seen", "token_hash")}
        if isinstance(value, list):
            return [room_public(item) for item in value]
        return value

    async def room_op(func, *args, **kwargs):
        def run():
            return func(*args, **kwargs)
        try:
            return await asyncio.to_thread(run)
        except room_mod.RoomError as exc:
            raise HTTPException(exc.status, exc.detail) from exc

    def room_descriptor_sync(target: str,
                             with_conversation: bool = False, *, skip_bot_history=False) -> dict:
        """Resolve a member target (#N/%N/host~%N/child#N) to the canonical
        roster descriptor with a binding snapshot.  ext:/muse:/dsh: targets
        are deferred in phase 1 and refused explicitly.

        The binding scopes pane_pid/bot_chat to the canonical machine
        (host id from the pane ref) and, when ``with_conversation``,
        snapshots the harness conversation identity so dispatch can
        refuse a same-pane session change."""
        text = str(target or "").strip()
        if not text:
            raise HTTPException(422, "member target is required")
        if text == room_mod.HUMAN["member_ref"]:
            return dict(room_mod.HUMAN)
        if text.startswith(("ext:", "muse:", "dsh:")) or chat_ref(text):
            raise HTTPException(403, room_mod.DEFERRED_DETAIL)
        transport, actual, pane, host = relay_target(text)
        ref = pane["id"]
        if bot_mailbox.name_of(ref) or chat_ref(ref):
            raise HTTPException(403, room_mod.DEFERRED_DETAIL)
        number = home.ensure_numbers([ref]).get(ref)
        handle = f"#{number}" if number else ref
        provider = pane_provider(pane) or pane.get("command") or "pane"
        native_agy = ""
        if transport is tmux and provider in room_mod.SHELL_PROVIDERS | {"agy"} and not chat_ipc.available(pane.get("pane_pid"), "agy"):
            native_agy = agy_room.native_session(pane.get("pane_pid"))
            if native_agy:
                provider = "agy"
        try:
            machine = split_pane_ref(ref)[0]
        except ValueError:
            machine = host or "localhost"
        binding = {"handle": handle, "host": host, "machine": machine,
                   "pane_pid": str(pane.get("pane_pid") or ""),
                   "session": pane.get("session") or "",
                   "provider": provider,
                   "command": pane.get("command") or "",
                   "path": pane.get("path") or ""}
        if pane.get("bot_chat"):
            binding["bot_chat"] = str(pane["bot_chat"])
        if native_agy:
            binding["conversation_id"] = native_agy
        elif provider == "agy" and transport is tmux and chat_ipc.available(pane.get("pane_pid"), "agy"):
            current = chat_ipc.query(pane["pane_pid"], actual, {"mode_status": True}, "agy")
            if current.get("session"):
                binding["conversation_id"] = current["session"]
        elif with_conversation and not (skip_bot_history and binding.get("bot_chat")):
            try:
                data = transport.transcript(actual, 1, pane=pane)
                conversation = str(data.get("session_id") or "")
                if conversation:
                    binding["conversation_id"] = conversation
            except Exception:  # noqa: BLE001 - bound on first dispatch
                pass
        return {"member_ref": ref, "kind": "pane",
                "display_name": f"{handle} {provider}",
                "binding": binding}

    async def room_descriptor(target: str,
                              with_conversation: bool = False, *, skip_bot_history=False) -> dict:
        return await asyncio.to_thread(
            room_descriptor_sync, target, with_conversation, skip_bot_history=skip_bot_history)

    async def room_grant_from_header(request: Request):
        """twroom_ grant from X-Tmuxweb-Room-Grant, or None when absent.
        Present-but-invalid is an error, never a silent downgrade."""
        token = request.headers.get("x-tmuxweb-room-grant", "").strip()
        if not token:
            return None
        if request.scope.get("tmuxweb.share"):
            raise HTTPException(403, "分享会话不能访问聊天室")
        return await room_op(room_store.lookup_grant, token)

    async def room_grant_actor(grant: dict, caller=None) -> dict:
        """Identity is the grant.  Caller, when supplied, must name the
        same canonical member; the live pane must still match the grant
        binding (pid/session/bot_chat), so a rebound pane or another
        pane presenting the grant is refused."""
        actor = grant["actor"]
        if caller not in (None, ""):
            text = str(caller).strip()
            handle = (grant.get("binding") or {}).get("handle") or ""
            if text not in (grant["member_ref"], handle):
                try:
                    named = await room_descriptor(text)
                except HTTPException as exc:
                    raise HTTPException(
                        403, "caller does not match the room grant's member"
                    ) from exc
                if named["member_ref"] != grant["member_ref"]:
                    raise HTTPException(
                        403, "caller does not match the room grant's member")
        # A grant may predate the first verified native conversation.
        bound = {**actor.get("binding", {}), **(grant.get("binding") or {})}
        try:
            live = await room_descriptor(
                grant["member_ref"],
                with_conversation=bool(bound.get("conversation_id")))
        except HTTPException as exc:
            raise HTTPException(
                403, "room grant's pane is no longer live; the owner must "
                     "re-invite and re-issue the grant") from exc
        if grant.get("managed") or bound.get("provider") == "agy":
            await room_op(room_store.verify_live, bound, live["binding"])
        for key in ("pane_pid", "session", "bot_chat", "machine",
                    "conversation_id"):
            if bound.get(key) and live["binding"].get(key) \
                    and bound[key] != live["binding"][key]:
                raise HTTPException(
                    403, "room grant binding no longer matches the live "
                         f"pane ({key} changed); the owner must re-issue it")
            if bound.get(key) and not live["binding"].get(key) \
                    and key in ("pane_pid", "bot_chat", "conversation_id"):
                raise HTTPException(
                    403, "room grant binding cannot be verified on the "
                         "live pane; the owner must re-issue it")
        return {**actor, "display_name": live["display_name"],
                "binding": {**actor.get("binding", {}), **live["binding"]}}

    async def room_join_project(project: str, descriptors) -> None:
        """A room's project_name is a real pane project: pane members join it
        (best-effort; the room itself is already created)."""
        if not project:
            return
        try:
            await asyncio.to_thread(home.create_project, project)
        except Exception:  # noqa: BLE001
            LOGGER.warning("room project %s could not be created", project,
                           exc_info=True)
            return
        for descriptor in descriptors:
            if descriptor.get("kind") != "pane":
                continue
            try:
                await edit_memberships(descriptor["member_ref"], [project], [])
            except Exception:  # noqa: BLE001
                LOGGER.warning("room member %s could not join project %s",
                               descriptor["member_ref"], project, exc_info=True)

    def session_fingerprint(payload: SessionCreateRequest) -> str:
        data = payload.model_dump(exclude={"idempotency_key"})
        return hashlib.sha256(json.dumps(
            data, sort_keys=True, default=str).encode()).hexdigest()

    async def reconcile_created_session(host_id: str, name: str, *, bot_chat=""):
        """Find a session a reserved/uncertain creation may have landed.

        Returns a create_session-shaped result, or None when the
        execution host positively has no such session.  Transport
        failure raises 503: the outcome stays uncertain, never a
        blind second create."""
        if host_id in ("", "localhost"):
            transport = tmux
        elif fed_node(host_id):
            transport = fed_transport(host_id)
        else:
            try:
                host = remote_hosts.get_host(host_id, include_credential=True)
            except KeyError as exc:
                raise HTTPException(404, "remote host not found") from exc
            transport = runner_for(host)
        try:
            panes = await asyncio.to_thread(transport.list_panes)
        except Exception as exc:  # noqa: BLE001 - outcome unknown
            raise HTTPException(
                503, f"cannot reconcile creation on {host_id}: {exc}") from exc
        fresh = []
        for pane in panes:
            # All sibling Bot chats can share one tmux session. A title
            # or session-name match is never proof of Bot chat identity.
            if bot_chat:
                if pane.get("bot_chat") != bot_chat or "~" in str(pane.get("pane_id") or ""):
                    continue
            elif pane.get("session") != name:
                continue
            metadata = pane_metadata(pane)
            if host_id != "localhost":
                metadata["id"] = pane_ref(
                    host_id, metadata.get("pane_id") or metadata["id"])
            metadata.setdefault("host_id", host_id)
            fresh.append(metadata)
        if not fresh:
            return None
        if bot_chat:
            if len(fresh) != 1:
                raise HTTPException(409, "同一聊天室 Chat 存在多个窗格，请核对")
            name = fresh[0]["session"]
        numbers = await asyncio.to_thread(
            home.ensure_numbers, [pane["id"] for pane in fresh])
        for pane in fresh:
            number = numbers.get(pane["id"])
            if number:
                pane["number"] = number
                pane["handle"] = f"#{number}"
        return {"session": {"session": name,
                            "path": fresh[0].get("path", ""),
                            "created_dir": False, "command": ""},
                "host": host_id, "panes": fresh, "reconciled": True}

    async def create_session_idempotent(payload: SessionCreateRequest,
                                        window_anchor: str = "", *,
                                        bot_instance: str = "",
                                        grant: dict | None = None,
                                        human_room_id: str = "", child_once: bool = False) -> dict:
        """create_session with scoped, durable idempotency.

        Room-scoped creation (grant or human create-harness) rechecks
        role, grant ops, live binding and harness limits *before*
        replaying a cached result or executing; reserves the scoped
        key and the quota durably before creating; reuses the stored
        session name on retry; and reconciles reserved/uncertain
        creations against the execution host instead of duplicating.
        Grant-scoped creation refuses arbitrary args and every
        privilege/trust escalation field."""
        key = (payload.idempotency_key or "").strip()
        if key and not re.fullmatch(r"[A-Za-z0-9_.:-]{1,128}", key):
            raise HTTPException(422, "idempotency_key must be 1-128 "
                                     "letters, digits, _ . : -")
        scoped = grant is not None or bool(human_room_id)
        if not key and not scoped:
            return await create_session_impl(
                payload, window_anchor, bot_instance=bot_instance)
        if not key and grant is None:
            key = "srv-" + secrets.token_hex(12)
            payload = payload.model_copy(update={"idempotency_key": key})
        room_id = grant["room_id"] if grant else human_room_id
        scope = (f"grant:{grant['grant_id']}" if grant
                 else f"room:{room_id}:human" if human_room_id
                 else f"owner:{window_anchor}" if window_anchor else "owner")
        # Canonical execution host before fingerprinting, so an alias
        # and the id are the same intent -- and limits judge the host
        # that will actually execute, not a name that merely matches.
        payload = payload.model_copy(update={
            "host": resolve_mcp_host(payload.host)})
        if grant is not None:
            payload = payload.model_copy(update={
                "inherit_skills": False, "inherit_mcp": False})
        async with room_create_lock:
            agent, token = "", ""
            profile = payload.bot_id or (bot_home.profile_id(payload.bot_name) if payload.bot_name else "")
            seat = None
            if scoped:
                if payload.chat_id:
                    raise HTTPException(422, "聊天室分配独立 Chat，不能指定已有 Chat")
                if profile:
                    seat = await room_op(room_store.bot_chat, room_id, payload.host, profile)
                quota_key = seat["request_key"] if seat and seat["scope"] == scope else key
                agent, profile_name = await validate_room_creation(
                    payload, grant, room_id, child_once=child_once,
                    exclude_scope_key=scope + "\x1f" + quota_key)
            bot_info = {"room_bot_name": profile_name, "room_bot_agent": agent} if scoped and profile else {}
            fingerprint = session_fingerprint(payload)
            prior = await room_op(room_store.session_creation, scope, key)
            if prior is not None and prior["fingerprint"] != fingerprint:
                raise HTTPException(
                    409, "idempotency_key was already used for a "
                         "different create_session request")
            if scoped and profile:
                if not seat and prior and prior["state"] != "failed":
                    raise HTTPException(409, "旧请求没有独立 Chat 记录，请重新添加 Bot")
                if not seat:
                    seat = await room_op(room_store.bot_chat, room_id, payload.host, profile,
                                         reserve=(scope, key))
                payload = payload.model_copy(update={"chat_id": seat["chat_id"]})
                token = profile + "/" + seat["chat_id"]
                original = await room_op(room_store.session_creation, seat["scope"], seat["request_key"])
                different_intent = (scope, key) != (seat["scope"], seat["request_key"])
                recovering = different_intent and original and original["state"] in ("reserved", "uncertain")
                if recovering or any(r and r["state"] == "created" for r in (prior, original)):
                    found = await reconcile_created_session(payload.host, payload.name, bot_chat=token)
                    if not found:
                        if recovering:
                            raise HTTPException(409, "独立 Chat 尚未确认创建，请重试原请求")
                        raise HTTPException(409, "聊天室独立 Chat 已离线，请先恢复该 Chat")
                    if recovering:
                        await room_op(room_store.settle_session_creation,
                                      seat["scope"], seat["request_key"], "created",
                                      result=found, pane_ref=found["panes"][0]["id"])
                    # A different client intent can reuse a live room chat,
                    # but cannot debit quota again or replay an old pane ID.
                    if not prior:
                        await room_op(room_store.reserve_session_creation, scope, key, fingerprint,
                                      name=payload.name, room_id=room_id,
                                      grant_id=grant["grant_id"] if grant else "")
                    await room_op(room_store.settle_session_creation, scope, key, "created",
                                  result=found, pane_ref=found["panes"][0]["id"])
                    return {**found, **bot_info, "duplicate": True, "idempotency_key": key}
            elif prior is not None and prior["state"] == "created":
                return {**prior["result"], "duplicate": True,
                        "idempotency_key": key}
            if prior is not None and prior["state"] in ("reserved",
                                                        "uncertain"):
                found = await reconcile_created_session(
                    payload.host, prior["name"] or payload.name, bot_chat=token)
                if found is not None:
                    panes = found.get("panes") or []
                    await room_op(
                        room_store.settle_session_creation, scope, key,
                        "created", result=found,
                        pane_ref=panes[0]["id"] if panes else "")
                    return {**found, **bot_info, "duplicate": True,
                            "idempotency_key": key}
                if prior["state"] == "reserved" and \
                        time.time() - (prior["updated_at"]
                                       or prior["created_at"]) < 30:
                    raise HTTPException(
                        409, "create_session with this idempotency_key "
                             "is still in progress; retry with the same key")
                # Uncertain/stale and positively absent on the host:
                # re-execute under the stored name.
                payload = payload.model_copy(
                    update={"name": prior["name"] or payload.name})
                await room_op(room_store.settle_session_creation,
                              scope, key, "reserved")
            harness = None
            if scoped:
                harness = {
                    "room_id": room_id,
                    "grant_id": grant["grant_id"] if grant else "",
                    "member_ref": grant["member_ref"] if grant
                    else room_mod.HUMAN["member_ref"],
                    "host": payload.host, "workspace": payload.path,
                    "harness": agent, "bot_id": profile}
            reservation = await room_op(
                room_store.reserve_session_creation, scope, key,
                fingerprint, name=payload.name,
                grant_id=grant["grant_id"] if grant else "",
                room_id=room_id, harness=harness)
            if reservation["state"] == "created":
                return {**reservation["result"], "duplicate": True,
                        "idempotency_key": key}
            payload = payload.model_copy(
                update={"name": reservation["name"] or payload.name})
            # A room needs a stable session ID and verifiable readiness.
            # Do not change ordinary launches, explicit modes or the request fingerprint.
            if (scoped and agent == "agy" and payload.host == "localhost"
                    and sys.platform.startswith("linux") and not payload.interface_mode
                    and not payload.agent_args):
                try:
                    explicit = json.loads(home.get_prefs().get("interface_defaults") or "{}")
                except (TypeError, ValueError):
                    explicit = {}
                if not isinstance(explicit, dict) or explicit.get("agy") != "native":
                    payload = payload.model_copy(update={"interface_mode": "structured"})
            try:
                result = await create_session_impl(
                    payload, window_anchor, bot_instance=bot_instance)
            except HTTPException as exc:
                definite = exc.status_code in (400, 403, 404, 409, 422)
                await room_op(room_store.settle_session_creation,
                              scope, key,
                              "failed" if definite else "uncertain")
                raise
            except Exception:
                await room_op(room_store.settle_session_creation,
                              scope, key, "uncertain")
                raise
            panes = result.get("panes") or []
            if token and (len(panes) != 1 or panes[0].get("bot_chat") != token):
                await room_op(room_store.settle_session_creation, scope, key, "uncertain")
                raise HTTPException(503, "无法核对新建的独立 Bot Chat，请用相同请求重试")
            await room_op(room_store.settle_session_creation, scope, key,
                          "created", result=result,
                          pane_ref=panes[0]["id"] if panes else "")
            return {**result, **bot_info, "duplicate": False, "idempotency_key": key}

    async def validate_room_creation(payload, grant, room_id, *,
                                     child_once=False, exclude_scope_key="") -> tuple[str, str]:
        """Recheck grant/role/binding and validate the effective Bot,
        host and workspace on the execution host. Returns the
        effective harness and Bot name.  Runs before replay and execution."""
        if grant is not None:
            actor = await room_grant_actor(grant)
            if "create_harness" not in grant["ops"]:
                raise HTTPException(
                    403, "room grant does not carry the "
                         "create_harness op; the owner must issue "
                         "a grant that does")
            if grant.get("state") != "joined" or \
                    actor.get("state") not in (None, "joined"):
                raise HTTPException(
                    403, "only a joined room owner/coordinator may "
                         "create harness sessions; join the room first")
            if grant["role"] not in ("owner", "coordinator"):
                raise HTTPException(
                    403, "only the room owner/coordinator may "
                         "create harness sessions")
            if (payload.agent_args or payload.full_access
                    or payload.trust_workspace or payload.bot_name):
                raise HTTPException(
                    403, "agent_args/full_access/trust_workspace/"
                         "bot_name are refused on grant-scoped "
                         "create_session (no arbitrary args, "
                         "privilege escalation or automatic trust)")
        if grant and not payload.idempotency_key.strip():
            raise HTTPException(422, "Room create_session requires a stable idempotency_key")
        host_id = payload.host
        node = fed_node(host_id)
        if host_id != "localhost" and node is None:
            try:
                remote_hosts.get_host(host_id)
            except KeyError as exc:
                raise HTTPException(404, "remote host not found") from exc
        if node is not None and not node["enabled"]:
            raise HTTPException(403, "该子节点已停用")
        agent = (payload.agent or "").strip().lower()
        if payload.bot_name:
            if payload.path:
                raise HTTPException(
                    422, "Bot 使用所属节点分配的目录，不能指定工作目录")
            if node is not None and not node["allow_bot_create"]:
                raise HTTPException(403, "这台子节点已关闭新建 Bot")
            if host_id != "localhost" and node is None:
                raise HTTPException(
                    422, "Bot 只能在所属节点创建，不能在 SSH 远端主机新建")
        if payload.bot_id:
            if payload.path:
                raise HTTPException(
                    422, "Bot 使用所属节点分配的目录，不能指定工作目录")
            if host_id == "localhost":
                try:
                    bot = await asyncio.to_thread(
                        bot_home.get, payload.bot_id)
                except Exception as exc:  # noqa: BLE001
                    raise HTTPException(
                        422, "bot_id does not name an existing Bot "
                             "on localhost") from exc
                if agent and agent != str(bot.get("agent") or "").lower():
                    raise HTTPException(
                        422, "Bot 已绑定其他 harness")
                agent = str(bot.get("agent") or "").lower()
            elif node is not None:
                try:
                    catalog = await asyncio.to_thread(
                        federation.FedTransport(node).client.bot_catalog,
                        False)
                except Exception as exc:  # noqa: BLE001
                    raise HTTPException(
                        503, "子节点 Bot 接口不可用，无法核对 bot_id") from exc
                bot = next((item for item in catalog.get("bots") or []
                            if item.get("id") == payload.bot_id), None)
                if bot is None:
                    raise HTTPException(
                        422, "bot_id does not name an existing Bot "
                             f"on host {host_id}")
                if agent and agent != str(bot.get("agent") or "").lower():
                    raise HTTPException(422, "Bot 已绑定其他 harness")
                agent = str(bot.get("agent") or "").lower()
            else:
                raise HTTPException(
                    422, "Bot chat 只能在所属节点打开，不能在 SSH "
                         "远端主机创建")
        if not agent:
            raise HTTPException(
                422, "harness creation requires an agent or bot_id; "
                     "bare shells are not room members")
        detail = await room_op(room_store.get_room, room_id,
                               room_mod.HUMAN)
        settings = detail["room"]["settings"]
        limits = dict(settings["harness_limits"])
        limits["hosts"] = [resolve_mcp_host(host)
                           for host in limits["hosts"]]
        # Explicit owner approval for just this child launch. Never edit
        # room settings or extend a coordinator's grant as a side effect.
        if child_once and grant is None and node is not None:
            limits["hosts"].append(host_id)
        settings = {**settings, "harness_limits": limits}
        creations = await room_op(
            room_store.harness_creations, room_id,
            grant_id=grant["grant_id"] if grant else "",
            member_ref=grant["member_ref"] if grant
            else room_mod.HUMAN["member_ref"],
            exclude_scope_key=exclude_scope_key)
        try:
            room_mod.check_harness_limits(
                settings, hosts=[host_id], workspace=payload.path,
                agent=agent, creations=creations,
                workspace_lexical=host_id != "localhost")
        except room_mod.RoomError as exc:
            raise HTTPException(exc.status, exc.detail) from exc
        if node is None:
            installed = await agents_for(host_id)
        elif not payload.bot_id:
            # Check the execution node, never the parent's local binaries.
            # Its admin-only create endpoint validates again at launch.
            if grant and payload.path:
                raise HTTPException(403, "子节点的协调员只能使用默认目录")
            try:
                catalog = await asyncio.to_thread(
                    federation.FedTransport(node).client.bot_catalog, False)
            except federation.FederationAccessError as exc:
                raise HTTPException(403, "子节点未授予整机管理权限") from exc
            except federation.FederationError as exc:
                raise HTTPException(503, "无法读取子节点 harness 列表") from exc
            installed = catalog.get("agents") or []
        else:
            installed = None  # The Bot catalog above supplied the agent.
        if installed is not None and not any(item.get("name") == agent for item in installed):
            raise HTTPException(422, f"agent not installed on host {host_id}: {agent}")
        if payload.full_access and (agent not in agent_catalog.FULL_ACCESS_FLAGS or
                (node is not None and agent not in (catalog.get("launch_permissions") or []))):
            raise HTTPException(422, "该主机不支持此工具的完整授权，请更新主机或取消 YOLO")
        return agent, (str(bot.get("name") or "") if payload.bot_id else payload.bot_name)

    def room_profile(target):
        binding = target.get("binding") or {}
        token = binding.get("bot_chat", "")
        if not token:
            return None
        if target["member_ref"].count("~") > 1:
            raise HTTPException(422, "请在 Bot 直属节点的聊天室添加该 Bot")
        if not re.fullmatch(r"[a-f0-9]{24}/[a-f0-9]{24}", token):
            raise HTTPException(409, "无法核对 Bot 身份，不能将私聊直接加入聊天室")
        return binding.get("machine") or "localhost", token.split("/")[0]

    async def room_bot_from_pane(room_id, target, role=None, *, full_access=False, child_once=False):
        host, bot_id = room_profile(target)
        return await room_create_harness(room_id, {
            "host": host, "bot_id": bot_id, "role": role,
            "full_access": full_access, "child_once": child_once,
            "idempotency_key": "join-" + hashlib.sha256(
                f"{host}:{target['binding']['bot_chat']}:{full_access}".encode()).hexdigest()[:32]})

    async def room_create_harness(room_id: str, args: dict) -> dict:
        """Human-owner REST create-harness: create via the same
        create_session path (idempotency + room harness limits), then add
        the pane as a joined member.  Coordinators instead call
        create_session with their grant header, then room_invite."""
        agent = str(args.get("agent") or "").strip()
        bot_name = str(args.get("bot_name") or "").strip()
        bot_id = str(args.get("bot_id") or "").strip()
        if not agent and not bot_id and not bot_name:
            raise HTTPException(422, "agent or bot_id is required")
        if bot_name and not agent:
            raise HTTPException(422, "agent is required with bot_name")
        # Generated names derive from the intent (room + idempotency
        # key) so a retry reuses the same name and fingerprint instead
        # of minting a fresh session name per attempt (#413).  Without
        # a key there is no intent to reuse; the creation layer mints
        # and returns one.
        intent_key = str(args.get("idempotency_key") or "").strip()
        generated_suffix = (
            hashlib.sha256(f"{room_id}\x1f{intent_key}".encode())
            .hexdigest()[:6] if intent_key else secrets.token_hex(3))
        name = str(args.get("name") or "").strip() or (
            f"{bot_name}-chat-{generated_suffix}" if bot_name
            else f"room-{agent or 'bot'}-{generated_suffix}")
        host = resolve_mcp_host(str(args.get("host") or "localhost"))
        profile = bot_id or (bot_home.profile_id(bot_name) if bot_name else "")
        existing = None
        if profile:
            info = await room_op(room_store.owner_detail, room_id)
            existing = next((m for m in info["members"]
                             if m.get("bot_id") == profile and m.get("bot_host") == host), None)
            if existing and not existing["dedicated_chat"]:
                raise HTTPException(409, "此 Bot 仍使用旧会话，请先核对待投递消息并移除旧成员")
        if not existing:
            await room_op(room_store.assert_can_add, room_id, dict(room_mod.HUMAN))
        try:
            payload = SessionCreateRequest(
                host=host, name=name, path=str(args.get("path") or ""),
                agent=agent, bot_name=bot_name, bot_id=bot_id,
                full_access=args.get("full_access", False),
                interface_mode=str(args.get("interface_mode") or ""),
                idempotency_key=str(args.get("idempotency_key") or ""))
        except ValidationError as exc:
            raise HTTPException(422, str(exc)) from exc
        result = await create_session_idempotent(
            payload, human_room_id=room_id, child_once=args.get("child_once", False))
        panes = result.get("panes") or []
        if not panes:
            raise HTTPException(503, "harness session created but no pane was reported")
        pane = panes[0]
        try:
            descriptor = await room_descriptor(pane["id"],
                                               with_conversation=True)
            if profile or (agent == "agy" and host == "localhost"):
                # A new tmux window can briefly report its startup shell.
                # Do not install a grant or bind that shell as the Bot.
                for delay in ((0.15, 0.35, 0.7, 1.2) if host == "localhost" else ()):
                    if descriptor["binding"].get("provider") not in room_mod.SHELL_PROVIDERS:
                        break
                    await asyncio.sleep(delay)
                    descriptor = await room_descriptor(pane["id"], with_conversation=True)
            if profile:
                binding = descriptor["binding"]
                if binding.get("provider") in room_mod.SHELL_PROVIDERS:
                    raise HTTPException(409, "独立 Chat 正在启动，请稍后重新添加同一 Bot")
                if (binding.get("provider") != result.get("room_bot_agent") or
                        binding.get("bot_chat") != pane.get("bot_chat") or
                        binding.get("machine") != host or not binding.get("pane_pid")):
                    raise HTTPException(409, "独立 Chat 窗格身份已变化，请刷新")
                if result.get("room_bot_name"):
                    descriptor["display_name"] = f"{binding['handle']} {result['room_bot_name']}"
                if existing:
                    await room_op(room_store.verify_live, existing["binding"], binding)
                    if existing["member_ref"] != descriptor["member_ref"]:
                        raise HTTPException(409, "独立 Chat 已移动，请核对成员")
            if descriptor["binding"].get("provider") in room_mod.SHELL_PROVIDERS \
                    and agent:
                descriptor["binding"]["provider"] = agent
                descriptor["display_name"] = f"{descriptor['binding']['handle']} {agent}"
        except HTTPException:
            if profile:
                raise
            handle = pane.get("handle") or (
                f"#{pane['number']}" if pane.get("number") else pane["id"])
            descriptor = {"member_ref": pane["id"], "kind": "pane",
                          "display_name": f"{handle} {agent or 'bot'}",
                          "binding": {"handle": handle, "host": host,
                                      "machine": host,
                                      "pane_pid": str(pane.get("pane_pid") or ""),
                                      "session": pane.get("session") or "",
                                      "provider": agent,
                                      **({"bot_chat": str(pane["bot_chat"])}
                                         if pane.get("bot_chat") else {})}}
        try:
            added = await room_op(room_store.add_member, room_id,
                                  dict(room_mod.HUMAN), descriptor,
                                  state="joined",
                                  role=existing["role"] if existing else str(args.get("role") or "member"))
        except HTTPException as exc:
            raise HTTPException(
                exc.status_code,
                f"harness pane {pane['id']} was created but could not join "
                f"the room: {exc.detail}") from exc
        detail = await room_op(room_store.get_room, room_id, room_mod.HUMAN)
        await room_join_project(detail["room"]["project_name"], [descriptor])
        return {"member": room_public(added["member"]),
                **({"dedicated_chat": True} if profile else {}),
                "pane": {"id": pane["id"], "number": pane.get("number"),
                         "handle": pane.get("handle") or descriptor["binding"].get("handle")},
                "duplicate": bool(result.get("duplicate")),
                "idempotency_key": result.get("idempotency_key", "")}

    async def room_resolve_mentions(room_id: str, values) -> list[str]:
        mentions = []
        for value in values or ():
            text = str(value or "").strip()
            if text in ("@all", "all", room_mod.HUMAN["member_ref"]):
                mentions.append(text)
                continue
            member = await room_op(room_store.find_member, room_id, text)
            if member is not None:
                mentions.append(member["member_ref"])
                continue
            try:
                mentions.append((await room_descriptor(text))["member_ref"])
            except HTTPException as exc:
                if exc.status_code == 403:
                    raise
                raise HTTPException(
                    422, f"unknown mention target: {value}") from exc
        return mentions

    room_file_locks = [asyncio.Lock() for _ in range(16)]
    room_copy_slots = asyncio.Semaphore(3)

    async def room_materialize(room_id, actor, messages):
        """Only for accepted exact wake seqs. No transfer on polling/history."""
        ref = actor["member_ref"]
        host, _ = split_pane_ref(ref)
        pinned = await file_target(ref) if host != "localhost" else None
        if pinned:
            transport, _, pane = pinned
            binding = actor.get("binding") or {}
            if any(binding.get(k) and str(binding[k]) != str(pane.get(k) or "")
                   for k in ("pane_pid", "session", "bot_chat")):
                raise HTTPException(403, "attachment recipient changed")
        paths = {}
        for msg in messages:
            for item in msg.get("attachments", []):
                ident = item["id"]
                source, _ = await room_op(room_store.attached_file, room_id, ident, actor)
                if not await asyncio.to_thread(room_mod.content_matches, source, item):
                    raise HTTPException(409, "room attachment integrity check failed")
                if not pinned:
                    paths[ident] = str(source)
                    continue
                # A mounted room share can avoid a copy entirely. Presence or
                # a matching filename/size alone doesn't prove file identity.
                async with room_file_locks[hash((host, ident)) % len(room_file_locks)], room_copy_slots:
                    async def matches(path):
                        return await asyncio.to_thread(room_mod.remote_matches, transport, str(path), item)
                    if await matches(source):
                        paths[ident] = str(source)
                        continue
                    cwd = pane.get("path") or ""
                    if not os.path.isabs(cwd):
                        raise HTTPException(409, "attachment target has no absolute working directory")
                    directory = Path(cwd) / "upload_files" / room_id / ident
                    dest = directory / source.name
                    if not await matches(dest):
                        await mcp_send_file_chunked(ref, source.name, str(directory), source,
                                                    "room-" + secrets.token_hex(8), pinned=pinned)
                        if not await matches(dest):
                            raise HTTPException(503, "relay file verification failed; retry the same room_read")
                    paths[ident] = str(dest)
        return paths

    async def room_tool(actor: dict, name: str, args: dict,
                        grant: dict | None = None) -> dict:
        """The eight room tools, grant-scoped.  Membership and role are
        re-checked in the store on every call."""
        args = args or {}
        if name not in room_mod.TOOL_OPS:
            raise HTTPException(404, f"unknown room tool: {name}")
        if grant is not None:
            if room_mod.TOOL_OPS[name] not in grant["ops"]:
                raise HTTPException(
                    403, f"room grant does not carry the "
                         f"{room_mod.TOOL_OPS[name]} op for {name}")
            if name == "list_rooms":
                detail = await room_op(room_store.get_room, grant["room_id"],
                                       actor)
                return room_public({"rooms": [detail["room"]]})
            if name != "create_room":
                room_id = await room_op(room_store.resolve_room, args.get("room"))
                if room_id != grant["room_id"]:
                    raise HTTPException(
                        403, "room grant is bound to another room")
        if name == "list_rooms":
            return room_public(await room_op(room_store.list_rooms, actor))
        if name == "create_room":
            members = [await room_descriptor(target, with_conversation=True, skip_bot_history=True)
                       for target in args.get("members") or ()]
            if room_profile(actor) or any(room_profile(m) for m in members):
                raise HTTPException(403, "Bot 必须使用新房间专属 Chat，请由房主创建聊天室后添加 Bot")
            project = (project_name(args.get("project_name"))
                       if str(args.get("project_name") or "").strip() else "")
            if project and actor["member_ref"] != room_mod.HUMAN["member_ref"]:
                # Project membership is owner state: an agent's room
                # creation must not move panes into a project without
                # explicit project authorization, which phase 1 does
                # not grant.  Refuse explicitly, change nothing.
                raise HTTPException(
                    403, "agents cannot set project_name on create_room "
                         "(project membership needs explicit owner "
                         "authorization); create the room without it or "
                         "ask the human owner")
            result = await room_op(
                room_store.create_room, actor, str(args.get("name") or ""),
                str(args.get("topic") or ""), members, project)
            if actor["member_ref"] == room_mod.HUMAN["member_ref"]:
                await room_join_project(project, members)
            room_dispatcher.notify()
            return room_public(result)
        room_id = await room_op(room_store.resolve_room, args.get("room"))
        if name == "join_room":
            result = await room_op(room_store.join_room, room_id, actor)
        elif name == "leave_room":
            result = await room_op(room_store.leave_room, room_id, actor)
        elif name == "room_members":
            return room_public(await room_op(room_store.members, room_id, actor))
        elif name == "room_read":
            options = dict(after_seq=args.get("after_seq") or 0, limit=args.get("limit") or 100,
                           before_seq=args.get("before_seq"), latest=args.get("latest") is True,
                           seqs=args.get("seqs"), start=args.get("start", False),
                           grant_id=grant["grant_id"] if grant else None)
            result = await room_op(room_store.read, room_id, actor, prepare=True, **options)
            if options["start"] and any(m.get("attachments") for m in result["messages"]):
                try:
                    paths = await room_materialize(room_id, actor, result["messages"])
                except (OSError, RuntimeError, ValueError, TmuxError, federation.FederationError) as exc:
                    raise HTTPException(503, "room file relay unavailable; retry the same room_read") from exc
                if grant:
                    await room_grant_actor(grant)
                result = await room_op(room_store.read, room_id, actor, **options)
                for message in result["messages"]:
                    files = message.get("attachments", [])
                    for file in files:
                        file["path"] = paths[file["id"]]
                    if files:
                        names = " & ".join(f["path"] for f in files)
                        message["attachment_prompt"] = f"user uploaded file “{names}”"
            return room_public(result)
        elif name == "room_invite":
            target = await room_descriptor(str(args.get("target") or ""),
                                           with_conversation=True, skip_bot_history=True)
            if profile := room_profile(target):
                seat = await room_op(room_store.bot_chat, room_id, *profile)
                if not seat or target["binding"]["bot_chat"] != profile[1] + "/" + seat["chat_id"]:
                    raise HTTPException(403, "不能邀请私聊。请先用 create_session 和 bot_id 创建本房间专属 Chat")
                live = await room_descriptor(target["member_ref"], with_conversation=True)
                await room_op(room_store.verify_live, target["binding"], live["binding"])
                target = live
            result = await room_op(room_store.add_member, room_id, actor, target,
                                   state="invited",
                                   role=args.get("role") or None)
        elif name == "room_send":
            mentions = await room_resolve_mentions(room_id, args.get("mentions"))
            result = await room_op(
                room_store.send, room_id, actor, str(args.get("text") or ""),
                mentions=mentions, reply_to=args.get("reply_to"),
                client_msg_id=str(args.get("client_msg_id") or ""))
        else:  # pragma: no cover - TOOL_OPS guard above
            raise HTTPException(404, f"unknown room tool: {name}")
        room_dispatcher.notify()
        return room_public(result)

    async def room_grant_tool(grant: dict, name: str, args: dict) -> dict:
        actor = await room_grant_actor(grant, (args or {}).get("caller"))
        clean = {key: value for key, value in (args or {}).items()
                 if key != "caller"}
        return await room_tool(actor, name, clean, grant=grant)

    async def room_deliver(room, member, messages, text, *, claim_id):
        """Dispatch one envelope to a pane, or refuse.

        Never inject into an unknown destination (#413): capture
        failure, an unclassifiable screen, a pending permission/form
        prompt, a transcript that says the harness is waiting on the
        human, or any binding drift (pid/session/bot_chat/machine/
        provider/conversation) all defer or fail explicitly -- the
        paste only happens into a verified idle harness conversation."""
        ref, kind = member["member_ref"], member["kind"]
        if ref in restarting_panes:
            raise room_mod.DeliveryDefer(5.0, "harness restart in progress")
        if kind in room_mod.DEFERRED_KINDS or chat_ref(ref) \
                or bot_mailbox.name_of(ref):
            raise room_mod.DeliveryFailed(room_mod.DEFERRED_DETAIL)
        chat_loop()
        try:
            transport, actual, pane, host = await asyncio.to_thread(relay_target, ref)
        except HTTPException as exc:
            if exc.status_code in (409, 503):
                raise room_mod.DeliveryDefer(5.0, str(exc.detail)) from exc
            raise room_mod.DeliveryFailed(str(exc.detail)) from exc
        # Dispatch-time binding check: %N is reused, so the pane pid /
        # session / bot_chat / machine snapshot -- not the number --
        # is identity.  A rebound pane is never pasted into.
        binding = member.get("binding") or {}
        bound_pid = str(binding.get("pane_pid") or "")
        live_pid = str(pane.get("pane_pid") or "")
        if bound_pid and live_pid and bound_pid != live_pid:
            raise room_mod.DeliveryFailed(
                "pane was replaced since joining (pid changed)")
        if bound_pid and not live_pid:
            raise room_mod.DeliveryDefer(5.0, "pane pid unavailable")
        if binding.get("bot_chat") and pane.get("bot_chat") \
                and binding["bot_chat"] != pane["bot_chat"]:
            raise room_mod.DeliveryFailed("bot chat changed since joining")
        if binding.get("bot_chat") and not pane.get("bot_chat"):
            raise room_mod.DeliveryFailed(
                "pane is no longer the bound Bot chat")
        if binding.get("session") \
                and pane.get("session") != binding["session"]:
            raise room_mod.DeliveryFailed(
                "pane session changed since joining "
                f"({binding['session']} -> {pane.get('session')})")
        bound_machine = str(binding.get("machine") or "")
        live_machine = split_pane_ref(ref)[0] or host or "localhost"
        if bound_machine and bound_machine != live_machine:
            raise room_mod.DeliveryFailed(
                f"pane machine changed since joining "
                f"({bound_machine} -> {live_machine})")
        provider = pane_provider(pane)
        bound_provider = str(binding.get("provider") or "")
        native_agy = ""
        agy_owner = False
        if bound_provider == "agy" and transport is tmux and live_pid and bound_pid:
            agy_owner = chat_ipc.available(live_pid, "agy")
            if not agy_owner and provider in room_mod.SHELL_PROVIDERS | {"agy"}:
                native_agy = await asyncio.to_thread(agy_room.native_session, live_pid)
                if native_agy:
                    provider = "agy"
                elif provider == "agy":
                    raise room_mod.DeliveryDefer(5.0, "Antigravity session unavailable")
        if provider in room_mod.SHELL_PROVIDERS:
            # Never paste into a shell.  A just-created harness may not
            # be recognized yet: defer inside the ready grace, then fail
            # explicitly instead of typing into a shell prompt.
            newest = max((m.get("created_at") or 0) for m in messages) \
                if messages else 0
            joined = member.get("joined_at") or 0
            if time.time() - max(newest, joined) < room_mod.HARNESS_READY_GRACE:
                raise room_mod.DeliveryDefer(
                    5.0, "harness not ready yet (provider unrecognized)")
            raise room_mod.DeliveryFailed(
                "pane is not running a recognized harness "
                f"(provider={provider or 'unknown'}); not pasting into a shell")
        if bound_provider not in room_mod.SHELL_PROVIDERS \
                and provider != bound_provider:
            raise room_mod.DeliveryFailed(
                f"pane provider changed since joining "
                f"({bound_provider} -> {provider})")
        # Conversation identity + transcript waiting state.  A bound
        # conversation must be verifiable and unchanged; an unbound
        # one is recorded on first verified dispatch (TOFU) so later
        # same-pane session switches are caught.
        bound_conversation = str(binding.get("conversation_id") or "")
        setup = len(messages) == 1 and messages[0].get("setup")
        first_turn = False
        try:
            if native_agy:
                transcript = {"provider": "agy", "session_id": native_agy}
            elif agy_owner:
                # The ACP terminal is a mirror. Its last line may be output,
                # while the actual owner knows about drafts, pending forms and busy turns.
                status = await asyncio.to_thread(chat_ipc.query, live_pid, actual, {"mode_status": True}, "agy")
                transcript = {"provider": "agy", "session_id": status.get("session"),
                              "waiting": status.get("status") != "idle"}
            else:
                transcript = await read_pane_transcript(
                    ref, pane, 1, True, target=(transport, actual))
        except Exception as exc:
            # Both local TmuxError and SSH RuntimeError use the exact empty
            # session sentinel. Distinguish first-run setup from binding drift.
            if bound_conversation or str(exc) != "this session has no messages yet":
                raise room_mod.DeliveryDefer(
                    5.0, "cannot verify bound conversation identity "
                    f"({type(exc).__name__})") from exc
            # Only an owner-authored setup event may initialize a fresh
            # harness. An ordinary mention must still have a native ID.
            if not (setup and live_pid and bound_pid and binding.get("session")
                    and provider == bound_provider and pane.get("command")):
                raise room_mod.DeliveryDefer(5.0, "waiting for native conversation id") from exc
            transcript = {}
            first_turn = True
        if not first_turn and (not transcript or not str(transcript.get("session_id") or "").strip()):
            raise room_mod.DeliveryDefer(5.0, "waiting for native conversation id")
        if pane.get("turn_status") == agent_status.BUSY:
            raise room_mod.DeliveryDefer(5.0, "native turn is busy")
        if transcript.get("waiting"):
            raise room_mod.DeliveryDefer(
                5.0, "harness is waiting on a human decision")
        live_provider = str(transcript.get("provider") or "")
        if live_provider and bound_provider \
                and live_provider != bound_provider:
            raise room_mod.DeliveryFailed(
                f"pane provider changed since joining "
                f"({bound_provider} -> {live_provider})")
        live_conversation = str(transcript.get("session_id") or "")
        if bound_conversation:
            if live_conversation != bound_conversation:
                raise room_mod.DeliveryFailed(
                    "harness conversation changed since joining "
                    "(same pane, different session)")
        # Older SSH memberships predate Bot metadata in the pane list.
        # Pin it alongside the verified native ID before checking read access.
        if not first_turn and (not bound_conversation or (pane.get("bot_chat") and not binding.get("bot_chat"))):
            recorded = await room_op(
                room_store.bind_conversation, room["id"], ref,
                live_conversation, pane.get("bot_chat") or "")
            if not recorded:
                raise room_mod.DeliveryFailed(
                    "harness conversation changed since joining "
                    "(same pane, different session)")
        # Readiness: an unavailable or ambiguous screen defers.  The
        # old best-effort "" screen classified unknown and still sent.
        try:
            if native_agy:
                screen = await asyncio.to_thread(transport.cursor_frame, actual)
            elif not agy_owner:
                screen = await asyncio.to_thread(transport.capture, actual, 60)
        except Exception as exc:  # noqa: BLE001 - readiness unknown
            raise room_mod.DeliveryDefer(
                5.0, f"pane capture unavailable ({type(exc).__name__}); "
                     "not injecting blind") from exc
        if native_agy:
            if not agy_room.empty_composer(screen, actual, live_pid):
                raise room_mod.DeliveryDefer(5.0, "waiting for an empty Antigravity input")
            state = "idle"
        else:
            state = "idle" if agy_owner else relay.classify(screen)
        if state == "busy":
            raise room_mod.DeliveryDefer(5.0, "pane is busy")
        if state == "unknown" and provider == "codex" and live_pid and "› Ask Codex to do anything" in screen:
            # Only pay for a physical cursor frame on the ambiguous path.
            capture_frame = getattr(transport, "cursor_frame", None)
            if capture_frame:
                try:
                    frame = await asyncio.to_thread(capture_frame, actual)
                except Exception as exc:
                    raise room_mod.DeliveryDefer(5.0, "Codex cursor unavailable") from exc
                if relay.codex_empty_composer(frame, actual, live_pid):
                    state = "idle"
        if state != "idle":
            raise room_mod.DeliveryDefer(
                5.0, f"pane readiness ambiguous (classify={state}); "
                     "not injecting blind")
        # Pending permission/form prompt: same guard the scoped relay
        # applies before pasting (read_prompt -> native_interaction).
        try:
            prompt, _prompt_text = await read_prompt(ref)
        except HTTPException as exc:
            raise room_mod.DeliveryDefer(
                5.0, f"prompt state unavailable ({exc.detail}); "
                     "not injecting blind") from exc
        except Exception as exc:  # noqa: BLE001
            raise room_mod.DeliveryDefer(
                5.0, f"prompt state unavailable "
                     f"({type(exc).__name__}); not injecting blind") from exc
        if prompt:
            raise room_mod.DeliveryDefer(
                5.0, "pane has a pending permission/form prompt")
        if first_turn:
            if not relay.fresh_room_composer(provider, pane["command"], screen):
                raise room_mod.DeliveryDefer(5.0, "waiting for an empty harness input")
        # State may have changed during network and transcript reads.
        live = dict(pane_pid=live_pid, session=pane.get("session"), machine=live_machine,
                    bot_chat=pane.get("bot_chat"), provider=provider,
                    conversation_id=live_conversation)
        managed, direct = await room_op(room_store.check_wake, room["id"], ref, messages,
                                        claim_id=claim_id, live=live)
        if direct:
            text = direct
        if managed:
            text += room_access.hint(managed, [m["seq"] for m in messages],
                                     member.get("state") == "invited", direct=bool(direct))
        try:
            if native_agy:
                sent = await asyncio.to_thread(agy_room.send, transport, actual, live_pid, native_agy, text)
            elif agy_owner:
                status = await asyncio.to_thread(chat_ipc.query, live_pid, actual, {"mode_status": True}, "agy")
                if status.get("status") != "idle" or status.get("session") != live_conversation:
                    raise room_mod.DeliveryDefer(5.0, "Antigravity owner no longer idle")
                else:
                    result = await asyncio.to_thread(chat_ipc.query, live_pid, actual, {
                        "prompt": text, "source": "room", "client_id": claim_id,
                        "room_session": live_conversation}, "agy")
                    if result.get("status") in ("busy", "stale", "absent"):
                        raise room_mod.DeliveryDefer(5.0, "Antigravity owner not ready")
                    sent = result.get("status") in ("submitted", "queued", "duplicate")
            else:
                sent = await asyncio.to_thread(transport.send, actual, text, True, pane=pane)
        except room_mod.DeliveryDefer:
            raise
        except HTTPException as exc:
            reason = f"Bot submission HTTP {exc.status_code}" if direct else str(exc.detail)
            if exc.status_code == 409:
                raise room_mod.DeliveryDefer(5.0, reason) from exc
            raise room_mod.DeliveryUncertain(reason) from exc
        except Exception as exc:  # noqa: BLE001 - the paste may have landed
            reason = type(exc).__name__ if direct else f"{type(exc).__name__}: {exc}"
            raise room_mod.DeliveryUncertain(reason) from exc
        if sent is False:
            raise room_mod.DeliveryUncertain("pasted but not submitted")

    def room_audit(batch, state, text):
        room, member = batch["room"], batch["member"]
        sender = batch["messages"][-1]["sender_ref"] if batch["messages"] else ""
        source = f"room:{room['id']}"
        relay_log.appendleft({"at": time.time(), "target": member["member_ref"],
                              "source": source, "status": state,
                              "question": text[:400], "elapsed": 0})
        call = calls_store.start(sender, member["member_ref"], text[:20000], source)
        calls_store.finish(call.id, status="ok" if state == "submitted" else "error",
                           error="" if state == "submitted" else state)

    room_dispatcher = room_mod.RoomDispatcher(
        room_store, room_deliver, relay_locks, audit=room_audit, preflight=True,
        poll=float(os.environ.get("TMUX_WEB_ROOM_POLL") or 1))
    app.state.room_dispatcher = room_dispatcher

    room_uploads = chunk_uploads.Uploads()

    @app.put("/api/rooms/{room_id}/uploads/{token}")
    async def room_upload(request: Request, room_id: str, token: str, name: str,
                          total: int, offset: int):
        require_room_owner(request)
        await room_op(room_store.check_files_room, room_id)
        if not re.fullmatch("[a-f0-9]{24,32}", token):
            raise HTTPException(422, "invalid upload id")
        if total > 32 * 1024 * 1024:
            raise HTTPException(413, "聊天室单个附件最多 32 MiB")

        async def finish(stream):
            return await room_op(room_store.store_file, room_id, name, total, stream)
        return await room_uploads.chunk((room_id, token), name, total, offset, request, finish)

    @app.get("/api/rooms/{room_id}/files/{ident}")
    async def room_file(request: Request, room_id: str, ident: str, download: bool = False):
        grant = await room_grant_from_header(request)
        if grant is None:
            require_room_owner(request)
            actor = room_mod.HUMAN
        else:
            if grant["room_id"] != room_id or "read" not in grant["ops"]:
                raise HTTPException(403, "room file read denied")
            actor = await room_grant_actor(grant)
        path, name = await room_op(room_store.attached_file, room_id, ident, actor)
        media = mimetypes.guess_type(name)[0]
        inline = not download and media in {"image/png","image/jpeg","image/gif","image/webp",
                                           "image/avif","application/pdf"}
        return FileResponse(path, filename=name,
            media_type=media if inline else "application/octet-stream",
            content_disposition_type="inline" if inline else "attachment",
            headers={"Cache-Control":"private, no-store", "X-Content-Type-Options":"nosniff",
                     "Content-Security-Policy":"default-src 'none'; sandbox"})

    @app.post("/api/rooms/{room_id}/avatar")
    async def set_member_icon(request: Request, room_id: str, payload: RoomAvatarRequest):
        require_room_owner(request)
        return await room_op(room_store.set_icon, room_id, payload.member_ref, payload.avatar)

    @app.put("/api/hosts/{host_id}/bots/{ident}/avatar")
    async def set_bot_icon(request: Request, host_id: str, ident: str, payload: RoomAvatarRequest):
        require_room_owner(request)
        data = await list_host_agents(request, host_id)
        if not any(bot["id"] == ident for bot in data.get("bots", [])):
            raise HTTPException(404, "unknown bot")
        return await room_op(room_store.set_icon, "bot:"+host_id, ident, payload.avatar)

    @app.get("/api/rooms")
    async def list_rooms_route(request: Request):
        require_room_owner(request)
        return room_public(await room_op(room_store.list_rooms, room_mod.HUMAN))

    @app.post("/api/rooms")
    async def create_room_route(request: Request, payload: RoomCreateRequest):
        require_room_owner(request)
        members, bots = [], {}
        for target in payload.members:
            item = await room_descriptor(target, with_conversation=True, skip_bot_history=True)
            if profile := room_profile(item):
                bots.setdefault(profile, item)
            else:
                members.append(item)
        project = project_name(payload.project_name) if payload.project_name.strip() else ""
        result = await room_op(
            room_store.create_room, dict(room_mod.HUMAN), payload.name,
            payload.topic, members, project, settings=payload.settings,
            member_state="joined")
        await room_join_project(project, members)
        if bots:
            rid = result["room"]["id"]
            errors = []
            for target in bots.values():
                try:
                    await room_bot_from_pane(rid, target)
                except HTTPException as exc:
                    errors.append({"target": target["member_ref"], "error": str(exc.detail)})
            result = await room_op(room_store.owner_detail, rid)
            if errors:
                result["member_errors"] = errors
        room_dispatcher.notify()
        return room_public(result)

    @app.get("/api/rooms/{room_id}")
    async def get_room_route(request: Request, room_id: str):
        require_room_owner(request)
        detail = await room_op(room_store.owner_detail, room_id)
        detail["room"]["directory"] = str(await room_op(room_store.directory, room_id))
        return room_public(detail)

    @app.patch("/api/rooms/{room_id}")
    async def patch_room_route(request: Request, room_id: str,
                               payload: RoomPatchRequest):
        require_room_owner(request)
        result = await room_op(room_store.patch_room, room_id, name=payload.name,
                               topic=payload.topic, settings=payload.settings)
        return room_public(result)

    @app.delete("/api/rooms/{room_id}")
    async def delete_room_route(request: Request, room_id: str):
        require_room_owner(request)
        return await room_op(room_store.archive_room, room_id)

    @app.post("/api/rooms/{room_id}/members")
    async def add_room_member_route(request: Request, room_id: str,
                                    payload: RoomJoinRequest):
        require_room_owner(request)
        target = await room_descriptor(payload.target, with_conversation=True, skip_bot_history=True)
        profile = room_profile(target)
        if payload.expected_bot_id is not None and payload.expected_bot_id != (profile[1] if profile else ""):
            raise HTTPException(409, "所选窗格所属 Bot 已变化，请刷新后重试")
        if profile:
            result = await room_bot_from_pane(
                room_id, target, payload.role, full_access=payload.full_access, child_once=payload.child_once)
        else:
            if payload.full_access or payload.child_once:
                raise HTTPException(422, "加入已有窗格不会更改启动权限，请使用重启续聊")
            result = await room_op(room_store.add_member, room_id,
                                   dict(room_mod.HUMAN), target, state="joined",
                                   role=payload.role)
        await onboard_joined_member(request, room_id, result, payload.role_prompt)
        room_dispatcher.notify()
        return room_public(result)

    @app.post("/api/rooms/{room_id}/members/role")
    async def set_room_member_role_route(request: Request, room_id: str,
                                         payload: RoomMemberRequest):
        require_room_owner(request)
        if payload.role is None:
            raise HTTPException(422, "role is required")
        member = await room_op(room_store.find_member, room_id, payload.target)
        if member is None:
            member = await room_descriptor(payload.target)
        result = await room_op(room_store.set_role, room_id,
                               dict(room_mod.HUMAN), member["member_ref"],
                               payload.role)
        room_dispatcher.notify()
        return room_public(result)

    @app.post("/api/rooms/{room_id}/members/remove")
    async def remove_room_member_route(request: Request, room_id: str,
                                       payload: RoomMemberRequest):
        grant = await room_grant_from_header(request)
        if grant is not None:
            if grant["room_id"] != room_id or "remove" not in grant["ops"]:
                raise HTTPException(403, "room grant does not authorize "
                                         "removing members of this room")
            actor = await room_grant_actor(grant)
        else:
            require_room_owner(request)
            actor = dict(room_mod.HUMAN)
        member = await room_op(room_store.find_member, room_id, payload.target)
        if member is None:
            member = await room_descriptor(payload.target)
        result = await room_op(room_store.remove_member, room_id,
                               actor, member["member_ref"])
        room_dispatcher.notify()
        return result

    @app.post("/api/rooms/{room_id}/messages")
    async def send_room_message_route(request: Request, room_id: str,
                                      payload: RoomMessageRequest):
        require_room_owner(request)
        mentions = await room_resolve_mentions(room_id, payload.mentions)
        result = await room_op(
            room_store.send, room_id, dict(room_mod.HUMAN), payload.text,
            mentions=mentions, reply_to=payload.reply_to,
            client_msg_id=payload.client_msg_id or "", file_ids=payload.file_ids)
        room_dispatcher.notify()
        return room_public(result)

    @app.get("/api/rooms/{room_id}/messages")
    async def read_room_messages_route(request: Request, room_id: str,
                                       after_seq: int = 0, limit: int = 100,
                                       before_seq: int | None = None,
                                       latest: int = 0, seqs: str = ""):
        require_room_owner(request)
        wanted = None
        if seqs.strip():
            try:
                wanted = [int(item) for item in seqs.split(",")
                          if item.strip()]
            except ValueError as exc:
                raise HTTPException(422, "seqs must be comma-separated "
                                         "message seqs") from exc
            if len(wanted) > 500:
                raise HTTPException(422, "seqs is capped at 500 rows")
        return room_public(await room_op(
            room_store.read, room_id, dict(room_mod.HUMAN),
            after_seq=after_seq, limit=limit, before_seq=before_seq,
            latest=bool(latest), seqs=wanted))

    @app.post("/api/rooms/{room_id}/pause")
    async def pause_room_route(request: Request, room_id: str,
                               payload: RoomPauseRequest):
        if request.headers.get("x-tmuxweb-room-grant"):
            raise HTTPException(403, "agents cannot pause or resume their "
                                     "own room; the human owner does")
        require_room_owner(request)
        result = await room_op(room_store.set_paused, room_id,
                               dict(room_mod.HUMAN), payload.paused)
        room_dispatcher.notify()
        return room_public(result)

    @app.post("/api/rooms/{room_id}/deliveries/{seq}/{member_ref}/resolve")
    async def resolve_room_delivery_route(request: Request, room_id: str,
                                          seq: int, member_ref: str,
                                          payload: RoomResolveRequest):
        grant = await room_grant_from_header(request)
        if grant is not None:
            if grant["room_id"] != room_id or "resolve" not in grant["ops"]:
                raise HTTPException(403, "room grant does not authorize "
                                         "resolving deliveries in this room")
            actor = await room_grant_actor(grant)
        else:
            require_room_owner(request)
            actor = dict(room_mod.HUMAN)
        member = await room_op(room_store.find_member, room_id, member_ref)
        ref = member["member_ref"] if member else member_ref
        result = await room_op(room_store.resolve_delivery, room_id, actor,
                               seq, ref, payload.action)
        room_dispatcher.notify()
        return room_public(result)

    @app.get("/api/rooms/{room_id}/deliveries")
    async def list_room_deliveries_route(request: Request, room_id: str):
        require_room_owner(request)
        return {"deliveries": await room_op(room_store.deliveries, room_id)}

    @app.post("/api/fed/room-access")
    async def fed_room_access(request: Request):
        full_fed_grant(request, "admin")
        # Only the locally bundled launcher is installed. A parent cannot
        # supply executable contents, a destination path or a shell command.
        try:
            data = await request.json()
            config = data.get("config")
            if config is not None and not room_access.valid_remote(config):
                raise ValueError()
            await asyncio.to_thread(room_access.configure, None, data["id"], config)
        except (AttributeError, KeyError, TypeError, ValueError, OSError):
            raise HTTPException(422, "无法安装聊天室访问工具") from None
        return {"installed": True}

    async def room_access_target(ref):
        host, pane = split_pane_ref(ref)
        if host == "localhost":
            return None, pane
        if "~" in pane:
            raise HTTPException(409, "暂不支持跨两层主机自动授权")
        transport, actual = await asyncio.to_thread(pane_transport, ref)
        return transport, actual

    async def retire_room_access(ref, ident):
        # Revocation in SQLite is authoritative even for disconnected nodes.
        try:
            transport, _ = await room_access_target(ref)
            await asyncio.to_thread(room_access.configure, transport, ident)
        except Exception:
            LOGGER.warning("Room launcher cleanup unavailable for %s", ident)

    @app.post("/api/rooms/{room_id}/access")
    async def manage_room_access(request: Request, room_id: str, payload: RoomAccessRequest):
        require_room_owner(request)
        member = await room_op(room_store.find_member, room_id, payload.member_ref)
        if not member or member["kind"] != "pane" or member["state"] not in ("invited","joined"):
            raise HTTPException(404, "请选择已加入或受邀的成员")
        ref = member["member_ref"]
        live = await room_descriptor(ref, with_conversation=True)
        await room_op(room_store.verify_live, member["binding"], live["binding"])
        if live["member_ref"] != ref:
            raise HTTPException(409, "会话已变化，请刷新成员列表")
        current = await room_op(room_store.list_grants, room_id, active_only=True)
        previous = [g for g in current["grants"] if g["active"] and g["member_ref"] == ref]
        if set(payload.replace) != {g["grant_id"] for g in previous}:
            raise HTTPException(409, "授权已变化，请刷新成员列表")
        transport, pane = await room_access_target(ref)
        try:
            url = room_access.callback(transport is not None)
        except ValueError:
            raise HTTPException(409, "该主机尚未配置可访问的 HTTPS 服务地址") from None
        ident = "grant_" + secrets.token_hex(8)
        token = room_mod.GRANT_PREFIX + secrets.token_hex(32)
        config = dict(token=token, url=url, room=room_id, pane=pane)
        # A staged credential has no server authority. Publish it and revoke
        # the exact previous set in one transaction after installation.
        try:
            await asyncio.to_thread(room_access.configure, transport, ident, config)
            fresh = await room_descriptor(ref, with_conversation=True)
            await room_op(room_store.verify_live, live["binding"], fresh["binding"])
            result = await room_op(room_store.issue_grant, room_id, ref, payload.ops,
                                   provision=(ident,token,fresh["binding"],payload.replace))
        except HTTPException:
            await retire_room_access(ref, ident)
            raise
        except Exception:
            await retire_room_access(ref, ident)
            raise HTTPException(503, "成员主机无法安装访问工具，请检查连接、管理权限和 Python 3。原授权保留。") from None
        for prior in previous:
            if prior["managed"]:
                await retire_room_access(ref, prior["grant_id"])
        room_dispatcher.notify()
        return room_public(result)

    async def onboard_joined_member(request, room_id, result, prompt):
        if not prompt.strip():
            return
        member = result["member"]
        key = hashlib.sha256(f"{member['member_ref']}:{member['joined_at']}".encode()).hexdigest()
        try:
            result["setup"] = await assign_room_brief(request, room_id, RoomBriefRequest(
                member_ref=member["member_ref"], prompt=prompt, authorize=True,
                client_msg_id="join-" + key))
        except HTTPException as exc:
            # Membership already exists. Do not prompt a second creation.
            result["setup_error"] = str(exc.detail)

    @app.post("/api/rooms/{room_id}/members/brief")
    async def assign_room_brief(request: Request, room_id: str, payload: RoomBriefRequest):
        require_room_owner(request)
        ref = payload.member_ref
        prompt = payload.prompt.strip()
        if not prompt or room_mod.GRANT_PREFIX in prompt or "TMUXWEB_REPLY_" in prompt:
            raise HTTPException(422, "请填写角色提示词，不要包含授权或回执标记")
        member = await room_op(room_store.find_member, room_id, ref)
        if (not member or member["member_ref"] != ref or member["kind"] != "pane"
                or member["state"] != "joined" or member["muted"]):
            raise HTTPException(409, "请选择已加入且未静音的成员")
        previous = await room_op(room_store.previous_brief, room_id, ref, prompt,
                                 payload.client_msg_id, member["joined_at"])
        if previous:
            return previous
        grants = await room_op(room_store.list_grants, room_id, active_only=True)
        existing = [g for g in grants["grants"] if g["member_ref"] == ref]
        if not existing and payload.authorize:
            ops = ["read"] if member["role"] == "observer" else ["read", "send"]
            await manage_room_access(request, room_id, RoomAccessRequest(member_ref=ref, ops=ops))
        elif not any("read" in g["ops"] for g in existing):
            raise HTTPException(409, "请先授权读取，已有权限不会被自动替换")
        result = await room_op(room_store.assign_brief, room_id, ref, prompt,
                               payload.client_msg_id, member["joined_at"])
        room_dispatcher.notify()
        return result

    @app.post("/api/rooms/{room_id}/grants")
    async def issue_room_grant_route(request: Request, room_id: str,
                                     payload: RoomGrantRequest):
        require_room_owner(request)
        member = await room_op(room_store.find_member, room_id,
                               payload.member_ref)
        if member is None:
            member = await room_descriptor(payload.member_ref,
                                           with_conversation=True)
        else:
            # Snapshot the live binding (incl. conversation identity)
            # so the grant binds the pane as it is now -- this is also
            # how the human issues the creator's grant in an
            # agent-created room.
            try:
                live = await room_descriptor(member["member_ref"],
                                             with_conversation=True)
                if live["member_ref"] == member["member_ref"]:
                    await room_op(room_store.refresh_member_binding,
                                  room_id, member["member_ref"],
                                  live["binding"])
            except HTTPException:
                pass  # stored binding still governs issuance
        result = await room_op(room_store.issue_grant, room_id,
                               member["member_ref"], payload.ops)
        # Token is returned exactly once here; it is never stored in
        # plaintext, logged, put in an envelope, or written to a shared
        # cwd.  The owner configures it in that pane's MCP environment.
        return room_public(result)

    @app.get("/api/rooms/{room_id}/grants")
    async def list_room_grants_route(request: Request, room_id: str, active_only: bool = False):
        require_room_owner(request)
        return room_public(await room_op(room_store.list_grants, room_id, active_only))

    @app.delete("/api/rooms/{room_id}/grants/{grant_id}")
    async def revoke_room_grant_route(request: Request, room_id: str,
                                      grant_id: str):
        require_room_owner(request)
        result = await room_op(room_store.revoke_grant, room_id, grant_id)
        if result["grant"]["managed"]:
            await retire_room_access(result["grant"]["member_ref"], grant_id)
        return room_public(result)

    @app.post("/api/rooms/{room_id}/create-harness")
    async def create_room_harness_route(request: Request, room_id: str,
                                        payload: RoomHarnessRequest):
        require_room_owner(request)
        result = await room_create_harness(room_id, payload.model_dump())
        await onboard_joined_member(request, room_id, result, payload.role_prompt)
        room_dispatcher.notify()
        return result

    @app.post("/api/relay/rooms")
    async def relay_room_tool_route(request: Request):
        """Stdio relay entry: the twroom_ grant (header) is the identity;
        the shared token alone and caller alone are refused."""
        grant = await room_grant_from_header(request)
        if grant is None:
            raise HTTPException(
                403, "room tools require a twroom_ grant "
                     "(X-Tmuxweb-Room-Grant from TMUXWEB_ROOM_GRANT); the "
                     "shared token and caller do not authorize room tools")
        try:
            payload = await request.json()
        except ValueError as exc:
            raise HTTPException(422, "invalid JSON") from exc
        if not isinstance(payload, dict) \
                or payload.get("tool") not in mcp_relay.ROOM_TOOLS:
            raise HTTPException(422, "unknown room tool")
        arguments = payload.get("arguments")
        arguments = dict(arguments) if isinstance(arguments, dict) else {}
        if payload.get("caller") not in (None, ""):
            arguments["caller"] = payload["caller"]
        return await room_grant_tool(grant, payload["tool"], arguments)

    external_tool = bot_relay.install(
        app, store=external_routes, mailbox=mailbox, news=mailbox_news, require_auth=require_auth,
        caller=bot_caller, reply=mailbox_reply, resolve=resolve_pane_ref, federated=fed_node, identify=pane_provider,
        capture=capture_prompt, transcript=read_pane_transcript, locks=relay_locks, local=tmux,
        limit=min(upload_limit, int(os.environ.get("TMUXWEB_SEND_FILE_MAX") or 64 * 1024 * 1024)), log=relay_log,
        rooms=None)  # ext bots: rooms deferred (403)

    @app.get("/bot/{name}/api/requests")
    async def external_bot_pending(request: Request, name: str, after: str = "0", limit: int = 20,
                                   wait: int = 0, request_id: str | None = None):
        """Use the same validation and cursors for HTTP, long polling and MCP."""
        row = bot_caller(request, name)
        chat_id = inbox_chat(request)
        args = dict(after=after, limit=limit, wait=wait)
        if chat_id:
            args["chat_id"] = chat_id
        if request_id is not None:
            args["request_id"] = request_id
        result = await external_tool(row, "receive", args, scope=request.scope)
        return JSONResponse(result, headers={"Cache-Control": "no-store"})

    @app.get("/bot/{name}/api/requests/{ident}")
    async def external_bot_request(request: Request, name: str, ident: str):
        """One request and its status, by the id a notice carried. Reading is not claiming."""
        bot_caller(request, name)
        try:
            found = await asyncio.to_thread(mailbox.read, name, ident, inbox_chat(request))
        except KeyError as exc:
            raise HTTPException(404, "没有这条请求") from exc
        return JSONResponse(found, headers={"Cache-Control": "no-store"})

    @app.post("/bot/{name}/api/requests/{ident}/claim")
    async def external_bot_claim(request: Request, name: str, ident: str, payload: ExternalBotClaim | None = None):
        """Take a pending request for processing. Only the first caller succeeds, for the length of its lease."""
        bot_caller(request, name)
        try:
            found = await asyncio.to_thread(mailbox.claim, name, ident,
                                            payload.lease if payload else bot_mailbox.LEASE, inbox_chat(request),
                                            payload.claim_key if payload else "")
        except KeyError as exc:
            raise HTTPException(404, "没有这条请求") from exc
        except bot_mailbox.Taken as exc:
            if exc.status == "archived":
                return JSONResponse({"detail": "通知已归档", "status": "archived"}, status_code=409)
            return JSONResponse({"detail": "这条请求已经被领取" if exc.status == "claimed" else "这条请求已经答复过",
                                 "status": exc.status}, status_code=409, headers={"Cache-Control": "no-store"})
        return JSONResponse(found, headers={"Cache-Control": "no-store"})

    @app.post("/bot/{name}/api/requests/{ident}/reply")
    @app.post("/bot/{name}/api/inbox/{ident}/reply")
    async def external_bot_reply(request: Request, name: str, ident: str, payload: ExternalBotReply):
        bot_caller(request, name)
        if not payload.text.strip():
            raise HTTPException(422, "答复不能为空")
        try:
            repeated, handoff = await mailbox_reply(name, ident, payload.text.strip(), payload.claim_token, inbox_chat(request))
        except KeyError as exc:
            raise HTTPException(404, "没有这条请求") from exc
        except bot_mailbox.Stale:
            return JSONResponse({"detail": "这次答复不属于当前的领取：请带上最近一次 claim 返回的 claim_token",
                                 "reason": "stale_claim"}, status_code=409)
        except ValueError as exc:
            raise HTTPException(409, str(exc)) from exc
        # `recorded` is what is certain. `handoff` says what became of it; the same reply sent twice is not handed on again.
        return {"status": "recorded", "handoff": handoff, "duplicate": repeated}

    @app.get("/bot/{name}/api/openapi.json")
    async def external_bot_openapi(request: Request, name: str):
        if not bot_mailbox.NAME.fullmatch(name):
            raise HTTPException(404, "没有这个外部机器人")
        item = {"type": "object", "properties": {
            "id": {"type": "string"}, "from": {"type": "string"}, "text": {"type": "string"},
            "chat_id": {"type": "string"}, "request_id": {"type": "string"},
            "needs_reply": {"type": "boolean"}, "created": {"type": "number"},
            "status": {"type": "string", "enum": ["pending", "claimed", "replied", "archived"]},
            "event": {"type":"string"}, "task_status": {"type":"string"},
            "reply": {"type":"string"}, "error": {"type":"string"}, "exit_code": {"type":"integer"},
            "file_id": {"type":"string"}, "sha256": {"type":"string"}, "size": {"type":"integer"},
            "files": {"type":"array","items":{"type":"object"}},
            "claim_expires": {"type": ["number", "null"],
                              "description": "Unix time the claim on a request that needs a reply lapses; null otherwise."}}}
        chat = {"name": "chat_id", "in": "query", "description": (
                    "Exact chat ID. Omit for the bot-wide inbox only. The bot client must bind its main chat "
                    "explicitly. The MCP installation window has no routing role."),
                "schema": {"type": "string", "pattern": bot_mailbox.CHAT_PATTERN}}
        ident = [{"name": "id", "in": "path", "required": True, "schema": {"type": "string"}}, chat]
        problem = {"401": {"description": "bot token missing or wrong"}, "404": {"description": "no such request"}}

        def body(schema, description):
            return {"description": description, "content": {"application/json": {"schema": schema}}}
        return JSONResponse({
            "openapi": "3.1.0",
            "info": {"title": "TmuxWeb bot relay", "version": "3", "x-tmuxweb-release": RELEASE_VERSION,
                     "description": "External bot credentials only. The executor's host MCP has separate tools. "
                                    "Bot send_agent starts work with chat_id and request_id. Only the executor "
                                    "uses in_reply_to for a separate report. Send the bot token as a Bearer "
                                    "token and a User-Agent of your own. A request is pending, then claimed, then replied. "
                                    "Email prompts carry only an ID. Receive full notifications via relay/receive. After interruption, retry the same poll and reuse the same claim_key."},
            "servers": [{"url": request_origin(request) + "/bot/" + name + "/api"}],
            "components": {"securitySchemes": {"botToken": {"type": "http", "scheme": "bearer"}}},
            "security": [{"botToken": []}],
            "paths": {
                **bot_relay.paths(),
                **bot_relay.bot_files.download_spec(),
                "/requests": {"get": {
                    "operationId": "listRequests",
                    "summary": "Pending mail. Sidechats newest first, main FIFO. Follow next until null.",
                    "parameters": [chat,
                        {"name": "request_id", "in": "query",
                         "schema": {"type": "string", "pattern": "^[A-Za-z0-9_-]{8,80}$"},
                         "description": "Exact task within chat_id."},
                        {"name": "wait", "in": "query", "schema": {"type": "integer", "minimum": 0, "maximum": 50}},
                        {"name": "after", "in": "query", "required": False, "schema": {"type": "string", "default": "0"},
                         "description": "The `next` value of the previous page."},
                        {"name": "limit", "in": "query", "required": False,
                         "schema": {"type": "integer", "minimum": 1, "maximum": 50, "default": 20}}],
                    "responses": {"200": body({"type": "object", "properties": {
                        "requests": {"type": "array", "items": item},
                        "next": {"type": ["string", "null"], "description": "null when this is the last page"}}},
                        "pending requests"), "401": problem["401"], "422": {"description": "after is not a cursor"}}}},
                "/requests/{id}": {"get": {
                    "operationId": "readRequest",
                    "summary": "Read one request and its status by id. Reading is not claiming.",
                    "parameters": ident,
                    "responses": {"200": body(item, "the request; skip it when status is replied"), **problem}}},
                "/requests/{id}/claim": {"post": {
                    "operationId": "claimRequest",
                    "summary": "Take a pending request for processing. Exactly one call succeeds.",
                    "description": "A claim on a request that needs a reply is a lease (default 1800 s, 60-86400): "
                                   "unanswered when it lapses, the request is pending again. Reclaim before replying "
                                   "after expiry. Reuse the same random claim_key to recover a lost claim response.",
                    "parameters": ident,
                    "requestBody": {"required": False, "content": {"application/json": {"schema": {
                        "type": "object", "properties": {"claim_key": {"type": "string", "pattern": "^[a-f0-9]{32}$"}, "lease": {
                            "type": "integer", "minimum": 60, "maximum": 86400, "default": 1800}}}}}},
                    "responses": {"200": body(dict(item, properties=dict(item["properties"], claim_token={
                        "type": "string", "description": "Send this with the reply. A later claim gets another."})),
                                             "claimed by this call; status is now claimed"),
                                  "409": body({"type": "object", "properties": {"status": {"type": "string"}}},
                                              "already claimed or replied (see status): do not process it again"),
                                  **problem}}},
                "/requests/{id}/reply": {"post": {
                    "operationId": "replyToRequest",
                    "summary": "Answer one request by its id, once.",
                    "description": "status=recorded means the reply is stored. handoff says what became of it: "
                                   "returned (to an ask still waiting), sent (as a message to the asker's session, "
                                   "not a confirmation that it was read), failed (that message could not be sent; "
                                   "the reply stays stored), none (nobody to tell). Sending the same text again "
                                   "returns duplicate=true and hands on nothing new.",
                    "parameters": ident,
                    "requestBody": {"required": True, "content": {"application/json": {"schema": {
                        "type": "object", "required": ["text"], "properties": {
                            "text": {"type": "string"},
                            "claim_token": {"type": "string", "description":
                                            "The claim_token of your claim. Required once the request has been claimed; "
                                            "omit it only when replying without a claim."}}}}}},
                    "responses": {"200": body({"type": "object", "properties": {
                        "status": {"type": "string", "enum": ["recorded"]}, "duplicate": {"type": "boolean"},
                        "handoff": {"type": "string", "enum": ["returned", "sent", "failed", "none"]}}}, "reply stored"),
                                  "409": {"description": "already answered with a different text, or (reason="
                                                         "stale_claim) the claim_token is not that of the current claim"},
                                  "422": {"description": "empty reply"}, **problem}}},
                "/inbox": {"get": {
                    "operationId": "readInbox", "deprecated": True,
                    "summary": "First interface: unanswered requests, with long poll. Prefer listRequests.",
                    "description": "Requests with needs_reply=true stay listed until answered. "
                                   "Notices (needs_reply=false) are consumed by this call and listed once.",
                    "parameters": [chat, {"name": "wait", "in": "query", "required": False,
                                    "description": "Seconds to hold the call until a request arrives (0-50).",
                                    "schema": {"type": "integer", "minimum": 0, "maximum": 50, "default": 0}}],
                    "responses": {"200": body({"type": "object", "properties": {
                        "requests": {"type": "array", "items": item}}}, "waiting requests"), "401": problem["401"]}}}},
        }, headers={"Cache-Control": "no-store"})

    async def perform_relay_message(payload: RelayMessageRequest, *, retry=True):
        chat_loop()
        transport, actual, pane, host = await asyncio.to_thread(relay_target, payload.target)
        target = pane["id"]
        parent = ""
        if payload.require_caller or payload.caller:
            resolve = mcp_caller_ref if payload.require_caller else relay_ref
            parent = await asyncio.to_thread(resolve, payload.caller)
        if payload.agent_only and not (pane.get("provider") or transcript_reader.provider_for_command(pane.get("command"))):
            raise HTTPException(409, "目标已不是 agent 会话，请重新选择")
        if chat_ref(target) and (payload.delegate or payload.return_result or not payload.submit):
            raise HTTPException(422, "%s 对话只支持直接发送；需要它的回复时请用 ask_agent"
                                % target.split(":", 1)[0])
        if payload.chat_id or payload.in_reply_to:
            if not (payload.chat_id and payload.in_reply_to and parent and bot_mailbox.name_of(target)
                    and not payload.return_result and not payload.delegate):
                raise HTTPException(422, "Bot reports require caller, chat_id and in_reply_to, without delegation")
        if bot_mailbox.name_of(target):
            if not payload.submit:
                raise HTTPException(422, "外部机器人没有输入框，只能直接发送")
            wanted = payload.return_result or payload.delegate
            if (parent and not wanted and not payload.chat_id
                    and await asyncio.to_thread(jobs.external.has_chat_task, actual, parent)):
                raise HTTPException(422, "Use the original chat_id and in_reply_to for this bot report")
            ident = await mailbox_post(actual, payload.text, caller=parent, needs_reply=wanted,
                                       chat_id=payload.chat_id, request_id=payload.in_reply_to)
            relay_log.appendleft({"at": time.time(), "target": target, "source": "message",
                                  "status": "sent", "question": payload.text[:400], "elapsed": 0})
            return {"status": "sent", "target": payload.target, "pane": target, "host": host, "call": ident,
                    "submitted": True, "retrying": False, "return_result": payload.return_result,
                    **({"return_state": "waiting"} if payload.return_result else {})}
        if payload.delegate and (not parent or parent == target or not payload.submit or len(payload.text) > 20000):
            raise HTTPException(422, "委派需要发送方、不同的接收方和可提交的任务")
        text = payload.text
        session = ""
        if payload.return_result:
            if not payload.delegate:
                raise HTTPException(422, "回复回程需要委派任务")
            session = await task_parent_session(parent)
            text = relay.build_prompt(text, secrets.token_hex(12), "委派任务，完成或失败后回报最终结果")
        call = calls_store.start(parent, target, payload.text, "message", timeout=320, delegate=payload.delegate,
                                 wire_hash=agent_calls.wire_hash(text) if text!=payload.text else "", return_session=session)
        resend_manager.cancel(target, "superseded")
        try:
            sent = await asyncio.to_thread(transport.send, actual, text, payload.submit)
        except federation.FederationError as exc:
            error = relay_federation_error(exc)
            calls_store.finish(call.id, status="error", error=error.detail)
            raise error from exc
        except (TmuxError, RuntimeError, OSError, ValueError) as exc:
            calls_store.finish(call.id, status="error", error=str(exc))
            raise HTTPException(status_code=503, detail=str(exc)) from exc
        sent = sent is not False
        status, retrying = "sent", False
        stage = "submitted" if payload.submit else "pasted"
        if payload.submit and not sent:
            status, retrying = retry_or_fail(resend_manager if retry else None, target, text)
            stage = "retrying" if retrying else "unsubmitted"
        calls_store.progress(call.id, stage)
        if retrying:
            def settled(result):
                ok = result == "submitted"
                calls_store.progress(call.id, "submitted" if ok else "unsubmitted")
                calls_store.finish(call.id, status="ok" if ok else "error")
            resend_manager.on_settled(target, settled)
        else:
            calls_store.finish(call.id, status="ok" if sent else "error")
        relay_log.appendleft({"at": time.time(), "target": target, "source": "message",
                              "status": status, "question": payload.text[:400], "elapsed": 0})
        return {"status": status, "target": payload.target, "pane": target, "host": host, "call": call.id,
                "submitted": sent, "retrying": retrying, "return_result": payload.return_result,
                **({"return_state": "waiting" if sent or retrying else "unsubmitted"} if payload.return_result else {})}

    def job_blocked(child, screen):
        if agent_prompts.codex_tool_menu(screen) or agent_prompts.codex_command_approval(screen):
            return True
        with pane_state_lock:
            return time.time() - pane_state_cache["at"] < 30 and any(
                item["id"] == child and item.get("needs_input") for item in pane_state_cache["states"])

    jobs = app.state.relay_jobs = relay_jobs.Jobs(
        calls_store, relay_target, pane_provider, read_pane_transcript, relay_locks, relay_log, job_blocked)
    jobs.external = app.state.external_jobs

    async def durable_ask(payload, *, jobs_only=False):
        chat_loop()
        rid = payload.request_id or secrets.token_hex(16)
        question = payload.question.strip()
        if not question:
            raise HTTPException(422, "Empty question")
        wait = payload.timeout if payload.max_wait is None else payload.max_wait
        fingerprint = relay_jobs.digest(payload.target, question, payload.caller, payload.source, payload.force)
        if jobs.store.lookup(rid, digest=fingerprint):
            return await jobs.wait(rid, "", wait)
        resolved = await asyncio.to_thread(relay_target, payload.target)
        child = resolved[2]["id"]
        if bot_mailbox.name_of(child) or chat_ref(child):
            if jobs_only:
                raise HTTPException(422, "Durable jobs require an agent pane")
            return await perform_relay_ask(payload)
        parent, session = payload.caller, ""
        if payload.require_caller:
            parent = await asyncio.to_thread(mcp_caller_ref, parent)
        if parent:
            try:
                parent = await asyncio.to_thread(relay_ref, parent)
                if parent != child:
                    session = await task_parent_session(parent)
            except HTTPException:
                pass  # Unbound callers can still poll. Never guess a return session.
        return await jobs.submit(rid, payload.target, question, payload.source, parent, session,
                                 fingerprint, wait, force=payload.force, resolved=resolved)

    def authorize_job(request):
        require_auth(request)
        if request.scope.get("tmuxweb.share") or request.headers.get("sec-fetch-site") == "cross-site":
            raise HTTPException(403, "Owner authentication required")

    @app.post("/api/relay/tasks")
    async def create_job(request: Request, payload: RelayAskRequest):
        authorize_job(request)
        return await durable_ask(payload.model_copy(update={"max_wait":0}), jobs_only=True)

    @app.get("/api/relay/tasks/{rid}")
    async def read_job(request: Request, rid: str):
        authorize_job(request)
        return JSONResponse(relay_jobs.public(jobs.store.lookup(rid)), headers={"Cache-Control":"no-store"})

    @app.post("/api/relay/tasks/{rid}/heartbeat")
    async def beat_job(request: Request, rid: str, payload: relay_jobs.Receipt):
        authorize_job(request)
        return jobs.finish(rid, payload)

    @app.post("/api/relay/tasks/{rid}/finish")
    async def finish_job(request: Request, rid: str, payload: relay_jobs.Result):
        authorize_job(request)
        return jobs.finish(rid, payload)

    async def perform_relay_ask(payload: RelayAskRequest, *, bound_pane=None, translating=False) -> dict:
        """Ask a pane and wait for the answer: used by the HTTP route and the MCP endpoint."""
        chat_loop()
        transport, pane_id, pane, host_name = await asyncio.to_thread(relay_target, payload.target)
        provider = pane.get("provider") or transcript_reader.provider_for_command(pane.get("command"))
        # Translation and compression use a pinned, one-shot relay. Never substitute
        # a shell, share, or a recycled pane. Keep excerpts out of the relay ledger.
        if bound_pane is not None:
            if (not provider or pane.get("id") != payload.target or
                    any(pane.get(k) != bound_pane.get(k)
                        for k in ("pane_pid", "bot_chat", "command")) or pane.get("sleep_session")):
                raise HTTPException(409, "压缩会话已变化，请重新选择")
        logged_question = "[智能翻译]" if translating else (
            payload.question if bound_pane is None else "[生成 handover.md]")
        target = pane["id"]
        lock = relay_locks.setdefault(target, asyncio.Lock())
        if lock.locked():
            busy = HTTPException(status_code=409, detail="another relay request is already waiting on this pane")
            try:
                busy.tail = relay.strip_ansi(await asyncio.to_thread(transport.capture, pane_id, 60))
            except Exception:
                busy.tail = ""
            raise busy
        started = time.monotonic()
        parent = payload.caller or ""
        if payload.require_caller:
            parent = await asyncio.to_thread(mcp_caller_ref, parent)
        elif parent:
            try:
                parent = await asyncio.to_thread(relay_ref, parent)
            except HTTPException:
                pass  # Preserve a historical caller label even if its pane is gone.
        if bot_mailbox.name_of(target):
            call = calls_store.start(parent, target, logged_question, payload.source, timeout=payload.timeout)
            answered = asyncio.get_running_loop().create_future()
            ident = await mailbox_post(pane_id, payload.question, caller=parent, needs_reply=True, waiter=answered)
            calls_store.progress(call.id, "submitted")
            try:
                reply = await asyncio.wait_for(answered, payload.timeout)
            except TimeoutError as exc:
                # The request stays in the mailbox; a late answer is forwarded to the asker.
                mailbox_waiters.pop(ident, None)
                note = f"外部机器人 {pane_id} 在 {payload.timeout} 秒内没有答复。请求 {ident} 仍在它的信箱里，答复到达后会转发给提问方。"
                calls_store.finish(call.id, status="timeout", error=note)
                raise RelayTimeoutError(note, "", call=call.id) from exc
            elapsed = round(time.monotonic() - started, 2)
            logged_reply = "[翻译已完成]" if translating else reply
            calls_store.finish(call.id, reply=logged_reply, status="ok")
            relay_log.appendleft({"at": time.time(), "target": payload.target, "source": payload.source,
                                  "status": "ok", "question": logged_question[:400],
                                  "reply": logged_reply[:400], "elapsed": elapsed})
            return {"reply": reply, "pane": target, "elapsed": elapsed, "target": payload.target,
                    "host": host_name, "provider": provider, "call": call.id}
        if chat_ref(target):
            # No screen to watch for a marker: the harness itself says when the turn ends.
            origin = f" · {payload.source}" if payload.source else ""
            call = calls_store.start(parent, target, logged_question, payload.source, timeout=payload.timeout)
            async with lock:
                calls_store.progress(call.id, "submitted")
                try:
                    reply = await manager.loaded[target.split(":", 1)[0]].ask(
                        pane_id, f"[TMUXWEB_RELAY{origin}]\n{payload.question.strip()}", payload.timeout)
                except TimeoutError as exc:
                    calls_store.finish(call.id, status="timeout", error=str(exc))
                    raise RelayTimeoutError(str(exc), "", call=call.id) from exc
                except HTTPException as exc:
                    calls_store.finish(call.id, status="error", error=str(exc.detail))
                    raise
            elapsed = round(time.monotonic() - started, 2)
            logged_reply = "[翻译已完成]" if translating else reply
            calls_store.finish(call.id, reply=logged_reply, status="ok")
            relay_log.appendleft({"at": time.time(), "target": payload.target, "source": payload.source,
                                  "status": "ok", "question": logged_question[:400],
                                  "reply": logged_reply[:400], "elapsed": elapsed})
            return {"reply": reply, "pane": target, "elapsed": elapsed, "target": payload.target,
                    "host": host_name, "provider": provider, "call": call.id}
        token = secrets.token_hex(12)
        envelope = relay.build_prompt(payload.question.strip(), token, payload.source)
        call = calls_store.start(parent, target, logged_question, payload.source, timeout=payload.timeout,
                                 wire_hash=agent_calls.wire_hash(envelope))
        def waiting():
            with pane_state_lock:
                return (time.time() - pane_state_cache["at"] < 30 and any(
                    item["id"] == target and item.get("needs_input") for item in pane_state_cache["states"]))

        def watch_late_reply():
            """After a no-reply return, keep watching for the marker: a build
            that outlives the ask timeout still lands its result on the call
            record, where the asker can poll GET /api/agents/calls/{id}."""
            instruction = {line.strip() for line in envelope.splitlines() if line.strip()}
            async def watch():
                deadline = time.monotonic() + 1800
                while time.monotonic() < deadline:
                    await asyncio.sleep(10)
                    try:
                        text = await asyncio.to_thread(transport.capture, pane_id, 1200)
                    except Exception:
                        return
                    reply = relay.extract_reply(text, token, instruction)
                    if reply is not None:
                        calls_store.finish(call.id, reply=reply, status="ok")
                        relay_log.appendleft({"at": time.time(), "target": payload.target,
                                              "source": payload.source, "status": "ok_late",
                                              "question": logged_question[:400],
                                              "reply": reply[:400],
                                              "elapsed": round(time.monotonic() - started, 2)})
                        return
            task = asyncio.create_task(watch())
            relay_late_watchers.add(task)
            task.add_done_callback(relay_late_watchers.discard)

        async def deliver():
            try:
                result = await asyncio.to_thread(
                    relay.ask, transport, pane_id, payload.question,
                    source=payload.source, provider=provider, token=token,
                    timeout=payload.timeout, force=payload.force,
                    progress=lambda stage: calls_store.progress(call.id, stage), waiting=waiting,
                )
            except relay.RelayBusy as exc:
                calls_store.finish(call.id, status="error", error=str(exc))
                busy = HTTPException(status_code=409, detail=str(exc))
                busy.tail = exc.tail
                busy.call = call.id
                raise busy from exc
            except relay.RelayTimeout as exc:
                calls_store.finish(call.id, status="timeout", error=str(exc))
                relay_log.appendleft({"at": time.time(), "target": payload.target, "source": payload.source,
                                      "status": exc.reason, "question": logged_question[:400],
                                      "elapsed": round(time.monotonic() - started, 2)})
                watch_late_reply()
                raise RelayTimeoutError(str(exc), exc.tail, call=call.id, reason=exc.reason) from exc
            except federation.FederationError as exc:
                error = relay_federation_error(exc)
                calls_store.finish(call.id, status="error", error=error.detail)
                raise error from exc
            except (relay.RelayError, TmuxError, RuntimeError, OSError, ValueError) as exc:
                calls_store.finish(call.id, status="error", error=str(exc))
                raise HTTPException(status_code=503, detail=str(exc)) from exc
            logged_reply = str(result.get("reply") or "") if bound_pane is None else (
                "[翻译已完成]" if translating else "[摘要已生成]")
            calls_store.finish(call.id, reply=logged_reply, status="ok")
            result.update({"target": payload.target, "host": host_name, "provider": provider,
                           "call": call.id})
            relay_log.appendleft({"at": time.time(), "target": payload.target, "source": payload.source,
                                  "status": "ok", "question": logged_question[:400],
                                  "reply": logged_reply[:400], "elapsed": result["elapsed"]})
            return result

        # A disconnected HTTP viewer must not release the pane to a second send
        # while the relay worker is still awaiting the original token.
        await lock.acquire()
        task = asyncio.create_task(deliver())
        def finished(done):
            lock.release()
            if not done.cancelled():
                done.exception()
        task.add_done_callback(finished)
        return await asyncio.shield(task)


    @app.get("/api/events")
    async def events_list(request: Request, pane: str = "", kind: str = "", limit: int = 50,
                          full: bool = False):
        """操作日志：这个 pane（或整机）上发生过什么，新的在前。"""
        require_auth(request)
        items = await asyncio.to_thread(events.recent, pane, kind, limit)
        return {"pane": pane, "events": [item.as_dict(full=full) for item in items]}

    @app.get("/api/events/inflight")
    async def events_inflight(request: Request):
        """还挂着没结果的操作（进程被杀/重启留下的那些）。"""
        require_auth(request)
        items = await asyncio.to_thread(events.inflight)
        return {"events": [item.as_dict() for item in items]}

    @app.get("/api/events/{event_id}")
    async def events_detail(request: Request, event_id: str):
        require_auth(request)
        item = events.get(event_id)
        if item is None:
            raise HTTPException(status_code=404, detail="没有这条记录")
        return item.as_dict(full=True)

    @app.get("/api/agents/calls")
    async def agent_calls_list(request: Request, pane: str = "", limit: int = 50, full: bool = False, relations: bool = False):
        """谁问过谁：这个 pane 相关的调用（父或子），新的在前。"""
        require_auth(request)
        if not pane:
            items = await asyncio.to_thread(calls_store.recent, "", limit)
            return {"pane": "", "calls": [item.as_dict(full=full) for item in items]}

        canonical = resolve_pane_ref(pane)
        if canonical.startswith("localhost~%"):
            canonical = canonical.split("~", 1)[1]
        hosts = (hosts_snapshot["value"] or {}).get("hosts") or []
        routes = pane_aliases.history_ids(hosts, canonical)
        aliases = routes | {pane}
        for ref in routes:
            if ref.startswith("%"):
                aliases.add("localhost~" + ref)
            number = home.existing_number(ref)
            if number:
                aliases.update((str(number), f"#{number}", f"@{number}"))
        for host in hosts:
            if host.get("kind") == "fed":
                for entry in host.get("panes") or []:
                    if entry["id"] in routes and entry.get("number"):
                        aliases.update(host["prefix"] + sep + str(entry["number"]) for sep in ("#", "/", ":"))
        if relations:
            rows = await asyncio.to_thread(calls_store.relationships, aliases, limit)
        else:
            items = await asyncio.to_thread(calls_store.recent, aliases, limit)
            # Keep original endpoints for links and receipts. The selected route
            # may differ from the recorded one, so report direction explicitly.
            rows = [dict(item.as_dict(full=full),
                         relation="parent" if item.child in aliases else "child",
                         peer=item.parent if item.child in aliases else item.child)
                    for item in items]
        return {"pane": canonical, "calls": rows}

    @app.get("/api/agents/calls/{call_id}")
    async def agent_call_detail(request: Request, call_id: str):
        require_auth(request)
        call = calls_store.get(call_id)
        if call is None:
            raise HTTPException(status_code=404, detail="没有这条调用记录")
        return call.as_dict(full=True)

    @app.get("/api/panes/{pane_id}/relay-context/{call_id}")
    async def relay_context(request: Request, pane_id: str, call_id: str, side: str, offset: int = 0, size: int = 499):
        require_auth(request)
        call = await asyncio.to_thread(calls_store.get, call_id)
        if side not in ("sent", "received") or offset < 0 or not 1 <= size <= 499:
            raise HTTPException(422, "无效的消息定位参数")
        if not call or (call.source != "message" and not call.wire_hash) or pane_id != (call.parent if side == "sent" else call.child):
            raise HTTPException(404, "此会话没有这条中继消息")
        pane = await asyncio.to_thread(pane_or_404, pane_id)
        start = None
        for limit in (500, 3000):
            try:
                data = await read_pane_transcript(pane_id, pane, limit, False)
            except (TmuxError, RuntimeError, OSError, ValueError) as exc:
                raise HTTPException(502, "暂时无法读取会话记录，请重试") from exc
            messages = data.get("messages") or []
            if side == "received" and not call.received_at:
                candidates = [m for m in messages if m.get("role") == "user" and
                              agent_calls.matches_call(call, m.get("text") or "")]
                if 0 < len(candidates) <= 500:
                    await asyncio.to_thread(calls_store.match_receipts, pane_id, dict(data, messages=candidates))
                    call = await asyncio.to_thread(calls_store.get, call_id)
            start = agent_calls.context_start(call, side, data)
            if (start is not None or (not data.get("has_more") and len(messages) < limit)
                    or (side == "received" and call.received_at and call.receipt_session != data.get("session_id"))):
                break
        result = {"call": call.as_dict(full=True), "messages": [], "offset": offset, "more": False,
                  "session_id": data.get("session_id")}
        if start is None:
            if not call.received_at and side == "received":
                result["notice"] = "尚未确认接收，可稍后刷新。"
            elif side == "received":
                result["notice"] = "当前可读记录中未找到已确认的原消息。"
            else:
                result["notice"] = "已定位发送回执。当前可读记录未覆盖发送时间。"
            return result
        # Keep the anchor plus its following page within the Chat DOM budget.
        begin = start + offset
        page = messages[begin:begin + size]
        routes = await asyncio.to_thread(calls_store.match_receipts, pane_id, dict(data, messages=page), known_only=True)
        for m in page:
            clean = {k: v for k, v in m.items() if k != "relay_receipt"}
            route = routes.get(str(m.get("id")))
            if route and m.get("role") == "user":
                clean["relay_receipt"] = route
            result["messages"].append(clean)
        if side == "received":
            original = messages[start - 1]
            result["anchor"] = dict(original, relay_receipt={"id": call.id, "parent": call.parent, "child": call.child,
                **({"relay_ask":True, "source":call.source, "status":call.status, "progress":call.progress} if call.wire_hash else {}),
                **({"task_stage": call.task_stage, "task_result": call.task_result[:280]} if call.task_stage else {})})
        result["more"] = begin + len(page) < len(messages)
        return result

    @app.get("/api/agents/tree")
    async def agent_call_tree(request: Request, pane: str, depth: int = 3, limit: int = 50):
        """A→B→C 的调用树（环会被剪掉：两个 agent 互相问是真实情况）。"""
        require_auth(request)
        if not pane:
            raise HTTPException(status_code=422, detail="要给 pane")
        return await asyncio.to_thread(calls_store.tree, pane, depth, limit)

    @app.websocket("/ws/panes/{pane_id}")
    async def stream_pane(websocket: WebSocket, pane_id: str):
        token = websocket.cookies.get(COOKIE_NAME, "")
        if not cookie_authenticated(token):
            await websocket.close(code=4401)
            return
        await stream_pane_frames(websocket, pane_id)

    async def stream_pane_frames(websocket, pane_id):
        try:
            pane = await asyncio.to_thread(pane_or_404, pane_id)
            transport, actual_pane_id = pane_transport(pane_id)
        except HTTPException:
            await websocket.close(code=4404)
            return
        await websocket.accept()
        # An idle screen sends no further frames. Relying on send_json to
        # notice disconnects leaves a snapshot loop behind on every tab switch.
        async def watch_disconnect():
            while (await websocket.receive())["type"] != "websocket.disconnect":
                pass  # The screen stream accepts no input.

        tasks = [asyncio.create_task(watch_disconnect()),
                 asyncio.create_task(publish_frames(websocket, pane_id, pane, transport, actual_pane_id))]
        try:
            done, _ = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
            for task in done:
                task.result()
        except (WebSocketDisconnect, OSError):
            pass
        finally:
            for task in tasks:
                task.cancel()
            # ASGI cancellation may arrive while the peer disconnect and frame
            # pump are already unwinding. Drain both without cancelling gather
            # a second time, then propagate any outer cancellation normally.
            import anyio
            with anyio.CancelScope(shield=True):
                await asyncio.gather(*tasks, return_exceptions=True)

    async def publish_frames(websocket, pane_id, pane, transport, actual_pane_id):
        # Poll the cheap digest first and only transfer the pane text when it
        # actually changed; idle panes then cost a few bytes per tick, and the
        # interval backs off so an idle tab stops hammering the host.
        digest: str | None = None
        interval = 0.7
        lines = stream_first_lines
        misses = 0
        try:
            while True:
                snapshot = getattr(transport, "snapshot_ansi", None)
                try:
                    cursor = None
                    if snapshot is None:
                        if hasattr(transport, "capture_screen"):
                            content, cursor = await asyncio.to_thread(transport.capture_screen, actual_pane_id, lines)
                        else:
                            capture_ansi = getattr(transport, "capture_ansi", transport.capture)
                            content = await asyncio.to_thread(capture_ansi, actual_pane_id, lines, pane=pane)
                        new_digest = hashlib.sha1(content.encode() + repr(cursor).encode()).hexdigest()
                        payload = None if digest == new_digest else content
                        digest = new_digest
                    else:
                        result = await asyncio.to_thread(snapshot, actual_pane_id, lines, digest, pane=pane)
                        digest, payload = result[:2]
                        if len(result) == 3:
                            cursor = result[2]
                    misses = 0
                except (RuntimeError, OSError, ValueError, federation.FederationError):
                    # 慢链路（或正在上传/下载大文件）会让一次抓屏超时；那是"这次没抓到"，
                    # 不是"这个 pane 没了"。以前这里直接 return，浏览器就断了。
                    misses += 1
                    if misses >= 8:
                        raise
                    await asyncio.sleep(min(5.0, 0.8 * misses))
                    continue
                # the first frame carries some scrollback, the rest is tail-only
                lines = stream_lines
                if payload is not None:
                    if len(payload) > stream_max_bytes:
                        tail = payload[-stream_max_bytes:]
                        cut = tail.find("\n")
                        dropped = len(payload) - (len(tail) - (cut + 1 if cut >= 0 else 0))
                        payload = f"\x1b[2m… 输出过快，已跳过前面 {dropped} 字节 …\x1b[0m\n" + tail[cut + 1 if cut >= 0 else 0:]
                    await websocket.send_json({"type": "capture", "pane": pane_id, "content": payload,
                                               "lines": lines, "cursor": cursor})
                    interval = 0.7
                else:
                    interval = min(3.0, interval * 1.5)
                await asyncio.sleep(interval)
        except (WebSocketDisconnect, TmuxError, RuntimeError, OSError, ValueError):
            return

    @app.websocket("/ws/terminal/{pane_id}")
    async def terminal_socket(websocket: WebSocket, pane_id: str, cols: int = 100, rows: int = 30):
        token = websocket.cookies.get(COOKIE_NAME, "")
        if not cookie_authenticated(token):
            await websocket.close(code=4401)
            return
        try:
            await asyncio.to_thread(pane_or_404, pane_id)
            host_id, actual_pane_id = split_pane_ref(pane_id)
        except (HTTPException, ValueError):
            await websocket.close(code=4404)
            return
        await websocket.accept()
        if host_id == "localhost":
            session = make_terminal(actual_pane_id, cols, rows)
        elif fed_node(host_id):
            # 子节点的终端：把它的 WS 当成 PTY 用（对端还要 admin 作用域 + 政策允许）
            try:
                node = await asyncio.to_thread(fed_nodes.get_node, host_id, True)
                session = federation.FedTerminalSession(node, actual_pane_id, cols, rows)
                await session.connect()
            except (KeyError, federation.FederationError, OSError, ValueError):
                await websocket.close(code=4503)
                return
        else:
            try:
                host = remote_hosts.get_host(host_id, include_credential=True)
                session = await open_remote_terminal(host, actual_pane_id, cols, rows)
            except (KeyError, RuntimeError, OSError, ValueError):
                await websocket.close(code=4503)
                return

        async def send_output():
            while True:
                data = await session.read()
                if not data:
                    return
                await websocket.send_bytes(data)

        async def receive_input():
            try:
                while True:
                    raw = await websocket.receive_text()
                    message = json.loads(raw)
                    if message.get("type") == "input" and isinstance(message.get("data"), str):
                        await session.write(message["data"].encode())
                    elif message.get("type") == "resize":
                        await session.resize(int(message.get("cols", 100)), int(message.get("rows", 30)))
            except WebSocketDisconnect:
                return

        tasks = [asyncio.create_task(send_output()), asyncio.create_task(receive_input())]
        try:
            done, pending = await asyncio.wait(tasks, timeout=900, return_when=asyncio.FIRST_COMPLETED)
            for task in pending:
                task.cancel()
            await asyncio.gather(*pending, return_exceptions=True)
            for task in done:
                task.result()
        except (WebSocketDisconnect, json.JSONDecodeError, ValueError, RuntimeError, asyncio.CancelledError):
            pass
        finally:
            for task in tasks:
                if not task.done():
                    task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
            await asyncio.shield(session.close())

    @app.exception_handler(HTTPException)
    async def http_error(request: Request, exc: HTTPException):
        headers = dict(exc.headers or {})
        headers[REQUEST_ID_HEADER] = request_id_for_scope(request.scope)
        body = {"detail": exc.detail}
        for field in ("tail", "call", "reason"):
            if getattr(exc, field, ""):
                body[field] = getattr(exc, field)
        return JSONResponse(body, status_code=exc.status_code, headers=headers)

    @app.exception_handler(Exception)
    async def unhandled_error(request: Request, exc: Exception):
        # ServerErrorMiddleware runs this outside RequestIdMiddleware:
        # its contextvar is already reset and it cannot stamp the
        # response, so read the id from the scope, rebind it for the
        # log line, and put it in the header, the body, and the detail
        # the user can quote back.
        request_id = request_id_for_scope(request.scope)
        with request_id_context(request_id):
            LOGGER.exception("unhandled error %s %s", request.method, request.url.path)
        detail = f"{sanitized_error_detail(exc)}（request_id={request_id}）"
        return JSONResponse({"detail": detail, "request_id": request_id},
                            status_code=500,
                            headers={REQUEST_ID_HEADER: request_id})

    # ---------------------------------------------------------------- plugins
    # A feature can live in plugins/<name>/ and be left out entirely: the relay is the first one. The
    # core hands plugins a small, documented set of capabilities (PluginServices) and nothing else.
    plugin_services = PluginServices(
        require_auth=require_auth,
        plugins_root=str(BASE_DIR / "plugins"),
        data_root=str(BASE_DIR),
        tmux=tmux,
        tmux_error=TmuxError,
        remote_hosts=remote_hosts,
        home_store=home,
        share_store=None,          # shares are still core-only; expose one when a plugin needs it
        relay_log=relay_log,
        relay_ask=durable_ask, relay_message=perform_relay_message,
        relay_target=relay_target, translation_worker=translation_worker,
        translation_ask=lambda payload: perform_relay_ask(payload, translating=True),
        collect_pane_states=lambda: collect_pane_states() + external_peers(),
        resend=resend_manager,
        needs_you=lambda pane_id, title, kind, summary: inbox_store.resolve_record(
            inbox_store.record(pane_id=pane_id, title=title, kind=kind,
                               summary=summary), "done"),
        version=os.environ.get("TMUX_WEB_VERSION", ""),
    )
    # Same rule as the password file: an app built with an explicit password (the tests, a throwaway
    # instance) must not adopt the deployment's plugin decisions.
    plugin_state_path = (
        plugin_state
        if plugin_state is not None
        else os.environ.get("TMUX_WEB_PLUGIN_STATE")
        or (None if password is not None else str(BASE_DIR / "plugins.json"))
    )
    manager = PluginManager(app, plugin_services, directory=plugins_dir, enabled=plugins,
                            state_path=plugin_state_path, logger=logging.getLogger("tmuxweb.plugins"))
    manager.reserved_tools = ({t["name"] for t in mcp_relay.tool_schemas(shared=True)}
                              | set(mcp_relay.ROOM_TOOLS) | {"room_create_harness"})
    app.state.muse_bridge = (mailbox, mailbox_reply, signal_mailbox, owner_session)
    manager.load_all()
    # Resolve at use time so enabling or disabling a transport takes effect immediately.
    make_remote_runner = remote_runner_factory or (lambda host: (manager.runner_factory() or SSHRunner)(host))
    agent_status_provider = manager.host_status
    def plugin_admin(request):
        require_auth(request)
        if request.method == "POST" and (not owner_session(request)
                or request.headers.get("sec-fetch-site") not in (None, "same-origin", "none")):
            raise HTTPException(403, "需要宿主登录后操作插件")
    install_routes(app, manager, plugin_admin)
    app.state.plugins = manager
    app.router.add_event_handler("shutdown", manager.shutdown)

    async def warm_addresses():
        """启动后先把本机地址算好。

        `fed_ping` 只读缓存（不能为了探测等 6 秒的子进程），所以刚重启的那一分钟
        它回的 addresses 是空的 —— 父节点以为这台机器没有直连地址，就一直走 Cloudflare。
        """
        try:
            await asyncio.get_running_loop().run_in_executor(None, lambda: cached_addresses(True))
        except Exception:                                   # noqa: BLE001 - 探测失败不影响启动
            logging.getLogger(__name__).debug("address warm-up failed", exc_info=True)

    app.router.add_event_handler("startup", warm_addresses)

    async def stop_public_tunnel():
        """服务停的时候把 cloudflared 一起收掉：别留一个还挂着旧地址的孤儿进程。"""
        try:
            await asyncio.to_thread(public_tunnel.stop)
        except Exception:                                   # noqa: BLE001
            logging.getLogger(__name__).debug("tunnel stop failed", exc_info=True)

    app.router.add_event_handler("shutdown", stop_public_tunnel)

    async def auto_sleep_loop():
        cursor = host_index = 0
        next_remote_scan = 0.0
        remote_candidates = {}
        while True:
            await asyncio.sleep(60)
            try:
                await asyncio.to_thread(chat_attention.save)
                observed_at = time.time()
                panes = list(await asyncio.to_thread(tmux.list_panes))
                # Reuse the host directory's most recent listing; offline SSH hosts
                # never consume an assessment slot or cause a background reconnect.
                snapshot = hosts_snapshot.get("value") or {}
                if time.time() - hosts_snapshot.get("at", 0) < 180:
                    for host in snapshot.get("hosts", []):
                        if host.get("id") != "localhost" and host.get("status") == "online" and not fed_node(host["id"]):
                            panes.extend(p for p in host.get("panes", []) if p.get("sleep_controller") == host["id"])
                if time.monotonic() >= next_remote_scan:
                    next_remote_scan = time.monotonic() + 900
                    hosts = [h for h in await asyncio.to_thread(remote_hosts.list_hosts)
                             if h.get("transport", "ssh") == "ssh" or
                             (agent_status_provider and agent_status_provider(h["id"]).get("agent_online"))]
                    if hosts:
                        host = hosts[host_index % len(hosts)]
                        host_index += 1
                        def discover():
                            saved = remote_hosts.get_host(host["id"], include_credential=True)
                            if not saved.get("host_key"):
                                return []
                            return [p for p in runner_for(saved).list_panes()
                                    if p.get("sleep_controller") == host["id"]]
                        remote_candidates.pop(host["id"], None)
                        try:
                            remote_candidates[host["id"]] = await asyncio.to_thread(discover)
                        except (RuntimeError, OSError, KeyError):
                            LOGGER.debug("sleep discovery unavailable on %s", host["id"])
                known = {p["id"] for p in panes}
                for rows in remote_candidates.values():
                    panes.extend(p for p in rows if p["id"] not in known)
                # Keep only the inventory needed by the read-only report. Never cache the session ID.
                sleep_inventory.update(at=time.time(), panes=[
                    dict(id=p["id"], observed_at=observed_at, provider=p.get("provider"), pane_pid=p.get("pane_pid"),
                         activity=p.get("activity"), sleep_owner=p.get("sleep_owner"),
                         sleep_session=bool(p.get("sleep_session"))) for p in panes])
                sleep_log.last_scan = time.time()
                await asyncio.to_thread(observe_checkpoints, panes)
                if chat_attention.clock() - chat_attention.start < hibernation.IDLE_SECONDS:
                    continue
                eligible_age = time.time() - hibernation.IDLE_SECONDS
                candidates = [p for p in panes if p.get("sleep_owner") and not p.get("sleep_session")
                              and 0 < p.get("activity", 0) <= eligible_age]
                if not candidates:
                    continue
                index = cursor % len(candidates)
                cursor = index + 1
                pane = candidates[index]
                ref = pane["id"]
                if chat_attention.active(ref) is not False or ref in restarting_panes:
                    continue
                async with hibernation_slots:
                    await asyncio.to_thread(try_auto_sleep, pane)
            except Exception:
                sleep_log.last_error = time.time()
                LOGGER.exception("automatic hibernation check failed")
            finally:
                await asyncio.to_thread(sleep_log.save)

    def observe_checkpoints(panes):
        # A checkpoint is published BEFORE the child exits. Only the owner can confirm release.
        latest = sleep_log.snapshot()["latest"]
        for pane in panes:
            if not pane.get("sleep_owner") or pane.get("host_id") not in (None, "localhost"):
                continue
            previous = latest.get(pane["id"], {})
            if not pane.get("sleep_session") and (previous.get("pid") != str(pane.get("pane_pid"))
                    or previous.get("state") not in ("parking", "asleep", "restoring", "wake_failed")):
                continue
            try:
                owner = sleep_owner.exchange(pane, "status")
                if owner.get("provider") == pane["sleep_owner"] and owner.get("phase") in sleep_history.PHASES:
                    sleep_log.record(pane, owner["phase"])
            except (ValueError, OSError):
                sleep_log.record(pane, "error", ["owner_unavailable"])

    def sleep_veto(ref, *, restarting=False, kimi=False):
        if not restarting and ref in restarting_panes:
            return "restarting"
        if chat_attention.active(ref) is not False:
            return "foreground"
        if (home.last_visit(ref) or 0) > time.time() - hibernation.IDLE_SECONDS:
            return "idle_window"
        if inbox_store.has_open_request(ref, allow_kimi_cache=kimi):
            return "waiting"
        if calls_store.unsettled_for(ref):
            return "delegated"
        if any(item.state in ("pending", "sending") for item in queue_store.list(ref)):
            return "queued"

    def try_auto_sleep(pane):
        ref = pane["id"]
        def blocked(*reasons):
            sleep_log.record(pane, "blocked", reasons)
        kimi = pane.get("sleep_owner") == "kimi"
        try:
            veto = sleep_veto(ref, kimi=kimi)
            if veto:
                return blocked(veto)
            if pane.get("host_id") not in (None, "localhost"):
                transport, _ = pane_transport(ref)
                if not hasattr(transport, "park_idle"):
                    return blocked("unsupported_transport")
                result = transport.park_idle(pane)
                phase = result.get("phase")
                if phase not in ("parking", "asleep", "restoring"):
                    reason = result.get("reason")
                    return blocked(reason if reason in sleep_history.REMOTE_REASONS else "remote_unverified")
                sleep_log.record(pane, phase)
                if phase == "parking" and result.get("confirmed_asleep") is True:
                    sleep_log.record(pane, "asleep")
                if sleep_veto(ref, kimi=kimi) and result.get("session"):
                    wake_observed(dict(pane, sleep_session=result["session"]), transport)
                return
            owner = sleep_owner.exchange(pane, "status")
            if owner.get("phase") != "awake" or owner.get("provider") != pane.get("sleep_owner"):
                return blocked("owner_unavailable")
            verdict, current, session = inspect_hibernation(ref, ref)
            if (str(current.get("pane_pid")) != str(pane["pane_pid"]) or current.get("sleep_owner") != owner["provider"]
                    or verdict["provider"] != owner["provider"]):
                return blocked("pane_changed")
            if not verdict["eligible"]:
                return blocked(*verdict["reasons"])
            rss = sleep_history.rss_kib(owner["child"])
            veto = sleep_veto(ref, kimi=kimi)
            if veto:
                return blocked(veto)
            reply = sleep_owner.exchange(current, "park", session=session, child=owner["child"],
                                         activity=current.get("activity"))
            if reply.get("phase") != "parking":
                return blocked("owner_refused")
            sleep_log.record(current, "parking", rss=rss)
            LOGGER.info("parking idle %s pane %s", owner["provider"], ref)
            if sleep_veto(ref, kimi=kimi):
                wake_observed(dict(current, sleep_session=session), tmux)
            elif sleep_owner.confirm_asleep(current, session):
                sleep_log.record(current, "asleep")
        except Exception:
            sleep_log.record(pane, "error", ["probe_failed"])
            raise

    async def start_queue_worker():
        """重启时仅重试未开始投递的消息。"""
        try:
            moved = await asyncio.to_thread(queue_store.reset_inflight)
            if moved:
                LOGGER.info("queue: %d 条中断的消息已核对投递阶段", moved)
        except Exception:                              # noqa: BLE001
            LOGGER.exception("queue: reset_inflight failed")
        if hibernation.enabled():
            app.state.sleep_worker = asyncio.create_task(auto_sleep_loop())
        app.state.queue_worker = asyncio.create_task(queue_worker_loop())
        app.state.receipt_worker = asyncio.create_task(receipt_worker())
        app.state.scoped_receipt_worker = asyncio.create_task(scoped_receipt_worker())
        app.state.relay_scheduler = asyncio.create_task(jobs.worker())
        app.state.task_return_worker = asyncio.create_task(task_return_worker())
        app.state.mailbox_reminders = asyncio.create_task(mailbox_outbox_loop())
        app.state.room_worker = asyncio.create_task(room_dispatcher.loop())

    async def stop_queue_worker():
        if sleep_wakes:
            await asyncio.gather(*tuple(sleep_wakes.values()), return_exceptions=True)
        sleeper = getattr(app.state, "sleep_worker", None)
        if sleeper:
            sleeper.cancel()
            await asyncio.gather(sleeper, return_exceptions=True)
        await asyncio.to_thread(chat_attention.save, force=True)
        await asyncio.to_thread(sleep_log.save)
        scoped_worker = getattr(app.state, "scoped_receipt_worker", None)
        if scoped_worker:
            scoped_worker.cancel()
            await asyncio.gather(scoped_worker, return_exceptions=True)
        reminders = getattr(app.state, "mailbox_reminders", None)
        if reminders:
            reminders.cancel()
            await asyncio.gather(reminders, return_exceptions=True)
        scheduler = getattr(app.state, "relay_scheduler", None)
        if scheduler:
            scheduler.cancel()
            await asyncio.gather(scheduler, return_exceptions=True)
        return_worker=getattr(app.state,"task_return_worker",None)
        if return_worker:
            return_worker.cancel()
            await asyncio.gather(return_worker,return_exceptions=True)
        receipt_task = getattr(app.state, "receipt_worker", None)
        if receipt_task is not None:
            receipt_task.cancel()
            await asyncio.gather(receipt_task, return_exceptions=True)
        room_task = getattr(app.state, "room_worker", None)
        if room_task is not None:
            room_task.cancel()
            await asyncio.gather(room_task, return_exceptions=True)
        task = getattr(app.state, "queue_worker", None)
        if task is None:
            return
        task.cancel()
        try:
            await task
        except (asyncio.CancelledError, RuntimeError):
            pass

    app.router.add_event_handler("startup", start_queue_worker)
    app.router.add_event_handler("shutdown", stop_queue_worker)

    # Added last so it is the outermost user middleware: early returns
    # from the host check, transfer CORS, and the plugin guard still
    # carry X-Request-Id. Only unhandled 500s bypass it (Starlette's
    # ServerErrorMiddleware); that handler stamps the id itself.
    app.add_middleware(bot_relay.PollDrain)
    app.add_middleware(RequestIdMiddleware)

    return app


if __name__ == "__main__":
    uvicorn.run(
        "tmux_web:create_app",
        host=os.environ.get("TMUX_WEB_HOST", "127.0.0.1"),
        port=int(os.environ.get("TMUX_WEB_PORT", "8787")),
        factory=True,
        reload=False,
        # 经过 Cloudflare：keep-alive 75s（在 CF 100s 空闲超时之内，不断建连），
        # 优雅停机 30s（.env 改动重启时让在途上传/WS 排空，而不是直接掐断变 502），
        # WS 协议层心跳 20s（空闲连接不会被中间代理静默掐掉）。
        timeout_keep_alive=75,
        timeout_graceful_shutdown=10,
        ws_ping_interval=20,
        ws_ping_timeout=20,
    )
