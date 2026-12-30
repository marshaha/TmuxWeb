"""Muse 直连: harness chats whose agents dial in.

Each Muse daemon (clients/muse-link) holds one outbound WebSocket to
``/api/muse/link`` and registers itself in its hello frame (``muse_id``,
``name``, ``capabilities``); several Muses can be connected at once, and a
reconnect with the same ``muse_id`` replaces the old connection. This plugin
is the server end of those links. It owns the registry of known Muses, the
chat directory the sidebar shows (one ``chat_hosts`` row per Muse, sessions
addressed ``muse:<session>`` with globally unique session ids, the same shape
the dsh plugin contributes), the message store behind the Chat view, and the
relay surface (peers / ask / Courier) so other agents can address a Muse
chat by its #N like any pane.

Nothing is configured until a link token exists (plugin config ``token`` for
a shared token, ``tokens`` for per-Muse tokens, or the ``MUSE_LINK_TOKEN``
environment variable for a shared one): without one the link endpoint
refuses, the sidebar is not decorated and the sessions endpoint is empty, so
an install that never uses Muse sees no trace of it. With a shared token an
unregistered ``muse_id`` registers itself on first hello; with per-Muse
tokens the hello's ``muse_id`` must match the token it presented.

Wire protocol (JSON frames). Daemon -> server: hello / delta / done / error /
state / ack / ping, plus side-chat channel frames (channels /
channel.created / channel.error / message) from daemons that declare
``channels`` in hello. Server -> daemon: prompt / cancel / channel.create /
pong / hello_ok. A session bound to a channel (``channel_id`` on its row)
routes its prompt/cancel frames with that channel_id, and only frames
carrying the matching channel_id may settle it. Prompts are
persisted in a queue before they are dispatched to the session's Muse, so a
prompt sent while that Muse is offline is delivered, in order, on its next
hello; an entry leaves the queue only on done/error. Delivery is
at-least-once (an unacknowledged prompt is re-sent after a reconnect), so
the daemon dedupes by prompt id.

Attachments (plugins/muse/attachments.py) ride beside the frames: the
browser uploads chunks to ``PUT /api/muse/sessions/{sid}/uploads/{token}``
and sends the returned receipt with the prompt; the prompt frame then
carries ``attachments`` metadata (absent when there are none, so an old
daemon sees the frame it knows) and the daemon pulls each blob from
``GET /api/muse/link/attachments/{sid}/{aid}`` with its link token. The
agent returns files the other way: ``PUT`` to that same link path, then
a done frame listing the attachments, which the server validates against
the store before mounting them on the assistant message.

Account sessions (mode="account") are the server-side counterpart:
each headless account's real Muse side chats are synced into local
session rows (account_id + remote_chat_id) and grouped in the sidebar
as one ``muse-account:<id>`` chat_hosts row per account.  Sending on
such a row spawns the headless worker directly from the server (no
daemon in the path); its delta/done lines settle the pending entry
through the same publish/pending machinery as daemon frames, and
remote history is imported into the message store incrementally
(deduped by remote message id) on open and on sync.  A locally
created account session pre-allocates its remote uuid and the side
chat itself is created by the first send.

Session files (plugins/muse/files.py) never touch the server disk: the
browser's ``/api/muse/sessions/{sid}/files*`` calls are proxied to the
session's daemon as ``file.op`` frames (list/stat/rename/delete/mkdir/
download/upload_*), correlated by ``request_id`` futures, with file
bytes riding ``file.chunk`` frames of at most 256 KiB. Only daemons
whose hello declares ``chat_capabilities.files`` serve them; an old
daemon answers 501 and an offline Muse 503, never a hang.

Account sessions serve the same session-files surface read-only from
the account VM's workspace (worker files_list/files_stat/files_read
over fs.list/fs.stat/fs.read, wire shapes verified live 2026-12-28):
the session root is the side chat's generated-files directory
``workspace/side-chats/<remote_chat_id>`` (falling back to the
workspace root, path ``.``, when the session generated nothing),
paths in listings are workspace-relative, and writes answer 501.
The account-level gateway is ``GET /api/muse/accounts/{id}/files``
(list; ``session_id`` defaults the directory to that side chat's
generated dir, ``directory`` overrides), ``.../files/stat``,
``.../files/show`` (inline) and ``.../files/download`` (attachment),
all jailed to ``workspace/`` and capped at 64 MiB per file.
"""

import asyncio
from base64 import b64decode, b64encode
import binascii
from contextlib import suppress
import hashlib
import hmac
import json
import os
from pathlib import Path
import re
import shutil
from tempfile import TemporaryFile
import threading
import time
from datetime import datetime, timezone
from typing import Literal
from urllib.parse import quote, urlsplit
from uuid import uuid4

from fastapi import HTTPException, Query, Request, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse, Response, StreamingResponse
from pydantic import BaseModel, Field, UUID4

from plugin_api import Plugin
from plugins.muse.attachments import (
    ATTACHMENT_MAX_BYTES, ATTACHMENT_MAX_PER_MESSAGE, AttachmentStore,
    AttachmentUploads, clean_attachment_metas, parse_aid, public_meta,
    valid_name, validate_upload)
from plugins.muse.accounts import (
    AccountError, AccountStore, INGRESS_HOST, validate_credential)
from plugins.muse.browser_login import (
    BrowserLoginError, BrowserLoginManager, is_tailnet_client)
from plugins.muse.headless_login import (
    DEFAULT_TIMEOUT_MS as HEADLESS_LOGIN_TIMEOUT_MS,
    HeadlessLoginError, HeadlessLoginManager, find_chrome_path,
    validate_login_credential)
from plugins.muse.files import (
    FILE_FRAME_CHUNK_BYTES, FILE_MAX_BYTES, OFFLINE_DETAIL,
    UNSUPPORTED_DETAIL, FileUploads, clean_list_data, clean_name,
    clean_rel_path, clean_stat_data, decode_frame_chunk,
    file_error_exception, join_rel, mime_for, split_rel)

SID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,127}")
MUSE_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,63}")
MAX_MESSAGES = 500
TITLE_MAX = 120
TEXT_MAX = 100_000
REPLY_MAX = 1_000_000
DEFAULT_MUSE = "default"
MAIN_SESSION = "main"
MAIN_TITLE = "巨妍"
OFFLINE_LABEL = "离线"
QUEUED_LABEL = "已排队，等待 Muse 上线"
# Account sidebar sync: list sync is throttled per account (the
# sidebar poll drives it; no extra timer), history import per
# session likewise.  Plugin config may tune both intervals and the
# worker timeouts (account_sync_interval_s /
# account_history_sync_interval_s / headless_worker_timeout /
# headless_send_timeout / headless_max_workers).
ACCOUNT_SYNC_INTERVAL_S = 60.0
# Sync health: alert when no success for this long (while attempts
# keep failing) or after this many consecutive failures.
ACCOUNT_SYNC_STALE_S = 600.0
ACCOUNT_SYNC_FAIL_ALERT = 3
ACCOUNT_HISTORY_SYNC_INTERVAL_S = 60.0
ACCOUNT_WORKER_TIMEOUT_S = 60.0
ACCOUNT_SEND_TIMEOUT_S = 600.0
ACCOUNT_MAX_WORKERS = 4
ACCOUNT_MODEL = {"provider": "muse", "model": "Muse Spark"}
# Account workspace file download cap (worker enforces the same bound
# before bytes move; upstream readWorkspaceFile allows 512 MiB, the
# HTTP gateway deliberately serves at most this much per file).
ACCOUNT_FILE_MAX_BYTES = 64 * 1024 * 1024
ACCOUNT_FILES_READONLY_DETAIL = "账号会话文件只读，不支持上传/改名/删除/新建"
# Widget-click reply poll: the reply only exists in remote history,
# and a long generation must not be abandoned after a couple of
# minutes (0.177: 24x5s, then remote_running stuck on for 25m+).
# Poll until the assistant turn completes / remote_running clears,
# bounded so a dead upstream cannot pin the state forever.
WIDGET_REPLY_SYNC_INTERVAL_S = 5.0
WIDGET_REPLY_SYNC_TIMEOUT_S = 900.0

# Unified Chat capabilities (0.130.0): one isomorphic dict for every
# chat surface (pane / dsh / muse). Clients gate UI on these fields
# only, never on id prefixes. The daemon declares what its bridge can
# honour in hello.chat_capabilities; the server merges that over the
# fail-closed base, so an old daemon that reports nothing hides every
# optional surface instead of showing dead buttons. Server-side
# adaptations (transcript/translate/share/handoff/rename/archive over
# the message store) do not need daemon support and are always on.
CHAT_CAP_KEYS = ("terminal", "transcript", "translate", "share",
                 "handoff_source", "handoff_target", "model_label",
                 "model_switch", "attachments", "files", "queue",
                 "interrupt", "prompt_card", "rename", "archive")
_SERVER_CAPS = {"transcript": True, "translate": True, "share": True,
                "handoff_source": True, "handoff_target": True,
                "queue": True, "rename": True, "archive": True}


def chat_capabilities(declared):
    """Merge a daemon's declared caps over the fail-closed base.

    ``declared`` is hello.chat_capabilities (dict) from a current
    daemon; legacy daemons send only the routing list, which carries
    no Chat surface information, so every daemon-gated cap stays off.
    Terminal is never negotiable: a Muse chat has no terminal.
    """
    caps = {key: bool(_SERVER_CAPS.get(key)) for key in CHAT_CAP_KEYS}
    if isinstance(declared, dict):
        for key in CHAT_CAP_KEYS:
            if key in declared:
                caps[key] = bool(declared[key])
    caps["terminal"] = False
    return caps


# Four-level delegation scopes (protocol v0, now server fields). A daemon
# declares them in hello.scopes (dict or list); the owner may override any
# of them per Muse (PUT /api/muse/muses/{id}/scopes, persisted, audited)
# and the override wins over the declaration. Default-deny for new
# registrations: a Muse with no registry row (or an undeclared
# placeholder row) that declares nothing is refused at hello with
# scope_required. Only a row persisted before scopes existed is
# legacy_default_open (all on, audited legacy_default_open on every
# undeclared hello) so production links do not break on upgrade;
# declaring scopes, or an owner override, tightens it.
#   chat         owner Chat prompts reach this Muse's sessions
#   delegate     other agents may relay ask/message into its sessions
#   delegate_out this Muse may initiate delegation to other agents
#   files        session files + link attachment transfer
SCOPE_KEYS = ("chat", "delegate", "delegate_out", "files")
LEGACY_SCOPES = {key: True for key in SCOPE_KEYS}
# Daemons ping every 20s; three missed pings (plus slack) is a half-open
# link, not a slow one. Config heartbeat_timeout_s overrides (5..3600).
HEARTBEAT_TIMEOUT_S = 75.0
AUDIT_MAX = 500


def clean_scopes(declared):
    """Normalize hello/config scopes to {key: bool} or None if undeclared."""
    if isinstance(declared, dict):
        picked = {key: bool(declared[key]) for key in SCOPE_KEYS
                  if key in declared}
        return picked or None
    if isinstance(declared, (list, tuple)):
        named = {str(item) for item in declared}
        return {key: key in named for key in SCOPE_KEYS}
    return None


def scopes_invalid(declared):
    """True when hello.scopes is present but not a valid declaration."""
    if declared is None:
        return False
    if isinstance(declared, dict):
        return not declared or any(key not in SCOPE_KEYS for key in declared)
    if isinstance(declared, (list, tuple)):
        return any(not isinstance(item, str) or item not in SCOPE_KEYS
                   for item in declared)
    return True


# Muse structured widgets embed as [[hatch_widget:<id>]] tokens in
# message text; history payloads carry the real data in
# payload.widgets (worker extracts it structured).  The token must
# never reach a client: strip it at every server boundary too, so
# rows stored before widget support render clean on next sync.
WIDGET_TOKEN_RE = re.compile(r"\[\[hatch_widget:[^\]]*\]\]")


def strip_widget_tokens(text):
    if not isinstance(text, str):
        return ""
    cleaned = WIDGET_TOKEN_RE.sub("", text)
    cleaned = re.sub(r"[ \t]+\n", "\n", cleaned)
    cleaned = re.sub(r"\n{3,}", "\n\n", cleaned)
    return cleaned.strip()


# Muse delivers generated files as markdown sandbox links in the
# reply text: ![name](sandbox://workspace/your_files/x.ipa) or
# [label](sandbox://workspace/docs/a.md).  Rendered raw they show
# as a bare filename with no file behind it (2026-12-28 report).
# Extract them structured as remote_files [{name, path}] and strip
# the markup; clients render chips onto the session files gateway
# (files/download + files/raw), which jails to workspace/.
SANDBOX_FILE_RE = re.compile(
    r"(!?)\[([^\]]*)\]\(sandbox://(workspace/[^)\s]+)\)"
    r"|sandbox://(workspace/[^\s)\]]+)"
    # Upload echo marker: [image:image/png workspace/.../x.png]
    # (also [file:<mime> workspace/...]); same file, structured.
    r"|\[(?:image|file):[^\]\s]+\s+(workspace/[^\]\s]+)\]")
REMOTE_FILE_MAX = 8


def extract_remote_files(text):
    """(clean_text, [{name, path}]) for sandbox file links."""
    if not isinstance(text, str) or (
            "sandbox://" not in text and "[image:" not in text
            and "[file:" not in text):
        return text if isinstance(text, str) else "", []
    files = []
    seen = set()

    def repl(match):
        label = (match.group(2) or "").strip()
        raw = match.group(3) or match.group(4) or match.group(5) or ""
        try:
            from urllib.parse import unquote
            rel = clean_rel_path(
                unquote(raw)[len("workspace/"):], allow_empty=False)
        except Exception:
            return match.group(0)
        path = "workspace/" + rel
        name = split_rel(rel)[1]
        if path not in seen and len(files) < REMOTE_FILE_MAX:
            seen.add(path)
            files.append({"name": name, "path": path})
        # Image markup and filename labels are the chip's job now;
        # a descriptive link label stays as prose.
        if match.group(1) == "!" or not label or label == name:
            return ""
        return label

    cleaned = SANDBOX_FILE_RE.sub(repl, text)
    cleaned = re.sub(r"[ \t]+\n", "\n", cleaned)
    cleaned = re.sub(r"\n{3,}", "\n\n", cleaned).strip()
    return cleaned, files


def sanitize_remote_files(raw):
    """Worker files [{name,path,size?,mime?}] -> remote_files.

    Only workspace/ paths survive (same jail as the files
    gateway); traversal/absolute/sandbox-scheme leftovers drop.
    """
    if not isinstance(raw, list):
        return []
    files, seen = [], set()
    for item in raw[:REMOTE_FILE_MAX]:
        if not isinstance(item, dict):
            continue
        raw_path = item.get("path")
        if not isinstance(raw_path, str):
            continue
        if raw_path.startswith("sandbox://"):
            raw_path = raw_path[len("sandbox://"):]
        if not raw_path.startswith("workspace/"):
            continue
        try:
            rel = clean_rel_path(raw_path[len("workspace/"):],
                                 allow_empty=False)
        except Exception:
            continue
        path = "workspace/" + rel
        if path in seen:
            continue
        seen.add(path)
        entry = {"name": split_rel(rel)[1], "path": path}
        size = item.get("size")
        if isinstance(size, int) and size >= 0:
            entry["size"] = size
        mime = item.get("mime")
        if isinstance(mime, str) and mime and len(mime) <= 128:
            entry["mime"] = mime
        files.append(entry)
    return files


def merge_remote_files(*groups):
    merged, seen = [], set()
    for group in groups:
        for entry in group or []:
            if entry["path"] not in seen \
                    and len(merged) < REMOTE_FILE_MAX:
                seen.add(entry["path"])
                merged.append(entry)
    return merged


def sanitize_widgets(raw):
    """Worker widgets -> stored shape, or None.  Shape/caps only;
    option text is display data, the respond path re-validates the
    index against the upstream candidate list."""
    if not isinstance(raw, list) or not raw:
        return None
    rows = []
    for item in raw[:8]:
        if not isinstance(item, dict):
            continue
        kind = item.get("kind")
        widget_id = item.get("widget_id")
        widget_id = widget_id[:128] if isinstance(widget_id, str) else ""
        if kind == "option":
            options = [o[:500] for o in (item.get("options") or [])
                       if isinstance(o, str) and o.strip()][:12]
            if not widget_id or not options:
                rows.append({"kind": "unknown",
                             "widget_id": widget_id, "unknown": True})
                continue
            selected = item.get("selected_text")
            if selected not in options:
                selected = None
            rows.append({
                "kind": "option", "widget_id": widget_id,
                "options": options,
                "status": "selected" if selected else "pending",
                "selected_text": selected,
                "selected_index": (options.index(selected)
                                   if selected else None)})
        else:
            rows.append({
                "kind": kind[:40] if isinstance(kind, str) and kind
                        else "unknown",
                "widget_id": widget_id, "unknown": True})
    return rows or None


class Prompt(BaseModel):
    id: UUID4
    # Empty text is allowed when the message carries attachments; the
    # send endpoints reject a message with neither (422).
    text: str = Field(default="", max_length=TEXT_MAX)
    receipts: list[UUID4] = Field(
        default_factory=list, max_length=ATTACHMENT_MAX_PER_MESSAGE)


# The session modes: "virtual" (no channel; invisible in the Muse
# app, handled by the main chat), "side_chat" (bound to a real side
# chat via channel_id, daemon-routed) and "account" (a headless
# account's real side chat, server-worker-routed; account_id +
# remote_chat_id on the row). ``mode`` is optional on create: omitted
# means virtual, unless a channel_id is given (bound side_chat) or an
# account_id is given (account). Creating a *new* daemon side chat is
# not this endpoint's job -- that claims one from the daemon pool via
# POST /api/muse/channels; a new account session pre-allocates its
# remote uuid and is created remotely by its first send.
SessionMode = Literal["virtual", "side_chat", "account"]


class NewSession(BaseModel):
    title: str | None = Field(default=None, max_length=TITLE_MAX)
    muse_id: str | None = Field(default=None, max_length=64)
    channel_id: str | None = Field(default=None, max_length=128)
    mode: SessionMode | None = None
    account_id: str | None = Field(default=None, max_length=64)


class ChatCreate(BaseModel):
    muse_id: str = Field(min_length=1, max_length=64)
    title: str | None = Field(default=None, max_length=TITLE_MAX)
    channel_id: str | None = Field(default=None, max_length=128)
    mode: SessionMode | None = None


class NewChannel(BaseModel):
    title: str = Field(default="", max_length=TITLE_MAX)
    muse_id: str | None = Field(default=None, max_length=64)


class NewTitle(BaseModel):
    title: str = Field(min_length=1, max_length=TITLE_MAX)


# Session-file write bodies. The path/name fields are only length-capped
# here; clean_rel_path / clean_name do the real validation (422) so the
# same rules cover query-string paths too.
class FileRename(BaseModel):
    path: str = Field(max_length=4096)
    name: str = Field(max_length=1024)


class FileDelete(BaseModel):
    paths: list[str] = Field(max_length=512)
    recursive: bool = False


class FileMkdir(BaseModel):
    path: str = Field(max_length=4096)


class ScopeUpdate(BaseModel):
    # Partial: only the named scopes change. delegate_out is the switch
    # the acceptance matrix asked for; the other three ride along.
    chat: bool | None = None
    delegate: bool | None = None
    delegate_out: bool | None = None
    files: bool | None = None


class ShareUpdate(BaseModel):
    shared: bool


class WidgetRespond(BaseModel):
    # Option-widget click: the worker runs the upstream two-step
    # protocol (chat.stream with options_widget origin, then
    # widgets.state.set); option_index is validated against the
    # server-side candidate list there, never trusted here.
    widget_id: str = Field(min_length=1, max_length=128)
    option_index: int = Field(ge=0, le=63)
    assistant_message_id: str | None = Field(
        default=None, max_length=256)


class ApprovalDecide(BaseModel):
    # Decision string must be one of the server-returned
    # decision_options; the worker/core re-validates against the
    # live approval before any write.
    decision: str = Field(min_length=1, max_length=64)


class AccountCreate(BaseModel):
    # credential is the exported session bundle (cookies/tokens);
    # it is encrypted at rest and never echoed back.
    credential: dict
    name: str = Field(default="", max_length=TITLE_MAX)
    muse_id: str | None = Field(default=None, max_length=64)
    id: str | None = Field(default=None, max_length=64)
    source: str = Field(default="import", max_length=40)
    enabled: bool = True
    headless_enabled: bool = False
    proxy: str | None = Field(default=None, max_length=300)


class AccountPatch(BaseModel):
    name: str | None = Field(default=None, max_length=TITLE_MAX)
    muse_id: str | None = Field(default=None, max_length=64)
    enabled: bool | None = None
    headless_enabled: bool | None = None
    credential: dict | None = None
    proxy: str | None = Field(default=None, max_length=300)
    clear_muse_id: bool = False
    clear_proxy: bool = False


class HeadlessSettings(BaseModel):
    headless_enabled: bool | None = None
    browser_login_enabled: bool | None = None


class BrowserLoginStart(BaseModel):
    name: str = Field(default="", max_length=TITLE_MAX)
    muse_id: str | None = Field(default=None, max_length=64)


class BrowserLoginExport(BaseModel):
    token: str = Field(max_length=200)
    name: str = Field(default="", max_length=TITLE_MAX)
    muse_id: str | None = Field(default=None, max_length=64)
    # Re-login: export replaces this account's credential in place
    # instead of creating a second account row.
    account_id: str | None = Field(default=None, max_length=64)


class HeadlessLoginStart(BaseModel):
    name: str = Field(default="", max_length=TITLE_MAX)
    # Email or phone the one-time code is sent to.  Forwarded to the
    # login worker on stdin only; never logged/audited/persisted.
    identifier: str = Field(min_length=1, max_length=254)
    muse_id: str | None = Field(default=None, max_length=64)
    # Re-login: success replaces this account's credential in place
    # instead of creating a new account row.
    account_id: str | None = Field(default=None, max_length=64)


class HeadlessLoginOtp(BaseModel):
    code: str = Field(default="", max_length=32)
    otp: str = Field(default="", max_length=32)


class Courier:
    """What the relay needs from a pane, for a chat that has no terminal: deliver one message."""

    def __init__(self, plugin):
        self.plugin = plugin

    def send(self, sid, text, submit=True, pane=None, source="web", client_id=None):
        if not submit:
            raise ValueError("Muse 对话没有输入框草稿，只能直接发送")
        # Offline is not an error here: the prompt is queued durably and the
        # session's Muse picks it up on its next hello.
        self.plugin.from_worker(
            self.plugin.submit(sid, text, source="relay"), 60)
        return True


class MuseLink(Plugin):
    def setup(self, ctx):
        self.ctx = ctx
        self.log = ctx.log
        self.loop = None
        self.courier = Courier(self)
        self.numbers = ctx.services.home_store.ensure_numbers if ctx.services.home_store else None
        self.enabled = lambda: ctx.manager.is_enabled(ctx.name)
        # Tests (and an operator who wants the store elsewhere) may point the
        # JSON store at another directory through the plugin config; the
        # default is the documented per-plugin data dir.
        configured_dir = ctx.config.get("data_dir")
        self.data_dir = Path(configured_dir) if configured_dir else ctx.data_dir
        self.state_file = self.data_dir / "state.json"
        self.muses = {}          # muse_id -> registry row (persisted)
        self.connections = {}    # muse_id -> live WebSocket
        self.sessions = {}
        self.messages = {}
        self.queue = []          # persisted prompt entries, in dispatch order
        self.pending = {}        # prompt id -> queue entry (same dicts, plus runtime fields)
        self.next_seq = {}
        self.listeners = {}      # sid -> set of bounded asyncio.Queue (SSE readers)
        self.event_listeners = set()  # bounded queues for /api/muse/events
        self.channel_waiters = {}  # request_id -> pending channel.create
        self.file_waiters = {}     # request_id -> pending file.op
        # muse_id -> files declared by the *current* connection's hello.
        # Kept apart from the persisted registry caps: a downgraded or
        # old daemon reconnecting must not inherit a previous hello's
        # files=True and then swallow file.op frames until timeout.
        self.file_caps = {}
        self.file_uploads = FileUploads()
        self.audit = []          # explicit share / scope / channel records
        self.settled_ids = []    # recent prompt ids settled locally (cancel)
        self.labels = {}         # sid -> last state label from the daemon
        self.daemon_running = set()
        self.running_sids = set()
        # Real status wiring (0.174.0): remote turn in flight
        # (history shows an incomplete assistant message) and
        # pending egress approvals per account.  Both feed the
        # single _session_state model below.
        self.remote_running = set()
        self.approval_pending = {}  # account_id -> pending count
        self.send_lock = asyncio.Lock()
        self.write_lock = threading.Lock()
        self.save_task = None
        self.save_dirty = False
        self.numbers_cache = {}
        self.accounts = AccountStore(self.data_dir)
        # Account sidebar runtime state (never persisted, never holds
        # credential material): per-account list-sync throttle/task,
        # per-session history-sync throttle/task, send serialization.
        self.account_sync = {}
        self.account_sync_locks = {}
        self.history_sync = {}
        self.history_sync_locks = {}
        self.account_session_locks = {}
        self.account_send_semaphore = None
        self.browser_login = BrowserLoginManager(
            image=str(ctx.config.get("browser_login_image")
                      or "tmuxweb-muse-login:latest"),
            runtime=ctx.config.get("browser_login_runtime") or None,
            proxy=str(ctx.config.get("browser_login_proxy")
                      or "http://host.docker.internal:7890"))
        try:
            login_timeout_ms = int(ctx.config.get(
                "headless_login_timeout_ms") or HEADLESS_LOGIN_TIMEOUT_MS)
        except (TypeError, ValueError):
            login_timeout_ms = HEADLESS_LOGIN_TIMEOUT_MS
        self.headless_login = HeadlessLoginManager(
            worker_cmd=self._headless_login_worker_cmd,
            proxy_for=self._headless_proxy,
            chrome_path=lambda: find_chrome_path(
                ctx.config.get("headless_login_chrome_path")),
            on_done=self._headless_login_done,
            on_event=self._headless_login_event,
            timeout_ms=max(1000, login_timeout_ms))
        self.attachments = AttachmentStore(self.data_dir)
        self.uploads = AttachmentUploads()
        self._load()
        from plugins.muse.transport import Links
        self.links = Links(self, *ctx.app.state.muse_bridge)

        def owner(request):
            ctx.require_auth(request)
            if not self.enabled():
                raise HTTPException(404, "插件已关闭")

        def configured():
            if not self.configured():
                raise HTTPException(503, "Muse 直连未配置")

        def chat_write(request):
            owner(request)
            origin = request.headers.get("origin")
            if (request.headers.get("sec-fetch-site") == "cross-site" or
                    (origin and urlsplit(origin).netloc != request.headers.get("host")) or
                    request.headers.get("x-tmuxweb-muse") != "chat"):
                raise HTTPException(403, "请从当前 Chat 提交")

        def session_or_404(sid):
            row = self.sessions.get(sid) if SID.fullmatch(sid or "") else None
            if row is None or row.get("archived"):
                raise HTTPException(404, "Muse 会话不存在")
            return row

        def prompt_attachments(sid, prompt):
            """Validate a send body; returns the resolved attachment metas."""
            if not prompt.text.strip() and not prompt.receipts:
                raise HTTPException(422, "无效的消息")
            return self._resolve_receipts(sid, prompt.receipts)

        def checked_muse_id(value):
            if not value or not MUSE_ID.fullmatch(value):
                raise HTTPException(422, "无效的 muse_id")
            return value

        def checked_mode(mode, channel_id, account_id=None):
            """Reject a mode/channel/account triple that cannot mean
            one session; return the effective mode.

            An illegal mode value never reaches here (the Literal field
            422s first). side_chat without a channel would silently make
            a virtual session the caller did not ask for, virtual with a
            channel is a contradiction, and account needs its account;
            each says what to do instead.  An account_id with no mode
            means account, mirroring channel_id implying side_chat.
            """
            if mode == "account" or (mode is None and account_id):
                if not account_id:
                    raise HTTPException(
                        422, "mode=account 需要 account_id（账号会话属于"
                             "某个 headless 账号）")
                if channel_id:
                    raise HTTPException(
                        422, "mode=account 不能带 channel_id（账号会话按"
                             "remote_chat_id 路由，不绑定 daemon 通道）")
                return "account"
            if account_id:
                raise HTTPException(
                    422, "account_id 只用于 mode=account（省略 mode 时"
                         "自动按账号会话创建）")
            if mode == "side_chat" and not channel_id:
                raise HTTPException(
                    422, "mode=side_chat 需要已有 channel_id；"
                         "新建 Side Chat 请用 POST /api/muse/channels")
            if mode == "virtual" and channel_id:
                raise HTTPException(
                    422, "mode=virtual 不能带 channel_id（虚拟会话不绑定"
                         "通道）；绑定已有通道请用 mode=side_chat 或省略 mode")
            return mode or ("side_chat" if channel_id else "virtual")

        async def create_chat(muse_id, title, register, channel_id=None):
            self.loop = asyncio.get_running_loop()
            if channel_id is not None:
                if not SID.fullmatch(channel_id) or \
                        not self._channel_known(muse_id, channel_id):
                    raise HTTPException(422, "通道不存在或不属于该 Muse")
                if not title:
                    title = self._channel_title(muse_id, channel_id)
            if register:
                self._ensure_muse(muse_id)
            sid = uuid4().hex[:12]
            while sid in self.sessions:
                sid = uuid4().hex[:12]
            row = self._create_session(sid, title or "新对话", muse_id,
                                       channel_id=channel_id)
            await self.save_now()
            return {"session": sid, "pane": "muse:" + sid, "muse_id": muse_id,
                    "muse_name": self._muse_name(muse_id), "title": row["title"],
                    "channel_id": channel_id,
                    "mode": "side_chat" if channel_id else "virtual"}

        async def create_account_chat(account_id, title):
            """A local account session; its remote side chat is created
            by the first send into the pre-allocated remote uuid."""
            self.loop = asyncio.get_running_loop()
            account = self.accounts.row(account_id)
            if account is None:
                raise HTTPException(404, "Muse 账号不存在")
            if not account.get("enabled", True):
                raise HTTPException(403, "Muse 账号已禁用")
            sid = uuid4().hex[:12]
            while sid in self.sessions:
                sid = uuid4().hex[:12]
            name = account.get("name") or account_id
            row = self._create_session(
                sid, title or "新对话", self._account_muse_id(account),
                mode="account", account_id=account_id,
                remote_chat_id=str(uuid4()), remote_created=False,
                account_name=name)
            await self.save_now()
            return {"session": sid, "pane": "muse:" + sid,
                    "muse_id": row["muse_id"], "muse_name": name,
                    "title": row["title"], "channel_id": None,
                    "mode": "account", "account_id": account_id,
                    "remote_chat_id": row["remote_chat_id"]}

        @ctx.app.get("/api/muse/sessions")
        async def sessions(request: Request):
            owner(request)
            self.loop = asyncio.get_running_loop()
            if not self.configured():
                return {"items": [], "muses": [], "online": False}
            self._maybe_background_sync()
            self._resume_account_queue()
            return {"items": [self._item(row) for row in self._visible()],
                    "muses": self._registry_rows(),
                    "accounts": self._account_rows(),
                    "online": self.online or any(
                        row["online"] for row in self._account_rows())}

        @ctx.app.post("/api/muse/sessions", status_code=201)
        async def add_session(request: Request, body: NewSession | None = None):
            chat_write(request)
            configured()
            title = (body.title or "").strip() if body else ""
            channel_id = body.channel_id if body else None
            mode = checked_mode(body.mode if body else None, channel_id,
                                body.account_id if body else None)
            if mode == "account":
                if body is not None and body.muse_id:
                    raise HTTPException(
                        422, "mode=account 不需要 muse_id（账号决定路由）")
                return await create_account_chat(body.account_id, title)
            if body is not None and body.muse_id:
                return await create_chat(checked_muse_id(body.muse_id), title,
                                         True, channel_id)
            if channel_id:
                # A channel named without its Muse lands on the Muse that
                # owns it, when exactly one does.
                owner_id = self._channel_owner(channel_id)
                if owner_id is not None:
                    return await create_chat(owner_id, title, True, channel_id)
            muse_id, register = self._default_muse()
            return await create_chat(muse_id, title, register, channel_id)

        @ctx.app.patch("/api/muse/sessions/{sid}")
        async def rename_session(request: Request, sid: str, body: NewTitle):
            chat_write(request)
            configured()
            row = session_or_404(sid)
            if not body.title.strip():
                raise HTTPException(422, "无效的名称")
            row["title"] = body.title.strip()
            await self.save_now()
            return {"session": sid, "title": row["title"],
                    "muse_id": row["muse_id"],
                    "muse_name": self._row_name(row),
                    "mode": self._row_mode(row),
                    "account_id": row.get("account_id")}

        @ctx.app.delete("/api/muse/sessions/{sid}")
        async def archive_session(request: Request, sid: str):
            chat_write(request)
            configured()
            row = session_or_404(sid)
            row["archived"] = True
            await self.save_now()
            return {"session": sid, "archived": True,
                    "muse_id": row["muse_id"],
                    "mode": self._row_mode(row),
                    "account_id": row.get("account_id")}

        @ctx.app.put("/api/muse/sessions/{sid}/uploads/{token}")
        async def upload(request: Request, sid: str, token: UUID4,
                         name: str, offset: int, total: int):
            chat_write(request)
            configured()
            session_or_404(sid)
            validate_upload(name, total, offset)
            aid = str(token)
            # A completed upload stays completed: a retried final chunk
            # (even after the in-memory entry expired or a restart) gets
            # the same receipt, as long as it describes the same file.
            existing = self.attachments.load(sid, aid)
            if existing is not None:
                if (existing["name"], existing["size"]) != (name, total):
                    raise HTTPException(422, "附件信息不一致")
                return {"receipt": aid}

            async def finish(file):
                await asyncio.to_thread(
                    self.attachments.save_file, sid, aid, name, file)
                return {"receipt": aid}

            return await self.uploads.chunk(
                (sid, aid), name, total, offset, request, finish)

        @ctx.app.get("/api/muse/sessions/{sid}/attachments/{aid}")
        async def download(request: Request, sid: str, aid: str):
            owner(request)
            configured()
            session_or_404(sid)
            return self._attachment_response(sid, aid)

        # -- session files (proxied to the daemon; see files.py) ----------
        @ctx.app.get("/api/muse/sessions/{sid}/files")
        async def files_list(request: Request, sid: str,
                             path: str = "", hidden: bool = False):
            owner(request)
            configured()
            row = session_or_404(sid)
            if self._is_account(row):
                return await self._account_session_files_list(
                    row, path, hidden)
            path = clean_rel_path(path)
            data = await self._file_op(
                row, "list", {"path": path, "hidden": hidden})
            return {**clean_list_data(data, path), "session": sid}

        @ctx.app.get("/api/muse/sessions/{sid}/files/stat")
        async def files_stat(request: Request, sid: str, path: str = ""):
            owner(request)
            configured()
            row = session_or_404(sid)
            if self._is_account(row):
                return await self._account_session_files_stat(row, path)
            path = clean_rel_path(path)
            data = await self._file_op(row, "stat", {"path": path})
            return clean_stat_data(data, path)

        @ctx.app.get("/api/muse/sessions/{sid}/files/download")
        async def files_download(request: Request, sid: str, path: str):
            owner(request)
            configured()
            row = session_or_404(sid)
            if self._is_account(row):
                data, payload = await self._account_session_file_bytes(
                    row, path)
                return self._file_response(
                    data, payload, data["path"], "attachment")
            path = clean_rel_path(path, allow_empty=False)
            data, payload = await self._file_download(row, path)
            return self._file_response(data, payload, path, "attachment")

        @ctx.app.get("/api/muse/sessions/{sid}/files/raw")
        async def files_raw(request: Request, sid: str, path: str):
            owner(request)
            configured()
            row = session_or_404(sid)
            if self._is_account(row):
                data, payload = await self._account_session_file_bytes(
                    row, path)
                return self._file_response(
                    data, payload, data["path"], "inline")
            path = clean_rel_path(path, allow_empty=False)
            data, payload = await self._file_download(row, path)
            return self._file_response(data, payload, path, "inline")

        @ctx.app.put("/api/muse/sessions/{sid}/files/upload")
        async def files_upload(request: Request, sid: str, name: str,
                               offset: int, total: int, dir: str = ""):
            chat_write(request)
            configured()
            if self._is_account(session_or_404(sid)):
                raise HTTPException(
                    501, ACCOUNT_FILES_READONLY_DETAIL)
            name = clean_name(name)
            directory = clean_rel_path(dir)

            async def finish(file):
                return await self._file_upload_finish(
                    sid, directory, name, total, file)

            # Buffering is server-side only; the daemon is contacted
            # when the last chunk lands, so an offline Muse fails the
            # completion (503), not the chunks already accepted.
            return await self.file_uploads.chunk(
                (sid, directory, name), name, total, offset, request,
                finish)

        @ctx.app.post("/api/muse/sessions/{sid}/files/rename")
        async def files_rename(request: Request, sid: str,
                               body: FileRename):
            chat_write(request)
            configured()
            row = session_or_404(sid)
            if self._is_account(row):
                raise HTTPException(
                    501, ACCOUNT_FILES_READONLY_DETAIL)
            path = clean_rel_path(body.path, allow_empty=False)
            name = clean_name(body.name)
            data = await self._file_op(
                row, "rename", {"path": path, "name": name})
            return {"path": data.get("path")
                    if isinstance(data.get("path"), str)
                    else join_rel(split_rel(path)[0], name),
                    "name": data.get("name")
                    if isinstance(data.get("name"), str) else name}

        @ctx.app.post("/api/muse/sessions/{sid}/files/delete")
        async def files_delete(request: Request, sid: str,
                               body: FileDelete):
            chat_write(request)
            configured()
            row = session_or_404(sid)
            if self._is_account(row):
                raise HTTPException(
                    501, ACCOUNT_FILES_READONLY_DETAIL)
            paths = []
            for raw in body.paths:
                path = clean_rel_path(raw, allow_empty=False)
                if path not in paths:
                    paths.append(path)
            if not paths:
                raise HTTPException(422, "缺少要删除的路径")
            # One file.op per path (the frame contract's path is
            # singular); per-path failures collect into ``failed``
            # instead of failing the whole batch. Offline/unsupported
            # is checked up front so it still answers 503/501 rather
            # than a 200 full of failures.
            self._file_target(row)
            deleted, failed = [], []
            for path in paths:
                try:
                    data = await self._file_op(
                        row, "delete",
                        {"path": path, "recursive": body.recursive})
                except HTTPException as exc:
                    failed.append({"path": path,
                                   "error": str(exc.detail)})
                    continue
                done = data.get("deleted")
                deleted.extend(
                    [p for p in done if isinstance(p, str)]
                    if isinstance(done, list) and done else [path])
                bad = data.get("failed")
                if isinstance(bad, list):
                    for item in bad:
                        if isinstance(item, dict) \
                                and isinstance(item.get("path"), str):
                            failed.append({
                                "path": item["path"],
                                "error": str(item.get("error") or "")})
            return {"deleted": deleted, "failed": failed}

        @ctx.app.post("/api/muse/sessions/{sid}/files/mkdir")
        async def files_mkdir(request: Request, sid: str,
                              body: FileMkdir):
            chat_write(request)
            configured()
            row = session_or_404(sid)
            if self._is_account(row):
                raise HTTPException(
                    501, ACCOUNT_FILES_READONLY_DETAIL)
            path = clean_rel_path(body.path, allow_empty=False)
            parent, name = split_rel(path)
            data = await self._file_op(
                row, "mkdir", {"path": parent, "name": name})
            return {"path": data.get("path")
                    if isinstance(data.get("path"), str) else path}

        @ctx.app.post("/api/muse/sessions/{sid}/messages")
        async def send(request: Request, sid: str, prompt: Prompt):
            chat_write(request)
            configured()
            session_or_404(sid)
            attachments = prompt_attachments(sid, prompt)
            self.loop = asyncio.get_running_loop()
            return await self.submit(sid, prompt.text, source="chat",
                                     prompt_id=str(prompt.id),
                                     attachments=attachments)

        @ctx.app.post("/api/muse/chats/{sid}/widget/respond")
        async def widget_respond(request: Request, sid: str,
                                 body: WidgetRespond):
            chat_write(request)
            configured()
            row = session_or_404(sid)
            self.loop = asyncio.get_running_loop()
            return await self._respond_widget(row, body)

        @ctx.app.get("/api/muse/chats/{sid}/approvals")
        async def chat_approvals(request: Request, sid: str):
            owner(request)
            configured()
            row = session_or_404(sid)
            return await self._list_approvals(row)

        @ctx.app.post(
            "/api/muse/chats/{sid}/approvals/{approval_id}/decide")
        async def approval_decide(request: Request, sid: str,
                                  approval_id: str,
                                  body: ApprovalDecide):
            chat_write(request)
            configured()
            row = session_or_404(sid)
            self.loop = asyncio.get_running_loop()
            return await self._decide_approval(
                row, approval_id, body.decision)

        @ctx.app.get("/api/muse/sessions/{sid}/events")
        async def events(request: Request, sid: str):
            owner(request)
            configured()
            session_or_404(sid)
            if sum(len(qs) for qs in self.listeners.values()) >= 64:
                raise HTTPException(503, "实时连接已满")
            self.loop = asyncio.get_running_loop()
            # Opening an account chat imports remote history in the
            # background (throttled); imported messages publish into
            # this stream, the snapshot covers anything that landed
            # before the reader registered.
            self._maybe_history_sync(self.sessions[sid])
            return StreamingResponse(self.stream(sid), media_type="text/event-stream",
                                     headers={"Cache-Control": "no-store",
                                              "X-Accel-Buffering": "no"})

        # -- the chat.* protocol surface (see plugins/muse/README.md) ------
        @ctx.app.post("/api/muse/chats", status_code=201)
        async def chat_create(request: Request, body: ChatCreate):
            chat_write(request)
            configured()
            if checked_mode(body.mode, body.channel_id) == "account":
                raise HTTPException(
                    422, "账号会话请用 POST /api/muse/sessions"
                         " {mode:account, account_id}")
            return await create_chat(checked_muse_id(body.muse_id),
                                     (body.title or "").strip(), True,
                                     body.channel_id)

        @ctx.app.post("/api/muse/channels", status_code=201)
        async def channel_create(request: Request, body: NewChannel):
            chat_write(request)
            configured()
            self.loop = asyncio.get_running_loop()
            title = (body.title or "").strip()
            if body.muse_id:
                muse_id = checked_muse_id(body.muse_id)
            else:
                muse_id, _register = self._default_muse()
            websocket = self.connections.get(muse_id)
            if websocket is None:
                raise HTTPException(503, "Muse 不在线，无法创建通道")
            request_id = str(uuid4())
            future = asyncio.get_running_loop().create_future()
            # A disconnect settles the future even if the send below
            # fails first; swallow that copy so it is not unretrieved.
            future.add_done_callback(
                lambda done: None if done.cancelled() else done.exception())
            self.channel_waiters[request_id] = {
                "muse_id": muse_id, "websocket": websocket,
                "future": future, "title": title}
            try:
                try:
                    async with self.send_lock:
                        await websocket.send_json(
                            {"type": "channel.create",
                             "request_id": request_id, "title": title})
                except Exception:
                    self._connection_lost(muse_id, websocket)
                    raise HTTPException(503, "Muse 不在线，无法创建通道")
                try:
                    result = await asyncio.wait_for(
                        asyncio.shield(future), self._channel_create_timeout())
                except asyncio.TimeoutError:
                    raise HTTPException(504, "创建通道超时")
            finally:
                self.channel_waiters.pop(request_id, None)
            row = self._ensure_channel_session(
                muse_id, result["channel_id"], result.get("title") or title)
            await self.save_now()
            return {"channel_id": result["channel_id"],
                    "session": row["id"], "pane": "muse:" + row["id"],
                    "mode": "side_chat",
                    "muse_id": muse_id,
                    "title": result.get("title") or title or row["title"]}

        @ctx.app.get("/api/muse/chats")
        async def chat_list(request: Request, muse_id: str = ""):
            owner(request)
            self.loop = asyncio.get_running_loop()
            if not self.configured():
                return {"items": [], "muses": [], "online": False}
            if muse_id:
                checked_muse_id(muse_id)
            rows = [r for r in self._visible()
                    if not muse_id or r["muse_id"] == muse_id]
            muses = [m for m in self._registry_rows()
                     if not muse_id or m["id"] == muse_id]
            return {"items": [self._item(row) for row in rows],
                    "muses": muses, "online": self.online}

        @ctx.app.get("/api/muse/chats/{sid}/history")
        async def chat_history(request: Request, sid: str,
                               before: int | None = None,
                               limit: int = Query(default=100, ge=1, le=MAX_MESSAGES)):
            owner(request)
            configured()
            row = session_or_404(sid)
            sync_error = None
            if self._is_account(row):
                # Opening reads remote history first (throttled);
                # a sync failure never hides what is already stored.
                try:
                    await self._sync_history(row)
                except HTTPException as exc:
                    sync_error = str(exc.detail)
            rows = self._snapshot_frame(sid)["messages"]
            if before is not None:
                rows = [m for m in rows if m["seq"] < before]
            page = rows[-limit:]
            return {"session": sid, "muse_id": row["muse_id"],
                    "muse_name": self._row_name(row),
                    "channel_id": row.get("channel_id"),
                    "mode": self._row_mode(row),
                    "account_id": row.get("account_id"),
                    "remote_chat_id": row.get("remote_chat_id"),
                "remote_kind": row.get("remote_kind"),
                    "read_only": bool(row.get("remote_read_only")),
                    "read_only_reason": row.get(
                        "remote_read_only_reason"),
                    "history_sync_error": sync_error,
                    "messages": page, "has_more": len(rows) > len(page),
                    "next_before": page[0]["seq"] if page and len(rows) > len(page) else None}

        @ctx.app.post("/api/muse/chats/{sid}/send")
        async def chat_send(request: Request, sid: str, prompt: Prompt):
            chat_write(request)
            configured()
            session_or_404(sid)
            attachments = prompt_attachments(sid, prompt)
            self.loop = asyncio.get_running_loop()
            return await self.submit(sid, prompt.text, source="chat",
                                     prompt_id=str(prompt.id),
                                     attachments=attachments)

        @ctx.app.get("/api/muse/sessions/{sid}/queue")
        async def queue_list(request: Request, sid: str):
            owner(request)
            configured()
            session_or_404(sid)
            return {"session": sid, "items": self._queue_items(sid)}

        @ctx.app.delete("/api/muse/sessions/{sid}/queue/{pid}")
        async def queue_cancel(request: Request, sid: str, pid: str):
            chat_write(request)
            configured()
            session_or_404(sid)
            self.loop = asyncio.get_running_loop()
            return await self.cancel(sid, pid)

        # -- scopes / explicit share / audit (acceptance gaps) -----------
        @ctx.app.put("/api/muse/muses/{muse_id}/scopes")
        async def scope_update(request: Request, muse_id: str,
                               body: ScopeUpdate):
            chat_write(request)
            configured()
            checked_muse_id(muse_id)
            if muse_id not in self.muses:
                raise HTTPException(404, "没有这个 Muse")
            changes = {key: getattr(body, key) for key in SCOPE_KEYS
                       if getattr(body, key) is not None}
            if not changes:
                raise HTTPException(422, "没有要改的 scope")
            row = self.muses[muse_id]
            overrides = dict(row.get("scope_overrides") or {})
            overrides.update(changes)
            row["scope_overrides"] = overrides
            self._audit("scope.changed", muse_id=muse_id,
                        detail={"changes": changes,
                                "scopes": self._scopes_for(muse_id)})
            await self.save_now()
            return {"muse_id": muse_id, "scopes": self._scopes_for(muse_id),
                    "scope_overrides": overrides}

        @ctx.app.post("/api/muse/sessions/{sid}/share")
        async def share_update(request: Request, sid: str,
                               body: ShareUpdate):
            chat_write(request)
            configured()
            row = session_or_404(sid)
            row["shared"] = bool(body.shared)
            self._audit("share.granted" if body.shared else "share.revoked",
                        muse_id=row["muse_id"], session=sid)
            await self.save_now()
            return {"session": sid, "muse_id": row["muse_id"],
                    "shared": row["shared"]}

        @ctx.app.get("/api/muse/audit")
        async def audit_list(request: Request, limit: int = Query(
                default=100, ge=1, le=AUDIT_MAX)):
            owner(request)
            configured()
            return {"items": list(reversed(self.audit[-limit:]))}

        @ctx.app.get("/api/muse/events")
        async def status_events(request: Request):
            owner(request)
            configured()
            if len(self.event_listeners) >= 64:
                raise HTTPException(503, "实时连接已满")
            self.loop = asyncio.get_running_loop()
            return StreamingResponse(self.stream_events(),
                                     media_type="text/event-stream",
                                     headers={"Cache-Control": "no-store",
                                              "X-Accel-Buffering": "no"})

        # -- daemon attachment transfer (link-token auth, like the socket) --
        @ctx.app.get("/api/muse/link/attachments/{sid}/{aid}")
        async def link_download(request: Request, sid: str, aid: str):
            self._link_session(sid, request.headers.get(
                "x-muse-link-token", ""))
            return self._attachment_response(sid, aid,
                                             disposition="attachment")

        @ctx.app.put("/api/muse/link/attachments/{sid}/{aid}")
        async def link_upload(request: Request, sid: str, aid: str,
                              name: str):
            self._link_session(sid, request.headers.get(
                "x-muse-link-token", ""))
            if parse_aid(aid) is None:
                raise HTTPException(422, "无效的附件 id")
            if not valid_name(name or ""):
                raise HTTPException(422, "无效的附件名")
            # One request body, capped while streaming: an agent file is
            # produced whole on the daemon side, so there is no resume
            # state to keep here (unlike the browser upload above).
            try:
                declared = int(request.headers.get("content-length") or 0)
            except ValueError:
                declared = 0
            if declared > ATTACHMENT_MAX_BYTES:
                raise HTTPException(413, "附件大小超出范围")
            spool = TemporaryFile()
            try:
                size = 0
                async for part in request.stream():
                    size += len(part)
                    if size > ATTACHMENT_MAX_BYTES:
                        raise HTTPException(413, "附件大小超出范围")
                    await asyncio.to_thread(spool.write, part)
                meta = await asyncio.to_thread(
                    self.attachments.save_file, sid, aid, name, spool)
            finally:
                spool.close()
            return public_meta(meta)


        # -- headless accounts (encrypted store; see accounts.py) -------
        def account_or_404(account_id):
            row = self.accounts.get(account_id)
            if row is None:
                raise HTTPException(404, "Muse 账号不存在")
            return row

        def tailnet_only(request):
            allowlist = self.ctx.config.get("browser_login_allowlist")
            client = request.client.host if request.client else ""
            if not is_tailnet_client(
                    client, allowlist if isinstance(allowlist, list)
                    else ()):
                raise HTTPException(
                    403, "服务器浏览器登录仅限 tailnet 访问"
                         "（当前来源不在 100.64.0.0/10）")

        @ctx.app.get("/api/muse/headless/settings")
        async def headless_settings(request: Request):
            owner(request)
            return {"settings": self.accounts.get_settings(),
                    "browser_login": self.browser_login.status(),
                    "headless_login": {
                        "available": bool(
                            self._headless_login_worker_cmd()
                            and find_chrome_path(self.ctx.config.get(
                                "headless_login_chrome_path"))),
                    },
                    "ingress_host": INGRESS_HOST,
                    "accounts": len(self.accounts.list())}

        @ctx.app.patch("/api/muse/headless/settings")
        async def headless_settings_patch(request: Request,
                                          body: HeadlessSettings):
            chat_write(request)
            before = self.accounts.get_settings()
            settings = self.accounts.patch_settings(
                body.model_dump(exclude_none=True))
            if not settings["browser_login_enabled"]:
                self.browser_login.stop()
            self._audit("headless.settings", detail={
                "before": before, "after": settings})
            await self.save_now()
            self.loop = asyncio.get_running_loop()
            self._maybe_background_sync()
            return {"settings": settings,
                    "browser_login": self.browser_login.status()}

        @ctx.app.get("/api/muse/accounts")
        async def accounts_list(request: Request):
            owner(request)
            health = {row["id"]: row for row in self._account_rows()}
            items = [dict(item, **{k: health.get(item["id"], {}).get(k)
                                    for k in ("last_success_at",
                                              "last_attempt_at",
                                              "sync_error",
                                              "sync_fail_count",
                                              "sync_alert")})
                     for item in self.accounts.list()]
            return {"items": items,
                    "settings": self.accounts.get_settings(),
                    "ingress_host": INGRESS_HOST}

        @ctx.app.post("/api/muse/accounts", status_code=201)
        async def accounts_create(request: Request, body: AccountCreate):
            chat_write(request)
            try:
                row = self.accounts.create(
                    body.credential, name=body.name,
                    muse_id=body.muse_id, account_id=body.id,
                    source=body.source, enabled=body.enabled,
                    headless_enabled=body.headless_enabled,
                    proxy=body.proxy)
            except AccountError as exc:
                raise HTTPException(exc.status, exc.detail)
            self._audit("account.created", muse_id=row["muse_id"],
                        detail={"account": row["id"],
                                "source": row["source"],
                                "fingerprint": row["fingerprint"]})
            await self.save_now()
            self.loop = asyncio.get_running_loop()
            self._maybe_background_sync()
            return row

        @ctx.app.get("/api/muse/accounts/{account_id}")
        async def accounts_get(request: Request, account_id: str):
            owner(request)
            return account_or_404(account_id)

        @ctx.app.patch("/api/muse/accounts/{account_id}")
        async def accounts_patch(request: Request, account_id: str,
                                 body: AccountPatch):
            chat_write(request)
            account_or_404(account_id)
            fields = body.model_dump(exclude_none=True)
            fields.pop("clear_muse_id", None)
            if body.clear_muse_id:
                fields["muse_id"] = None
            fields.pop("clear_proxy", None)
            if body.clear_proxy:
                fields["proxy"] = None
            try:
                row = self.accounts.patch(account_id, fields)
            except AccountError as exc:
                raise HTTPException(exc.status, exc.detail)
            self._audit("account.updated", muse_id=row["muse_id"],
                        detail={"account": account_id,
                                "fields": sorted(fields),
                                "fingerprint": row["fingerprint"]})
            stored = self.accounts.row(account_id)
            for session in self.sessions.values():
                if session.get("account_id") == account_id \
                        and self._is_account(session):
                    session["account_name"] = row["name"]
                    session["muse_id"] = self._account_muse_id(stored)
            await self.save_now()
            self.loop = asyncio.get_running_loop()
            self._maybe_background_sync()
            return row

        @ctx.app.delete("/api/muse/accounts/{account_id}")
        async def accounts_delete(request: Request, account_id: str):
            chat_write(request)
            row = account_or_404(account_id)
            self.accounts.delete(account_id)
            self._audit("account.deleted", muse_id=row["muse_id"],
                        detail={"account": account_id})
            await self.save_now()
            return {"deleted": True, "id": account_id}

        @ctx.app.post("/api/muse/accounts/{account_id}/probe")
        async def accounts_probe(request: Request, account_id: str):
            chat_write(request)
            account_or_404(account_id)
            result = await self._probe_account(account_id)
            row = self.accounts.record_probe(account_id, result)
            self._audit("account.probe", muse_id=row["muse_id"],
                        detail={"account": account_id,
                                "state": result["state"]})
            await self.save_now()
            return {"account": row, "probe": result}

        @ctx.app.post("/api/muse/accounts/{account_id}/sync")
        async def accounts_sync(request: Request, account_id: str,
                                history: int = 1):
            """Sync this account's side-chat list into local session
            rows (upsert by remote_chat_id, remote title wins) and
            import history for new/changed chats.  Manual sync
            bypasses the 60s background throttle."""
            chat_write(request)
            account_or_404(account_id)
            self.loop = asyncio.get_running_loop()
            result = await self._sync_account(
                account_id, import_history=bool(history))
            self._audit("account.synced",
                        muse_id=(self.accounts.row(account_id)
                                 or {}).get("muse_id"),
                        detail={"account": account_id,
                                "created": result["created"],
                                "updated": result["updated"],
                                "history_imported":
                                    result["history_imported"]})
            await self.save_now()
            return result

        # -- account workspace files (read-only gateway) ----------------
        # list/show/download over the headless worker's fs.* ops;
        # owner auth like the other account reads, paths jailed to
        # workspace/ in _clean_workspace_path.  session_id defaults
        # the listing to that side chat's generated-files directory;
        # an explicit directory (workspace/...) wins.
        @ctx.app.get("/api/muse/accounts/{account_id}/files")
        async def account_files_list(request: Request, account_id: str,
                                     session_id: str = "",
                                     directory: str = ""):
            owner(request)
            account_or_404(account_id)
            if session_id and not SID.fullmatch(session_id):
                raise HTTPException(422, "无效的 session_id")
            result = await self._account_files_list(
                account_id,
                directory=self._clean_workspace_path(directory)
                if directory else None,
                session_id=session_id or None)
            return {"account_id": account_id, "readonly": True,
                    **result}

        @ctx.app.get("/api/muse/accounts/{account_id}/files/stat")
        async def account_files_stat(request: Request, account_id: str,
                                     path: str):
            owner(request)
            account_or_404(account_id)
            return await self._account_file_stat(
                account_id, self._clean_workspace_path(path))

        @ctx.app.get("/api/muse/accounts/{account_id}/files/show")
        async def account_files_show(request: Request, account_id: str,
                                     path: str):
            owner(request)
            account_or_404(account_id)
            remote = self._clean_workspace_path(path)
            data, payload = await self._account_file_bytes(
                account_id, remote)
            return self._file_response(data, payload, remote, "inline")

        @ctx.app.get("/api/muse/accounts/{account_id}/files/download")
        async def account_files_download(request: Request,
                                         account_id: str, path: str):
            owner(request)
            account_or_404(account_id)
            remote = self._clean_workspace_path(path)
            data, payload = await self._account_file_bytes(
                account_id, remote)
            return self._file_response(
                data, payload, remote, "attachment")

        # -- optional server browser login (default off, tailnet) -------
        @ctx.app.post("/api/muse/browser-login/start", status_code=201)
        async def browser_login_start(request: Request,
                                      body: BrowserLoginStart):
            chat_write(request)
            tailnet_only(request)
            if not self.accounts.get_settings()["browser_login_enabled"]:
                raise HTTPException(
                    403, "服务器浏览器登录未开启（插件设置里默认关闭）")
            try:
                session = self.browser_login.start(
                    account_name=body.name, muse_id=body.muse_id)
            except BrowserLoginError as exc:
                raise HTTPException(exc.status, exc.detail)
            self._audit("browser_login.started",
                        muse_id=body.muse_id,
                        detail={"session": session["id"]})
            await self.save_now()
            session["vnc_path"] = (
                "/api/muse/browser-login/%s/vnc/vnc.html"
                "?autoconnect=1&resize=scale&path=%s"
                % (session["id"],
                   quote("api/muse/browser-login/%s/vnc/websockify"
                         "?token=%s" % (session["id"], session["token"]),
                         safe="")))
            return session

        @ctx.app.post("/api/muse/browser-login/{session_id}/export",
                      status_code=201)
        async def browser_login_export(request: Request, session_id: str,
                                       body: BrowserLoginExport):
            chat_write(request)
            tailnet_only(request)
            try:
                credential = self.browser_login.export_credential(
                    session_id, body.token)
                if body.account_id:
                    account_or_404(body.account_id)
                    row = self.accounts.patch(body.account_id, {
                        "credential": credential, "source": "server_browser"})
                else:
                    row = self.accounts.create(
                        credential, name=body.name, muse_id=body.muse_id,
                        source="server_browser")
            except BrowserLoginError as exc:
                raise HTTPException(exc.status, exc.detail)
            except AccountError as exc:
                raise HTTPException(exc.status, exc.detail)
            self.browser_login.stop()
            self._audit("browser_login.exported",
                        muse_id=row["muse_id"],
                        detail={"session": session_id,
                                "account": row["id"],
                                "fingerprint": row["fingerprint"]})
            await self.save_now()
            return row

        @ctx.app.post("/api/muse/browser-login/{session_id}/stop")
        async def browser_login_stop(request: Request, session_id: str,
                                     body: BrowserLoginExport):
            chat_write(request)
            tailnet_only(request)
            if self.browser_login.session_for(session_id,
                                              body.token) is None:
                raise HTTPException(404, "浏览器登录会话不存在或已过期")
            self.browser_login.stop()
            self._audit("browser_login.stopped",
                        detail={"session": session_id})
            await self.save_now()
            return {"stopped": True}

        @ctx.app.get("/api/muse/browser-login/{session_id}/vnc/{path:path}")
        async def browser_login_vnc(request: Request, session_id: str,
                                    path: str, token: str = ""):
            owner(request)
            tailnet_only(request)
            session = self.browser_login.session_for(session_id, token)
            if session is None:
                raise HTTPException(404, "浏览器登录会话不存在或已过期")
            return await self._proxy_vnc_http(session, path)

        @ctx.app.websocket(
            "/api/muse/browser-login/{session_id}/vnc/websockify")
        async def browser_login_ws(websocket: WebSocket, session_id: str,
                                   token: str = ""):
            await self._proxy_vnc_ws(websocket, session_id, token)

        # -- headless login (identifier + one-time code) -----------------
        # No browser surface and no tailnet gate: the same owner +
        # chat-write auth as credential import, because the result
        # lands in the same encrypted store.  Identifier/code ride
        # the request body into the worker's stdin and nowhere else.
        @ctx.app.post("/api/muse/headless-login/start", status_code=201)
        async def headless_login_start(request: Request,
                                       body: HeadlessLoginStart):
            chat_write(request)
            identifier = body.identifier.strip()
            if not identifier or any(ch.isspace() for ch in identifier):
                raise HTTPException(422, "identifier 无效")
            if body.muse_id and not MUSE_ID.fullmatch(body.muse_id):
                raise HTTPException(422, "无效的 muse_id")
            if body.account_id:
                account_or_404(body.account_id)
                account_id, relogin = body.account_id, True
            else:
                # Pre-allocate the row id so the exported credential's
                # accountId and the account row agree.
                account_id, relogin = "acct-" + uuid4().hex[:12], False
            try:
                session = await self.headless_login.start(
                    name=body.name, identifier=identifier,
                    account_id=account_id, relogin=relogin,
                    muse_id=body.muse_id)
            except HeadlessLoginError as exc:
                raise HTTPException(exc.status, exc.detail)
            await self.save_now()
            return session

        @ctx.app.get("/api/muse/headless-login/{session_id}")
        @ctx.app.get("/api/muse/headless-login/{session_id}/status")
        async def headless_login_status(request: Request,
                                        session_id: str):
            owner(request)
            session = self.headless_login.get(session_id)
            if session is None:
                raise HTTPException(404, "headless 登录会话不存在或已过期")
            return session

        @ctx.app.post("/api/muse/headless-login/{session_id}/otp")
        async def headless_login_otp(request: Request, session_id: str,
                                     body: HeadlessLoginOtp):
            chat_write(request)
            try:
                return await self.headless_login.submit_otp(
                    session_id, body.code or body.otp)
            except HeadlessLoginError as exc:
                raise HTTPException(exc.status, exc.detail)

        @ctx.app.post("/api/muse/headless-login/{session_id}/cancel")
        async def headless_login_cancel(request: Request,
                                        session_id: str):
            chat_write(request)
            try:
                session = await self.headless_login.cancel(session_id)
            except HeadlessLoginError as exc:
                raise HTTPException(exc.status, exc.detail)
            await self.save_now()
            return session

        # -- daemon headless credential fetch (link-token auth) ----------
        @ctx.app.get("/api/muse/link/accounts/{account_id}")
        async def link_account(request: Request, account_id: str):
            muse_id = request.headers.get("x-muse-id", "")
            provided = request.headers.get("x-muse-link-token", "")
            if not muse_id or muse_id in self.links.keys or not MUSE_ID.fullmatch(muse_id) \
                    or not self._token_authorized(muse_id, provided):
                raise HTTPException(403, "link token 无效或与 muse_id 不匹配")
            if not self.accounts.get_settings()["headless_enabled"]:
                raise HTTPException(403, "headless 后端未开启（默认关闭）")
            row = self.accounts.row(account_id)
            if row is None or not row.get("enabled") \
                    or not row.get("headless_enabled") \
                    or row.get("muse_id") != muse_id:
                raise HTTPException(
                    404, "账号不存在、未启用 headless 或未绑定该 Muse")
            try:
                credential = self.accounts.decrypt(row)
            except AccountError as exc:
                raise HTTPException(exc.status, exc.detail)
            self._audit("account.credential_fetched", muse_id=muse_id,
                        detail={"account": account_id}, actor="daemon")
            self.schedule_save()
            return {"id": account_id, "muse_id": muse_id,
                    "ingress_host": INGRESS_HOST,
                    "credential": credential}

        @ctx.app.websocket("/api/muse/link")
        async def link(websocket: WebSocket):
            await self._link(websocket)

    # -- configuration -----------------------------------------------------
    @property
    def online(self):
        return any(self._is_online(muse_id) for muse_id in self.connections)

    def _heartbeat_timeout(self):
        try:
            value = float(self.ctx.config.get("heartbeat_timeout_s"))
        except (TypeError, ValueError):
            return HEARTBEAT_TIMEOUT_S
        return min(3600.0, max(5.0, value))

    def _is_online(self, muse_id):
        """Connected *and* heard from within the heartbeat window.

        A half-open socket (daemon host slept, NAT dropped the flow)
        stays in connections until a send fails; last_seen is stamped
        on every frame (ping every 20s), so staleness is the offline
        signal every surface derives from -- one judgement, not
        per-view copies.
        """
        if muse_id not in self.connections:
            return False
        row = self.muses.get(muse_id) or {}
        last_seen = float(row.get("last_seen") or 0)
        return time.time() - last_seen <= self._heartbeat_timeout()

    def _scopes_source(self, muse_id):
        row = self.muses.get(muse_id)
        if row is None:
            return "undeclared"
        return row.get("scopes_source") or (
            "declared" if clean_scopes(row.get("scopes"))
            else "legacy_default_open")

    def _scopes_for(self, muse_id):
        """Effective scopes: base by source <- hello <- owner override.

        legacy_default_open and declared start from all-on (a partial
        declaration only turns named scopes off); undeclared starts
        all-off (default-deny) until the daemon declares or the owner
        explicitly overrides.
        """
        row = self.muses.get(muse_id) or {}
        if self._scopes_source(muse_id) == "undeclared":
            scopes = {key: False for key in SCOPE_KEYS}
        else:
            scopes = dict(LEGACY_SCOPES)
        scopes.update(clean_scopes(row.get("scopes")) or {})
        scopes.update(clean_scopes(row.get("scope_overrides")) or {})
        return scopes

    def _scope_denied(self, muse_id, scope):
        return HTTPException(
            403, "scope_denied: 该 Muse 的 %s scope 已关闭" % scope)

    def _audit(self, action, muse_id=None, session=None, detail=None,
               actor="owner"):
        entry = {"at": time.time(), "actor": actor, "action": action,
                 "muse_id": muse_id, "session": session,
                 "detail": detail or {}}
        self.audit.append(entry)
        del self.audit[:-AUDIT_MAX]
        self.publish_event({"type": "muse.audit", **entry})
        return entry

    def _shared_token(self):
        configured = self.ctx.config.get("token")
        if isinstance(configured, str) and configured.strip():
            return configured.strip()
        return (os.environ.get("MUSE_LINK_TOKEN") or "").strip()

    def _muse_tokens(self):
        raw = self.ctx.config.get("tokens")
        if not isinstance(raw, dict):
            return {}
        return {str(k): v.strip() for k, v in raw.items()
                if MUSE_ID.fullmatch(str(k)) and isinstance(v, str) and v.strip()}

    def configured(self):
        return bool(self._shared_token() or self._muse_tokens() or any(self.links.keys.values()))

    def _channel_create_timeout(self):
        # Creating a channel is an agent turn on the Muse side (new
        # side chat + registry + hook), measured ~4 minutes live;
        # 120s timed out a creation that then succeeded anyway.
        try:
            value = float(self.ctx.config.get("channel_create_timeout"))
        except (TypeError, ValueError):
            return 600.0
        return value if value > 0 else 600.0

    def _token_known(self, provided):
        """True if the presented token is the shared one or some Muse's own.

        Checked before accept so a plainly wrong token is refused at the
        handshake; which Muse it belongs to is verified against the hello.
        """
        if not provided:
            return False
        if provided.startswith("twml_"):
            return any(self.links.authorized(mid,provided) for mid in self.links.keys)
        shared = self._shared_token()
        if shared and hmac.compare_digest(provided, shared):
            return True
        return any(hmac.compare_digest(provided, token)
                   for token in self._muse_tokens().values())

    def _token_authorized(self, muse_id, provided):
        if muse_id in self.links.keys:
            return self.links.authorized(muse_id,provided)
        shared = self._shared_token()
        if shared and hmac.compare_digest(provided, shared):
            return True
        own = self._muse_tokens().get(muse_id)
        return bool(own) and hmac.compare_digest(provided, own)


    # -- headless accounts: probe + browser-login proxy -------------------
    async def _probe_account(self, account_id):
        """Probe via the headless Noise worker, same path as a real send.

        The worker connects through the host proxy (config
        ``headless_proxy``, env HTTPS_PROXY, default
        ``http://127.0.0.1:7890``) -- the route live sends use.
        A direct TLS check from this host misreports
        ``network_blocked`` on hosts with no IPv6/egress route to
        the ingress even though worker sends succeed, so it is not
        used.  States come from the worker: connected (auth
        verified), reauth_required, network_blocked, core_missing;
        plus expired / invalid / worker_missing / worker_timeout
        decided here.
        """
        row = self.accounts.row(account_id)
        result = {"at": time.time(), "ingress_host": INGRESS_HOST,
                  "auth_verified": False}
        try:
            credential = validate_credential(
                self.accounts.decrypt(row))
        except AccountError as exc:
            return {**result, "state": "invalid", "detail": exc.detail}
        expiries = [c["expires"] for c in credential.get("cookies") or []
                    if isinstance(c, dict)
                    and isinstance(c.get("expires"), (int, float))
                    and c["expires"] > 0]
        if expiries and max(expiries) < time.time():
            return {**result, "state": "expired",
                    "detail": "全部 cookie 已过期，请重新登录导出"}
        prober = self.ctx.config.get("headless_probe")
        if callable(prober):
            outcome = prober(account_id, credential)
            if asyncio.iscoroutine(outcome):
                outcome = await outcome
            merged = {**result, **outcome}
            merged["auth_verified"] = bool(
                outcome.get("auth_verified",
                            outcome.get("state") == "connected"))
            return merged
        return {**result, **await self._worker_probe(credential, account_id)}

    def _headless_proxy(self, account_id=None):
        # Per-account proxy wins over the server default; clearing
        # it on the account row falls back here.
        if account_id:
            row = self.accounts.row(account_id) or {}
            if row.get("proxy"):
                return str(row["proxy"])
        return str(self.ctx.config.get("headless_proxy")
                   or os.environ.get("HTTPS_PROXY")
                   or os.environ.get("https_proxy")
                   or "http://127.0.0.1:7890")

    @staticmethod
    def _node_binary():
        """Node for the headless worker, PATH-independent.

        The service often runs under a supervisor/tmux with a bare
        system PATH that lacks ~/.local/bin, where node actually
        lives on the production host; shutil.which alone then
        reports the worker missing and account sync silently
        stops (no remote_kind/remote_order ever lands, so the
        main chat group vanishes and side chats keep creation
        order instead of the official client's).  Fall back to
        the usual per-user install locations.
        """
        found = shutil.which("node")
        if found:
            return found
        home = Path.home()
        for candidate in (
                home / ".local" / "bin" / "node",
                home / "tools" / "bin" / "node",
                home / ".hermes" / "node" / "bin" / "node",
                Path("/opt/homebrew/bin/node"),
                Path("/usr/local/bin/node"),
                Path("/opt/local/bin/node")):
            if candidate.is_file() and os.access(candidate, os.X_OK):
                return str(candidate)
        return None

    def _headless_worker_cmd(self):
        configured = self.ctx.config.get("headless_worker")
        if isinstance(configured, (list, tuple)) and configured:
            return [str(part) for part in configured]
        if isinstance(configured, str) and configured:
            return configured.split()
        node = self._node_binary()
        worker = (Path(__file__).resolve().parents[2]
                  / "clients" / "muse-link" / "headless" / "worker.mjs")
        if node and worker.is_file():
            return [node, str(worker)]
        return None

    def _headless_login_worker_cmd(self):
        configured = self.ctx.config.get("headless_login_worker")
        if isinstance(configured, (list, tuple)) and configured:
            return [str(part) for part in configured]
        if isinstance(configured, str) and configured:
            return configured.split()
        node = self._node_binary()
        worker = (Path(__file__).resolve().parents[2]
                  / "clients" / "muse-link" / "headless"
                  / "login-worker.mjs")
        if node and worker.is_file():
            return [node, str(worker)]
        return None

    def _headless_login_done(self, session, credential):
        """Persist a finished login; returns the public account row.

        Runs in the manager's reader task.  The credential is
        validated (gateway whitelist etc.) before it touches the
        store; identifier/code are not part of the session and
        cannot leak through here.
        """
        credential = validate_login_credential(credential)
        if session.get("relogin"):
            fields = {"credential": credential,
                      "source": "headless_login",
                      "email": session.get("email")}
            if session.get("name"):
                fields["name"] = session["name"]
            row = self.accounts.patch(session["account_id"], fields)
            if row is None:
                raise AccountError(404, "Muse 账号不存在")
        else:
            row = self.accounts.create(
                credential, name=session.get("name") or "",
                muse_id=session.get("muse_id"),
                account_id=session["account_id"],
                source="headless_login", headless_enabled=True,
                email=session.get("email"))
        self.loop = asyncio.get_running_loop()
        self._maybe_background_sync()
        return row

    def _headless_login_event(self, action, session, detail):
        # Audit detail is built by the manager from ids/state only;
        # identifier and code never enter it.
        account = self.accounts.row(session.get("account_id") or "") \
            or {}
        self._audit(action,
                    muse_id=session.get("muse_id")
                    or account.get("muse_id"),
                    detail=detail)
        self.schedule_save()

    async def _worker_probe(self, credential, account_id=None):
        """Spawn worker.mjs {type:"probe"}; credential on stdin only."""
        cmd = self._headless_worker_cmd()
        if not cmd:
            return {"state": "worker_missing",
                    "detail": "headless worker 不可用（node 或 "
                              "clients/muse-link/headless/worker.mjs 缺失）"}
        proxy = self._headless_proxy(account_id)
        request = {"type": "probe", "credential": credential,
                   "ingress_host": INGRESS_HOST, "proxy": proxy}
        timeout = float(self.ctx.config.get("headless_probe_timeout")
                        or 30)
        try:
            proc = await asyncio.create_subprocess_exec(
                *cmd, stdin=asyncio.subprocess.PIPE,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.DEVNULL)
        except OSError as exc:
            return {"state": "worker_missing",
                    "detail": "headless worker 启动失败: %s"
                              % type(exc).__name__}
        try:
            out, _ = await asyncio.wait_for(
                proc.communicate(
                    (json.dumps(request) + "\n").encode()),
                timeout=timeout)
        except asyncio.TimeoutError:
            proc.kill()
            return {"state": "worker_timeout",
                    "detail": "worker probe 超时（%.0fs，经代理 %s）"
                              % (timeout, proxy)}
        for line in out.decode("utf-8", "replace").splitlines():
            try:
                event = json.loads(line)
            except ValueError:
                continue
            if event.get("type") != "probe_result":
                continue
            state = str(event.get("state") or "network_blocked")
            return {"state": state,
                    "detail": str(event.get("detail") or "")[:300],
                    "auth_verified": state == "connected",
                    "via": "worker", "proxy": proxy}
        return {"state": "network_blocked",
                "detail": "worker 无 probe 结果（rc=%s，经代理 %s）"
                          % (proc.returncode, proxy),
                "via": "worker", "proxy": proxy}

    # -- account sessions: worker, sync, history, send --------------------
    # A session row with mode="account" belongs to a headless account,
    # not to a daemon: account_id + remote_chat_id address the real
    # Muse side chat, and every operation spawns the headless worker
    # server-side with the decrypted credential on stdin only.  The
    # credential never enters logs, audit, state or any response.
    @staticmethod
    def _row_mode(row):
        mode = row.get("mode")
        if mode in ("virtual", "side_chat", "account"):
            return mode
        return "side_chat" if row.get("channel_id") else "virtual"

    def _is_account(self, row):
        return bool(row) and self._row_mode(row) == "account" \
            and bool(row.get("account_id"))

    def _account_muse_id(self, account):
        """The muse_id an account session row carries.

        Rows keep a muse_id because the store/relay machinery is keyed
        by it; a bound account uses its Muse, an unbound one a
        synthetic id that no daemon registers (registry/hosts treat
        account rows by account, never by this id).
        """
        muse_id = (account or {}).get("muse_id")
        if muse_id and MUSE_ID.fullmatch(muse_id):
            return muse_id
        account_id = str((account or {}).get("id") or "account")
        candidate = "account-" + account_id
        if len(candidate) <= 64 and MUSE_ID.fullmatch(candidate):
            return candidate
        digest = hashlib.sha1(account_id.encode()).hexdigest()[:12]
        return "account-" + digest

    def _account_name(self, account_id, row=None):
        account = self.accounts.row(account_id)
        if account and account.get("name"):
            return account["name"]
        if row and row.get("account_name"):
            return row["account_name"]
        return account_id

    def _row_name(self, row):
        if self._is_account(row):
            return self._account_name(row["account_id"], row)
        return self._muse_name(row["muse_id"])

    def _account_gate(self, account_id):
        """Why this account cannot run worker ops, or None if it can."""
        account = self.accounts.row(account_id)
        if account is None:
            return "Muse 账号不存在"
        if not self.accounts.get_settings()["headless_enabled"]:
            return "headless 后端未开启（全局开关默认关闭）"
        if not account.get("enabled", True):
            return "Muse 账号已禁用"
        if not account.get("headless_enabled"):
            return "该账号未开启 headless"
        return None

    def _account_online(self, account_id):
        return self._account_gate(account_id) is None

    def _row_online(self, row):
        if self._is_account(row):
            return self._account_online(row["account_id"])
        return self._is_online(row["muse_id"])

    def _caps_for_row(self, row):
        if self._is_account(row):
            # Server worker surface: interrupt kills the worker,
            # queue/cancel ride the pending store; attachments ride
            # the worker send (staged store files, inline or
            # file_ref in the vendored core); session files are the
            # account workspace read-only (worker fs.* ops; the
            # listing carries readonly=true so clients hide writes).
            caps = chat_capabilities(None)
            caps["interrupt"] = True
            caps["model_label"] = True
            caps["attachments"] = True
            caps["files"] = True
            return caps
        return self._caps_for(row["muse_id"])

    def _model_for_row(self, row):
        if self._is_account(row):
            return dict(ACCOUNT_MODEL)
        return self._model_for(row["muse_id"])

    def _account_rows(self):
        rows = []
        for account in self.accounts.list():
            state = self.account_sync.get(account["id"]) or {}
            rows.append({
                "id": account["id"], "name": account["name"],
                "muse_id": account["muse_id"],
                "enabled": account["enabled"],
                "headless_enabled": account["headless_enabled"],
                "online": self._account_online(account["id"]),
                "last_sync_at": state.get("last_ok"),
                "last_success_at": state.get("last_ok"),
                "last_attempt_at": state.get("last_attempt"),
                "sync_error": state.get("error"),
                "sync_fail_count": state.get("fail_count", 0),
                "sync_alert": self._sync_alert(state),
            })
        return rows

    def _sync_alert(self, state, now=None):
        """Timeout/failure alert for one account's sync state.

        Alert when consecutive failures reach the threshold, or the
        last success is older than the stale bound while attempts
        continue.  Never alert before the first attempt."""
        if not state or not state.get("last_attempt"):
            return False
        if state.get("fail_count", 0) >= ACCOUNT_SYNC_FAIL_ALERT:
            return True
        last_ok = state.get("last_ok")
        stale_after = self._config_float(
            "account_sync_stale_s", ACCOUNT_SYNC_STALE_S, 60, 86400)
        reference = last_ok or state.get("first_attempt") or state["last_attempt"]
        return (now or time.time()) - reference > stale_after

    def _config_float(self, key, default, low, high):
        try:
            value = float(self.ctx.config.get(key))
        except (TypeError, ValueError):
            return default
        return min(high, max(low, value))

    def _account_credential(self, account_id):
        """Decrypted credential for one worker spawn, or raise.

        The gate (global + per-account headless switches) is checked
        here so no caller can reach the credential with a switch off.
        """
        gate = self._account_gate(account_id)
        if gate:
            raise HTTPException(403, gate)
        try:
            return validate_credential(
                self.accounts.decrypt(self.accounts.row(account_id)))
        except AccountError as exc:
            raise HTTPException(exc.status, exc.detail)

    async def _worker_events(self, request, timeout, entry=None,
                             on_event=None):
        """Spawn the headless worker once; stream its JSON lines.

        ``request`` (credential included) goes to stdin only and is
        never logged.  Returns the parsed events; raises
        HTTPException(503) when the worker cannot start and
        TimeoutError when it overruns (killed either way).  A cancel
        of the surrounding task kills the worker too.
        """
        cmd = self._headless_worker_cmd()
        if not cmd:
            raise HTTPException(
                503, "headless worker 不可用（node 或 "
                     "clients/muse-link/headless/worker.mjs 缺失）")
        try:
            proc = await asyncio.create_subprocess_exec(
                *cmd, stdin=asyncio.subprocess.PIPE,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.DEVNULL,
                limit=16 * 1024 * 1024)
        except OSError as exc:
            raise HTTPException(
                503, "headless worker 启动失败: %s" % type(exc).__name__)
        if entry is not None:
            entry["worker_proc"] = proc
        events = []
        try:
            try:
                proc.stdin.write((json.dumps(request) + "\n").encode())
                await proc.stdin.drain()
                proc.stdin.close()
            except (BrokenPipeError, ConnectionResetError, OSError):
                raise HTTPException(
                    502, "headless worker 启动后立即退出")
            deadline = asyncio.get_running_loop().time() + timeout
            while True:
                remaining = deadline - asyncio.get_running_loop().time()
                if remaining <= 0:
                    raise TimeoutError("headless worker 超时")
                try:
                    line = await asyncio.wait_for(
                        proc.stdout.readline(), remaining)
                except asyncio.TimeoutError:
                    raise TimeoutError("headless worker 超时")
                except ValueError:
                    raise HTTPException(
                        502, "headless worker 输出行过长")
                if not line:
                    break
                try:
                    event = json.loads(line.decode("utf-8", "replace"))
                except ValueError:
                    continue
                if not isinstance(event, dict):
                    continue
                events.append(event)
                if on_event is not None:
                    on_event(event)
            await asyncio.wait_for(proc.wait(), 10)
        finally:
            if proc.returncode is None:
                with suppress(ProcessLookupError):
                    proc.kill()
                with suppress(Exception):
                    await proc.wait()
            if entry is not None and entry.get("worker_proc") is proc:
                entry["worker_proc"] = None
        return events

    @staticmethod
    def _worker_error(events):
        for event in events:
            if event.get("type") == "error":
                return event
        return None

    @staticmethod
    def _friendly_worker_error(event):
        """(bubble_text, code, raw_detail) for a worker error event.

        Pre-send connect/history failures (0.179: proxy/TLS jitter,
        worker already retried) map to Chinese friendly text so raw
        English ("VM request failed: Client network socket
        disconnected before secure TLS...") never lands in the
        bubble; code + raw detail stay available for logs/debug.
        Other errors keep their detail verbatim.
        """
        code = str(event.get("code") or "")
        detail = str(event.get("error") or "headless worker 出错")[:500]
        raw = str(event.get("detail") or detail)[:500]
        if code in ("connect_failed", "history_failed") and \
                str(event.get("phase") or "pre_send") == "pre_send":
            if "连接 Muse 失败" in detail:
                return detail, code, raw
            attempts = event.get("attempts")
            tried = ("（代理/TLS 抖动，已重试 %s 次）" % attempts
                     if isinstance(attempts, int) and attempts > 1
                     else "（代理/TLS 抖动）")
            return ("连接 Muse 失败%s，消息未发送，请再发一次" % tried,
                    code, raw)
        return detail, code, raw

    def _raise_worker_error(self, event):
        detail, code, raw = self._friendly_worker_error(event)
        if raw != detail:
            self.log.warning(
                "muse: worker error code=%s detail=%s", code, raw)
        if code in ("core_missing", "worker_missing"):
            status = 503
        elif code == "not_found":
            status = 404
        elif code == "invalid_params":
            status = 400
        elif code == "too_large":
            status = 413
        elif code == "files_unsupported":
            status = 501
        elif code in ("MUSE_FILE_PATH_INVALID", "MUSE_FILE_NOT_FILE"):
            status = 422
        elif code in ("reauth_required", "credential_incomplete",
                      "credential_invalid", "MUSE_CHAT_READ_ONLY"):
            status = 403
        elif code in ("ingress_not_allowed", "gateway_not_allowed",
                      "bad_request", "MUSE_OPTION_NOT_FOUND",
                      "MUSE_OPTION_AMBIGUOUS"):
            status = 422
        elif code in ("MUSE_APPROVAL_DECISION_UNAVAILABLE",
                      "MUSE_APPROVAL_SCOPE_REQUIRED",
                      "MUSE_APPROVAL_REVISION_REQUIRED"):
            status = 422
        elif code in ("MUSE_APPROVAL_NOT_FOUND",
                      "MUSE_APPROVAL_ALREADY_RESOLVED",
                      "MUSE_APPROVAL_NOT_ACTIONABLE",
                      "MUSE_APPROVAL_MISMATCH",
                      "MUSE_UNCONFIRMED_APPROVAL",
                      "MUSE_INTERACTION_NOT_FOUND",
                      "MUSE_INTERACTION_ALREADY_RESOLVED",
                      "MUSE_INTERACTION_AMBIGUOUS",
                      "MUSE_UNCONFIRMED_INTERACTION"):
            # Already selected / unconfirmed: never retry blindly.
            status = 409
        else:
            status = 502
        raise HTTPException(status, detail)

    async def _worker_call(self, request, timeout, on_event=None):
        """One list/history round trip; the result event or raise."""
        try:
            events = await self._worker_events(
                request, timeout, on_event=on_event)
        except TimeoutError:
            raise HTTPException(
                504, "headless worker 超时（%.0fs）" % timeout)
        error = self._worker_error(events)
        if error is not None:
            self._raise_worker_error(error)
        return events

    # -- account workspace files --------------------------------------
    @staticmethod
    def _clean_workspace_path(value):
        """A remote account path jailed to workspace/, or 422.

        Accepts ``workspace``, ``workspace/...`` and the
        ``/workspace/...`` spelling fs.stat returns; a bare relative
        path is read as workspace-relative.  Absolute paths outside
        /workspace, ``..``/``.`` segments, backslashes and control
        characters never reach the worker (the VM re-jails anyway).
        """
        if not isinstance(value, str) or not value.strip() \
                or len(value) > 4096 \
                or any(ord(c) < 32 or ord(c) == 127 for c in value) \
                or "\\" in value:
            raise HTTPException(422, "无效的路径")
        text = value.strip()
        if text.startswith("/"):
            if text != "/workspace" \
                    and not text.startswith("/workspace/"):
                raise HTTPException(
                    422, "路径必须在 workspace/ 下")
            text = text[1:]
        text = text.rstrip("/")
        if text != "workspace" and not text.startswith("workspace/"):
            text = "workspace/" + text
        parts = text.split("/")
        if any(part in ("", ".", "..") for part in parts):
            raise HTTPException(422, "路径不能包含 . 或 .. 段")
        return "/".join(parts)

    def _account_files_request(self, account_id, fields):
        return {**fields,
                "credential": self._account_credential(account_id),
                "ingress_host": INGRESS_HOST,
                "proxy": self._headless_proxy(account_id)}

    def _account_files_timeout(self, transfer=False):
        if transfer:
            return self._config_float(
                "headless_files_timeout", 300.0, 10, 3600)
        return self._config_float(
            "headless_worker_timeout", ACCOUNT_WORKER_TIMEOUT_S,
            1, 3600)

    async def _account_files_list(self, account_id, directory=None,
                                  session_id=None):
        """Cleaned fs.list result: {directory, missing, entries}.

        Entry paths are full workspace/... paths; anything the
        worker returns that does not sit directly under the listed
        directory is dropped rather than trusted.
        """
        fields = {"type": "files_list"}
        if directory:
            fields["directory"] = directory
        if session_id:
            fields["session_id"] = session_id
        started = time.monotonic()
        events = await self._worker_call(
            self._account_files_request(account_id, fields),
            self._account_files_timeout())
        result = next(
            (e for e in events if e.get("type") == "files_list_result"),
            None)
        if result is None or not isinstance(result.get("entries"), list) \
                or not isinstance(result.get("directory"), str):
            raise HTTPException(502, "headless worker 无文件列表结果")
        listed = self._clean_workspace_path(result["directory"])
        entries = []
        truncated = False
        for raw in result["entries"]:
            if len(entries) >= 2000:
                truncated = True
                break
            if not isinstance(raw, dict):
                continue
            name, path = raw.get("name"), raw.get("path")
            try:
                name = clean_name(name)
            except HTTPException:
                continue
            if path != listed + "/" + name:
                continue
            size = raw.get("size")
            entries.append({
                "name": name, "path": path,
                "type": "dir" if raw.get("type") == "dir" else "file",
                "size": size if isinstance(size, int)
                        and not isinstance(size, bool) and size >= 0
                        else 0,
                "mtime": self._stamp_value(raw.get("modified_at"))
                         or 0.0,
                "mode": "",
                "read_only": bool(raw.get("read_only")),
            })
        self.log.info(
            "muse: account files list account=%s directory=%s "
            "entries=%d missing=%s ms=%d", account_id, listed,
            len(entries), bool(result.get("missing")),
            int((time.monotonic() - started) * 1000))
        return {"directory": listed,
                "missing": bool(result.get("missing")),
                "entries": entries, "truncated": truncated}

    async def _account_file_stat(self, account_id, remote):
        events = await self._worker_call(
            self._account_files_request(
                account_id, {"type": "files_stat", "path": remote}),
            self._account_files_timeout())
        result = next(
            (e for e in events if e.get("type") == "files_stat_result"),
            None)
        if result is None:
            raise HTTPException(502, "headless worker 无文件 stat 结果")
        size = result.get("size")
        modified_ms = result.get("modified_ms")
        return {
            "name": split_rel(remote)[1] or "workspace",
            "path": remote,
            "type": "dir" if result.get("kind") == "dir" else "file",
            "size": size if isinstance(size, int)
                    and not isinstance(size, bool) and size >= 0 else 0,
            "mtime": modified_ms / 1000.0
                     if isinstance(modified_ms, (int, float))
                     and not isinstance(modified_ms, bool) else 0.0,
            "mode": "", "exists": True, "readonly": True,
        }

    async def _account_file_bytes(self, account_id, remote):
        """(meta, payload) for one account file, chunks verified.

        Chunks decode as they stream in (the stored event's base64
        is dropped immediately, so a 64 MiB file never sits in the
        event list twice); offsets must be sequential and the
        final size must match the worker's claim.
        """
        spool = bytearray()
        state = {"offset": 0, "error": None}

        def on_event(event):
            if event.get("type") != "files_read_chunk":
                return
            data = event.pop("data_base64", None)
            if state["error"] is not None:
                return
            if event.get("offset") != state["offset"] \
                    or not isinstance(data, str):
                state["error"] = "offset 不连续"
                return
            try:
                raw = b64decode(data, validate=True)
            except (binascii.Error, ValueError):
                state["error"] = "base64 无效"
                return
            if len(spool) + len(raw) > ACCOUNT_FILE_MAX_BYTES:
                state["error"] = "超过大小上限"
                return
            spool.extend(raw)
            state["offset"] += len(raw)

        started = time.monotonic()
        events = await self._worker_call(
            self._account_files_request(account_id, {
                "type": "files_read", "path": remote,
                "max_bytes": ACCOUNT_FILE_MAX_BYTES}),
            self._account_files_timeout(transfer=True),
            on_event=on_event)
        result = next(
            (e for e in events if e.get("type") == "files_read_result"),
            None)
        if result is None or state["error"] is not None \
                or result.get("size") != len(spool):
            raise HTTPException(
                502, "Muse 账号文件读取校验失败（%s）"
                % (state["error"] or "大小不一致"))
        self.log.info(
            "muse: account file read account=%s path=%s size=%d ms=%d",
            account_id, remote, len(spool),
            int((time.monotonic() - started) * 1000))
        meta = {"name": split_rel(remote)[1], "path": remote,
                "size": len(spool)}
        return meta, bytes(spool)

    # Session-surface mapping: listings carry workspace-relative
    # paths, "" is the side chat's generated dir (workspace root
    # "." when it generated nothing), "." is the workspace root.
    async def _account_session_files_list(self, row, path, hidden):
        account_id = row["account_id"]
        raw = (path or "").strip()
        if raw in ("", "/"):
            remote = row.get("remote_chat_id") or ""
            result = await self._account_files_list(
                account_id, session_id=remote or None)
            if result["missing"]:
                result = await self._account_files_list(
                    account_id, directory="workspace")
                shown, parent = ".", None
            elif not remote:
                shown, parent = ".", None
            else:
                shown = result["directory"][len("workspace/"):]
                parent = split_rel(shown)[0] or "."
        elif raw == ".":
            result = await self._account_files_list(
                account_id, directory="workspace")
            shown, parent = ".", None
        else:
            rel = clean_rel_path(
                raw[len("workspace/"):]
                if raw.startswith("workspace/") else raw,
                allow_empty=False)
            result = await self._account_files_list(
                account_id, directory="workspace/" + rel)
            shown = rel
            parent = split_rel(rel)[0] or "."
        entries = []
        for entry in result["entries"]:
            if not hidden and entry["name"].startswith("."):
                continue
            entries.append({
                **entry,
                "path": entry["path"][len("workspace/"):],
            })
        return {"path": shown, "parent": parent, "entries": entries,
                "truncated": result["truncated"], "readonly": True,
                "session": row["id"]}

    async def _account_session_files_stat(self, row, path):
        raw = (path or "").strip()
        if raw in ("", "/", "."):
            remote = "workspace"
            shown = "."
        else:
            rel = clean_rel_path(
                raw[len("workspace/"):]
                if raw.startswith("workspace/") else raw,
                allow_empty=False)
            remote, shown = "workspace/" + rel, rel
        stat = await self._account_file_stat(row["account_id"], remote)
        return {**stat, "path": shown}

    async def _account_session_file_bytes(self, row, path):
        raw = (path or "").strip()
        rel = clean_rel_path(
            raw[len("workspace/"):]
            if raw.startswith("workspace/") else raw,
            allow_empty=False)
        data, payload = await self._account_file_bytes(
            row["account_id"], "workspace/" + rel)
        return {**data, "path": rel}, payload

    @staticmethod
    def _stamp_value(value):
        """Remote timestamp (s / ms / ISO) -> epoch seconds or None."""
        if isinstance(value, (int, float)) and not isinstance(value, bool):
            stamp = float(value)
            if stamp > 1e12:  # milliseconds
                stamp /= 1000.0
            return stamp if stamp > 0 else None
        if isinstance(value, str) and value.strip():
            text = value.strip().replace("Z", "+00:00")
            try:
                parsed = datetime.fromisoformat(text)
            except ValueError:
                return None
            if parsed.tzinfo is None:
                parsed = parsed.replace(tzinfo=timezone.utc)
            return parsed.timestamp()
        return None

    def _account_session_row(self, account_id, remote_chat_id):
        for row in self.sessions.values():
            if self._is_account(row) \
                    and row["account_id"] == account_id \
                    and row.get("remote_chat_id") == remote_chat_id:
                return row
        return None

    async def _sync_account(self, account_id, import_history=True):
        """List-sync one account: upsert rows, import new history."""
        lock = self.account_sync_locks.setdefault(
            account_id, asyncio.Lock())
        async with lock:
            state = self.account_sync.setdefault(account_id, {})
            state["last_attempt"] = time.time()
            try:
                credential = self._account_credential(account_id)
                timeout = self._config_float(
                    "headless_worker_timeout", ACCOUNT_WORKER_TIMEOUT_S,
                    1, 3600)
                events = await self._worker_call({
                    "type": "list", "credential": credential,
                    "ingress_host": INGRESS_HOST,
                    "proxy": self._headless_proxy(account_id)}, timeout)
                result = next(
                    (e for e in events if e.get("type") == "list_result"),
                    None)
                if result is None or not isinstance(
                        result.get("sessions"), list):
                    raise HTTPException(
                        502, "headless worker 无 list 结果")
                account = self.accounts.row(account_id)
                name = account.get("name") or account_id
                created = updated = 0
                changed = []  # (row, stamp before this sync)
                seen_remote = set()
                for item in result["sessions"]:
                    if not isinstance(item, dict):
                        continue
                    remote_id = item.get("session_id") or item.get("id")
                    if not isinstance(remote_id, str) \
                            or not SID.fullmatch(remote_id) \
                            or remote_id in seen_remote:
                        continue
                    seen_remote.add(remote_id)
                    title = str(item.get("title") or "").strip()[:TITLE_MAX]
                    stamp = self._stamp_value(item.get("updated_at"))
                    row = self._account_session_row(account_id, remote_id)
                    if row is None:
                        sid = uuid4().hex[:12]
                        while sid in self.sessions:
                            sid = uuid4().hex[:12]
                        row = self._create_session(
                            sid, title or "未命名对话",
                            self._account_muse_id(account),
                            mode="account", account_id=account_id,
                            remote_chat_id=remote_id, remote_created=True,
                            account_name=name, remote_updated_at=stamp,
                            remote_kind=("main" if item.get("kind") == "main"
                                         else "side"),
                            remote_read_only=bool(
                                item.get("read_only")
                                or item.get("can_send_messages") is False),
                            remote_read_only_reason=(
                                str(item.get("read_only_reason") or "")
                                [:120] or None),
                            remote_order=(item.get("order")
                                          if isinstance(item.get("order"),
                                                        int) else None))
                        created += 1
                        changed.append((row, stamp))
                        continue
                    dirty = False
                    if title and title != row["title"]:
                        row["title"] = title
                        dirty = True
                    kind = "main" if item.get("kind") == "main" else "side"
                    if row.get("remote_kind") != kind:
                        row["remote_kind"] = kind
                        dirty = True
                    read_only = bool(
                        item.get("read_only")
                        or item.get("can_send_messages") is False)
                    reason = (str(item.get("read_only_reason") or "")
                              [:120] or None) if read_only else None
                    if bool(row.get("remote_read_only")) != read_only \
                            or row.get("remote_read_only_reason") != reason:
                        row["remote_read_only"] = read_only
                        row["remote_read_only_reason"] = reason
                        dirty = True
                    if not row.get("remote_created"):
                        row["remote_created"] = True
                        dirty = True
                    if row.get("account_name") != name:
                        row["account_name"] = name
                        dirty = True
                    muse_id = self._account_muse_id(account)
                    if row["muse_id"] != muse_id:
                        row["muse_id"] = muse_id
                        dirty = True
                    if isinstance(item.get("order"), int) \
                            and row.get("remote_order") != item["order"]:
                        row["remote_order"] = item["order"]
                        dirty = True
                    old_stamp = row.get("remote_updated_at")
                    # remote_updated_at is the sidebar sort truth
                    # (last-used, like the official client): always
                    # advance it.  History import progress is a
                    # separate watermark so a deferred/failed import
                    # retries without rolling the sort stamp back
                    # (0.193: list-only refresh used to revert every
                    # stamp, so the order never moved).
                    stamp_changed = stamp is not None and (
                        old_stamp is None or stamp > old_stamp)
                    if stamp_changed:
                        row["remote_updated_at"] = stamp
                        dirty = True
                    history_at = row.get("remote_history_at")
                    if history_at is None:
                        history_at = old_stamp
                    needs_history = stamp is not None and (
                        history_at is None or stamp > history_at)
                    if dirty:
                        updated += 1
                    if needs_history and not row.get("archived"):
                        changed.append((row, stamp))
                await self.save_now()
                # History import is one worker spawn per chat: cap a
                # single sync (newest first) so a first sync over a
                # long side-chat list cannot run for minutes; deferred
                # or failed chats keep their history watermark, so
                # the next sync retries them (opening one imports
                # on demand); their sort stamp stays advanced.
                cap = int(self._config_float(
                    "account_history_import_per_sync", 20, 1, 1000)) \
                    if import_history else 0
                changed.sort(
                    key=lambda pair: pair[0].get("remote_updated_at")
                    or 0, reverse=True)
                imported = 0
                history_errors = 0
                deferred = changed[cap:]
                for row, stamp in changed[:cap]:
                    try:
                        imported += await self._sync_history(
                            row, force=True)
                        row["remote_history_at"] = stamp
                    except HTTPException as exc:
                        history_errors += 1
                        self.log.warning(
                            "muse: account history sync failed "
                            "account=%s session=%s: %s",
                            account_id, row["id"], exc.detail)
                if changed:
                    await self.save_now()
                state["last_ok"] = time.time()
                state["error"] = None
                state["fail_count"] = 0
                state["alerted"] = False
                rows = [r for r in self._visible()
                        if self._is_account(r)
                        and r["account_id"] == account_id]
                self.publish_event({
                    "type": "account.synced", "account_id": account_id,
                    "account_name": name, "created": created,
                    "updated": updated, "history_imported": imported})
                return {"account_id": account_id, "account_name": name,
                        "created": created, "updated": updated,
                        "history_imported": imported,
                        "history_errors": history_errors,
                        "history_deferred": len(deferred),
                        "synced_at": state["last_ok"],
                        "last_success_at": state["last_ok"],
                        "sync_fail_count": 0, "sync_alert": False,
                        "items": [self._item(r) for r in rows]}
            except HTTPException as exc:
                state["error"] = str(exc.detail)
                state["fail_count"] = state.get("fail_count", 0) + 1
                state.setdefault("first_attempt", state.get("last_attempt"))
                if self._sync_alert(state) and not state.get("alerted"):
                    state["alerted"] = True
                    self.log.warning(
                        "muse: account sync alert account=%s "
                        "fail_count=%s last_success_at=%s error=%s",
                        account_id, state["fail_count"],
                        state.get("last_ok"), state["error"])
                raise

    def _maybe_background_sync(self):
        """Throttled (60s/account) background list sync, driven by
        sidebar/session reads; only while headless is on."""
        if not self.enabled() or not self.configured():
            return
        if not self.accounts.get_settings()["headless_enabled"]:
            return
        try:
            asyncio.get_running_loop()
        except RuntimeError:
            return
        interval = self._config_float(
            "account_sync_interval_s", ACCOUNT_SYNC_INTERVAL_S, 0, 86400)
        now = time.time()
        for account in self.accounts.list():
            if not account["enabled"] or not account["headless_enabled"]:
                continue
            state = self.account_sync.setdefault(account["id"], {})
            task = state.get("task")
            if task is not None and not task.done():
                continue
            if now - float(state.get("last_attempt") or 0) < interval:
                continue
            state["last_attempt"] = now
            state["task"] = self.ctx.spawn(
                self._background_sync_one(account["id"]))

    async def _background_sync_one(self, account_id):
        if not self.enabled():
            return
        try:
            await self._sync_account(account_id)
        except HTTPException as exc:
            self.log.warning("muse: account sync failed account=%s: %s",
                             account_id, exc.detail)
        except Exception:
            self.log.warning("muse: account sync failed account=%s",
                             account_id, exc_info=True)

    async def _approval_worker(self, row, request):
        if not self._is_account(row):
            raise HTTPException(422, "只有账号会话支持授权请求")
        credential = self._account_credential(row["account_id"])
        timeout = self._config_float(
            "headless_worker_timeout", ACCOUNT_WORKER_TIMEOUT_S,
            1, 3600)
        return await self._worker_call({
            **request, "credential": credential,
            "ingress_host": INGRESS_HOST,
            "proxy": self._headless_proxy(row["account_id"])},
            timeout)

    def _set_approval_pending(self, row, count):
        account_id = row.get("account_id")
        if not account_id:
            return
        if self.approval_pending.get(account_id, 0) == count:
            return
        self.approval_pending[account_id] = count
        for other in self.sessions.values():
            if other.get("account_id") == account_id \
                    and not other.get("archived"):
                self.publish_state(other["id"])

    async def _list_approvals(self, row):
        """Pending egress approvals for this chat's account.

        Approvals are account-level (CLI egress.approvals); the
        card renders in the account chat the user is looking at.
        """
        events = await self._approval_worker(
            row, {"type": "approvals"})
        result = next((e for e in events
                       if e.get("type") == "approvals_result"), None)
        if result is None:
            raise HTTPException(502, "headless worker 无 approvals 结果")
        pending = result.get("pending") or []
        self._set_approval_pending(row, len(pending))
        return {"pending": pending,
                "recent": result.get("recent") or []}

    async def _decide_approval(self, row, approval_id, decision):
        if row.get("remote_read_only"):
            raise HTTPException(403, "该会话为只读会话，已阻止决策")
        events = await self._approval_worker(row, {
            "type": "approval_decide",
            "approval_id": approval_id[:256],
            "decision": decision})
        result = next((e for e in events
                       if e.get("type") == "approval_result"), None)
        if result is None:
            raise HTTPException(502, "headless worker 无 approval 结果")
        self._audit("approval.decided", muse_id=row["muse_id"],
                    session=row["id"],
                    detail={"approval_id": approval_id[:256],
                            "decision": decision,
                            "status": result.get("status")})
        await self.save_now()
        # Refresh the pending count so waiting_approval clears.
        try:
            await self._list_approvals(row)
        except HTTPException:
            self._set_approval_pending(row, 0)
        return {"status": result.get("status"),
                "approval_id": approval_id, "decision": decision}

    async def _respond_widget(self, row, body):
        """Option-widget click on an account chat.

        Runs the upstream two-step protocol in the worker (the
        option text goes out as a native user turn tagged
        options_widget, then widget state is set), marks the stored
        widget selected, appends the chosen text as the user row
        (history sync links it by text), marks the session
        generating at once, and polls history in the background
        until the assistant reply completes.  Errors from
        the worker keep their code mapping; an unconfirmed result
        is 409 and must not be retried as a plain send.
        """
        if not self._is_account(row) or not row.get("remote_chat_id"):
            raise HTTPException(
                422, "只有账号会话支持选项按钮")
        if row.get("remote_read_only"):
            raise HTTPException(403, "该会话为只读会话，已阻止发送")
        sid = row["id"]
        credential = self._account_credential(row["account_id"])
        timeout = self._config_float(
            "headless_worker_timeout", ACCOUNT_WORKER_TIMEOUT_S,
            1, 3600)
        events = await self._worker_call({
            "type": "widget_respond",
            "chat_id": row["remote_chat_id"],
            "widget_id": body.widget_id,
            "option_index": body.option_index,
            "assistant_message_id": body.assistant_message_id,
            "credential": credential,
            "ingress_host": INGRESS_HOST,
            "proxy": self._headless_proxy(row["account_id"])},
            timeout)
        result = next((e for e in events
                       if e.get("type") == "widget_result"), None)
        if result is None:
            raise HTTPException(502, "headless worker 无 widget 结果")
        selected = str(result.get("selected_text") or "")[:TEXT_MAX]
        for message in self.messages.get(sid, []):
            for widget in message.get("widgets") or []:
                if widget.get("widget_id") == body.widget_id \
                        and widget.get("kind") == "option":
                    widget["status"] = "selected"
                    widget["selected_text"] = selected or None
                    widget["selected_index"] = body.option_index
                    self.publish(sid, {"type": "message",
                                       "message": dict(message)})
        if selected:
            user_row = {"seq": self._alloc_seq(sid), "role": "user",
                        "text": selected, "at": time.time(),
                        "id": str(uuid4())}
            self._append_message(sid, user_row)
            self.publish(sid, {"type": "message",
                               "message": user_row})
        # Generating from the click, not from the first history
        # sync that happens to see the incomplete assistant row:
        # every client (and a reload) shows 生成中 immediately.
        # _widget_reply_sync / _sync_history clear it on completion.
        self.remote_running.add(sid)
        self.labels[sid] = "生成中"
        self._refresh_running(sid)
        await self.save_now()
        self._audit("widget.responded", muse_id=row["muse_id"],
                    session=sid,
                    detail={"widget_id": body.widget_id,
                            "option_index": body.option_index})
        self.publish_state(sid)
        asyncio.create_task(self._widget_reply_sync(row))
        return {"status": "selected", "selected_text": selected,
                "option_index": body.option_index,
                "widget_id": body.widget_id}

    async def _widget_reply_sync(self, row):
        """Poll remote history until the widget reply completes.

        The click already sent the user turn upstream; the reply
        only exists in remote history, so force-sync (bypassing the
        throttle) until the assistant turn is complete.  A new
        assistant remote_id alone is NOT completion: upstream first
        exposes an incomplete placeholder (echoing the user text),
        and stopping there left remote_running set with nothing
        left to clear it (生成中 stuck 25m+, 0.177).  Completion is
        a new assistant turn (per the sync's remote_turn record)
        reported complete with remote_running clear, or
        remote_running clearing after a sync saw it incomplete
        (reply settled without an importable row).  Until history
        shows the new turn at all, the generating state preset by
        the click is held (hold_running_for), so a lagging history
        whose last assistant is the old complete widget message
        cannot clear it early.  Bounded by
        WIDGET_REPLY_SYNC_TIMEOUT_S; on the bound (or any
        non-completion exit) the generating state is cleared and
        published, so it can never pin forever -- a later history
        sync re-adds it if upstream really is still running.
        Sync itself dedupes and publishes, so clients just see the
        reply appear.
        """
        sid = row["id"]
        before = {m.get("remote_id")
                  for m in self.messages.get(sid, [])
                  if m.get("role") == "assistant"}
        saw_sync_running = False
        completed = False
        deadline = time.monotonic() + WIDGET_REPLY_SYNC_TIMEOUT_S
        try:
            while time.monotonic() < deadline:
                await asyncio.sleep(min(
                    WIDGET_REPLY_SYNC_INTERVAL_S,
                    max(0.0, deadline - time.monotonic())))
                if sid not in self.sessions:
                    return
                try:
                    await self._sync_history(
                        row, force=True, hold_running_for=before)
                except Exception:
                    continue
                if sid in self.remote_running:
                    # Only a sync that itself saw the incomplete
                    # turn counts; the click's preset does not.
                    turn = (self.history_sync.get(sid) or {}).get(
                        "remote_turn") or {}
                    if not turn.get("complete", True):
                        saw_sync_running = True
                    continue
                turn = (self.history_sync.get(sid) or {}).get(
                    "remote_turn") or {}
                new_turn = turn.get("assistant_id") is not None \
                    and turn["assistant_id"] not in before
                if saw_sync_running or (new_turn
                                        and turn.get("complete")):
                    completed = True
                    return
                # New turn not in history yet (or no sync record):
                # keep polling to the bound.
        finally:
            # Timeout / session gone / cancelled: never leave the
            # generating state pinned.  A normal completion already
            # cleared it via sync; do not touch a newer turn's
            # running state that may have started since.
            if not completed and sid in self.remote_running:
                self.remote_running.discard(sid)
                if not any(e["session"] == sid and e["dispatched"]
                           for e in self.pending.values()):
                    self.labels[sid] = ""
                self._refresh_running(sid)
                if sid in self.sessions:
                    self.publish_state(sid)

    async def _sync_history(self, row, force=False,
                            hold_running_for=None):
        """Import remote history into the message store, incrementally.

        Deduped by remote message id; a remote message matching an
        unlinked local one (our own send, settled before its remote
        id was known) links to it instead of duplicating.  Assistant
        messages arriving while a send is streaming are deferred to
        the next sync so the pending settle stays the single copy.
        An incomplete assistant row echoing the immediately
        preceding user text is an upstream placeholder, not a
        reply: it is never imported, and a copy stored by an older
        sync (same remote_id) is removed.  The last assistant
        turn's id/completeness is recorded in
        history_sync[sid]["remote_turn"] for the widget poll.
        hold_running_for (a set of pre-click assistant remote_ids)
        keeps a preset remote_running while history's last
        assistant is still one of those old rows.  Returns how
        many messages were imported.
        """
        if not self._is_account(row) or not row.get("remote_created") \
                or not row.get("remote_chat_id"):
            return 0
        sid = row["id"]
        interval = self._config_float(
            "account_history_sync_interval_s",
            ACCOUNT_HISTORY_SYNC_INTERVAL_S, 0, 86400)
        state = self.history_sync.setdefault(sid, {})
        if not force and time.time() - float(
                state.get("last_attempt") or 0) < interval:
            return 0
        lock = self.history_sync_locks.setdefault(sid, asyncio.Lock())
        async with lock:
            if not force and time.time() - float(
                    state.get("last_attempt") or 0) < interval:
                return 0
            state["last_attempt"] = time.time()
            try:
                credential = self._account_credential(row["account_id"])
                timeout = self._config_float(
                    "headless_worker_timeout", ACCOUNT_WORKER_TIMEOUT_S,
                    1, 3600)
                events = await self._worker_call({
                    "type": "history", "chat_id": row["remote_chat_id"],
                    "credential": credential,
                    "ingress_host": INGRESS_HOST,
                    "proxy": self._headless_proxy(row["account_id"])},
                    timeout)
                result = next(
                    (e for e in events
                     if e.get("type") == "history_result"), None)
                if result is None or not isinstance(
                        result.get("messages"), list):
                    raise HTTPException(
                        502, "headless worker 无 history 结果")
                stored = self.messages.setdefault(sid, [])
                by_remote = {m.get("remote_id"): m for m in stored
                             if m.get("remote_id")}
                known = set(by_remote)
                unlinked = [m for m in stored if not m.get("remote_id")]
                streaming = any(
                    e["session"] == sid and e["dispatched"]
                    for e in self.pending.values())
                imported = 0
                linked = False
                cleaned = False
                prev_user_text = None
                for item in result["messages"]:
                    if not isinstance(item, dict):
                        continue
                    role = item.get("role")
                    text, remote_files = extract_remote_files(
                        strip_widget_tokens(item.get("text")))
                    remote_files = merge_remote_files(
                        remote_files,
                        sanitize_remote_files(item.get("files")))
                    if remote_files and text in (
                            f["name"] for f in remote_files):
                        # File-widget event: display_text is just
                        # the filename; the chip carries it now.
                        text = ""
                    widgets = sanitize_widgets(item.get("widgets"))
                    if role not in ("user", "assistant") \
                            or (not text and not widgets
                                and not remote_files
                                and item.get("complete", True)):
                        continue
                    if not text and not widgets and not remote_files:
                        continue  # status-only marker row
                    remote_id = str(item.get("id") or "")[:256] or None
                    # Upstream placeholder: while generating, history
                    # exposes an incomplete assistant row whose text
                    # echoes the user turn it answers (robo seq149
                    # assistant 文艺复古 right after seq148 user
                    # 文艺复古).  Importing it showed a fake reply
                    # and fooled the widget poll into stopping.
                    # A complete row repeating the user verbatim is
                    # a real reply and is kept.
                    echo = role == "assistant" \
                        and not item.get("complete", True) \
                        and bool(text) and not widgets \
                        and prev_user_text is not None \
                        and text == prev_user_text
                    prev_user_text = text if role == "user" else None
                    if echo:
                        existing = by_remote.pop(remote_id, None) \
                            if remote_id else None
                        if existing is not None:
                            known.discard(remote_id)
                            if existing in stored:
                                stored.remove(existing)
                            cleaned = True
                        continue
                    if remote_id and remote_id in known:
                        # Drop a stored local duplicate of this row:
                        # an upload echo ([image:...] marker) once
                        # failed the text match and imported beside
                        # the optimistic row.  File evidence is
                        # required so repeated plain text survives.
                        if remote_files:
                            dup = next(
                                (m for m in unlinked
                                 if m.get("role") == role
                                 and extract_remote_files(
                                     strip_widget_tokens(
                                         m.get("text")))[0] == text
                                 and (m.get("attachments")
                                      or not text)),
                                None)
                            if dup is not None:
                                unlinked.remove(dup)
                                if dup in stored:
                                    stored.remove(dup)
                                cleaned = True
                        # Refresh in place: widget selection state
                        # changes upstream, and rows stored before
                        # widget support still carry the raw token.
                        existing = by_remote[remote_id]
                        if existing.get("text") != text[:REPLY_MAX] \
                                or existing.get("widgets") != widgets \
                                or existing.get("remote_files") \
                                != (remote_files or None):
                            existing["text"] = text[:REPLY_MAX]
                            if widgets:
                                existing["widgets"] = widgets
                            else:
                                existing.pop("widgets", None)
                            if remote_files:
                                existing["remote_files"] = remote_files
                            else:
                                existing.pop("remote_files", None)
                            linked = True
                            self.publish(sid, {
                                "type": "message",
                                "message": dict(existing)})
                        continue
                    match = next(
                        (m for m in unlinked
                         if m.get("role") == role
                         and extract_remote_files(strip_widget_tokens(
                             m.get("text")))[0] == text), None)
                    if match is not None:
                        unlinked.remove(match)
                        changed = False
                        if widgets and match.get("widgets") != widgets:
                            match["widgets"] = widgets
                            changed = True
                        if remote_files and match.get(
                                "remote_files") != remote_files:
                            match["remote_files"] = remote_files
                            match["text"] = text[:REPLY_MAX]
                            changed = True
                        if remote_id:
                            match["remote_id"] = remote_id
                            known.add(remote_id)
                            by_remote[remote_id] = match
                            linked = True
                        if changed:
                            # Live clients must see the widget buttons
                            # now, not on next reopen (0.175: sync
                            # linked silently, buttons minutes late).
                            linked = True
                            self.publish(sid, {
                                "type": "message",
                                "message": dict(match)})
                        continue
                    if role == "assistant" and streaming:
                        continue  # the pending settle owns this reply
                    message = {
                        "seq": self._alloc_seq(sid), "role": role,
                        "text": text[:REPLY_MAX],
                        "at": self._stamp_value(item.get("at"))
                              or time.time(),
                        "id": ("remote:" + remote_id) if remote_id
                              else str(uuid4())}
                    if widgets:
                        message["widgets"] = widgets
                    if remote_files:
                        message["remote_files"] = remote_files
                    if remote_id:
                        message["remote_id"] = remote_id
                        known.add(remote_id)
                        by_remote[remote_id] = message
                    self._append_message(sid, message)
                    self.publish(sid, {"type": "message",
                                       "message": message})
                    imported += 1
                # Remote turn state: last assistant incomplete =>
                # running (tool label when the payload names one).
                assistants = [i for i in result["messages"]
                              if isinstance(i, dict)
                              and i.get("role") == "assistant"]
                last = assistants[-1] if assistants else None
                last_id = (str(last.get("id") or "")[:256] or None) \
                    if last else None
                state["remote_turn"] = {
                    "assistant_id": last_id,
                    "complete": bool(last.get("complete", True))
                    if last else True}
                was_remote = sid in self.remote_running
                if last and not last.get("complete", True):
                    self.remote_running.add(sid)
                    tool = last.get("tool")
                    self.labels[sid] = (
                        "工具运行中 · %s" % tool if tool else "生成中")
                elif hold_running_for is not None and was_remote \
                        and (last is None
                             or last_id in hold_running_for):
                    # Widget poll: history has not registered the
                    # new turn yet; the old complete assistant row
                    # must not clear the click's generating state.
                    if not self.labels.get(sid):
                        self.labels[sid] = "生成中"
                else:
                    self.remote_running.discard(sid)
                    if was_remote and not any(
                            e["session"] == sid and e["dispatched"]
                            for e in self.pending.values()):
                        self.labels[sid] = ""
                if was_remote != (sid in self.remote_running):
                    self._refresh_running(sid)
                    self.publish_state(sid)
                if cleaned:
                    # No per-message delete frame exists; a fresh
                    # snapshot replaces the client's rows, dropping
                    # the stored echo placeholder from display.
                    self.publish(sid, self._snapshot_frame(sid))
                if imported or linked or cleaned:
                    await self.save_now()
                if imported:
                    self.publish_event({
                        "type": "session.history_synced", "session": sid,
                        "account_id": row["account_id"],
                        "imported": imported})
                state["error"] = None
                # History is current as of the sort stamp; advance
                # the import watermark (sort stamp never rolls back).
                stamp = row.get("remote_updated_at")
                if isinstance(stamp, (int, float)) and stamp > (
                        row.get("remote_history_at") or 0):
                    row["remote_history_at"] = stamp
                    await self.save_now()
                return imported
            except HTTPException as exc:
                state["error"] = str(exc.detail)
                raise

    def _maybe_history_sync(self, row):
        """Background history import on open (throttled, gated)."""
        if not self._is_account(row) or not row.get("remote_created"):
            return
        if not self._account_online(row["account_id"]):
            return
        try:
            asyncio.get_running_loop()
        except RuntimeError:
            return
        state = self.history_sync.setdefault(row["id"], {})
        task = state.get("task")
        if task is not None and not task.done():
            return
        interval = self._config_float(
            "account_history_sync_interval_s",
            ACCOUNT_HISTORY_SYNC_INTERVAL_S, 0, 86400)
        if time.time() - float(state.get("last_attempt") or 0) < interval:
            return
        state["task"] = self.ctx.spawn(
            self._background_history_one(row))

    async def _background_history_one(self, row):
        if not self.enabled():
            return
        try:
            await self._sync_history(row)
        except HTTPException as exc:
            self.log.warning(
                "muse: account history sync failed session=%s: %s",
                row["id"], exc.detail)
        except Exception:
            self.log.warning(
                "muse: account history sync failed session=%s",
                row["id"], exc_info=True)

    def _dispatch_account(self, entry):
        """Start (or keep) the worker task settling this entry."""
        task = entry.get("worker_task")
        if task is not None and not task.done():
            entry["dispatched"] = True
            return True
        entry["dispatched"] = True
        entry["worker_task"] = asyncio.create_task(
            self._run_account_send(entry))
        self._refresh_running(entry["session"])
        return True

    def _resume_account_queue(self):
        """After a restart, account prompts that never reached the
        worker are dispatched again; one that had been sent settles
        as interrupted instead of double-sending (history sync then
        shows the remote truth)."""
        try:
            asyncio.get_running_loop()
        except RuntimeError:
            return
        for entry in list(self.queue):
            row = self.sessions.get(entry["session"])
            if not self._is_account(row) \
                    or entry["id"] not in self.pending:
                continue
            task = entry.get("worker_task")
            if task is not None and not task.done():
                continue
            if entry.get("interrupted"):
                entry["worker_task"] = asyncio.create_task(
                    self._settle_entry(
                        entry,
                        error="服务重启时发送已中断，请同步历史确认远端回复"))
            else:
                self._dispatch_account(entry)

    async def _run_account_send(self, entry):
        sid = entry["session"]
        row = self.sessions.get(sid)
        if row is not None:
            # Last-used ordering: a local send makes this chat the
            # most recent, matching the official client, even
            # before the next account sync brings a remote stamp.
            row["remote_updated_at"] = max(
                float(row.get("remote_updated_at") or 0), time.time())
            # remote_order (official list position) is the sort
            # truth; a local send moves this chat to the front
            # until the next sync rewrites every order.
            if isinstance(row.get("remote_order"), int):
                row["remote_order"] = -1
        try:
            lock = self.account_session_locks.setdefault(
                sid, asyncio.Lock())
            async with lock:
                if entry["id"] not in self.pending:
                    return  # cancelled while queued behind a send
                if self.account_send_semaphore is None:
                    limit = int(self._config_float(
                        "headless_max_workers", ACCOUNT_MAX_WORKERS,
                        1, 64))
                    self.account_send_semaphore = asyncio.Semaphore(limit)
                async with self.account_send_semaphore:
                    if entry["id"] not in self.pending:
                        return
                    await self._account_send_once(entry)
        except asyncio.CancelledError:
            proc = entry.get("worker_proc")
            if proc is not None and proc.returncode is None:
                with suppress(ProcessLookupError):
                    proc.kill()
            # cancel() owns the settle; nothing else to report.
        except Exception:
            self.log.warning("muse: account send failed session=%s",
                             sid, exc_info=True)
            if entry["id"] in self.pending:
                await self._settle_entry(
                    entry, error="账号发送失败（服务端内部错误）")
        finally:
            entry["worker_task"] = None
            if sid in self.sessions:
                self._refresh_running(sid)

    def _account_attachment_files(self, sid, metas):
        """Worker attachment descriptors for stored metas, or None.

        The blob is ``<aid>.bin`` in the attachment store; filename
        and mime ride along explicitly so the worker core can inline
        or file_ref it under its real name.  A meta whose blob is
        gone (store pruned under a queued prompt) returns None and
        the caller settles visibly instead of sending text-only.
        """
        files = []
        for meta in metas or []:
            stored = self.attachments.load(sid, meta.get("id"))
            blob = self.attachments.blob_path(sid, meta.get("id"))
            if stored is None or blob is None or not blob.is_file():
                return None
            files.append({"path": str(blob), "filename": stored["name"],
                          "mime": stored["mime"]})
        return files

    async def _account_send_once(self, entry):
        sid = entry["session"]
        row = self.sessions[sid]
        attachment_files = self._account_attachment_files(
            sid, entry.get("attachments"))
        if attachment_files is None:
            await self._settle_entry(
                entry, error="附件文件已不存在，请重新上传后发送")
            return
        try:
            credential = self._account_credential(row["account_id"])
        except HTTPException as exc:
            await self._settle_entry(entry, error=str(exc.detail))
            return
        timeout = self._config_float(
            "headless_send_timeout", ACCOUNT_SEND_TIMEOUT_S, 1, 86400)
        outcome = {}

        def on_event(event):
            kind = event.get("type")
            if kind == "sent":
                entry["status"] = "sent"
                if not row.get("remote_created"):
                    row["remote_created"] = True
                self.labels[sid] = "thinking"
                self.publish_state(sid)
                self.schedule_save()
            elif kind == "delta" and isinstance(event.get("text"), str):
                text = event["text"]
                room = REPLY_MAX - len(entry["accumulated"])
                if room > 0:
                    if not entry["accumulated"]:
                        self.labels[sid] = "生成中"
                        self.publish_state(sid)
                    entry["accumulated"] += text[:room]
                self.publish(sid, {"type": "delta", "id": entry["id"],
                                   "text": text})
                self.publish_event({
                    "type": "message.delta", "session": sid,
                    "channel_id": None, "muse_id": row["muse_id"],
                    "muse_name": self._row_name(row),
                    "account_id": row["account_id"], "mode": "account",
                    "id": entry["id"], "text": text[:500],
                    "text_length": len(text)})
            elif kind == "done":
                outcome["done"] = str(event.get("text") or "")
                outcome["widgets"] = sanitize_widgets(
                    event.get("widgets"))
                outcome["files"] = event.get("files")
                remote_id = event.get("remote_id")
                outcome["remote_id"] = (
                    str(remote_id)[:256]
                    if isinstance(remote_id, str) and remote_id
                    else None)
            elif kind == "error":
                outcome["error"] = event

        request = {"type": "send", "id": entry["id"],
                   "chat_id": row["remote_chat_id"],
                   "text": entry["text"], "credential": credential,
                   "ingress_host": INGRESS_HOST,
                   "proxy": self._headless_proxy(row["account_id"]),
                   "timeout_ms": int(timeout * 1000)}
        if attachment_files:
            request["attachments"] = attachment_files
        if not row.get("remote_created"):
            request["create"] = True
        try:
            await self._worker_events(request, timeout + 30,
                                      entry=entry, on_event=on_event)
        except TimeoutError:
            if entry["id"] in self.pending:
                await self._settle_entry(entry, error=(
                    "回复超时，可打开会话同步历史确认"
                    if entry.get("status") == "sent"
                    else "headless worker 超时，消息未确认发送"))
            return
        except HTTPException as exc:
            if entry["id"] in self.pending:
                await self._settle_entry(entry, error=str(exc.detail))
            return
        if entry["id"] not in self.pending:
            return  # cancelled while the worker ran; cancel settled it
        if "done" in outcome:
            row["remote_created"] = True
            await self._settle_entry(
                entry, final_text=outcome["done"], notify=True,
                widgets=outcome.get("widgets"),
                remote_id=outcome.get("remote_id"),
                files=outcome.get("files"))
        elif "error" in outcome:
            event = outcome["error"]
            detail, code, raw = self._friendly_worker_error(event)
            if raw != detail:
                self.log.warning(
                    "muse: worker send error code=%s phase=%s "
                    "attempts=%s detail=%s",
                    code, event.get("phase"), event.get("attempts"),
                    raw)
            friendly = code in ("connect_failed", "history_failed") \
                and str(event.get("phase") or "pre_send") == "pre_send"
            await self._settle_entry(
                entry,
                error=detail if friendly or not code
                else "%s（%s）" % (detail, code),
                notify=True)
        else:
            await self._settle_entry(
                entry, error="headless worker 无最终回复", notify=True)

    async def _proxy_vnc_http(self, session, path):
        """noVNC static files from the local websockify, owner-gated."""
        import httpx
        clean = path.lstrip("/")
        if ".." in clean.split("/"):
            raise HTTPException(422, "无效路径")
        url = "http://127.0.0.1:%d/%s" % (session["ws_port"], clean)
        try:
            async with httpx.AsyncClient(timeout=10) as client:
                upstream = await client.get(url)
        except Exception as exc:
            raise HTTPException(502, "noVNC 未就绪: %s"
                                % type(exc).__name__)
        return Response(
            content=upstream.content, status_code=upstream.status_code,
            media_type=upstream.headers.get("content-type"),
            headers={"Cache-Control": "no-store",
                     "X-Content-Type-Options": "nosniff"})

    async def _proxy_vnc_ws(self, websocket, session_id, token):
        """RFB-over-WebSocket proxy; owner cookie + tailnet + token."""
        ctx = self.ctx
        try:
            ctx.require_auth(websocket)
        except Exception:
            await websocket.close(code=4401)
            return
        allowlist = ctx.config.get("browser_login_allowlist")
        client = websocket.client.host if websocket.client else ""
        if not self.enabled() or not is_tailnet_client(
                client, allowlist if isinstance(allowlist, list) else ()):
            await websocket.close(code=4403)
            return
        session = self.browser_login.session_for(session_id, token)
        if session is None:
            await websocket.close(code=4404)
            return
        import websockets
        await websocket.accept()
        try:
            async with websockets.connect(
                    "ws://127.0.0.1:%d/websockify" % session["ws_port"],
                    subprotocols=["binary"]) as upstream:
                async def to_upstream():
                    while True:
                        message = await websocket.receive()
                        if message["type"] == "websocket.disconnect":
                            return
                        data = message.get("bytes")
                        if data is None:
                            data = (message.get("text") or "").encode()
                        await upstream.send(data)

                async def to_client():
                    async for data in upstream:
                        if isinstance(data, str):
                            data = data.encode()
                        await websocket.send_bytes(data)

                done, pending = await asyncio.wait(
                    [asyncio.create_task(to_upstream()),
                     asyncio.create_task(to_client())],
                    return_when=asyncio.FIRST_COMPLETED)
                for task in pending:
                    task.cancel()
        except Exception:
            self.log.info("muse: browser-login VNC proxy ended",
                          exc_info=True)
        finally:
            with suppress(Exception):
                await websocket.close()

    # -- attachments ---------------------------------------------------------
    def _resolve_receipts(self, sid, receipts):
        """Receipts -> attachment metas, each owned by this session.

        A receipt from another session (or one that never completed) is
        a 409: the client re-uploads rather than the server guessing.
        """
        metas = []
        seen = set()
        for receipt in receipts:
            aid = str(receipt)
            if aid in seen:
                continue
            seen.add(aid)
            meta = self.attachments.load(sid, aid)
            if meta is None:
                raise HTTPException(
                    409, "附件不存在或不属于该会话，请重新上传")
            metas.append(public_meta(meta))
        return metas

    def _link_session(self, sid, provided):
        """The session row a link-token request may touch, or raise.

        The token must be the shared one or the owning Muse's own
        (403 otherwise); a missing/archived session is a 404, but only
        once the token is known at all, mirroring the socket handshake.
        """
        row = self.sessions.get(sid) if SID.fullmatch(sid or "") else None
        if row is None or row.get("archived"):
            if not self._token_known(provided):
                raise HTTPException(403, "Muse link token 无效")
            raise HTTPException(404, "Muse 会话不存在")
        if not self._token_authorized(row["muse_id"], provided):
            raise HTTPException(403, "Muse link token 无效")
        if self._is_account(row) and row["muse_id"] in self.links.keys:
            raise HTTPException(403, "直连密钥仅适用于虚拟会话")
        if not self._scopes_for(row["muse_id"])["files"]:
            raise self._scope_denied(row["muse_id"], "files")
        return row

    def _attachment_response(self, sid, aid, disposition=None):
        meta = self.attachments.load(sid, aid)
        if meta is None:
            raise HTTPException(404, "附件不存在")
        if disposition is None:
            disposition = "inline" if meta["mime"].startswith("image/") \
                else "attachment"
        headers = {
            "Content-Disposition": "%s; filename*=UTF-8''%s" % (
                disposition, quote(meta["name"], safe="")),
            "Cache-Control": "private, no-store",
            "X-Content-Type-Options": "nosniff",
            # An inline SVG must not script in this origin.
            "Content-Security-Policy": "sandbox",
        }
        return FileResponse(self.attachments.blob_path(sid, aid),
                            media_type=meta["mime"], headers=headers)

    def _done_attachments(self, sid, claimed):
        """Validate a done frame's attachments against the store.

        Returns (accepted metas, rejected labels). Each claimed id must
        exist under this session with the claimed size and sha256; the
        stored metadata wins over the claimed name/mime. A rejected
        attachment is never silent: the caller appends a notice naming
        it to the message text.
        """
        if claimed is None:
            return [], []
        if not isinstance(claimed, list):
            return [], ["（附件列表格式无效）"]
        accepted, rejected, seen = [], [], set()
        for item in claimed:
            label = None
            if isinstance(item, dict):
                name = item.get("name")
                if isinstance(name, str) and name.strip():
                    label = "".join(
                        c for c in name if ord(c) >= 32 and ord(c) != 127
                    )[:120] or None
                if label is None and isinstance(item.get("id"), str):
                    label = item["id"][:64]
            meta = None
            aid = parse_aid(item.get("id")) if isinstance(item, dict) else None
            if aid is not None and aid in seen:
                continue  # the same attachment listed twice is one file
            if aid is not None and len(accepted) + len(rejected) \
                    < ATTACHMENT_MAX_PER_MESSAGE:
                seen.add(aid)
                stored = self.attachments.load(sid, aid)
                sha = item.get("sha256")
                if stored is not None \
                        and item.get("size") == stored["size"] \
                        and isinstance(sha, str) \
                        and sha.lower() == stored["sha256"]:
                    meta = public_meta(stored)
            if meta is not None:
                accepted.append(meta)
            else:
                rejected.append(label or "未知附件")
        return accepted, rejected

    @staticmethod
    def _with_rejected_notice(text, rejected):
        """Message text plus a visible notice for dropped attachments."""
        if not rejected:
            return text[:REPLY_MAX]
        notice = "[附件未接收：%s（校验不通过，已忽略）]" % "、".join(rejected)
        if not text.strip():
            return notice
        return text[:REPLY_MAX - len(notice) - 2] + "\n\n" + notice

    # -- session files -------------------------------------------------------
    def _file_timeout(self, transfer):
        """Seconds to wait for a file.result; plugin config may tune both."""
        key = "file_transfer_timeout" if transfer else "file_op_timeout"
        default = 120.0 if transfer else 30.0
        try:
            value = float(self.ctx.config.get(key))
        except (TypeError, ValueError):
            return default
        return value if value > 0 else default

    def _file_target(self, row):
        """The live websocket a file op may use, or raise 503/501.

        Offline wins over unsupported: with no connection the current
        daemon's caps are unknowable, and "not online" is the
        actionable answer either way.
        """
        if self._is_account(row):
            # Account rows never reach the daemon frame path; reads
            # branch to the worker in the endpoints, writes land here.
            raise HTTPException(501, ACCOUNT_FILES_READONLY_DETAIL)
        if not self._scopes_for(row["muse_id"])["files"]:
            raise self._scope_denied(row["muse_id"], "files")
        websocket = self.connections.get(row["muse_id"])
        if websocket is None:
            raise HTTPException(503, OFFLINE_DETAIL)
        if not self.file_caps.get(row["muse_id"]):
            raise HTTPException(501, UNSUPPORTED_DETAIL)
        return websocket

    def _file_waiter(self, row, websocket, download=False):
        """Register a pending file.op; returns (request_id, waiter)."""
        request_id = str(uuid4())
        waiter = {"muse_id": row["muse_id"], "websocket": websocket,
                  "future": self._file_future(),
                  "buffer": bytearray() if download else None}
        self.file_waiters[request_id] = waiter
        return request_id, waiter

    @staticmethod
    def _file_future():
        future = asyncio.get_running_loop().create_future()
        # A disconnect/timeout may settle a future nobody awaits any
        # more; swallow that copy so it is not logged unretrieved.
        future.add_done_callback(
            lambda done: None if done.cancelled() else done.exception())
        return future

    def _file_frame(self, row, request_id, op, fields):
        frame = {"type": "file.op", "request_id": request_id,
                 "session": row["id"], "op": op}
        # Bound sessions carry their channel_id, virtual ones omit the
        # key entirely, exactly like prompt/cancel frames.
        if row.get("channel_id"):
            frame["channel_id"] = row["channel_id"]
        frame.update(fields)
        return frame

    async def _file_send(self, row, websocket, frame):
        try:
            async with self.send_lock:
                await websocket.send_json(frame)
        except Exception:
            self._connection_lost(row["muse_id"], websocket)
            raise HTTPException(503, OFFLINE_DETAIL)

    async def _file_op(self, row, op, fields, download=False):
        """One file.op round trip; returns data (and bytes if download)."""
        websocket = self._file_target(row)
        request_id, waiter = self._file_waiter(row, websocket, download)
        try:
            await self._file_send(
                row, websocket, self._file_frame(row, request_id, op,
                                                 fields))
            try:
                data = await asyncio.wait_for(
                    asyncio.shield(waiter["future"]),
                    self._file_timeout(download))
            except asyncio.TimeoutError:
                raise HTTPException(504, "Muse 文件操作超时")
        finally:
            # A result arriving after this (timeout, disconnect) finds
            # no waiter and is ignored as an unknown request_id.
            self.file_waiters.pop(request_id, None)
        if download:
            return data, bytes(waiter["buffer"])
        return data

    async def _file_download(self, row, path):
        """Download one file, verifying the daemon's size/sha256 claim."""
        data, payload = await self._file_op(
            row, "download", {"path": path}, download=True)
        size, sha = data.get("size"), data.get("sha256")
        if isinstance(size, int) and not isinstance(size, bool) \
                and size > FILE_MAX_BYTES:
            raise HTTPException(413, "文件大小超出范围")
        if size != len(payload) or not isinstance(sha, str) \
                or sha.lower() != hashlib.sha256(payload).hexdigest():
            raise HTTPException(502, "Muse 文件校验失败")
        return data, payload

    def _file_response(self, data, payload, path, disposition):
        try:
            name = clean_name(data.get("name"))
        except HTTPException:
            name = split_rel(path)[1]
        headers = {
            "Content-Disposition": "%s; filename*=UTF-8''%s" % (
                disposition, quote(name, safe="")),
            "Cache-Control": "private, no-store",
            "X-Content-Type-Options": "nosniff",
            # Inline previews (SVG/HTML) must not script in this origin.
            "Content-Security-Policy": "sandbox",
        }
        return Response(payload, media_type=mime_for(name,
                                                     data.get("mime")),
                        headers=headers)

    async def _file_upload_finish(self, sid, directory, name, total, file):
        """Push a fully buffered browser upload to the daemon."""
        row = self.sessions.get(sid)
        if row is None or row.get("archived"):
            raise HTTPException(404, "Muse 会话不存在")
        # Offline/unsupported is reported here, at completion, with the
        # buffered file kept for a retry of the final chunk.
        self._file_target(row)

        def read_all():
            file.seek(0)
            return file.read()

        payload = await asyncio.to_thread(read_all)
        if len(payload) != total:
            raise HTTPException(422, "文件数据不完整")
        path = join_rel(directory, name)
        data = await self._file_push(
            row, path, payload, hashlib.sha256(payload).hexdigest())
        size = data.get("size")
        if isinstance(size, int) and not isinstance(size, bool) \
                and size != total:
            raise HTTPException(502, "Muse 文件校验失败")
        return {"path": data.get("path")
                if isinstance(data.get("path"), str) else path,
                "name": data.get("name")
                if isinstance(data.get("name"), str) else name,
                "size": total}

    async def _file_push(self, row, path, payload, sha256):
        """upload_begin -> file.chunk* -> upload_commit, one request_id.

        The daemon answers with a single file.result (after commit, or
        as soon as begin/commit fails). An ok result arriving before
        commit is sent can only be a begin acknowledgement from a
        daemon that acks each phase, so the waiter re-arms for the
        final result instead of mistaking the ack for completion.
        """
        websocket = self._file_target(row)
        request_id, waiter = self._file_waiter(row, websocket)
        try:
            return await asyncio.wait_for(
                self._file_push_frames(row, websocket, request_id, waiter,
                                       path, payload, sha256),
                self._file_timeout(transfer=True))
        except asyncio.TimeoutError:
            await self._file_abort(row, websocket, request_id, path)
            raise HTTPException(504, "Muse 文件操作超时")
        finally:
            self.file_waiters.pop(request_id, None)

    async def _file_push_frames(self, row, websocket, request_id, waiter,
                                path, payload, sha256):
        def early_settle():
            """Raise/re-arm if the daemon already answered mid-push."""
            future = waiter["future"]
            if not future.done():
                return
            if future.cancelled():
                raise HTTPException(503, OFFLINE_DETAIL)
            if future.exception() is not None:
                raise future.exception()
            waiter["future"] = self._file_future()  # begin ack; re-arm

        await self._file_send(row, websocket, self._file_frame(
            row, request_id, "upload_begin",
            {"path": path, "size": len(payload)}))
        for offset in range(0, len(payload), FILE_FRAME_CHUNK_BYTES):
            early_settle()
            chunk = payload[offset:offset + FILE_FRAME_CHUNK_BYTES]
            await self._file_send(row, websocket, {
                "type": "file.chunk", "request_id": request_id,
                "offset": offset,
                "data": b64encode(chunk).decode("ascii")})
        early_settle()
        await self._file_send(row, websocket, self._file_frame(
            row, request_id, "upload_commit",
            {"path": path, "sha256": sha256}))
        return await asyncio.shield(waiter["future"])

    async def _file_abort(self, row, websocket, request_id, path):
        """Best-effort upload_abort on the same request_id after a timeout."""
        if self.connections.get(row["muse_id"]) is not websocket:
            return
        with suppress(Exception):
            async with self.send_lock:
                await websocket.send_json(self._file_frame(
                    row, request_id, "upload_abort", {"path": path}))

    def _fail_file_waiters(self, muse_id, websocket=None):
        """Settle pending file ops whose link just died (503)."""
        for request_id, waiter in list(self.file_waiters.items()):
            if waiter["muse_id"] != muse_id:
                continue
            if websocket is not None and waiter["websocket"] is not websocket:
                continue
            self.file_waiters.pop(request_id, None)
            if not waiter["future"].done():
                waiter["future"].set_exception(
                    HTTPException(503, OFFLINE_DETAIL))

    def _file_daemon_frame(self, muse_id, websocket, frame):
        """A daemon file.chunk / file.result, strictly waiter-matched.

        Only the current connection of the Muse that owns a pending
        request_id may feed or settle it; unknown, late, crossed or
        replaced-link frames are ignored.
        """
        request_id = frame.get("request_id")
        waiter = self.file_waiters.get(request_id) \
            if isinstance(request_id, str) else None
        if waiter is None or waiter["muse_id"] != muse_id \
                or waiter["websocket"] is not websocket \
                or self.connections.get(muse_id) is not websocket:
            return False
        future = waiter["future"]
        if frame.get("type") == "file.chunk":
            if waiter["buffer"] is None or future.done():
                return False  # chunks only belong to a pending download
            try:
                raw = decode_frame_chunk(frame, len(waiter["buffer"]),
                                         len(waiter["buffer"]))
            except HTTPException as exc:
                self.file_waiters.pop(request_id, None)
                if not future.done():
                    future.set_exception(exc)
                return True
            waiter["buffer"].extend(raw)
            return True
        # file.result
        if future.done():
            return True  # duplicate/late settle for an answered request
        if frame.get("ok") is True:
            data = frame.get("data")
            future.set_result(data if isinstance(data, dict) else {})
        else:
            future.set_exception(file_error_exception(frame.get("error")))
        return True

    # -- registry ------------------------------------------------------------
    def _muse_name(self, muse_id):
        row = self.muses.get(muse_id)
        if row and row.get("name"):
            return row["name"]
        return MAIN_TITLE if muse_id == DEFAULT_MUSE else muse_id

    def _ensure_muse(self, muse_id, name=None, capabilities=None,
                     chat_caps=None, model=None, scopes=None):
        row = self.muses.get(muse_id)
        if row is None:
            row = {"id": muse_id, "name": name or self._muse_name(muse_id),
                   "online": False, "last_seen": 0, "capabilities": {},
                   "channels": {}, "scopes_source": "undeclared"}
            self.muses[muse_id] = row
        if not isinstance(row.get("channels"), dict):
            row["channels"] = {}
        if name:
            row["name"] = str(name)[:TITLE_MAX]
        if isinstance(capabilities, (dict, list)):
            row["capabilities"] = capabilities
        if isinstance(chat_caps, dict):
            row["chat_capabilities"] = chat_caps
        if isinstance(model, dict):
            row["model"] = {k: str(model[k])[:120]
                            for k in ("provider", "model", "effort")
                            if model.get(k)}
        declared_scopes = clean_scopes(scopes)
        if declared_scopes is not None:
            row["scopes"] = declared_scopes
            row["scopes_source"] = "declared"
        row["online"] = self._is_online(muse_id)
        return row

    def _caps_for(self, muse_id):
        row = self.muses.get(muse_id) or {}
        return chat_capabilities(row.get("chat_capabilities"))

    def _model_for(self, muse_id):
        row = self.muses.get(muse_id) or {}
        model = row.get("model")
        return model if isinstance(model, dict) and model else None

    def _registry_rows(self):
        # Account rows carry a (possibly synthetic) muse_id for the
        # store machinery; they are not Muses and never register one.
        ids = set(self.muses) | {r["muse_id"]
                                 for r in self.sessions.values()
                                 if not self._is_account(r)}
        rows = []
        for muse_id in ids:
            row = self.muses.get(muse_id) or {}
            rows.append({"id": muse_id, "name": self._muse_name(muse_id),
                         "online": self._is_online(muse_id),
                         "last_seen": row.get("last_seen") or 0,
                         "capabilities": self._caps_for(muse_id),
                         "routing": row.get("capabilities") or {},
                         "channels": [dict(c) for c in
                                      (row.get("channels") or {}).values()],
                         "scopes": self._scopes_for(muse_id),
                         "scopes_source": self._scopes_source(muse_id),
                         "model": self._model_for(muse_id)})
        return sorted(rows, key=lambda r: (r["id"] != DEFAULT_MUSE, r["name"], r["id"]))

    def _default_muse(self):
        """Where a session created without a muse_id lands.

        The owner of the main session if there is one, else the only
        registered Muse, else an unregistered default that the first daemon
        to hello adopts (the single-Muse behaviour from before the registry).
        """
        main = self.sessions.get(MAIN_SESSION)
        if main is not None and not main.get("archived") \
                and not self._is_account(main):
            return main["muse_id"], main["muse_id"] in self.muses
        if len(self.muses) == 1:
            return next(iter(self.muses)), True
        if self.muses:
            online = [m for m in self.muses if self._is_online(m)]
            return sorted(online or self.muses)[0], True
        return DEFAULT_MUSE, False

    def _adopt_default_sessions(self, muse_id):
        """First explicit Muse inherits sessions queued for the implicit default."""
        if muse_id == DEFAULT_MUSE or DEFAULT_MUSE in self.muses:
            return False
        orphans = [r for r in self.sessions.values()
                   if r["muse_id"] == DEFAULT_MUSE
                   and not self._is_account(r)]
        if not orphans:
            return False
        for row in orphans:
            row["muse_id"] = muse_id
        for entry in self.queue:
            if entry["muse_id"] == DEFAULT_MUSE \
                    and not entry.get("account_id"):
                entry["muse_id"] = muse_id
        return any(r["id"] == MAIN_SESSION for r in orphans)

    @staticmethod
    def _default_sid(muse_id):
        if muse_id in (DEFAULT_MUSE, MAIN_SESSION):
            return MAIN_SESSION
        candidate = muse_id + "-main"
        if len(candidate) <= 128:
            return candidate
        digest = hashlib.sha1(muse_id.encode()).hexdigest()[:12]
        return muse_id[:100] + "-" + digest

    # -- side-chat channels --------------------------------------------------
    # A channel is a daemon-side conversation (e.g. a Muse side chat)
    # the server knows only by an opaque channel_id. The registry of a
    # Muse's channels persists on its muses row; sessions bind to one via
    # their channel_id (None = the main / an ordinary conversation).
    # Registration is add-only: a channel missing from a later hello /
    # channels frame keeps its table entry and bound sessions (history
    # stays readable, prompts still queue and dispatch; a daemon that no
    # longer has the channel fail-closes with an error frame).
    @staticmethod
    def _channel_row(channel_id, kind, title):
        return {"channel_id": channel_id,
                "kind": str(kind or "")[:64],
                "title": str(title or "").strip()[:TITLE_MAX]}

    def _channel_table(self, muse_id):
        row = self.muses.get(muse_id)
        if row is None:
            return {}
        if not isinstance(row.get("channels"), dict):
            row["channels"] = {}
        return row["channels"]

    def _channel_known(self, muse_id, channel_id):
        if channel_id in self._channel_table(muse_id):
            return True
        return any(r["muse_id"] == muse_id
                   and r.get("channel_id") == channel_id
                   for r in self.sessions.values())

    def _channel_owner(self, channel_id):
        owners = {muse_id for muse_id in self.muses
                  if channel_id in self._channel_table(muse_id)}
        owners |= {r["muse_id"] for r in self.sessions.values()
                   if r.get("channel_id") == channel_id}
        return owners.pop() if len(owners) == 1 else None

    def _channel_title(self, muse_id, channel_id):
        row = self._channel_table(muse_id).get(channel_id) or {}
        return row.get("title") or "直连"

    def _bound_sessions(self, muse_id, channel_id):
        rows = [r for r in self.sessions.values()
                if r["muse_id"] == muse_id
                and r.get("channel_id") == channel_id
                and not r.get("archived")]
        return sorted(rows, key=lambda r: (r["created"], r["id"]))

    def _ensure_channel_session(self, muse_id, channel_id, title=None):
        """The channel's default bound session, created once if missing."""
        existing = self._bound_sessions(muse_id, channel_id)
        if existing:
            return existing[0]
        sid = uuid4().hex[:12]
        while sid in self.sessions:
            sid = uuid4().hex[:12]
        title = (str(title or "").strip()
                 or self._channel_title(muse_id, channel_id))
        return self._create_session(sid, title, muse_id,
                                    channel_id=channel_id)

    def _register_channels(self, muse_id, channels):
        """Record a hello / channels frame's channels; ensure bound sessions."""
        if not isinstance(channels, list):
            return []
        self._ensure_muse(muse_id)
        table = self._channel_table(muse_id)
        registered = []
        for item in channels:
            if not isinstance(item, dict):
                continue
            channel_id = item.get("channel_id")
            if not isinstance(channel_id, str) \
                    or not SID.fullmatch(channel_id):
                continue
            row = self._channel_row(channel_id, item.get("kind"),
                                    item.get("title"))
            if channel_id not in table:
                # First registration is the daemon explicitly sharing
                # this side chat with TmuxWeb; audit it once.
                self._audit("channel.shared", muse_id=muse_id,
                            detail={"channel_id": channel_id,
                                    "kind": row.get("kind"),
                                    "title": row.get("title")},
                            actor="daemon")
            table[channel_id] = row
            registered.append(row)
            self._ensure_channel_session(muse_id, channel_id, row["title"])
        if registered:
            self.schedule_save()
        return registered

    def _fail_channel_waiters(self, muse_id, websocket=None):
        """Settle pending channel.create waits whose link just died (503)."""
        for request_id, waiter in list(self.channel_waiters.items()):
            if waiter["muse_id"] != muse_id:
                continue
            if websocket is not None and waiter["websocket"] is not websocket:
                continue
            self.channel_waiters.pop(request_id, None)
            future = waiter["future"]
            if not future.done():
                future.set_exception(
                    HTTPException(503, "Muse 不在线，无法创建通道"))

    # -- store -------------------------------------------------------------
    @classmethod
    def _load_channels(cls, raw):
        """Persisted channel table (dict), tolerating a list shape too."""
        items = []
        if isinstance(raw, dict):
            items = [{"channel_id": cid, **(row if isinstance(row, dict) else {})}
                     for cid, row in raw.items()]
        elif isinstance(raw, list):
            items = [row for row in raw if isinstance(row, dict)]
        table = {}
        for item in items:
            channel_id = item.get("channel_id")
            if isinstance(channel_id, str) and SID.fullmatch(channel_id):
                table[channel_id] = cls._channel_row(
                    channel_id, item.get("kind"), item.get("title"))
        return table

    def _load(self):
        try:
            raw = json.loads(self.state_file.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return
        except (OSError, ValueError):
            self.log.warning("muse: unreadable state file, starting empty", exc_info=True)
            with suppress(OSError):
                os.replace(self.state_file,
                           self.state_file.with_suffix(".json.bad"))
            return
        if not isinstance(raw, dict):
            return
        for muse_id, row in (raw.get("muses") or {}).items():
            if MUSE_ID.fullmatch(str(muse_id)) and isinstance(row, dict):
                self.muses[muse_id] = {
                    "id": muse_id,
                    "name": str(row.get("name") or muse_id)[:TITLE_MAX],
                    # No daemon is connected at boot; hello re-registers it.
                    "online": False,
                    "last_seen": float(row.get("last_seen") or 0),
                    "capabilities": row.get("capabilities")
                    if isinstance(row.get("capabilities"), (dict, list)) else {},
                    "chat_capabilities": row.get("chat_capabilities")
                    if isinstance(row.get("chat_capabilities"), dict) else {},
                    "model": row.get("model")
                    if isinstance(row.get("model"), dict) else {},
                    "channels": self._load_channels(row.get("channels")),
                    "scopes": clean_scopes(row.get("scopes")) or {},
                    "scope_overrides":
                        clean_scopes(row.get("scope_overrides")) or {},
                    "scopes_source": row.get("scopes_source")
                    if row.get("scopes_source") in (
                        "declared", "legacy_default_open", "undeclared")
                    else ("declared" if clean_scopes(row.get("scopes"))
                          else "legacy_default_open"),
                }
                if self.muses[muse_id]["scopes_source"] \
                        == "legacy_default_open":
                    self.log.warning(
                        "muse: legacy_default_open muse_id=%s scopes=all "
                        "(declare hello.scopes or PUT scope overrides "
                        "to tighten)", muse_id)
        if isinstance(raw.get("audit"), list):
            self.audit = [entry for entry in raw["audit"]
                          if isinstance(entry, dict)][-AUDIT_MAX:]
        for sid, row in (raw.get("sessions") or {}).items():
            if SID.fullmatch(str(sid)) and isinstance(row, dict):
                muse_id = row.get("muse_id")
                self.sessions[sid] = {
                    "id": sid,
                    "muse_id": muse_id if isinstance(muse_id, str)
                               and MUSE_ID.fullmatch(muse_id) else DEFAULT_MUSE,
                    "title": str(row.get("title") or sid)[:TITLE_MAX],
                    "created": float(row.get("created") or 0),
                    "archived": bool(row.get("archived")),
                    "running": False,
                    # Absent in pre-channel state: an ordinary session.
                    "channel_id": row.get("channel_id")
                    if isinstance(row.get("channel_id"), str)
                    and SID.fullmatch(row["channel_id"]) else None,
                    # Explicit share: absent in old state = shared (the
                    # pre-audit behaviour); revoking blocks relay only.
                    "shared": row.get("shared", True) is not False,
                    # Account rows (absent in older state): mode plus
                    # the account/remote addressing.  A mode without a
                    # valid account_id degrades to an ordinary row.
                    "mode": row.get("mode")
                    if row.get("mode") in ("virtual", "side_chat",
                                           "account")
                    and (row.get("mode") != "account"
                         or (isinstance(row.get("account_id"), str)
                             and MUSE_ID.fullmatch(row["account_id"])))
                    else None,
                    "account_id": row.get("account_id")
                    if isinstance(row.get("account_id"), str)
                    and MUSE_ID.fullmatch(row["account_id"]) else None,
                    "remote_chat_id": row.get("remote_chat_id")
                    if isinstance(row.get("remote_chat_id"), str)
                    and SID.fullmatch(row["remote_chat_id"]) else None,
                    "remote_created": bool(row.get("remote_created")),
                    "account_name": str(row.get("account_name") or "")[:TITLE_MAX]
                    or None,
                    "remote_updated_at": row.get("remote_updated_at")
                    if isinstance(row.get("remote_updated_at"),
                                  (int, float)) else None,
                    "remote_history_at": row.get("remote_history_at")
                    if isinstance(row.get("remote_history_at"),
                                  (int, float)) else None,
                }
        for sid, rows in (raw.get("messages") or {}).items():
            if sid in self.sessions and isinstance(rows, list):
                self.messages[sid] = [m for m in rows if isinstance(m, dict)][-MAX_MESSAGES:]
        for sid in self.sessions:
            self.messages.setdefault(sid, [])
            seqs = [m.get("seq") for m in self.messages[sid] if isinstance(m.get("seq"), int)]
            stored = (raw.get("next_seq") or {}).get(sid)
            self.next_seq[sid] = max(stored if isinstance(stored, int) else 1,
                                     max(seqs or [0]) + 1)
        for entry in raw.get("queue") or []:
            if not isinstance(entry, dict):
                continue
            sid, pid = entry.get("session"), entry.get("id")
            if sid not in self.sessions or not isinstance(pid, str) or pid in self.pending:
                continue
            row = self.sessions[sid]
            account = self._is_account(row)
            status = entry.get("status") \
                if entry.get("status") in ("queued", "sent") else "queued"
            restored = {
                "id": pid, "session": sid,
                "muse_id": row["muse_id"],
                "account_id": row.get("account_id") if account else None,
                "mail": entry.get("mail"),
                "text": str(entry.get("text") or ""),
                "source": entry.get("source") or "chat",
                "caller": entry.get("caller") or "",
                # Sent-but-unfinished before a restart is re-dispatched on the
                # next hello; the daemon dedupes by prompt id.  An account
                # prompt already sent has no such dedupe: it settles as
                # interrupted on resume instead of double-sending.
                "status": status if account else "queued",
                "interrupted": bool(account and status == "sent"),
                "at": float(entry.get("at") or time.time()),
                "seq": entry.get("seq") if isinstance(entry.get("seq"), int)
                       else self._alloc_seq(sid),
                # Absent in pre-attachment state: a text-only prompt.
                "attachments": clean_attachment_metas(
                    entry.get("attachments")),
                "dispatched": False, "accumulated": "", "future": None,
                "worker_proc": None, "worker_task": None,
            }
            self.queue.append(restored)
            self.pending[pid] = restored

    def _snapshot_json(self):
        for sid, row in self.sessions.items():
            row["running"] = sid in self.running_sids
        for muse_id, row in self.muses.items():
            row["online"] = self._is_online(muse_id)
        return json.dumps({
            "version": 2,
            "muses": self.muses,
            "sessions": self.sessions,
            "messages": self.messages,
            "queue": [{k: e.get(k) for k in
                       ("id", "session", "muse_id", "account_id", "text",
                        "source", "caller", "status", "at", "seq",
                        "attachments","mail") if k != "mail" or e.get(k)}
                      for e in self.queue],
            "next_seq": self.next_seq,
            "audit": self.audit[-AUDIT_MAX:],
        }, ensure_ascii=False)

    def _write(self, text):
        with self.write_lock:
            self.data_dir.mkdir(parents=True, exist_ok=True)
            temporary = self.state_file.with_suffix(".json.tmp")
            with open(temporary, "w", encoding="utf-8") as handle:
                handle.write(text)
                handle.flush()
                os.fsync(handle.fileno())
            temporary.chmod(0o600)
            os.replace(temporary, self.state_file)

    async def save_now(self):
        await asyncio.to_thread(self._write, self._snapshot_json())

    def schedule_save(self):
        """Coalesce bursts (state/ack/done) into one write; deltas never save."""
        try:
            asyncio.get_running_loop()
        except RuntimeError:
            return
        if self.save_task is not None and not self.save_task.done():
            self.save_dirty = True
            return

        async def debounced():
            await asyncio.sleep(0.15)
            while True:
                self.save_dirty = False
                try:
                    await self.save_now()
                except OSError:
                    self.log.warning("muse: could not persist state", exc_info=True)
                if not self.save_dirty:
                    return
                await asyncio.sleep(0.15)

        self.save_task = asyncio.create_task(debounced())

    # -- sessions ----------------------------------------------------------
    def _create_session(self, sid, title, muse_id, channel_id=None,
                        mode=None, account_id=None, remote_chat_id=None,
                        remote_created=False, account_name=None,
                        remote_updated_at=None, remote_history_at=None, remote_kind=None,
                        remote_read_only=False,
                        remote_read_only_reason=None,
                        remote_order=None):
        row = {"id": sid, "muse_id": muse_id, "title": title[:TITLE_MAX],
               "created": time.time(), "archived": False, "running": False,
               "channel_id": channel_id, "shared": True,
               "mode": mode, "account_id": account_id,
               "remote_chat_id": remote_chat_id,
               "remote_created": bool(remote_created),
               "account_name": account_name,
               "remote_updated_at": remote_updated_at,
               "remote_history_at": remote_history_at,
               "remote_kind": remote_kind,
               "remote_read_only": bool(remote_read_only),
               "remote_read_only_reason": remote_read_only_reason,
               "remote_order": remote_order}
        self.sessions[sid] = row
        self.messages.setdefault(sid, [])
        self.next_seq.setdefault(sid, 1)
        self.publish_event({"type": "session.created", "session": sid,
                            "muse_id": muse_id,
                            "muse_name": self._row_name(row),
                            "title": row["title"],
                            "channel_id": channel_id,
                            "mode": self._row_mode(row),
                            "account_id": account_id,
                            "remote_chat_id": remote_chat_id})
        return row

    def _visible(self):
        rows = [r for r in self.sessions.values() if not r.get("archived")]
        return sorted(rows, key=lambda r: (self._row_name(r),
                                           r["id"] != MAIN_SESSION, r["created"]))

    def _blank(self, sid):
        return not self.messages.get(sid) and not any(
            e["session"] == sid for e in self.pending.values())

    def _item(self, row):
        return {"id": row["id"], "title": row["title"],
                "channel_id": row.get("channel_id"),
                "muse_id": row["muse_id"],
                "muse_name": self._row_name(row),
                "mode": self._row_mode(row),
                "account_id": row.get("account_id"),
                "remote_chat_id": row.get("remote_chat_id"),
                "running": self._session_state(row["id"])[0]
                           in ("running", "waiting_approval"),
                "state": self._session_state(row["id"])[0],
                "state_label": self._session_state(row["id"])[1],
                "blank": self._blank(row["id"]),
                "online": self._row_online(row),
                "capabilities": self._caps_for_row(row),
                "shared": row.get("shared", True),
                "model": self._model_for_row(row),
                "queued": sum(1 for e in self.pending.values()
                              if e["session"] == row["id"])}

    def _alloc_seq(self, sid):
        seq = self.next_seq.get(sid, 1)
        self.next_seq[sid] = seq + 1
        return seq

    def _append_message(self, sid, message):
        rows = self.messages.setdefault(sid, [])
        rows.append(message)
        rows.sort(key=lambda m: m["seq"])
        del rows[:-MAX_MESSAGES]

    def _refresh_running(self, sid):
        running = sid in self.daemon_running \
            or sid in self.remote_running or any(
                e["session"] == sid and e["dispatched"]
                for e in self.pending.values())
        if running:
            self.running_sids.add(sid)
        else:
            self.running_sids.discard(sid)
        return running

    def _session_state(self, sid):
        """Single status model: waiting_approval > running > idle.

        running covers local dispatched sends, daemon turns and
        remote turns seen in history (incomplete assistant);
        waiting_approval is a pending egress approval on the
        session's account.  Label carries the human detail
        (thinking / 生成中 / 工具运行中 / 等待授权).
        """
        row = self.sessions.get(sid) or {}
        if self._is_account(row) and self.approval_pending.get(
                row.get("account_id"), 0) > 0:
            return "waiting_approval", "等待授权"
        self._refresh_running(sid)
        if sid in self.running_sids:
            return "running", self.labels.get(sid) or "thinking"
        return "idle", self.labels.get(sid, "")

    def _state_frame(self, sid, label=None):
        row = self.sessions[sid]
        if not self._row_online(row):
            offline = "账号 headless 未开启" if self._is_account(row) \
                else OFFLINE_LABEL
            return {"type": "state", "running": False,
                    "state": "offline",
                    "label": label if label is not None else offline}
        state, derived = self._session_state(sid)
        return {"type": "state",
                "running": state in ("running", "waiting_approval"),
                "state": state,
                "label": label if label is not None else derived}

    def publish_state(self, sid, label=None):
        frame = self._state_frame(sid, label)
        self.publish(sid, frame)
        row = self.sessions[sid]
        self.publish_event({"type": "session.state", "session": sid,
                            "channel_id": row.get("channel_id"),
                            "muse_id": row["muse_id"],
                            "muse_name": self._row_name(row),
                            "mode": self._row_mode(row),
                            "account_id": row.get("account_id"),
                            "running": frame["running"],
                            "state": frame.get("state") or (
                                "running" if frame["running"]
                                else "idle"),
                            "label": frame["label"]})

    def _snapshot_frame(self, sid):
        rows = [dict(m) for m in self.messages.get(sid, [])]
        # A turn still streaming is part of the snapshot (its seq was
        # pre-allocated at submit), so a late reader sees the partial reply
        # and the deltas that follow continue it.
        for entry in self.pending.values():
            if entry["session"] == sid and entry["accumulated"]:
                rows.append({"seq": entry["seq"], "role": "assistant",
                             "text": entry["accumulated"], "at": entry["at"],
                             "id": entry["id"]})
        rows.sort(key=lambda m: m["seq"])
        return {"type": "snapshot", "messages": rows[-MAX_MESSAGES:]}

    # -- SSE fan-out ---------------------------------------------------------
    def publish(self, sid, frame):
        for queue in list(self.listeners.get(sid, ())):
            if not queue.full():
                queue.put_nowait(frame)
            elif frame["type"] == "delta":
                continue  # a slow reader drops deltas; done carries the full text
            else:
                while not queue.empty():
                    queue.get_nowait()
                queue.put_nowait(self._snapshot_frame(sid))
                # The snapshot already contains a settled message; the frame
                # and state follow as room allows (real queues hold 64).
                for extra in (frame, self._state_frame(sid)):
                    if not queue.full():
                        queue.put_nowait(extra)

    def publish_event(self, frame):
        frame.setdefault("at", time.time())
        for queue in list(self.event_listeners):
            if not queue.full():
                queue.put_nowait(frame)
            elif frame["type"] == "message.delta":
                continue
            else:
                while not queue.empty():
                    queue.get_nowait()
                queue.put_nowait(self._events_snapshot())
                if not queue.full():
                    queue.put_nowait(frame)

    def _events_snapshot(self):
        return {"type": "snapshot", "muses": self._registry_rows(),
                "sessions": [self._item(r) for r in self._visible()],
                "at": time.time()}

    async def stream(self, sid):
        queue = asyncio.Queue(maxsize=64)
        self.listeners.setdefault(sid, set()).add(queue)
        snapshot = self._snapshot_frame(sid)
        settled = {m["seq"] for m in self.messages.get(sid, [])}
        try:
            yield "retry: 5000\n\n"
            yield "data: " + json.dumps(snapshot, ensure_ascii=False,
                                         separators=(",", ":")) + "\n\n"
            yield "data: " + json.dumps(self._state_frame(sid), ensure_ascii=False,
                                         separators=(",", ":")) + "\n\n"
            async for item in self._queued(queue):
                if item is None:
                    yield ": keepalive\n\n"
                    continue
                if (item["type"] == "message"
                        and item["message"]["seq"] in settled):
                    continue  # already in the snapshot this reader started from
                yield "data: " + json.dumps(item, ensure_ascii=False,
                                             separators=(",", ":")) + "\n\n"
        finally:
            readers = self.listeners.get(sid)
            if readers is not None:
                readers.discard(queue)
                if not readers:
                    self.listeners.pop(sid, None)

    async def stream_events(self):
        queue = asyncio.Queue(maxsize=64)
        self.event_listeners.add(queue)
        try:
            yield "retry: 5000\n\n"
            yield "data: " + json.dumps(self._events_snapshot(),
                                         ensure_ascii=False,
                                         separators=(",", ":")) + "\n\n"
            async for item in self._queued(queue):
                if item is None:
                    yield ": keepalive\n\n"
                    continue
                yield "data: " + json.dumps(item, ensure_ascii=False,
                                             separators=(",", ":")) + "\n\n"
        finally:
            self.event_listeners.discard(queue)

    async def _queued(self, queue):
        idle = 0
        while True:
            try:
                item = await asyncio.wait_for(queue.get(), 1)
                idle = 0
            except asyncio.TimeoutError:
                if not self.enabled():
                    return
                idle += 1
                if idle >= 15:
                    idle = 0
                    yield None  # keepalive marker, handled by callers below
                continue
            if not self.enabled():
                return
            yield item

    # -- prompts -------------------------------------------------------------
    async def _settle_entry(self, entry, final_text=None, error=None,
                            cancelled=False, notify=False,
                            attachments=None, save_now=True,
                            widgets=None, remote_id=None,
                            files=None):
        """Settle one pending entry exactly once, whoever ends it.

        Daemon done/error frames, a local cancel and the account
        worker's done/error all land here, so the message store, SSE
        publish, event stream, waiter and needs-you record cannot
        drift between paths.  Returns False when the entry was
        already settled (a duplicate frame, a cancel racing done).
        """
        sid = entry["session"]
        if self.pending.get(entry["id"]) is not entry:
            return False
        self.pending.pop(entry["id"], None)
        self.queue = [e for e in self.queue if e is not entry]
        row = self.sessions.get(sid) or {}
        if error is None:
            raw_text = strip_widget_tokens(
                final_text if isinstance(final_text, str)
                else entry["accumulated"])
            remote_files = []
            if entry.get("account_id"):
                raw_text, remote_files = extract_remote_files(raw_text)
                remote_files = merge_remote_files(
                    remote_files, sanitize_remote_files(files))
                if remote_files and raw_text in (
                        f["name"] for f in remote_files):
                    raw_text = ""
            message = {"seq": entry["seq"], "role": "assistant",
                       "text": raw_text,
                       "at": time.time(), "id": entry["id"]}
            if remote_files:
                message["remote_files"] = remote_files
            if attachments:
                message["attachments"] = attachments
            if widgets:
                message["widgets"] = widgets
            if remote_id:
                message["remote_id"] = remote_id
        else:
            message = {"seq": entry["seq"], "role": "assistant",
                       "text": entry["accumulated"], "at": time.time(),
                       "id": entry["id"], "error": error}
        self._append_message(sid, message)
        if entry.get("mail"):
            await self.links.finish(entry,message["text"],error or cancelled)
        if not any(e["session"] == sid and e["dispatched"]
                   for e in self.pending.values()):
            # Settling ends the turn even if no state frame follows.
            self.daemon_running.discard(sid)
        self._refresh_running(sid)
        if not any(e["session"] == sid for e in self.pending.values()):
            self.labels[sid] = ""
        self.publish(sid, {"type": "message", "message": message})
        self.publish_event({
            "type": "message.done", "session": sid,
            "channel_id": row.get("channel_id"),
            "muse_id": entry["muse_id"],
            "muse_name": self._row_name(row) if row
            else self._muse_name(entry["muse_id"]),
            "mode": self._row_mode(row) if row else "virtual",
            "account_id": entry.get("account_id"),
            "id": entry["id"], "seq": message["seq"],
            "text": "" if cancelled else message["text"][:500],
            "text_length": 0 if cancelled else len(message["text"]),
            **({"attachments": message["attachments"]}
               if message.get("attachments") else {}),
            **({"error": message["error"]} if "error" in message else {}),
            **({"cancelled": True} if cancelled else {})})
        if sid in self.sessions:
            self.publish_state(sid)
        waiter = entry.get("future")
        if waiter is not None and not waiter.done():
            if cancelled:
                waiter.set_exception(HTTPException(409, "已取消"))
            elif error is None:
                waiter.set_result(message["text"])
            else:
                waiter.set_exception(HTTPException(502, error))
        if notify and entry["source"] != "relay":
            # Needs-you: a finished Muse turn lands in the same inbox
            # history as pane completions (done/error), via the core
            # callback when present.
            notify_fn = getattr(self.ctx.services, "needs_you", None)
            if notify_fn is not None:
                try:
                    title = "%s · %s" % (self._row_name(row),
                                         row.get("title") or sid)
                    summary = message.get("error") or message["text"][:200]
                    await asyncio.to_thread(
                        notify_fn, "muse:" + sid, title,
                        "muse_error" if error is not None else "muse_done",
                        summary)
                except Exception:
                    self.log.warning("muse: needs-you record failed",
                                     exc_info=True)
        if save_now:
            await self.save_now()
        else:
            self.schedule_save()
        if error is None and row and self._is_account(row):
            self._schedule_settle_sync(row)
        return True

    def _schedule_settle_sync(self, row):
        """Force one history sync seconds after an account settle.

        Widget payloads can attach after the text completes; the
        only other sync triggers were Web-open (60s throttle) and
        manual account sync, so iOS buttons lagged minutes
        (0.176). One forced sync per settle bounds the lag to
        ~3s + one history call; the sync publishes widget
        updates and the transcript signature now tracks them.
        """
        state = self.history_sync.setdefault(row["id"], {})
        task = state.get("settle_task")
        if task is not None and not task.done():
            return

        async def run():
            await asyncio.sleep(3)
            try:
                await self._sync_history(row, force=True)
            except Exception:
                self.log.warning(
                    "muse: settle history sync failed session=%s",
                    row["id"], exc_info=True)

        try:
            state["settle_task"] = asyncio.create_task(run())
        except RuntimeError:
            pass

    async def submit(self, sid, text, source="chat", caller="",
                     prompt_id=None, waiter=None, attachments=None, mail=None):
        """Persist the user message + queue entry, then dispatch if online.

        Never blocks on the daemon: the reply arrives as delta/done frames.
        ``attachments`` are resolved metas (see _resolve_receipts); they
        ride on the user message, the persisted queue entry and the
        prompt frame, so an offline prompt keeps them across restarts.
        An account row never touches a daemon: its entry is settled by
        a server-side headless worker task (see _run_account_send).
        """
        self.loop = asyncio.get_running_loop()
        pid = prompt_id or str(uuid4())
        existing = self.pending.get(pid)
        if existing is not None:
            return {"queued": not existing["dispatched"], "id": pid}
        if any(m.get("id") == pid and m.get("role") == "user"
               for m in self.messages.get(sid, [])):
            return {"queued": False, "id": pid}  # a client retry of a settled send
        if not text.strip() and not attachments:
            raise HTTPException(422, "无效的消息")
        row = self.sessions[sid]
        account = self._is_account(row)
        if account and row.get("remote_read_only"):
            # Peer/read-only chat: fail before persisting a user
            # bubble that can never be delivered.  The worker
            # preflight (MUSE_CHAT_READ_ONLY) stays authoritative
            # for rows whose flag is stale.
            reason = row.get("remote_read_only_reason") or "unknown"
            raise HTTPException(
                403, "目标会话为只读会话（%s），已阻止发送" % reason)
        # Daemon scopes gate daemon rows only; an account row's gate
        # is the headless switches, checked when the worker spawns
        # (a closed gate settles the turn with a visible error).
        scopes = self._scopes_for(row["muse_id"])
        if not account and source == "chat" and not scopes["chat"]:
            raise self._scope_denied(row["muse_id"], "chat")
        if source in ("relay", "delegate"):
            if not account and not scopes["delegate"]:
                raise self._scope_denied(row["muse_id"], "delegate")
            if row.get("shared", True) is False:
                raise HTTPException(
                    403, "share_revoked: 该会话已撤销显式共享，relay 不可达")
        # A Muse initiating delegation identifies as caller muse:<sid>
        # (or its muse_id); delegate_out is its switch, checked here so
        # every outbound path through submit honours it.
        caller_muse = None
        if isinstance(caller, str) and caller.startswith("muse:"):
            caller_row = self.sessions.get(caller[5:])
            # An account session delegating out is the owner speaking
            # through their own account, not a daemon Muse.
            if caller_row and not self._is_account(caller_row):
                caller_muse = caller_row["muse_id"]
        elif isinstance(caller, str) and caller in self.muses:
            caller_muse = caller
        if caller_muse and caller_muse != row["muse_id"] \
                and not self._scopes_for(caller_muse)["delegate_out"]:
            raise self._scope_denied(caller_muse, "delegate_out")
        now = time.time()
        user = {"seq": self._alloc_seq(sid), "role": "user", "text": text,
                "at": now, "id": pid}
        if attachments:
            user["attachments"] = attachments
        self._append_message(sid, user)
        entry = {"id": pid, "session": sid, "muse_id": row["muse_id"],
                 "account_id": row.get("account_id") if account else None,
                 "text": text, "source": source, "caller": caller,
                 "status": "queued", "at": now,
                 "seq": self._alloc_seq(sid), "dispatched": False,
                 "attachments": attachments or [],
                 "accumulated": "", "future": waiter,
                 "worker_proc": None, "worker_task": None}
        if mail:
            entry["mail"] = mail
        self.queue.append(entry)
        self.pending[pid] = entry
        await self.save_now()  # the user message is durable before anyone sees it
        self.publish(sid, {"type": "message", "message": user})
        dispatched = self._dispatch_account(entry) if account \
            else await self._dispatch(entry)
        self.publish_state(sid, None if dispatched or self._row_online(row)
                           else QUEUED_LABEL)
        return {"queued": not dispatched, "id": pid}

    async def _dispatch(self, entry):
        if entry.get("account_id"):
            return False  # account entries settle via the worker task
        muse_id = entry["muse_id"]
        websocket = self.connections.get(muse_id)
        if websocket is None:
            return False
        frame = {"type": "prompt", "session": entry["session"], "id": entry["id"],
                 "text": entry["text"], "source": entry["source"],
                 "caller": entry["caller"]}
        # No attachments, no key: an old daemon sees the frame it knows.
        if entry.get("attachments"):
            frame["attachments"] = entry["attachments"]
        # The binding lives on the session row (persisted), so a queued
        # prompt re-dispatched after a restart still carries it.
        channel_id = (self.sessions.get(entry["session"]) or {}).get("channel_id")
        if channel_id:
            frame["channel_id"] = channel_id
        async with self.send_lock:
            if self.connections.get(muse_id) is not websocket:
                return False
            if entry.get("mail"):
                # submit() and the reconnect replay can overlap while save_now awaits I/O.
                if self.pending.get(entry["id"]) is not entry or entry.get("_sent_to") is websocket:
                    return True
                ticket = self.links.ticket(entry)
                if not ticket or self.links.route(muse_id, ticket["chat_id"]) != entry["session"]:
                    await self._settle_entry(entry, error="直连路由不可用，已回退到信箱")
                    return True
                frame.update(needs_reply=entry["mail"]["needs_reply"],
                             request_id=entry["mail"]["request_id"] or entry["mail"]["id"])
            try:
                await websocket.send_json(frame)
            except Exception:
                self._connection_lost(muse_id, websocket)
                return False
            if entry.get("mail"):
                entry["_sent_to"] = websocket
        entry["dispatched"] = True
        if self.labels.get(entry["session"]) == QUEUED_LABEL:
            self.labels[entry["session"]] = ""
        self._refresh_running(entry["session"])
        return True

    def _queue_items(self, sid):
        row = self.sessions.get(sid) or {}
        return [{"id": e["id"], "text": e["text"][:500],
                 "channel_id": row.get("channel_id"),
                 "mode": self._row_mode(row) if row else "virtual",
                 "account_id": e.get("account_id"),
                 "status": "running" if e["dispatched"] else "queued",
                 "source": e["source"], "at": e["at"],
                 "attachments": e.get("attachments") or []}
                for e in self.queue if e["session"] == sid]

    async def cancel(self, sid, pid):
        """Cancel one queued/running prompt (cap queue/interrupt).

        A not-yet-dispatched entry settles locally; a dispatched one
        also gets a cancel frame so the daemon drops its bridge files.
        An account entry's worker is killed instead (the remote turn
        may still finish; a later history sync shows the truth).
        Either way the turn ends as an error message (已取消) through
        the same settle path, so every reader settles identically and
        no waiter hangs."""
        entry = self.pending.get(pid)
        if entry is None or entry["session"] != sid:
            raise HTTPException(404, "没有这个排队消息")
        if entry.get("account_id"):
            proc = entry.get("worker_proc")
            if proc is not None and proc.returncode is None:
                # Killing the worker ends its stream; the send task
                # then observes the settled entry and exits.  The
                # task itself is only cancelled while it is still
                # queued (no worker yet), so a settle already in
                # flight is never interrupted mid-save.
                with suppress(ProcessLookupError):
                    proc.kill()
            else:
                task = entry.get("worker_task")
                if task is not None and not task.done():
                    task.cancel()
        websocket = self.connections.get(entry["muse_id"])
        if not entry.get("account_id") and entry["dispatched"] \
                and websocket is not None:
            frame = {"type": "cancel", "session": sid, "id": pid}
            channel_id = (self.sessions.get(sid) or {}).get("channel_id")
            if channel_id:
                frame["channel_id"] = channel_id
            try:
                async with self.send_lock:
                    await websocket.send_json(frame)
            except Exception:
                self._connection_lost(entry["muse_id"], websocket)
        # Settle now; the daemon's confirming error frame (if any)
        # finds no pending entry and stays quiet via settled_ids.
        self.settled_ids.append(pid)
        del self.settled_ids[:-200]
        await self._settle_entry(entry, error="已取消", cancelled=True)
        return {"cancelled": True, "id": pid}

    async def ask(self, sid, text, timeout):
        """Send one message and return the chat's reply once its turn ends.

        The session's Muse may be offline: the prompt queues and the wait
        covers it coming back within ``timeout``.
        """
        row = self.sessions.get(sid)
        if row is None or row.get("archived"):
            raise HTTPException(404, "没有这个 Muse 对话（可能已归档）")
        if sid in self.running_sids:
            raise HTTPException(409, "这个 Muse 对话正在运行，稍后再问")
        waiter = asyncio.get_running_loop().create_future()
        # A reply that lands after the timeout must not log as unretrieved.
        waiter.add_done_callback(
            lambda done: None if done.cancelled() else done.exception())
        await self.submit(sid, text, source="relay", waiter=waiter)
        try:
            return await asyncio.wait_for(asyncio.shield(waiter), timeout)
        except asyncio.TimeoutError as exc:
            raise TimeoutError("Muse 对话没有在限定时间内答完") from exc

    def from_worker(self, coroutine, timeout):
        """Run one of this plugin's coroutines from a worker thread and wait for it."""
        try:
            asyncio.get_running_loop()
        except RuntimeError:
            if self.loop is not None:
                return asyncio.run_coroutine_threadsafe(coroutine, self.loop).result(timeout)
        coroutine.close()
        raise HTTPException(503, "Muse 还没有就绪，请稍后重试")

    # -- core adaptations (share / handoff read the same store) -------------
    def session_info(self, sid):
        row = self.sessions.get(sid)
        if row is None or row.get("archived"):
            return None
        return {"id": "muse:" + sid, "provider": "muse", "command": "muse",
                "title": row["title"], "session_id": sid,
                "channel_id": row.get("channel_id"),
                "muse_id": row["muse_id"],
                "muse_name": self._row_name(row),
                "mode": self._row_mode(row),
                "account_id": row.get("account_id"),
                "remote_chat_id": row.get("remote_chat_id"),
                "active": sid in self.running_sids,
                "capabilities": self._caps_for_row(row),
                "model": self._model_for_row(row)}

    def transcript(self, sid, limit=300):
        """Share/handoff snapshot: the message store in transcript shape."""
        info = self.session_info(sid)
        if info is None:
            return None
        rows = self._snapshot_frame(sid)["messages"][-max(1, limit):]
        return {"provider": "muse", "session_id": sid,
                "messages": [{"id": m.get("id") or str(m["seq"]),
                              "role": m["role"],
                              "text": strip_widget_tokens(
                                  m.get("text") or ""),
                              "timestamp": m.get("at"),
                              **({"remote_id": m["remote_id"]}
                                 if m.get("remote_id") else {}),
                              **({"widgets": m["widgets"]}
                                 if m.get("widgets") else {}),
                              **({"attachments": m["attachments"]}
                                 if m.get("attachments") else {}),
                              **({"remote_files": m["remote_files"]}
                                 if m.get("remote_files") else {})}
                             for m in rows],
                "mtime": rows[-1]["at"] if rows else 0,
                "waiting": self._session_state(sid)[0] in ("running", "waiting_approval"),
                "state": self._session_state(sid)[0],
                "state_label": self._session_state(sid)[1]}

    def relay_target(self, ref):
        """(transport, session, pane, host) for a relay addressed to ``muse:<session>``. Runs on a worker."""
        sid = ref[5:]
        if not self.enabled() or not self.configured() or not SID.fullmatch(sid):
            raise HTTPException(404, "没有这个 Muse 对话")
        row = self.sessions.get(sid)
        if row is None or row.get("archived"):
            raise HTTPException(404, "没有这个 Muse 对话（可能已归档）")
        name = self._row_name(row)
        pane = dict(id=ref, provider="muse", command="muse", title=row["title"],
                    active=sid in self.running_sids,
                    channel_id=row.get("channel_id"),
                    mode=self._row_mode(row),
                    account_id=row.get("account_id"),
                    muse_id=row["muse_id"], muse_name=name)
        return self.courier, sid, pane, name

    async def _numbers(self, refs):
        """home_store numbers, cached: hosts decoration must not do IO per read."""
        missing = [ref for ref in refs if ref not in self.numbers_cache]
        if missing and self.numbers is not None:
            found = await asyncio.to_thread(self.numbers, missing)
            self.numbers_cache.update(found)
        return {ref: self.numbers_cache[ref] for ref in refs
                if ref in self.numbers_cache}

    async def peers(self):
        """The chats as relay peers, from the directory already in memory."""
        if not self.enabled() or not self.configured():
            return []
        rows = self._visible()
        numbers = await self._numbers(["muse:" + r["id"] for r in rows])
        peers = []
        for row in rows:
            number = numbers.get("muse:" + row["id"])
            if not number:
                continue
            name = self._row_name(row)
            title = row["title"] if row["title"] == name else "%s · %s" % (name, row["title"])
            peers.append(dict(
                id="muse:" + row["id"], number=number, handle="#%s" % number,
                host_name=name, target=name, provider="muse",
                channel_id=row.get("channel_id"),
                mode=self._row_mode(row),
                account_id=row.get("account_id"),
                muse_id=row["muse_id"], muse_name=name,
                status=("offline" if not self._row_online(row) else
                        "working" if row["id"] in self.running_sids else "idle"),
                path="", title=title))
        return peers

    async def with_chat_sessions(self, snapshot):
        """Decorate the owner-facing directory only: one chat_hosts row
        per headless account (``muse-account:<id>``, icon ``muse``)
        holding main/side chats plus bound virtual sessions, appended
        after any row dsh already added.  Pure memory after the first
        number lookup; the read also drives the throttled background
        account sync and resumes any account queue left by a restart.
        """
        if not self.enabled() or not self.configured():
            return snapshot
        self._maybe_background_sync()
        self._resume_account_queue()
        rows = self._visible()
        numbers = await self._numbers(["muse:" + r["id"] for r in rows])
        account_ids = []
        for account in self.accounts.list():
            account_ids.append(account["id"])
        for row in rows:
            if self._is_account(row) \
                    and row["account_id"] not in account_ids:
                account_ids.append(row["account_id"])
        account_hosts = []
        for account_id in account_ids:
            account = self.accounts.get(account_id)
            sessions_rows = [r for r in rows if self._is_account(r)
                             and r["account_id"] == account_id]
            if not sessions_rows and not (
                    account and account["enabled"]
                    and account["headless_enabled"]):
                continue
            name = self._account_name(
                account_id, sessions_rows[0] if sessions_rows else None)
            state = self.account_sync.get(account_id) or {}
            sessions = [dict(id="muse:" + r["id"], session="muse",
                             title=r["title"], command="muse",
                             **({"number": numbers["muse:" + r["id"]]}
                                if numbers.get("muse:" + r["id"]) else {}),
                             provider="muse", target=name, path="",
                             workspace=name,
                             workspace_id="muse-account:" + account_id,
                             channel_id=None,
                             muse_id=r["muse_id"], muse_name=name,
                             mode="account", account_id=account_id,
                             group_kind=("main" if r.get("remote_kind") == "main"
                                         else "side"),
                             group_label=("主聊" if r.get("remote_kind") == "main"
                                          else "Side Chat"),
                             remote_chat_id=r.get("remote_chat_id"),
                             remote_updated_at=r.get(
                                 "remote_updated_at"),
                             remote_order=(r.get("remote_order")
                                           if isinstance(
                                               r.get("remote_order"),
                                               int) else None),
                             read_only=bool(r.get("remote_read_only")),
                             read_only_reason=r.get(
                                 "remote_read_only_reason"),
                             active=r["id"] in self.running_sids,
                             managed=True,
                             capabilities=self._caps_for_row(r),
                             model=self._model_for_row(r))
                        # Official-client order is the truth:
                        # main pinned, then the upstream list
                        # position (remote_order) exactly as the
                        # web client shows it; the last-used
                        # stamp only breaks ties / orders rows
                        # that have no upstream position yet.
                        for r in sorted(sessions_rows, key=lambda r: (
                            r.get("remote_kind") != "main",
                            0 if isinstance(r.get("remote_order"),
                                            int) else 1,
                            r.get("remote_order")
                            if isinstance(r.get("remote_order"), int)
                            else 0,
                            -(r.get("remote_updated_at") or 0),
                            -(r.get("created") or 0)))]
            bound_muse = (account or {}).get("muse_id")
            if bound_muse:
                sessions.extend(
                    dict(id="muse:" + r["id"], session="muse",
                         title=r["title"], command="muse",
                         **({"number": numbers["muse:" + r["id"]]}
                            if numbers.get("muse:" + r["id"]) else {}),
                         provider="muse", target=name, path="",
                         workspace=name,
                         workspace_id="muse-account:" + account_id,
                         channel_id=None, muse_id=bound_muse,
                         muse_name=name, mode="virtual",
                         account_id=account_id, group_kind="direct",
                         group_label="直连模式",
                         active=r["id"] in self.running_sids,
                         managed=True,
                         capabilities=self._caps_for(bound_muse),
                         model=self._model_for(bound_muse))
                    for r in rows if r["muse_id"] == bound_muse
                    and not self._is_account(r)
                    and self._row_mode(r) == "virtual"
                    and not r.get("channel_id"))
            account_hosts.append(dict(
                id="muse-account:" + account_id, name=name, kind="chat",
                icon="muse", account_id=account_id, mode="account",
                status="online" if self._account_online(account_id)
                else "offline",
                last_sync_at=state.get("last_ok"),
                sync_error=state.get("error"),
                panes=[], chat_sessions=sessions))
        account_hosts.sort(key=lambda h: (h["name"], h["account_id"]))
        # Legacy daemon-registered groups are gone (0.184): virtual
        # sessions surface only under their bound account's
        # 直连模式.  Daemon link, delegation, files, offline queue
        # and the sessions API are untouched.
        hosts = [h for h in (snapshot.get("chat_hosts") or [])
                 if h.get("id") != "muse"
                 and not str(h.get("id", "")).startswith("muse:")
                 and not str(h.get("id", "")).startswith("muse-account:")]
        hosts.extend(account_hosts)
        return dict(snapshot, chat_hosts=hosts)

    # -- the daemon links ------------------------------------------------------
    async def _link(self, websocket):
        if not self.enabled():
            await websocket.close(code=4404)
            return
        if not self.configured():
            # WebSocket has no HTTP status once upgraded; 4503 is this
            # codebase's "not configured / unavailable" close (cf. fed socket).
            await websocket.close(code=4503)
            return
        provided = websocket.headers.get("x-muse-link-token", "")
        if not self._token_known(provided):
            await websocket.close(code=4401)
            return
        await websocket.accept()
        self.loop = asyncio.get_running_loop()
        try:
            hello = await asyncio.wait_for(websocket.receive_json(), 10)
        except Exception:
            with suppress(Exception):
                await websocket.close(code=4400)
            return
        if not isinstance(hello, dict) or hello.get("type") != "hello":
            with suppress(Exception):
                await websocket.close(code=4400)
            return
        muse_id = hello.get("muse_id") or DEFAULT_MUSE
        if not isinstance(muse_id, str) or not MUSE_ID.fullmatch(muse_id):
            with suppress(Exception):
                await websocket.close(code=4400)
            return
        if not self._token_authorized(muse_id, provided):
            with suppress(Exception):
                await websocket.close(code=4401)
            return
        name = str(hello.get("name") or hello.get("agent") or "")[:TITLE_MAX]
        if scopes_invalid(hello.get("scopes")):
            with suppress(Exception):
                await websocket.send_json(
                    {"type": "error", "code": "scope_invalid",
                     "detail": "hello.scopes must name scopes drawn from "
                               + "/".join(SCOPE_KEYS)})
                await websocket.close(code=4403)
            return
        if clean_scopes(hello.get("scopes")) is None:
            source = self._scopes_source(muse_id)
            if source == "undeclared":
                # Default-deny: new registrations must declare scopes.
                with suppress(Exception):
                    await websocket.send_json(
                        {"type": "error", "code": "scope_required",
                         "detail": "hello.scopes is required for a new "
                                   "Muse registration (declare any of "
                                   + "/".join(SCOPE_KEYS) + ")"})
                    await websocket.close(code=4403)
                return
            if source == "legacy_default_open":
                self.log.warning(
                    "muse: legacy_default_open muse_id=%s scopes=all "
                    "(declare hello.scopes or PUT scope overrides "
                    "to tighten)", muse_id)
                self._audit("legacy_default_open", muse_id=muse_id,
                            detail={"scopes": self._scopes_for(muse_id)},
                            actor="daemon")
        adopted_main = muse_id not in self.links.keys and self._adopt_default_sessions(muse_id)
        registry = self._ensure_muse(muse_id, name or None,
                                     hello.get("capabilities"),
                                     chat_caps=hello.get("chat_capabilities"),
                                     model=hello.get("model"),
                                     scopes=hello.get("scopes"))
        registry["last_seen"] = time.time()
        default_sid = self._default_sid(muse_id)
        if not adopted_main and default_sid not in self.sessions:
            title = registry["name"] if muse_id != DEFAULT_MUSE else MAIN_TITLE
            self._create_session(default_sid, title, muse_id)
        # Side-chat channels (absent from an old daemon's hello: no-op).
        # Bound sessions exist before the queued prompts dispatch below,
        # and the binding is durable before hello_ok, not just debounced.
        if self._register_channels(muse_id, hello.get("channels")):
            try:
                await self.save_now()
            except OSError:
                self.log.warning("muse: could not persist channels",
                                 exc_info=True)
        if not self._token_authorized(muse_id,provided):
            await websocket.close(code=4401)
            return
        previous = self.connections.get(muse_id)
        self.links.offline(muse_id)
        self.connections[muse_id] = websocket
        declared = hello.get("chat_capabilities")
        self.file_caps[muse_id] = bool(
            isinstance(declared, dict) and declared.get("files"))
        registry["online"] = True
        if previous is not None and previous is not websocket:
            # A channel.create sent on the replaced link will never be
            # answered by the new one; settle its waiter now (503).
            # Pending file ops on the old link settle the same way.
            self._fail_channel_waiters(muse_id, previous)
            self._fail_file_waiters(muse_id, previous)
            with suppress(Exception):
                await previous.close(code=4409)
        try:
            queued = [e for e in self.queue
                      if e["muse_id"] == muse_id
                      and not e.get("account_id")]
            async with self.send_lock:
                await websocket.send_json({
                    "type": "hello_ok", "queued": len(queued),
                    "heartbeat_timeout_s": self._heartbeat_timeout(),
                    "scopes": self._scopes_for(muse_id),
                    "scopes_source": self._scopes_source(muse_id)})
            if self.connections.get(muse_id) is not websocket:
                return
            self.links.connected(muse_id, hello, websocket)
            self.publish_event({"type": "muse.online", "muse_id": muse_id,
                                "name": registry["name"],
                                "scopes": self._scopes_for(muse_id),
                                "capabilities": registry["capabilities"]})
            self.schedule_save()
            for entry in queued:
                if entry["id"] in self.pending and not await self._dispatch(entry):
                    break
            for row in self._visible():
                if row["muse_id"] == muse_id \
                        and not self._is_account(row):
                    self.publish_state(row["id"])
            watchdog = asyncio.get_running_loop().call_later(
                self._heartbeat_timeout(),
                lambda: asyncio.ensure_future(
                    self._heartbeat_watchdog(muse_id, websocket)))
            try:
                while True:
                    frame = await websocket.receive_json()
                    if isinstance(frame, dict):
                        await self._frame(muse_id, websocket, frame)
                        watchdog.cancel()
                        watchdog = asyncio.get_running_loop().call_later(
                            self._heartbeat_timeout(),
                            lambda: asyncio.ensure_future(
                                self._heartbeat_watchdog(muse_id, websocket)))
            finally:
                watchdog.cancel()
        except WebSocketDisconnect:
            pass
        except Exception:
            self.log.warning("muse: link for %s ended with error", muse_id,
                             exc_info=True)
        finally:
            self._connection_lost(muse_id, websocket)

    async def _heartbeat_watchdog(self, muse_id, websocket):
        """Half-open judgement for one link, fired by a loop timer.

        No frame (ping included) inside the heartbeat window means
        the daemon is gone even though TCP never said so: close 4408
        and mark offline through the same path a clean disconnect
        takes. A timer handle (cancelled/rearmed per frame and on
        disconnect) rather than a task, so teardown never waits out
        the heartbeat window.
        """
        if self.connections.get(muse_id) is not websocket:
            return
        if self._is_online(muse_id):
            return  # a frame landed after the timer was armed
        self.log.warning(
            "muse: heartbeat timeout for %s, marking offline", muse_id)
        self._connection_lost(muse_id, websocket,
                              reason="heartbeat_timeout")
        with suppress(Exception):
            await websocket.close(code=4408)

    def _connection_lost(self, muse_id, websocket, reason="disconnect"):
        if self.connections.get(muse_id) is not websocket:
            return  # a newer link for this Muse already replaced this one
        del self.connections[muse_id]
        self.links.offline(muse_id)
        self.file_caps.pop(muse_id, None)
        self._fail_channel_waiters(muse_id, websocket)
        self._fail_file_waiters(muse_id, websocket)
        registry = self.muses.get(muse_id)
        if registry is not None:
            registry["online"] = False
            if reason != "heartbeat_timeout":
                # On heartbeat expiry last_seen is the evidence (when
                # the daemon was last actually heard from); keep it.
                registry["last_seen"] = time.time()
        rows = [r for r in self.sessions.values()
                if r["muse_id"] == muse_id and not self._is_account(r)]
        for row in rows:
            self.daemon_running.discard(row["id"])
            self.running_sids.discard(row["id"])
        for entry in self.queue:
            if entry["muse_id"] == muse_id \
                    and not entry.get("account_id"):
                entry["dispatched"] = False
                entry.pop("_sent_to", None)
                entry["status"] = "queued"
        self.publish_event({"type": "muse.offline", "muse_id": muse_id,
                            "name": self._muse_name(muse_id),
                            "reason": reason,
                            "last_seen": registry["last_seen"] if registry else time.time()})
        for row in rows:
            if not row.get("archived"):
                self.publish_state(row["id"])
        self.schedule_save()

    async def _frame_error(self, websocket, code, frame, detail=""):
        """Answer a rejected daemon frame instead of dropping it silently.

        The error goes only to the offending link and carries the
        frame's own session/id/request_id so the daemon can correlate
        and log it; acceptance checks can assert the code.
        """
        reply = {"type": "error", "code": code,
                 "error": detail or code}
        for key in ("session", "id", "request_id", "channel_id"):
            if isinstance(frame.get(key), str):
                reply[key] = frame[key]
        with suppress(Exception):
            async with self.send_lock:
                await websocket.send_json(reply)

    async def _frame(self, muse_id, websocket, frame):
        if self.connections.get(muse_id) is not websocket or not self.enabled():
            return
        kind = frame.get("type")
        registry = self.muses.get(muse_id)
        if registry is not None:
            registry["last_seen"] = time.time()
        if kind == "ping":
            with suppress(Exception):
                async with self.send_lock:
                    await websocket.send_json({"type": "pong"})
            return
        if kind == "ack":
            entry = self.pending.get(frame.get("id"))
            if entry is None:
                if frame.get("id") not in self.settled_ids:
                    await self._frame_error(websocket, "unknown_prompt",
                                            frame)
            elif entry["muse_id"] != muse_id:
                await self._frame_error(websocket, "cross_muse_frame",
                                        frame)
            elif entry["status"] != "sent":
                entry["status"] = "sent"
                self.schedule_save()
            return
        if kind == "channels":
            registered = self._register_channels(muse_id,
                                                 frame.get("channels"))
            self.links.online(muse_id,frame.get("channels"))
            self.publish_event({"type": "muse.channels",
                                "muse_id": muse_id,
                                "channels": [dict(c) for c in registered]})
            if registered:
                try:
                    await self.save_now()
                except OSError:
                    self.log.warning("muse: could not persist channels",
                                     exc_info=True)
            return
        if kind == "channel.created":
            if not self._channel_created(muse_id, frame):
                await self._frame_error(websocket, "cross_muse_frame",
                                        frame)
            return
        if kind == "channel.error":
            if not self._channel_error(muse_id, frame):
                await self._frame_error(websocket, "cross_muse_frame",
                                        frame)
            return
        if kind == "message":
            if not self._channel_message(muse_id, frame):
                await self._frame_error(websocket, "cross_muse_frame",
                                        frame)
            return
        if kind in ("file.result", "file.chunk"):
            # Correlated by request_id alone (the frames carry no
            # session); the waiter check inside is the strict part.
            if not self._file_daemon_frame(muse_id, websocket, frame):
                await self._frame_error(websocket, "cross_muse_frame",
                                        frame)
            return
        if kind not in ("state", "delta", "done", "error"):
            await self._frame_error(websocket, "unknown_frame_type",
                                    frame)
            return
        sid = frame.get("session")
        row = self.sessions.get(sid) if isinstance(sid, str) else None
        if row is None:
            await self._frame_error(websocket, "unknown_session", frame)
            return
        if row["muse_id"] != muse_id or self._is_account(row):
            # A Muse only speaks for its own sessions (account rows
            # settle via the server worker, never a daemon); say so on
            # the wire instead of dropping the frame silently.
            await self._frame_error(websocket, "cross_muse_frame", frame)
            return
        # Channel binding is strict both ways: a bound session's
        # state/delta/done/error must carry its channel_id (an old
        # daemon never receives a channel prompt, so a missing one is
        # a crossed frame, not a legacy one), and an ordinary
        # session's frames must not carry one at all.
        if frame.get("channel_id") != row.get("channel_id"):
            await self._frame_error(websocket, "channel_mismatch", frame)
            return
        if kind == "state":
            if frame.get("running"):
                self.daemon_running.add(sid)
            else:
                self.daemon_running.discard(sid)
            label = frame.get("label")
            self.labels[sid] = str(label)[:200] if label else ""
            self._refresh_running(sid)
            self.publish_state(sid)
            self.schedule_save()
        elif kind == "delta":
            entry = self.pending.get(frame.get("id"))
            text = frame.get("text")
            if entry is None or entry["session"] != sid \
                    or not isinstance(text, str):
                await self._frame_error(websocket, "unknown_prompt",
                                        frame)
                return
            room = REPLY_MAX - len(entry["accumulated"])
            if room > 0:
                entry["accumulated"] += text[:room]
            self.publish(sid, {"type": "delta", "id": entry["id"], "text": text})
            self.publish_event({"type": "message.delta", "session": sid,
                                "channel_id": row.get("channel_id"),
                                "muse_id": muse_id,
                                "muse_name": self._row_name(row),
                                "mode": self._row_mode(row),
                                "account_id": row.get("account_id"),
                                "id": entry["id"], "text": text[:500],
                                "text_length": len(text)})
        elif kind in ("done", "error"):
            entry = self.pending.get(frame.get("id"))
            if entry is None or entry["session"] != sid:
                # A duplicate settle after a local cancel is expected
                # and stays quiet; anything else gets an error code.
                if frame.get("id") not in self.settled_ids:
                    await self._frame_error(websocket, "unknown_prompt",
                                            frame)
                return
            if kind == "done":
                text = frame.get("text")
                final = text if isinstance(text, str) \
                    else entry["accumulated"]
                # Agent attachments: only ids stored under this session
                # with matching size/sha256 are mounted; anything else
                # is dropped with a visible notice, never silently.
                accepted, rejected = self._done_attachments(
                    sid, frame.get("attachments"))
                await self._settle_entry(
                    entry,
                    final_text=self._with_rejected_notice(final, rejected),
                    notify=True, attachments=accepted or None,
                    save_now=False)
            else:
                error = str(frame.get("error") or "Muse 出错")[:2000]
                await self._settle_entry(entry, error=error, notify=True,
                                         save_now=False)

    def _channel_created(self, muse_id, frame):
        channel_id = frame.get("channel_id")
        if not isinstance(channel_id, str) or not SID.fullmatch(channel_id):
            return False
        waiter = self.channel_waiters.get(frame.get("request_id"))
        title = str(frame.get("title") or "").strip()[:TITLE_MAX]
        if not title and waiter is not None and waiter["muse_id"] == muse_id:
            title = waiter["title"]
        # Register even with no waiter (the wait timed out, or the daemon
        # created it unasked): the channel exists either way.
        self._register_channels(muse_id, [{
            "channel_id": channel_id,
            "kind": frame.get("kind") or "side_chat",
            "title": title}])
        row = self._ensure_channel_session(muse_id, channel_id, title)
        self.schedule_save()
        if waiter is None or waiter["muse_id"] != muse_id:
            # Registered above either way; never settle another
            # Muse's create wait. No waiter at all is the timed-out
            # case (accepted), a foreign waiter is a crossed frame.
            return waiter is None
        self.channel_waiters.pop(frame.get("request_id"), None)
        future = waiter["future"]
        if not future.done():
            future.set_result({"channel_id": channel_id,
                               "session": row["id"],
                               "title": title or row["title"]})
        return True

    def _channel_error(self, muse_id, frame):
        waiter = self.channel_waiters.get(frame.get("request_id"))
        if waiter is None or waiter["muse_id"] != muse_id:
            return False
        self.channel_waiters.pop(frame.get("request_id"), None)
        future = waiter["future"]
        if not future.done():
            error = str(frame.get("error") or "创建通道失败")[:2000]
            future.set_exception(HTTPException(502, error))
        return True

    def _channel_message(self, muse_id, frame):
        """A side chat speaking first: append an assistant message.

        The channel must be this Muse's (registered, or already bound to
        a session); an explicit session must be this Muse's and bound to
        that channel. Deduped by message id within the session.
        """
        channel_id = frame.get("channel_id")
        text = frame.get("text")
        message_id = frame.get("id")
        if not isinstance(channel_id, str) or not SID.fullmatch(channel_id):
            return False
        # Attachment-only messages are allowed, like attachment prompts.
        if not isinstance(text, str) or (not text.strip() and not (
                isinstance(frame.get("attachments"), list)
                and frame["attachments"])):
            return False
        if not isinstance(message_id, str) or not message_id:
            return False
        message_id = message_id[:256]
        if not self._channel_known(muse_id, channel_id):
            return False
        sid = frame.get("session")
        if sid is not None:
            row = self.sessions.get(sid) if isinstance(sid, str) else None
            if row is None or row["muse_id"] != muse_id \
                    or row.get("channel_id") != channel_id \
                    or row.get("archived"):
                return False
        else:
            row = self._ensure_channel_session(muse_id, channel_id)
            sid = row["id"]
        if any(m.get("id") == message_id
               for m in self.messages.get(sid, [])):
            return True  # duplicate delivery, already stored
        # Same store validation as a done frame's attachments.
        accepted, rejected = self._done_attachments(
            sid, frame.get("attachments"))
        message = {"seq": self._alloc_seq(sid), "role": "assistant",
                   "text": self._with_rejected_notice(text, rejected),
                   "at": time.time(), "id": message_id}
        if accepted:
            message["attachments"] = accepted
        self._append_message(sid, message)
        self.publish(sid, {"type": "message", "message": message})
        self.publish_event({"type": "message.done", "session": sid,
                            "muse_id": muse_id,
                            "muse_name": self._muse_name(muse_id),
                            "channel_id": channel_id,
                            "id": message_id, "seq": message["seq"],
                            "text": message["text"][:500],
                            "text_length": len(message["text"]),
                            **({"attachments": accepted}
                               if accepted else {})})
        self.schedule_save()
        return True
