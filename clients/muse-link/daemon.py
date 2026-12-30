#!/usr/bin/env python3
"""Muse link daemon: resident bridge between TmuxWeb server and local Muse.

Pure-stdlib WebSocket client (no third-party `websockets` in the sandbox):
handshake + frame codec + ping/pong + fragmentation, optionally tunnelled
through an HTTP CONNECT proxy (HTTPS_PROXY / HTTP_PROXY).

Wire contract (JSON text frames, discriminated by "type"):
  daemon -> server:
    hello {agent, version:1, muse_id, name, capabilities:["chat","relay"],
           channels:[{channel_id, kind, title}]}
    ack   {id[, channel_id]}
    state {session, running, label[, channel_id]}
    delta {session, id, text[, channel_id]}
    done  {session, id, text[, channel_id][, attachments:[meta]]}
    error {session, id, error[, channel_id]}
    channels {channels:[{channel_id, kind, title}]}   (registry hot reload)
    channel.created {request_id, channel_id, title}
    channel.error   {request_id, error}
    message {channel_id, session, id, text[, attachments:[meta]]}
            (agent-initiated, via send/)
    file.result {request_id, ok, data[, error:{code, message}]}
    file.chunk  {request_id, offset, data:base64}   (download data)
    ping  {}
  server -> daemon:
    hello_ok {queued}
    prompt   {session, id, text, source, caller[, channel_id]
              [, attachments:[{id, name, mime, size, sha256}]]}
    cancel   {id}
    channel.create {request_id, title}
    file.op {request_id, session, op, path[, channel_id][, name]
             [, recursive][, hidden][, size][, sha256]}
    file.chunk {request_id, offset, data:base64}    (upload data)
    pong     {}

Session files (cap files=True): file.op list/stat/rename/delete/
mkdir/download/upload_begin/upload_commit/upload_abort against a
per-session file root -- channels/<cid>/files for a frame carrying
channel_id (unknown/pooled channel fails closed, error code
forbidden), sessions/<safe_stem(session)>/files under the daemon
home otherwise; the root is created 0700 on first use. Paths are
relative and jailed to the root (absolute paths, `..` segments and
symlinks resolving outside the root are rejected). Download sends
256 KiB file.chunk frames then file.result{data:{size, sha256,
name, mime}}; upload is upload_begin -> file.chunk frames ->
upload_commit{sha256} (atomic rename into place, overwriting a
same-name file). Single files are capped at 32 MiB both ways.

Attachments (cap attachments=True): at most 8 per
message, each at most 32 MiB, moved over plain HTTP beside the WS
connection (same proxy path, X-Muse-Link-Token header). Inbound, the
daemon GETs {http_base}/api/muse/link/attachments/{session}/{id} for
each prompt attachment, verifies size+sha256, and lands the files
under attachments/<job_id>/ (channels/<cid>/attachments/<job_id>/ for
channel jobs) before writing the inbox record, which then carries
attachments:[{name, mime, size, sha256, path}] with absolute paths.
Any failure rejects the whole job with `error` and writes no inbox
(fail-closed). Outbound, a done/send JSON `attachments` list of local
paths is PUT to .../attachments/{session}/{aid}?name=<basename> with
aid a fresh uuid4; the done/message frame then carries the meta list.
Per-file outbound failures never block the text: the file is skipped
and a failure note is appended to the reply text. http_base is derived
from the WS URL (ws->http, wss->https, /api/muse/link/ws suffix -- or
the legacy /api/muse/link -- stripped).

Side-chat channels: one daemon multiplexes the default (main chat)
channel plus any channels registered in home/channels.json
({"version":1,"channels":{<id>:{kind:"side_chat",chat_id,title,hook_id,
state?:"pooled"|"active",title_synced?,created_by_request?}}}).
chat_id is local-only and never appears in any frame (it is not even
retained in memory). A prompt without channel_id takes the legacy
main-chat path unchanged; a prompt naming an unknown or still-pooled
channel fails closed with `error` and lands in no inbox. Channel jobs
carry channel_id on ack/state/delta/done/error; main-chat jobs do not.

Channel creation is served from a pre-created pool: the local agent
keeps `state:"pooled"` side chats registered ahead of time (never
advertised in hello/channels), and channel.create is completed by the
daemon alone -- it atomically claims one pooled channel (state ->
active, title/created_by_request set, title_synced=false, all other
registry fields preserved), then sends `channels` + `channel.created`
with no agent round-trip. An empty pool queues the request durably
under control/queue/ (no error frame) until replenishment lands, and
the daemon asks the agent to refill the pool asynchronously via
control/inbox/replenish-<epoch>.json (delayed, or immediately when a
create is queued). The agent's only remaining creation duties are
that async replenishment and renaming the claimed side chat
(title_synced=false marks it pending).

File bridge under MUSE_LINK_HOME (default ~/workspace/muse-link):
  inbox/<id>.json    prompt, written atomically by the daemon
  outbox/<id>.delta  agent appends streaming text; daemon forwards increments
  outbox/<id>.done   agent writes final full text (atomically); daemon sends
                     `done`, state running=false, then cleans up all files
  outbox/<id>.error  agent writes error message; same finalisation via `error`
  attachments/<job_id>/<name>   inbound prompt attachments (main chat);
                     channels/<cid>/attachments/<job_id>/<name> for
                     channel jobs; kept after the job finishes
  outbox/<id>.done   may instead be a JSON envelope
                     {text, attachments:[path, ...]} (absolute paths,
                     or relative to the daemon home / channel dir)
  channels/<cid>/{inbox,outbox,sessions}/   same bridge per channel;
                     outbox/send/<msg>.json {session?, id?, text,
                     attachments?} is an agent-initiated message
                     forwarded as `message`
  channels/<cid>/files/   session file root for channel sessions
  sessions/<sid>/files/   session file root for virtual/main-chat
                     sessions (<sid> = safe_stem(session id)); the
                     agent drops deliverables here for the user to
                     browse/download in TmuxWeb
  control/queue/<request>.json   channel.create requests waiting for a
                     pooled channel (daemon-owned, survives restarts)
  control/inbox/replenish-<epoch>.json   async pool-refill request for
                     the local control plane {type:"replenish",pooled,
                     target,needed,requested_at}
  control/outbox/<request>.done|.error   legacy control-plane answers
                     for in-flight pre-pool creates; still forwarded
                     as channel.created / channel.error

Config (env):
  MUSE_LINK_URL    default wss://tmux.122990.xyz/api/muse/link
  MUSE_LINK_TOKEN  else read ~/.muse-link-token; never logged
  MUSE_LINK_HOME   default ~/workspace/muse-link
  MUSE_LINK_AGENT  default "muse"
  MUSE_LINK_ID     else read ~/.muse-link-id, generating+persisting one
                   (uuid4) on first run; each Muse registers its own id
  MUSE_LINK_NAME   default "巨妍" (display name in hello)
  MUSE_LINK_POOL_TARGET  pre-created pooled channels to keep ready
                   (default 3; 0 disables replenishment requests)
  MUSE_LINK_REPLENISH_DELAY_SECS  pool below target this long before a
                   refill request is written (default 120; a queued
                   create triggers one immediately)
  HTTPS_PROXY / HTTP_PROXY / NO_PROXY honoured for the CONNECT tunnel
                   and for attachment HTTP transfer (same proxy path)
  MUSE_HEADLESS_ENABLED  "1" enables the headless Noise worker backend
                   for side-chat channels (default OFF: hook path).
                   A pre-send worker failure falls back to the hook
                   inbox; once sent, never (no double-send).
  MUSE_HEADLESS_ACCOUNT_ID  plugin account id to fetch the credential
                   for (per-channel `account_id` in channels.json
                   wins); else MUSE_HEADLESS_ACCOUNT_FILE points at
                   a local 0600 credential JSON.
  MUSE_HEADLESS_WORKER  worker command (default: node
                   headless/worker.mjs beside this file)
  MUSE_HEADLESS_TIMEOUT_SECS  reply capture timeout (default 600)
"""

from __future__ import annotations

import base64
import codecs
import errno
import fcntl
import hashlib
import json
import logging
import logging.handlers
import mimetypes
import os
import queue
import random
import re
import shutil
import subprocess
import signal
import socket
import stat as statmod
import ssl
import struct
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from dataclasses import dataclass, field
from pathlib import Path

DEFAULT_URL = "wss://tmux.122990.xyz/api/muse/link"
WS_GUID = "258EAFA5-E914-47DA-95CA-C5AB0DC85B11"
MAX_FRAME_PAYLOAD = 16 * 1024 * 1024
POLL_INTERVAL = 0.2
HEARTBEAT_INTERVAL = 20.0
LIVENESS_TIMEOUT = 70.0  # no inbound frame for this long -> reconnect
BACKOFF_MIN = 1.0
BACKOFF_MAX = 30.0
DEFAULT_NAME = "巨妍"
DEFAULT_POOL_TARGET = 3
DEFAULT_REPLENISH_DELAY_SECS = 120.0
# A replenish request file younger than this suppresses duplicates; an
# older one is deleted and rewritten under a fresh name (the control
# hook dedupes wakes by file stem, so only a new id can wake it again).
REPLENISH_TTL_SECS = 15 * 60.0
# Attachment limits (both directions, mirrored by the server): at most
# 8 files per message, each at most 32 MiB. One HTTP attempt gets 60s;
# a failed transfer is retried once before giving up.
MAX_ATTACHMENTS = 8
MAX_ATTACHMENT_SIZE = 32 * 1024 * 1024
ATTACHMENT_TIMEOUT_SECS = 60.0
ATTACHMENT_ATTEMPTS = 2  # initial try + 1 retry
# Session-file limits (file.op): single file at most 32 MiB either
# way (mirrors attachments), download chunks 256 KiB of raw bytes
# (~341 KiB base64 per frame, far under MAX_FRAME_PAYLOAD), one list
# returns at most 2000 entries. An upload that sees no chunk for
# FILE_UPLOAD_TTL_SECS is aborted by the poll loop (temp removed).
MAX_FILE_SIZE = 32 * 1024 * 1024
FILE_CHUNK_SIZE = 256 * 1024
FILE_LIST_LIMIT = 2000
FILE_UPLOAD_TTL_SECS = 30 * 60.0
CAPABILITIES = ("chat", "relay")
# Four-level delegation scopes declared in hello.scopes; the server
# enforces them and the owner can override per Muse. MUSE_LINK_SCOPES
# is a comma list of the scopes to enable (default: all four).
SCOPE_KEYS = ("chat", "delegate", "delegate_out", "files")
# Unified Chat capabilities (0.130.0): the same isomorphic dict every
# chat surface reports (pane / dsh / muse), so clients gate UI on cap
# fields only, never on id prefixes. This daemon declares what the
# file bridge can actually honour: transcript/translate/share/handoff
# are server-side adaptations over the message store, queue+interrupt
# ride the cancel frame, rename/archive are server session ops.
# attachments is True: the bridge carries files both ways over HTTP
# beside the WS connection (see the module docstring). files is
# True: file.op serves the per-session file root over the WS
# connection itself. model_switch stays False until the bridge can
# carry it -- a cap the daemon does not report renders no button at
# all (fail-closed), never a dead one.
CHAT_CAPABILITIES = {
    "terminal": False,
    "transcript": True,
    "translate": True,
    "share": True,
    "handoff_source": True,
    "handoff_target": True,
    "model_label": True,
    "model_switch": False,
    "attachments": True,
    "files": True,
    "queue": True,
    "interrupt": True,
    "prompt_card": False,
    "rename": True,
    "archive": True,
}

OP_CONTINUATION = 0x0
OP_TEXT = 0x1
OP_BINARY = 0x2
OP_CLOSE = 0x8
OP_PING = 0x9
OP_PONG = 0xA

log = logging.getLogger("muse-link")


# --------------------------------------------------------------------------
# WebSocket frame codec (pure functions / incremental parser, unit-tested)
# --------------------------------------------------------------------------

@dataclass
class Frame:
    fin: bool
    opcode: int
    payload: bytes


def encode_frame(opcode: int, payload: bytes = b"", fin: bool = True,
                 mask_key: bytes | None = None) -> bytes:
    """Encode one frame. mask_key=None -> unmasked (server side);
    clients MUST pass a 4-byte mask key."""
    if opcode >= 0x8 and (not fin or len(payload) > 125):
        raise ValueError("control frames must be unfragmented and <=125 bytes")
    first = (0x80 if fin else 0x00) | opcode
    mask_bit = 0x80 if mask_key is not None else 0x00
    length = len(payload)
    if length < 126:
        header = struct.pack("!BB", first, mask_bit | length)
    elif length <= 0xFFFF:
        header = struct.pack("!BBH", first, mask_bit | 126, length)
    else:
        header = struct.pack("!BBQ", first, mask_bit | 127, length)
    if mask_key is None:
        return header + payload
    if len(mask_key) != 4:
        raise ValueError("mask key must be 4 bytes")
    masked = bytes(b ^ mask_key[i % 4] for i, b in enumerate(payload))
    return header + mask_key + masked


class FrameParser:
    """Incremental parser: feed() raw bytes, get complete frames back."""

    def __init__(self) -> None:
        self._buf = bytearray()

    def feed(self, data: bytes) -> list[Frame]:
        self._buf += data
        frames: list[Frame] = []
        while True:
            frame = self._try_parse()
            if frame is None:
                return frames
            frames.append(frame)

    def _try_parse(self) -> Frame | None:
        buf = self._buf
        if len(buf) < 2:
            return None
        b0, b1 = buf[0], buf[1]
        fin = bool(b0 & 0x80)
        if b0 & 0x70:
            raise ValueError("RSV bits set without negotiated extension")
        opcode = b0 & 0x0F
        masked = bool(b1 & 0x80)
        length = b1 & 0x7F
        offset = 2
        if length == 126:
            if len(buf) < offset + 2:
                return None
            length = struct.unpack("!H", buf[offset:offset + 2])[0]
            offset += 2
        elif length == 127:
            if len(buf) < offset + 8:
                return None
            length = struct.unpack("!Q", buf[offset:offset + 8])[0]
            offset += 8
        if length > MAX_FRAME_PAYLOAD:
            raise ValueError(f"frame payload too large: {length}")
        if opcode >= 0x8 and (not fin or length > 125):
            raise ValueError("invalid control frame")
        mask_key = None
        if masked:
            if len(buf) < offset + 4:
                return None
            mask_key = bytes(buf[offset:offset + 4])
            offset += 4
        if len(buf) < offset + length:
            return None
        payload = bytes(buf[offset:offset + length])
        del buf[:offset + length]
        if mask_key is not None:
            payload = bytes(b ^ mask_key[i % 4] for i, b in enumerate(payload))
        return Frame(fin=fin, opcode=opcode, payload=payload)


class MessageAssembler:
    """Reassembles fragmented data messages; control frames pass through
    (they may legally interleave inside a fragmented message)."""

    def __init__(self) -> None:
        self._frag_opcode: int | None = None
        self._frag_parts: list[bytes] = []

    def feed(self, frame: Frame) -> tuple[str, int, bytes] | None:
        """Returns (kind, opcode, payload); kind in
        message|ping|pong|close, or None if more fragments are needed."""
        op = frame.opcode
        if op == OP_PING:
            return ("ping", op, frame.payload)
        if op == OP_PONG:
            return ("pong", op, frame.payload)
        if op == OP_CLOSE:
            return ("close", op, frame.payload)
        if op in (OP_TEXT, OP_BINARY):
            if self._frag_opcode is not None:
                raise ValueError("new data frame during fragmented message")
            if frame.fin:
                return ("message", op, frame.payload)
            self._frag_opcode = op
            self._frag_parts = [frame.payload]
            return None
        if op == OP_CONTINUATION:
            if self._frag_opcode is None:
                raise ValueError("continuation frame without a start frame")
            self._frag_parts.append(frame.payload)
            if not frame.fin:
                return None
            payload = b"".join(self._frag_parts)
            opcode = self._frag_opcode
            self._frag_opcode = None
            self._frag_parts = []
            return ("message", opcode, payload)
        raise ValueError(f"unknown opcode {op:#x}")


class ConnectionClosed(ConnectionError):
    pass


# --------------------------------------------------------------------------
# WebSocket client connection (proxy CONNECT + TLS + upgrade handshake)
# --------------------------------------------------------------------------

def _proxy_for(url: urllib.parse.ParseResult) -> urllib.parse.ParseResult | None:
    host = (url.hostname or "").lower()
    no_proxy = os.environ.get("NO_PROXY") or os.environ.get("no_proxy") or ""
    for entry in no_proxy.split(","):
        entry = entry.strip().lower()
        if not entry:
            continue
        if entry == "*" or host == entry or host.endswith("." + entry.lstrip(".")):
            return None
    if host in ("localhost", "127.0.0.1", "::1"):
        return None
    # wss/https share the HTTPS proxy, ws/http the HTTP proxy, so the
    # attachment HTTP transfer takes exactly the WS connection's path.
    if url.scheme in ("wss", "https"):
        raw = os.environ.get("HTTPS_PROXY") or os.environ.get("https_proxy")
    else:
        raw = os.environ.get("HTTP_PROXY") or os.environ.get("http_proxy")
    if not raw:
        return None
    if "://" not in raw:
        raw = "http://" + raw
    return urllib.parse.urlparse(raw)


# --------------------------------------------------------------------------
# Attachment HTTP transfer (same proxy path as the WS connection)
# --------------------------------------------------------------------------

class AttachmentError(Exception):
    """Attachment validation/transfer failure; str() is user-facing
    (it lands in an `error` frame or a reply-text failure note) and
    never contains the token."""


def http_base_from_ws_url(url: str) -> str:
    """HTTP base for attachment transfer, derived from the WS URL:
    ws->http, wss->https, and the /api/muse/link/ws path suffix (or
    the legacy /api/muse/link the default URL still uses) stripped,
    keeping any prefix in front of it. Query/fragment are dropped.
    Raises ValueError for a non-ws(s) URL or a missing host."""
    parsed = urllib.parse.urlparse(url)
    if parsed.scheme not in ("ws", "wss"):
        raise ValueError(f"unsupported URL scheme: {parsed.scheme!r}")
    host = parsed.hostname
    if not host:
        raise ValueError("URL has no host")
    scheme = "https" if parsed.scheme == "wss" else "http"
    netloc = f"[{host}]" if ":" in host else host  # IPv6 literal
    if parsed.port:
        netloc += f":{parsed.port}"
    path = (parsed.path or "").rstrip("/")
    for suffix in ("/api/muse/link/ws", "/api/muse/link"):
        if path == suffix:
            path = ""
            break
        if path.endswith(suffix):
            path = path[:-len(suffix)].rstrip("/")
            break
    return urllib.parse.urlunsplit((scheme, netloc, path, "", ""))


def sanitize_attachment_name(name) -> str:
    """Safe on-disk filename for an inbound attachment: basename only
    (both / and \\ separators), rejecting empty/`.`/`..` results and
    any control character. Overlong names are truncated (extension
    kept) to stay inside filesystem limits. Raises ValueError."""
    if not isinstance(name, str):
        raise ValueError("attachment name is not a string")
    if any(ord(ch) < 0x20 or ord(ch) == 0x7F for ch in name):
        raise ValueError("attachment name contains control characters")
    base = name.replace("\\", "/").rsplit("/", 1)[-1]
    if base in ("", ".", ".."):
        raise ValueError("attachment name has no usable basename")
    while len(base.encode("utf-8")) > 200:
        stem, dot, ext = base.rpartition(".")
        if dot and stem:
            base = stem[:-1] + dot + ext
        else:
            base = base[:-1]
        if base in ("", ".", ".."):
            raise ValueError("attachment name has no usable basename")
    return base


def _dedupe_attachment_name(name: str, used: set) -> str:
    """name, or name-1/name-2/... (before the extension) when taken;
    records the result in `used`."""
    if name not in used:
        used.add(name)
        return name
    stem, dot, ext = name.rpartition(".")
    if not (dot and stem):
        stem, dot, ext = name, "", ""
    index = 1
    while True:
        candidate = f"{stem}-{index}{dot}{ext}"
        if candidate not in used:
            used.add(candidate)
            return candidate
        index += 1


def _proxy_opener(url: str) -> urllib.request.OpenerDirector:
    """urllib opener honouring exactly the WS proxy decision for this
    URL (_proxy_for: env proxy + NO_PROXY + localhost bypass). No
    proxy means an explicit empty ProxyHandler, so urllib's own env
    lookup cannot quietly take a different path."""
    parsed = urllib.parse.urlparse(url)
    proxy = _proxy_for(parsed)
    if proxy is None:
        handlers = [urllib.request.ProxyHandler({})]
    else:
        handlers = [urllib.request.ProxyHandler(
            {parsed.scheme: proxy.geturl()})]
    return urllib.request.build_opener(*handlers)


def _http_request(method: str, url: str, token: str,
                  body: bytes | None = None,
                  content_type: str | None = None,
                  timeout: float = ATTACHMENT_TIMEOUT_SECS,
                  max_bytes: int = MAX_ATTACHMENT_SIZE) -> bytes:
    """One HTTP attempt (no retry here; callers retry). Returns the
    response body, capped at max_bytes. Raises AttachmentError."""
    headers = {"X-Muse-Link-Token": token,
               "User-Agent": "muse-link-daemon"}
    if body is not None:
        headers["Content-Type"] = content_type or "application/octet-stream"
        headers["Content-Length"] = str(len(body))
    request = urllib.request.Request(url, data=body, headers=headers,
                                     method=method)
    try:
        with _proxy_opener(url).open(request, timeout=timeout) as resp:
            data = resp.read(max_bytes + 1)
    except urllib.error.HTTPError as exc:
        detail = ""
        try:
            detail = exc.read(512).decode("utf-8", "replace").strip()
        except Exception:  # noqa: BLE001 - detail is best-effort only
            pass
        raise AttachmentError(
            f"HTTP {exc.code}" + (f"：{detail}" if detail else "")
        ) from exc
    except (urllib.error.URLError, OSError) as exc:
        reason = getattr(exc, "reason", None) or exc
        raise AttachmentError(str(reason)) from exc
    if len(data) > max_bytes:
        raise AttachmentError(
            f"响应超过大小上限（{max_bytes} 字节）")
    return data


def _attachment_url(http_base: str, session: str,
                    attachment_id: str) -> str:
    return (f"{http_base.rstrip('/')}/api/muse/link/attachments/"
            f"{urllib.parse.quote(str(session), safe='')}/"
            f"{urllib.parse.quote(str(attachment_id), safe='')}")


def download_attachment(http_base: str, token: str, session: str,
                        attachment_id: str,
                        timeout: float = ATTACHMENT_TIMEOUT_SECS) -> bytes:
    """GET one inbound attachment's raw bytes (single attempt)."""
    return _http_request(
        "GET", _attachment_url(http_base, session, attachment_id),
        token, timeout=timeout, max_bytes=MAX_ATTACHMENT_SIZE)


def upload_attachment(http_base: str, token: str, session: str,
                      attachment_id: str, name: str, data: bytes,
                      mime: str,
                      timeout: float = ATTACHMENT_TIMEOUT_SECS) -> dict:
    """PUT one outbound attachment's raw bytes (single attempt) and
    return the server's meta dict ({} when it returns none / non-JSON;
    the caller assembles the frame meta locally either way)."""
    url = (_attachment_url(http_base, session, attachment_id)
           + "?name=" + urllib.parse.quote(name, safe=""))
    raw = _http_request("PUT", url, token, body=data,
                        content_type=mime, timeout=timeout,
                        max_bytes=1024 * 1024)
    if not raw.strip():
        return {}
    try:
        payload = json.loads(raw.decode("utf-8", "replace"))
    except ValueError:
        return {}
    if not isinstance(payload, dict):
        return {}
    for key in ("attachment", "meta"):
        nested = payload.get(key)
        if isinstance(nested, dict):
            return nested
    return payload


class _BufferedSocket:
    """Socket wrapper keeping bytes read past an HTTP header block."""

    def __init__(self, sock: socket.socket) -> None:
        self.sock = sock
        self.leftover = b""

    def read_until(self, marker: bytes, limit: int = 65536) -> bytes:
        data = self.leftover
        self.leftover = b""
        while marker not in data:
            if len(data) > limit:
                raise ConnectionError("HTTP header block too large")
            chunk = self.sock.recv(4096)
            if not chunk:
                raise ConnectionClosed("connection closed during handshake")
            data += chunk
        head, _, rest = data.partition(marker)
        self.leftover = rest
        return head

    def recv(self, n: int) -> bytes:
        if self.leftover:
            chunk, self.leftover = self.leftover[:n], self.leftover[n:]
            return chunk
        return self.sock.recv(n)


class WSConnection:
    def __init__(self, buffered: _BufferedSocket) -> None:
        self._io = buffered
        self._parser = FrameParser()
        self._assembler = MessageAssembler()
        self._pending: list[tuple[str, int, bytes]] = []
        self._send_lock = threading.Lock()
        self.closed = False
        if buffered.leftover:
            self._feed(buffered.leftover)
            buffered.leftover = b""

    # -- construction ------------------------------------------------------
    @classmethod
    def connect(cls, url: str, token: str, timeout: float = 15.0) -> "WSConnection":
        parsed = urllib.parse.urlparse(url)
        if parsed.scheme not in ("ws", "wss"):
            raise ValueError(f"unsupported URL scheme: {parsed.scheme!r}")
        host = parsed.hostname
        if not host:
            raise ValueError("URL has no host")
        port = parsed.port or (443 if parsed.scheme == "wss" else 80)
        path = parsed.path or "/"
        if parsed.query:
            path += "?" + parsed.query

        proxy = _proxy_for(parsed)
        if proxy is not None:
            proxy_host = proxy.hostname
            proxy_port = proxy.port or 8080
            log.info("connecting via proxy %s:%s to %s:%s",
                     proxy_host, proxy_port, host, port)
            sock = socket.create_connection((proxy_host, proxy_port), timeout)
            io = _BufferedSocket(sock)
            authority = f"{host}:{port}"
            lines = [
                f"CONNECT {authority} HTTP/1.1",
                f"Host: {authority}",
                "Proxy-Connection: keep-alive",
            ]
            if proxy.username:
                creds = urllib.parse.unquote(proxy.username)
                if proxy.password:
                    creds += ":" + urllib.parse.unquote(proxy.password)
                basic = base64.b64encode(creds.encode()).decode()
                lines.append(f"Proxy-Authorization: Basic {basic}")
            sock.sendall(("\r\n".join(lines) + "\r\n\r\n").encode())
            status = io.read_until(b"\r\n\r\n").split(b"\r\n", 1)[0].decode(
                "latin-1", "replace")
            if " 200" not in status:
                sock.close()
                raise ConnectionError(f"proxy CONNECT failed: {status}")
            if io.leftover:
                sock.close()
                raise ConnectionError("unexpected bytes after CONNECT response")
        else:
            log.info("connecting directly to %s:%s", host, port)
            sock = socket.create_connection((host, port), timeout)
            io = _BufferedSocket(sock)

        if parsed.scheme == "wss":
            context = ssl.create_default_context()
            sock = context.wrap_socket(sock, server_hostname=host)
            io = _BufferedSocket(sock)
        sock.settimeout(timeout)

        key = base64.b64encode(os.urandom(16)).decode()
        host_header = host if port in (80, 443) else f"{host}:{port}"
        request = "\r\n".join([
            f"GET {path} HTTP/1.1",
            f"Host: {host_header}",
            "Upgrade: websocket",
            "Connection: Upgrade",
            f"Sec-WebSocket-Key: {key}",
            "Sec-WebSocket-Version: 13",
            f"X-Muse-Link-Token: {token}",
            "",
            "",
        ])
        sock.sendall(request.encode())
        head = io.read_until(b"\r\n\r\n").decode("latin-1", "replace")
        status_line = head.split("\r\n", 1)[0]
        if " 101" not in status_line:
            sock.close()
            raise ConnectionError(f"websocket upgrade failed: {status_line}")
        expected = base64.b64encode(
            hashlib.sha1((key + WS_GUID).encode()).digest()).decode()
        accept = None
        for line in head.split("\r\n")[1:]:
            name, _, value = line.partition(":")
            if name.strip().lower() == "sec-websocket-accept":
                accept = value.strip()
        if accept != expected:
            sock.close()
            raise ConnectionError("bad Sec-WebSocket-Accept in upgrade response")
        sock.settimeout(5.0)
        return cls(io)

    # -- I/O ---------------------------------------------------------------
    def _feed(self, data: bytes) -> None:
        for frame in self._parser.feed(data):
            event = self._assembler.feed(frame)
            if event is not None:
                self._pending.append(event)

    def send_frame(self, opcode: int, payload: bytes = b"") -> None:
        data = encode_frame(opcode, payload, mask_key=os.urandom(4))
        with self._send_lock:
            if self.closed:
                raise ConnectionClosed("connection is closed")
            self._io.sock.sendall(data)

    def send_text(self, text: str) -> None:
        self.send_frame(OP_TEXT, text.encode("utf-8"))

    def send_json(self, obj: dict) -> None:
        self.send_text(json.dumps(obj, ensure_ascii=False))

    def recv_message(self) -> str:
        """Block for the next complete text message. WS ping is answered
        with pong transparently; close raises ConnectionClosed."""
        while True:
            while self._pending:
                kind, _opcode, payload = self._pending.pop(0)
                if kind == "ping":
                    self.send_frame(OP_PONG, payload)
                elif kind == "pong":
                    continue
                elif kind == "close":
                    raise ConnectionClosed("server sent close frame")
                else:
                    return payload.decode("utf-8", "replace")
            if self.closed:
                raise ConnectionClosed("connection is closed")
            try:
                chunk = self._io.recv(65536)
            except socket.timeout:
                continue
            except OSError as exc:
                raise ConnectionClosed(f"recv failed: {exc}") from exc
            if not chunk:
                raise ConnectionClosed("connection closed by peer")
            self._feed(chunk)

    def close(self) -> None:
        if self.closed:
            return
        self.closed = True
        try:
            data = encode_frame(OP_CLOSE, b"", mask_key=os.urandom(4))
            with self._send_lock:
                self._io.sock.sendall(data)
        except OSError:
            pass
        try:
            self._io.sock.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass
        try:
            self._io.sock.close()
        except OSError:
            pass


# --------------------------------------------------------------------------
# File bridge
# --------------------------------------------------------------------------

def safe_stem(job_id: str) -> str:
    stem = re.sub(r"[^A-Za-z0-9._-]", "_", str(job_id)).lstrip(".")
    return stem or "_"


# Channel ids become directory names under home/channels/, so the
# alphabet is deliberately tight (no dots/slashes: no traversal).
CHANNEL_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,127}$")


@dataclass
class Channel:
    channel_id: str
    kind: str = "side_chat"
    title: str = ""
    created_by_request: str | None = None
    # "pooled" = pre-created, unclaimed, never advertised or routed to;
    # "active" = claimed (or a legacy entry with no state at all).
    state: str = "active"
    # False after a pool claim until the agent renames the side chat to
    # the claimed title; legacy entries default to True.
    title_synced: bool = True
    # chat_id is retained ONLY for the headless worker (it addresses
    # the real side chat over Noise).  It is local-only routing and
    # must never reach a wire frame: public_channels() is the sole
    # wire shape and carries id/kind/title only.  hook_id is still
    # not retained.  (Claim write-back merges into the raw registry
    # JSON, so those fields survive regardless.)
    chat_id: str | None = None
    account_id: str | None = None

    @property
    def pooled(self) -> bool:
        return self.state == "pooled"


class FileOpError(Exception):
    """One file.op failure: `code` is the wire error code
    (not_found|forbidden|conflict|too_large|invalid|io)."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


@dataclass
class FileUpload:
    """One in-flight upload transaction, keyed by request_id from
    upload_begin to upload_commit/abort. Bytes land in a hidden temp
    file in the target directory; commit fsyncs and atomically
    renames it over the target (same-name overwrite allowed), any
    failure removes the temp and leaves the target untouched."""
    request_id: str
    root: Path
    rel_path: str
    target: Path
    temp: Path
    size: int
    handle: object = None  # binary file object for temp
    received: int = 0      # next expected chunk offset
    digest: object = field(default_factory=hashlib.sha256)
    declared_sha256: str | None = None
    last_activity: float = 0.0  # time.monotonic() of begin/last chunk


@dataclass
class Job:
    job_id: str
    session: str
    stem: str
    label: str = ""
    channel_id: str | None = None  # None = main chat (legacy path)
    delta_offset: int = 0
    headless: bool = False        # worker-owned; outbox polling skips it
    worker_proc: object = None    # Popen while the worker runs
    decoder: codecs.IncrementalDecoder = field(
        default_factory=lambda: codecs.getincrementaldecoder("utf-8")("replace"))



class HeadlessError(Exception):
    """Worker failure; phase decides hook fallback (pre_send only)."""

    def __init__(self, phase, message, code=""):
        super().__init__(message)
        self.phase = phase if phase in ("pre_send", "post_send") \
            else "post_send"
        self.code = code


class HeadlessRunner:
    """Spawns headless/worker.mjs per prompt; JSON lines both ways.

    The credential is fetched from the plugin account store over the
    link-token HTTP surface (or read from a local 0600 file) and is
    handed to the worker on stdin -- never written to disk here,
    never logged.  ``run`` returns the final reply text and calls
    ``on_delta`` for increments; it raises HeadlessError with
    phase=pre_send only when the prompt provably never reached
    Muse (core missing, connect/history failure, credential fetch
    failure), which is the daemon's licence to fall back to the hook.
    """

    INGRESS_HOST = "hatch.metaaivm.com"

    def __init__(self, worker_cmd, credential_fn, timeout=600.0,
                 popen=subprocess.Popen):
        self.worker_cmd = list(worker_cmd)
        self.credential_fn = credential_fn  # account_id -> dict
        self.timeout = float(timeout)
        self._popen = popen

    def run(self, job, channel, text, on_delta):
        account_id = channel.account_id if channel else None
        try:
            credential = self.credential_fn(account_id)
        except Exception as exc:
            raise HeadlessError(
                "pre_send", "headless 凭据获取失败: %s" % exc,
                "credential_failed") from exc
        request = {"type": "send", "id": job.job_id,
                   "chat_id": channel.chat_id, "text": text,
                   "credential": credential,
                   "ingress_host": self.INGRESS_HOST,
                   "timeout_ms": int(self.timeout * 1000)}
        try:
            proc = self._popen(
                self.worker_cmd, stdin=subprocess.PIPE,
                stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                text=True)
        except OSError as exc:
            raise HeadlessError(
                "pre_send", "headless worker 启动失败: %s" % exc,
                "worker_missing") from exc
        job.worker_proc = proc
        sent = False
        final = None
        try:
            proc.stdin.write(json.dumps(request) + "\n")
            proc.stdin.close()
            deadline = time.monotonic() + self.timeout + 30
            for line in proc.stdout:
                if time.monotonic() > deadline:
                    proc.kill()
                    raise HeadlessError(
                        "post_send" if sent else "pre_send",
                        "headless worker 超时", "worker_timeout")
                try:
                    event = json.loads(line)
                except ValueError:
                    continue
                kind = event.get("type")
                if kind == "sent":
                    sent = True
                elif kind == "delta" and isinstance(
                        event.get("text"), str):
                    sent = True
                    on_delta(event["text"])
                elif kind == "done":
                    final = event.get("text") or ""
                elif kind == "error":
                    raise HeadlessError(
                        event.get("phase"),
                        str(event.get("error") or "headless worker 出错"),
                        str(event.get("code") or ""))
            proc.wait(timeout=10)
        finally:
            job.worker_proc = None
            if proc.poll() is None:
                proc.kill()
        if final is None:
            raise HeadlessError(
                "post_send" if sent else "pre_send",
                "headless worker 无最终回复（rc=%s）" % proc.returncode,
                "no_reply")
        return final


class FileBridge:
    """Owns inbox/outbox (main chat + per-channel), the channel registry
    (incl. the pre-created pool), the control-plane directories and the
    pending-job table. All send operations go through the `send`
    callable passed in (dict -> None, raises on failure); a job/file is
    only cleaned up after its frames were sent."""

    def __init__(self, home: Path,
                 pool_target: int = DEFAULT_POOL_TARGET,
                 replenish_delay: float = DEFAULT_REPLENISH_DELAY_SECS,
                 now_fn=None,
                 http_base: str | None = None,
                 token: str = "",
                 download_fn=None,
                 upload_fn=None,
                 headless_runner=None) -> None:
        self.home = home
        # Attachment transfer: http_base/token drive the real HTTP
        # GET/PUT; download_fn(session, id) -> bytes and
        # upload_fn(session, aid, name, data, mime) -> server meta
        # dict are injectable for tests. Without either, attachment
        # prompts fail closed and outbound files report a failure
        # note -- never a silent drop.
        self.attachment_http_base = http_base.rstrip("/") \
            if isinstance(http_base, str) and http_base else None
        self._attachment_token = token or ""
        self._download_fn = download_fn
        self._upload_fn = upload_fn
        # Headless Noise backend (default None = off, hook path).
        self.headless_runner = headless_runner
        self.inbox = home / "inbox"
        self.outbox = home / "outbox"
        self.channels_dir = home / "channels"
        self.registry_path = home / "channels.json"
        self.control_inbox = home / "control" / "inbox"
        self.control_outbox = home / "control" / "outbox"
        self.control_queue = home / "control" / "queue"
        for directory in (self.inbox, self.outbox, self.control_inbox,
                          self.control_outbox, self.control_queue):
            directory.mkdir(parents=True, exist_ok=True)
        self.pool_target = max(0, int(pool_target))
        self.replenish_delay = max(0.0, float(replenish_delay))
        # Injectable clock (epoch seconds) for pool timing tests.
        self._now = now_fn or time.time
        # Serialises channel.create handling / queue draining / claims.
        # The daemon loop is single-threaded, so this is belt-and-braces
        # making concurrent create calls claim distinct pooled channels.
        self._create_lock = threading.RLock()
        # When the pool was first seen below target (None = at/above
        # target or replenishment disabled); in-memory only, so a
        # restart restarts the delay rather than waking the control
        # chat the moment the daemon boots.
        self._pool_below_since: float | None = None
        self.jobs: dict[str, Job] = {}
        # In-flight file uploads by request_id (file.op upload_*).
        self.file_uploads: dict[str, FileUpload] = {}
        self.channels: dict[str, Channel] = {}
        # (mtime_ns, size) of channels.json as last loaded; None = absent.
        # The sentinel forces the initial load below.
        self._registry_sig: object = object()
        self.reload_channels()  # initial load; hello carries the list

    # -- channel registry --------------------------------------------------
    def public_channels(self, channels: dict[str, Channel] | None = None
                        ) -> list[dict]:
        """Wire shape of the registry: id/kind/title only, never chat_id.
        Pooled (pre-created, unclaimed) channels are not advertised --
        the server only ever sees active ones."""
        chans = self.channels if channels is None else channels
        return [{"channel_id": c.channel_id, "kind": c.kind,
                 "title": c.title,
                 **({"route_tag": hashlib.sha256(c.chat_id.encode()).hexdigest()}
                    if c.chat_id and self._attachment_token.startswith("twml_") else {})}
                for c in sorted(chans.values(), key=lambda c: c.channel_id)
                if not c.pooled]

    def pooled_count(self) -> int:
        return sum(1 for c in self.channels.values() if c.pooled)

    def _note_pool_level(self) -> None:
        """Track how long the pool has been below target, for the
        delayed replenishment trigger. Recovery to target (or a zero
        target) clears the timer."""
        if self.pool_target <= 0 \
                or self.pooled_count() >= self.pool_target:
            self._pool_below_since = None
        elif self._pool_below_since is None:
            self._pool_below_since = self._now()

    def reload_channels(self, send=None) -> bool:
        """Hot-reload channels.json when its mtime/size changed.

        With `send`, a successful reload first emits a `channels` frame
        (the registry is only committed after the send succeeds, so a
        dropped connection retries on the next poll / next hello).
        A missing file means no channels. A parse failure keeps the old
        registry, warns once per change, and never crashes the daemon.
        Returns True when a new registry was committed."""
        sig = self._registry_signature()
        if sig == self._registry_sig:
            return False
        candidate = self._parse_registry()
        if candidate is None:
            # Remember the bad signature so we warn once, not every poll;
            # fixing the file changes the signature and reloads then.
            self._registry_sig = sig
            return False
        if send is not None:
            public = self.public_channels(candidate)
            # Only push a frame when the server-visible list changed:
            # a pooled channel appearing/disappearing (or being
            # retitled) is not something the server may ever see.
            if public != self.public_channels():
                send({"type": "channels", "channels": public})
        self.channels = candidate
        self._registry_sig = sig
        for channel_id in candidate:
            self._ensure_channel_dirs(channel_id)
        self._note_pool_level()
        log.info("channels registry loaded: %s",
                 sorted(candidate) or "(none)")
        return True

    def _registry_signature(self):
        try:
            stat = self.registry_path.stat()
        except OSError:
            return None
        return (stat.st_mtime_ns, stat.st_size)

    def _parse_registry(self) -> dict[str, Channel] | None:
        """Parsed registry, {} when absent, None on parse failure."""
        try:
            raw = self.registry_path.read_text(encoding="utf-8")
        except FileNotFoundError:
            return {}
        except OSError as exc:
            log.warning("channels.json unreadable (%s); keeping old "
                        "registry", exc)
            return None
        try:
            data = json.loads(raw)
        except ValueError as exc:
            log.warning("channels.json is not valid JSON (%s); keeping "
                        "old registry", exc)
            return None
        if not isinstance(data, dict) \
                or not isinstance(data.get("channels"), dict):
            log.warning("channels.json has no channels object; keeping "
                        "old registry")
            return None
        if data.get("version") not in (1, None):
            log.warning("channels.json version %r unsupported; keeping "
                        "old registry", data.get("version"))
            return None
        return self._channels_from_data(data)

    def _read_raw_registry(self) -> dict | None:
        """Raw channels.json object, or None when absent/unreadable/
        malformed. Pool claims merge into this raw form so fields the
        in-memory Channel deliberately drops (chat_id, hook_id, any
        future keys) survive the write-back untouched."""
        try:
            data = json.loads(
                self.registry_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None
        if not isinstance(data, dict) \
                or not isinstance(data.get("channels"), dict) \
                or data.get("version") not in (1, None):
            return None
        return data

    @staticmethod
    def _channels_from_data(data: dict, warn: bool = True
                            ) -> dict[str, Channel]:
        channels: dict[str, Channel] = {}
        for channel_id, entry in data["channels"].items():
            if not CHANNEL_ID_RE.match(str(channel_id)):
                if warn:
                    log.warning("ignoring channel with invalid id %r",
                                channel_id)
                continue
            if not isinstance(entry, dict):
                if warn:
                    log.warning("ignoring channel %s: entry is not an "
                                "object", channel_id)
                continue
            title = entry.get("title")
            created_by = entry.get("created_by_request")
            state = entry.get("state")
            if state not in ("pooled", "active"):
                if warn and state is not None:
                    log.warning("channel %s: unknown state %r, treating "
                                "as active", channel_id, state)
                state = "active"  # legacy entries have no state
            title_synced = entry.get("title_synced")
            channels[channel_id] = Channel(
                channel_id=channel_id,
                kind=str(entry.get("kind") or "side_chat"),
                title=title if isinstance(title, str)
                else ("" if title is None else str(title)),
                created_by_request=str(created_by) if created_by else None,
                state=state,
                title_synced=title_synced
                if isinstance(title_synced, bool) else True,
                chat_id=str(entry["chat_id"])[:256]
                if isinstance(entry.get("chat_id"), str)
                and entry["chat_id"] else None,
                account_id=str(entry["account_id"])[:64]
                if isinstance(entry.get("account_id"), str)
                and entry["account_id"] else None,
            )
        return channels

    def _ensure_channel_dirs(self, channel_id: str) -> Path:
        base = self.channels_dir / channel_id
        for sub in ("inbox", "outbox", "sessions", "outbox/send"):
            (base / sub).mkdir(parents=True, exist_ok=True)
        return base

    def _inbox_dir(self, channel_id: str | None) -> Path:
        if channel_id is None:
            return self.inbox
        return self.channels_dir / channel_id / "inbox"

    def _outbox_dir(self, channel_id: str | None) -> Path:
        if channel_id is None:
            return self.outbox
        return self.channels_dir / channel_id / "outbox"

    @staticmethod
    def _frame(kind: str, channel_id: str | None = None, **fields) -> dict:
        """Job frame: channel jobs carry channel_id, main-chat jobs keep
        the exact legacy shape (no channel_id key at all)."""
        frame = {"type": kind, **fields}
        if channel_id is not None:
            frame["channel_id"] = channel_id
        return frame

    def _state_frame(self, job: Job, running: bool) -> dict:
        return self._frame("state", job.channel_id, session=job.session,
                           running=running, label=job.label)

    # -- attachments -------------------------------------------------------
    def _attachments_dir(self, channel_id: str | None,
                         job_id: str) -> Path:
        base = self.home if channel_id is None \
            else self.channels_dir / channel_id
        return base / "attachments" / safe_stem(job_id)

    def _download(self, session: str, attachment_id: str) -> bytes:
        if self._download_fn is not None:
            data = self._download_fn(session, attachment_id)
        elif self.attachment_http_base and self._attachment_token:
            data = download_attachment(
                self.attachment_http_base, self._attachment_token,
                session, attachment_id)
        else:
            raise AttachmentError(
                "附件下载未配置（缺少 http_base/token）")
        if isinstance(data, (bytearray, memoryview)):
            data = bytes(data)
        if not isinstance(data, bytes):
            raise AttachmentError("附件下载返回的不是字节数据")
        return data

    def _upload(self, session: str, aid: str, name: str, data: bytes,
                mime: str) -> dict:
        if self._upload_fn is not None:
            meta = self._upload_fn(session, aid, name, data, mime)
        elif self.attachment_http_base and self._attachment_token:
            meta = upload_attachment(
                self.attachment_http_base, self._attachment_token,
                session, aid, name, data, mime)
        else:
            raise AttachmentError(
                "附件上传未配置（缺少 http_base/token）")
        return meta if isinstance(meta, dict) else {}

    def _receive_attachments(self, raw, session: str,
                             channel_id: str | None,
                             job_id: str) -> list[dict]:
        """Validate + download a prompt's attachments and land them
        under attachments/<job_id>/ (channel jobs under the channel
        dir). Returns the inbox meta list [{name, mime, size, sha256,
        path}] with absolute paths. Raises AttachmentError on any
        problem -- the caller rejects the whole job and writes no
        inbox; files already landed for this job are removed again,
        so a failed job leaves nothing behind (fail-closed)."""
        if not isinstance(raw, list):
            raise AttachmentError("附件列表不合法（attachments 必须是数组）")
        if len(raw) > MAX_ATTACHMENTS:
            raise AttachmentError(
                f"附件超过数量上限（最多 {MAX_ATTACHMENTS} 个，"
                f"收到 {len(raw)} 个）")
        if not raw:
            return []
        if not session:
            raise AttachmentError("附件下载失败：prompt 缺少 session")
        # Validate every meta before downloading anything, so a bad
        # entry never leaves a half-downloaded set behind.
        entries = []
        for item in raw:
            if not isinstance(item, dict):
                raise AttachmentError("附件元数据不合法（必须是对象）")
            attachment_id = item.get("id")
            if not isinstance(attachment_id, str) \
                    or not attachment_id \
                    or attachment_id in (".", "..") \
                    or any(ch in attachment_id for ch in "/\\") \
                    or any(ord(ch) < 0x20 or ord(ch) == 0x7F
                           for ch in attachment_id):
                raise AttachmentError(
                    f"附件 id 不合法：{attachment_id!r}")
            try:
                name = sanitize_attachment_name(item.get("name"))
            except ValueError:
                raise AttachmentError(
                    f"附件文件名不合法：{item.get('name')!r}") from None
            size = item.get("size")
            if not isinstance(size, int) or isinstance(size, bool) \
                    or size < 0:
                raise AttachmentError(
                    f"附件「{name}」大小不合法：{size!r}")
            if size > MAX_ATTACHMENT_SIZE:
                raise AttachmentError(
                    f"附件「{name}」超过大小上限"
                    f"（单个最多 {MAX_ATTACHMENT_SIZE // (1024 * 1024)}"
                    f"MiB，声明 {size} 字节）")
            sha256 = item.get("sha256")
            if not isinstance(sha256, str) \
                    or not re.fullmatch(r"[0-9a-fA-F]{64}", sha256):
                raise AttachmentError(
                    f"附件「{name}」sha256 不合法：{sha256!r}")
            mime = item.get("mime")
            if not isinstance(mime, str) or not mime.strip() \
                    or any(ord(ch) < 0x20 or ord(ch) == 0x7F
                           for ch in mime):
                mime = "application/octet-stream"
            entries.append({"id": attachment_id, "name": name,
                            "mime": mime, "size": size,
                            "sha256": sha256.lower()})
        dest_dir = self._attachments_dir(channel_id, job_id)
        try:
            dest_dir.mkdir(parents=True, exist_ok=True)
            # Dedupe against files already there (a reused job id must
            # not overwrite an earlier job's attachments) and within
            # this batch.
            used = {p.name for p in dest_dir.iterdir()}
        except OSError as exc:
            raise AttachmentError(
                f"附件目录创建失败：{dest_dir}（{exc}）") from exc
        records: list[dict] = []
        written: list[Path] = []
        try:
            for entry in entries:
                entry["name"] = _dedupe_attachment_name(
                    entry["name"], used)
                data = self._download_verified(entry, session)
                path = dest_dir / entry["name"]
                try:
                    self._atomic_write_bytes(path, data)
                except OSError as exc:
                    raise AttachmentError(
                        f"附件「{entry['name']}」落盘失败：{exc}"
                    ) from exc
                written.append(path)
                records.append({
                    "name": entry["name"], "mime": entry["mime"],
                    "size": entry["size"], "sha256": entry["sha256"],
                    "path": str(path.absolute()),
                })
                log.info("attachment id=%s job=%s channel=%s -> %s "
                         "(%d bytes)", entry["id"], job_id,
                         channel_id or "(main)", path, entry["size"])
        except BaseException:
            for path in written:
                try:
                    path.unlink()
                except OSError:
                    pass
            try:
                dest_dir.rmdir()  # only when now empty
            except OSError:
                pass
            raise
        return records

    def _download_verified(self, entry: dict, session: str) -> bytes:
        """Download one attachment and verify size+sha256, retrying
        the whole attempt once on any failure. Nothing is written to
        disk here, so a corrupt download never becomes a bad file."""
        last: AttachmentError | None = None
        for _attempt in range(ATTACHMENT_ATTEMPTS):
            try:
                try:
                    data = self._download(session, entry["id"])
                except AttachmentError as exc:
                    raise AttachmentError(
                        f"附件「{entry['name']}」下载失败：{exc}"
                    ) from exc
                except Exception as exc:  # noqa: BLE001 - reported
                    raise AttachmentError(
                        f"附件「{entry['name']}」下载失败：{exc}"
                    ) from exc
                if len(data) != entry["size"]:
                    raise AttachmentError(
                        f"附件「{entry['name']}」大小校验不符"
                        f"（期望 {entry['size']} 字节，"
                        f"实际 {len(data)} 字节）")
                digest = hashlib.sha256(data).hexdigest()
                if digest != entry["sha256"]:
                    raise AttachmentError(
                        f"附件「{entry['name']}」sha256 校验不符"
                        f"（期望 {entry['sha256']}，实际 {digest}）")
                return data
            except AttachmentError as exc:
                last = exc
        assert last is not None
        raise last

    def _resolve_outbound_path(self, raw: str,
                               channel_id: str | None) -> Path:
        """Outbound attachment path: absolute as-is; relative tried
        against the channel dir first (channel jobs), then the daemon
        home -- both are supported, whichever exists wins."""
        path = Path(raw).expanduser()
        if path.is_absolute():
            return path
        candidates = []
        if channel_id is not None:
            candidates.append(self.channels_dir / channel_id / path)
        candidates.append(self.home / path)
        for candidate in candidates:
            if candidate.exists():
                return candidate
        return candidates[0]

    def _send_attachments(self, raw, session: str,
                          channel_id: str | None
                          ) -> tuple[list[dict], list[str]]:
        """Upload an outbox `attachments` path list. Returns (metas,
        failures): metas [{id, name, mime, size, sha256}] for the
        frame (mime guessed locally, server-returned fields merged
        over the local assembly), failures one explicit reason per
        skipped file (over the count/size limits, missing, unreadable,
        upload error after one retry). Never raises for a bad file:
        the reply text always goes out, with the failures appended."""
        if raw is None:
            return [], []
        if not isinstance(raw, list):
            return [], [f"{raw!r}（attachments 必须是路径数组）"]
        metas: list[dict] = []
        failures: list[str] = []
        for index, item in enumerate(raw):
            label = item if isinstance(item, str) else repr(item)
            if index >= MAX_ATTACHMENTS:
                failures.append(
                    f"{label}（超过最多 {MAX_ATTACHMENTS} 个附件上限）")
                continue
            if not isinstance(item, str) or not item.strip():
                failures.append(f"{label}（附件路径不合法）")
                continue
            if not session:
                failures.append(
                    f"{label}（缺少 session，无法上传附件）")
                continue
            path = self._resolve_outbound_path(item, channel_id)
            name = path.name
            if not name:
                failures.append(f"{label}（附件路径不合法）")
                continue
            if any(ord(ch) < 0x20 or ord(ch) == 0x7F for ch in name):
                failures.append(
                    f"{label}（文件名含控制字符，服务端不接受）")
                continue
            try:
                size = path.stat().st_size
            except OSError:
                failures.append(f"{label}（文件不存在或不可读）")
                continue
            if not path.is_file():
                failures.append(f"{label}（不是文件）")
                continue
            if size > MAX_ATTACHMENT_SIZE:
                failures.append(
                    f"{label}（超过单个附件 "
                    f"{MAX_ATTACHMENT_SIZE // (1024 * 1024)}MiB 上限，"
                    f"{size} 字节）")
                continue
            try:
                data = path.read_bytes()
            except OSError as exc:
                failures.append(f"{label}（读取失败：{exc}）")
                continue
            if len(data) > MAX_ATTACHMENT_SIZE:
                failures.append(
                    f"{label}（超过单个附件 "
                    f"{MAX_ATTACHMENT_SIZE // (1024 * 1024)}MiB 上限，"
                    f"{len(data)} 字节）")
                continue
            mime = mimetypes.guess_type(name)[0] \
                or "application/octet-stream"
            aid = str(uuid.uuid4())
            server_meta = None
            last: Exception | None = None
            for _attempt in range(ATTACHMENT_ATTEMPTS):
                try:
                    server_meta = self._upload(
                        session, aid, name, data, mime)
                    break
                except Exception as exc:  # noqa: BLE001 - reported
                    last = exc
            if server_meta is None:
                failures.append(f"{label}（上传失败：{last}）")
                continue
            meta = {"id": aid, "name": name, "mime": mime,
                    "size": len(data),
                    "sha256": hashlib.sha256(data).hexdigest()}
            # The server's returned meta wins where it speaks (it is
            # the stored object's record), except mime, which the
            # contract guesses locally.
            for key in ("id", "name", "sha256"):
                value = server_meta.get(key)
                if isinstance(value, str) and value:
                    meta[key] = value
            value = server_meta.get("size")
            if isinstance(value, int) and not isinstance(value, bool) \
                    and value >= 0:
                meta["size"] = value
            metas.append(meta)
            log.info("attachment uploaded aid=%s session=%s name=%s "
                     "(%d bytes)", meta["id"], session, name, len(data))
        return metas, failures

    @staticmethod
    def _append_attachment_failures(text: str,
                                    failures: list[str]) -> str:
        if not failures:
            return text
        note = "\n".join(f"[附件发送失败：{failure}]"
                         for failure in failures)
        return f"{text}\n\n{note}" if text else note

    # -- inbound -----------------------------------------------------------
    def handle_prompt(self, frame: dict, send) -> None:
        job_id = str(frame.get("id") or "")
        session = str(frame.get("session") or "")
        if not job_id:
            log.warning("prompt without id ignored (session=%r)", session)
            return
        channel_id = frame.get("channel_id")
        if channel_id is not None:
            # The channel may have been registered (or claimed from the
            # pool) on disk a moment ago; give the registry one reload
            # chance before failing closed. (isinstance first: an
            # unhashable channel_id must not crash the membership test.)
            if isinstance(channel_id, str) and (
                    channel_id not in self.channels
                    or self.channels[channel_id].pooled):
                self.reload_channels(send)
            channel = self.channels.get(channel_id) \
                if isinstance(channel_id, str) else None
            if channel is None or channel.pooled:
                # Fail closed: never fall back to the main inbox, never
                # create a job for a channel we do not know -- and a
                # pooled channel is not addressable until claimed, so
                # it is unknown as far as routing is concerned.
                log.warning("prompt id=%s for unknown channel %r rejected",
                            job_id, channel_id)
                send({"type": "error", "session": session, "id": job_id,
                      "channel_id": channel_id, "error": "未知通道"})
                return
            self._ensure_channel_dirs(channel_id)
        text = frame.get("text")
        if not isinstance(text, str):
            text = "" if text is None else str(text)
        label = " ".join(text.split())[:60]
        existing = self.jobs.get(job_id)
        if existing is not None:
            job = existing
            log.info("duplicate prompt id=%s; re-acking only", job_id)
            send(self._frame("ack", job.channel_id, id=job_id))
            send(self._state_frame(job, running=True))
            return
        # Attachments land (verified) before the inbox record exists:
        # any failure rejects the whole job with `error`, no inbox, no
        # ack/state, nothing half-written for the hook to wake on.
        attachment_records: list[dict] = []
        if frame.get("attachments") is not None:
            try:
                attachment_records = self._receive_attachments(
                    frame["attachments"], session, channel_id, job_id)
            except AttachmentError as exc:
                log.warning("prompt id=%s session=%s channel=%s "
                            "rejected: %s", job_id, session,
                            channel_id or "(main)", exc)
                send(self._frame("error", channel_id, session=session,
                                 id=job_id, error=str(exc)))
                return
        job = Job(job_id=job_id, session=session,
                  stem=safe_stem(job_id), label=label,
                  channel_id=channel_id)
        if attachment_records:
            # Like pane sessions (upload_files + a leading
            # `user uploaded file “...”` line in the message), the
            # landed absolute paths go into the prompt text itself,
            # so the agent sees them in the conversation without
            # depending on hook wording or digging the JSON sidecar.
            # One line per file: paths may contain " & ".
            lines = [f"user uploaded file “{a['path']}”"
                     for a in attachment_records]
            text = "\n".join(lines + ([text] if text.strip() else []))
        channel = self.channels.get(channel_id) if channel_id else None
        if self.headless_runner is not None and channel is not None \
                and channel.chat_id and not attachment_records:
            job.headless = True
            self.jobs[job_id] = job
            send(self._frame("ack", job.channel_id, id=job_id))
            send(self._state_frame(job, running=True))
            thread = threading.Thread(
                target=self._run_headless,
                args=(job, channel, text, frame, send), daemon=True)
            thread.start()
            return
        record = {
            "id": job_id,
            "session": session,
            "text": text,
            "source": frame.get("source"),
            "caller": frame.get("caller"),
            "received_at": time.time(),
        }
        if "needs_reply" in frame:
            record["needs_reply"] = frame["needs_reply"] is True
            record["request_id"] = frame.get("request_id")
        if channel_id is not None:
            record["channel_id"] = channel_id
        if attachment_records:
            record["attachments"] = attachment_records
        self._atomic_write(
            self._inbox_dir(channel_id) / f"{job.stem}.json",
            json.dumps(record, ensure_ascii=False, indent=2))
        self.jobs[job_id] = job
        log.info("prompt id=%s session=%s channel=%s chars=%d "
                 "attachments=%d -> %s",
                 job_id, session, channel_id or "(main)",
                 len(record["text"]), len(attachment_records),
                 self._inbox_dir(channel_id) / f"{job.stem}.json")
        send(self._frame("ack", job.channel_id, id=job_id))
        send(self._state_frame(job, running=True))


    def _run_headless(self, job, channel, text, frame, send) -> None:
        """Worker thread: delta/done frames, or hook fallback pre-send."""
        def on_delta(chunk):
            if self.jobs.get(job.job_id) is job:
                send(self._frame("delta", job.channel_id,
                                 session=job.session, id=job.job_id,
                                 text=chunk))
        try:
            final = self.headless_runner.run(job, channel, text, on_delta)
        except HeadlessError as exc:
            if self.jobs.get(job.job_id) is not job:
                return  # cancelled meanwhile; cancel already settled it
            if exc.phase == "pre_send":
                # Provably never sent: fall back to the hook inbox,
                # exactly the record the hook path would have written.
                log.warning("headless pre-send failure id=%s code=%s; "
                            "falling back to hook", job.job_id, exc.code)
                job.headless = False
                record = {"id": job.job_id, "session": job.session,
                          "text": text, "source": frame.get("source"),
                          "caller": frame.get("caller"),
                          "received_at": time.time(),
                          "channel_id": job.channel_id}
                self._atomic_write(
                    self._inbox_dir(job.channel_id) / f"{job.stem}.json",
                    json.dumps(record, ensure_ascii=False, indent=2))
                return
            log.warning("headless post-send failure id=%s code=%s; "
                        "NOT falling back (would double-send)",
                        job.job_id, exc.code)
            send(self._frame("error", job.channel_id,
                             session=job.session, id=job.job_id,
                             error=str(exc)))
            send(self._state_frame(job, running=False))
            self.jobs.pop(job.job_id, None)
            return
        if self.jobs.get(job.job_id) is not job:
            return
        send(self._frame("done", job.channel_id, session=job.session,
                         id=job.job_id, text=final))
        send(self._state_frame(job, running=False))
        self.jobs.pop(job.job_id, None)

    def handle_cancel(self, frame: dict, send) -> None:
        """Server asked to drop a queued/running prompt (cap interrupt).

        Removes the job and its bridge files so the agent hook never
        wakes for it (or stops mattering if it already did), then
        finalises with error+state so the server queue entry settles
        exactly like a failed turn. Unknown ids are a no-op: the turn
        may have finished between the click and this frame."""
        job_id = str(frame.get("id") or "")
        job = self.jobs.pop(job_id, None)
        if job is None:
            log.info("cancel for unknown id=%s ignored", job_id)
            return
        if job.worker_proc is not None:
            try:
                job.worker_proc.kill()
            except Exception:
                pass
        self._cleanup(job)
        log.info("cancelled id=%s session=%s channel=%s",
                 job_id, job.session, job.channel_id or "(main)")
        send(self._frame("error", job.channel_id, session=job.session,
                         id=job_id, error="已取消"))
        send(self._state_frame(job, running=False))

    # -- session files (file.op / file.chunk) ------------------------------
    # Per-session file root, jailed: channels/<cid>/files for frames
    # carrying channel_id, sessions/<safe_stem(session)>/files (under
    # the daemon home) otherwise. Every op answers exactly one
    # file.result {request_id, ok, data[, error:{code, message}]};
    # download precedes its result with file.chunk frames, upload
    # consumes file.chunk frames between upload_begin and
    # upload_commit (a successful chunk is not acked -- the result
    # frames belong to the begin/commit/abort ops, and to a chunk
    # that fails, which also aborts the upload). Transfers run
    # synchronously in the main loop, like attachment HTTP.
    _FILE_OPS = frozenset({
        "list", "stat", "rename", "delete", "mkdir", "download",
        "upload_begin", "upload_commit", "upload_abort",
    })

    def handle_file_op(self, frame: dict, send) -> None:
        request_id = frame.get("request_id")
        if isinstance(request_id, bool) \
                or not isinstance(request_id, (str, int)) \
                or request_id == "":
            send({"type": "file.result", "request_id": "",
                  "ok": False, "data": {},
                  "error": {"code": "invalid",
                            "message": "缺少 request_id"}})
            return
        try:
            op = frame.get("op")
            if op not in self._FILE_OPS:
                raise FileOpError("invalid", f"未知文件操作：{op!r}")
            if op in ("upload_commit", "upload_abort"):
                data = self._file_upload_finish(
                    frame, send, commit=op == "upload_commit")
            else:
                rel = self._validate_file_path(frame.get("path"))
                root = self._files_root(frame, send)
                if op == "list":
                    data = self._file_list(
                        root, rel, bool(frame.get("hidden")))
                elif op == "stat":
                    data = self._file_stat(root, rel)
                elif op == "rename":
                    data = self._file_rename(root, rel, frame.get("name"))
                elif op == "delete":
                    data = self._file_delete(
                        root, rel, bool(frame.get("recursive")))
                elif op == "mkdir":
                    data = self._file_mkdir(
                        root, rel, frame.get("name"))
                elif op == "download":
                    data = self._file_download(
                        root, rel, request_id, send)
                else:  # upload_begin: silent on success; the single
                    # file.result for an upload arrives at commit/abort
                    # or on error, so the server waiter never settles
                    # on a begin ack.
                    self._file_upload_begin(
                        root, rel, frame, str(request_id))
                    return
        except FileOpError as exc:
            send({"type": "file.result", "request_id": request_id,
                  "ok": False, "data": {},
                  "error": {"code": exc.code, "message": exc.message}})
            return
        except OSError as exc:
            log.warning("file.op %s failed: %s", frame.get("op"), exc)
            send({"type": "file.result", "request_id": request_id,
                  "ok": False, "data": {},
                  "error": {"code": "io", "message": str(exc)}})
            return
        send({"type": "file.result", "request_id": request_id,
              "ok": True, "data": data})

    def handle_file_chunk(self, frame: dict, send) -> None:
        """One upload data chunk. Success is silent (see above); any
        protocol error aborts the upload, removes its temp file and
        answers file.result ok=false for the transaction."""
        request_id = frame.get("request_id")
        echo = request_id if isinstance(request_id, (str, int)) \
            and not isinstance(request_id, bool) else ""
        upload = self.file_uploads.get(str(request_id)) \
            if echo != "" else None
        try:
            if upload is None:
                raise FileOpError("invalid", "没有进行中的上传")
            offset = frame.get("offset")
            if isinstance(offset, bool) or not isinstance(offset, int):
                raise FileOpError("invalid", "chunk offset 不合法")
            raw = frame.get("data")
            if not isinstance(raw, str):
                raise FileOpError("invalid", "chunk data 不合法")
            try:
                chunk = base64.b64decode(raw, validate=True)
            except ValueError:
                raise FileOpError("invalid", "chunk data 不是合法 base64")
            if offset != upload.received:
                raise FileOpError(
                    "invalid",
                    f"chunk offset 乱序：期望 {upload.received}，"
                    f"收到 {offset}")
            if upload.received + len(chunk) > upload.size:
                raise FileOpError("invalid", "chunk 超出声明的文件大小")
            try:
                upload.handle.write(chunk)
            except OSError as exc:
                raise FileOpError("io", f"写入上传临时文件失败：{exc}")
            upload.digest.update(chunk)
            upload.received += len(chunk)
            upload.last_activity = time.monotonic()
        except FileOpError as exc:
            if upload is not None:
                self._discard_upload(upload)
            send({"type": "file.result", "request_id": echo,
                  "ok": False, "data": {},
                  "error": {"code": exc.code, "message": exc.message}})

    def abort_file_uploads(self) -> None:
        """Drop every in-flight upload (connection lost): temp files
        removed, targets untouched. The server re-begins on retry."""
        for upload in list(self.file_uploads.values()):
            self._discard_upload(upload)

    def _expire_file_uploads(self) -> None:
        now = time.monotonic()
        for upload in list(self.file_uploads.values()):
            if now - upload.last_activity > FILE_UPLOAD_TTL_SECS:
                log.warning("file upload %s expired (%d/%d bytes); "
                            "aborting", upload.request_id,
                            upload.received, upload.size)
                self._discard_upload(upload)

    def _discard_upload(self, upload: FileUpload) -> None:
        self.file_uploads.pop(upload.request_id, None)
        if upload.handle is not None:
            try:
                upload.handle.close()
            except OSError:
                pass
            upload.handle = None
        try:
            upload.temp.unlink()
        except OSError:
            pass

    def _files_root(self, frame: dict, send) -> Path:
        """Resolve (creating 0700 when absent) the session file root.
        A frame carrying channel_id uses the channel root and fails
        closed (forbidden) for an unknown or pooled channel -- never
        falls back to a virtual root; without channel_id the root is
        keyed by the sanitised session id."""
        channel_id = frame.get("channel_id")
        if channel_id is not None:
            if isinstance(channel_id, str) and (
                    channel_id not in self.channels
                    or self.channels[channel_id].pooled):
                # Registered/claimed on disk a moment ago? One reload
                # chance before failing closed, like handle_prompt.
                self.reload_channels(send)
            channel = self.channels.get(channel_id) \
                if isinstance(channel_id, str) else None
            if channel is None or channel.pooled:
                raise FileOpError("forbidden", "未知通道")
            return self._ensure_files_root(
                ("channels", channel_id, "files"))
        session = frame.get("session")
        if not isinstance(session, str) or not session:
            raise FileOpError("invalid", "缺少 session")
        return self._ensure_files_root(
            ("sessions", safe_stem(session), "files"))

    def _ensure_files_root(self, parts: tuple) -> Path:
        """Create home/<parts> component by component (0700 for the
        components we create). A symlinked component is forbidden:
        the root must be the real directory it claims to be, or the
        jail below would anchor outside the daemon home."""
        current = Path(os.path.realpath(self.home))
        for part in parts:
            current = current / part
            try:
                info = os.lstat(current)
            except FileNotFoundError:
                try:
                    os.mkdir(current, 0o700)
                    os.chmod(current, 0o700)
                    continue
                except FileExistsError:
                    info = os.lstat(current)  # raced creation; check it
                except OSError as exc:
                    raise FileOpError(
                        "io", f"创建文件根目录失败：{exc}")
            except OSError as exc:
                raise FileOpError("io", f"访问文件根目录失败：{exc}")
            if statmod.S_ISLNK(info.st_mode):
                raise FileOpError(
                    "forbidden", "文件根路径含符号链接，拒绝使用")
            if not statmod.S_ISDIR(info.st_mode):
                raise FileOpError("io", "文件根路径不是目录")
        return current

    @staticmethod
    def _validate_file_path(raw) -> str:
        """Relative path syntax: "" is the root; absolute paths and
        `..` segments are forbidden (traversal), empty/`.` segments
        and control characters are invalid. Returns the path
        unchanged (the checks leave nothing to normalise)."""
        if raw is None:
            return ""
        if not isinstance(raw, str):
            raise FileOpError("invalid", "path 必须是字符串")
        if raw == "":
            return ""
        if raw.startswith("/"):
            raise FileOpError("forbidden", "不允许绝对路径")
        for part in raw.split("/"):
            if part == "":
                raise FileOpError("invalid", "path 含空段")
            if part == "..":
                raise FileOpError("forbidden", "不允许 .. 路径穿越")
            if part == ".":
                raise FileOpError("invalid", "path 含 . 段")
            if any(ord(ch) < 0x20 or ord(ch) == 0x7F for ch in part):
                raise FileOpError("invalid", "path 含控制字符")
        return raw

    @staticmethod
    def _validate_file_name(raw) -> str:
        """Rename target: a single path component, same directory."""
        if not isinstance(raw, str) or raw in ("", ".", "..") \
                or "/" in raw \
                or any(ord(ch) < 0x20 or ord(ch) == 0x7F for ch in raw):
            raise FileOpError("invalid", "文件名不合法")
        return raw

    @staticmethod
    def _within_root(root: Path, resolved: Path) -> bool:
        return resolved == root or root in resolved.parents

    def _jail_file_path(self, root: Path, rel: str,
                        allow_final_escape: bool = False) -> Path:
        """Lexical root/rel after checking every existing component:
        a symlink (intermediate or final) resolving outside the root
        is forbidden. Internal symlinks are followed by the ops.
        allow_final_escape lets delete inspect an escaping final
        link itself so it can report it in failed[] (still refused).
        Nonexistent tails need no check: nothing below a missing
        component can exist to escape through."""
        parts = rel.split("/") if rel else []
        current = root
        for index, part in enumerate(parts):
            current = current / part
            try:
                info = os.lstat(current)
            except (FileNotFoundError, NotADirectoryError):
                break
            except OSError as exc:
                if exc.errno == errno.ELOOP:
                    raise FileOpError("invalid", "符号链接成环")
                raise FileOpError("io", str(exc))
            if statmod.S_ISLNK(info.st_mode):
                if allow_final_escape and index == len(parts) - 1:
                    break
                resolved = Path(os.path.realpath(current))
                if not self._within_root(root, resolved):
                    raise FileOpError(
                        "forbidden", "符号链接指向文件根之外")
        return root.joinpath(*parts) if parts else root

    @staticmethod
    def _file_entry(rel: str, name: str, info) -> dict:
        mode = info.st_mode
        if statmod.S_ISDIR(mode):
            kind, size = "dir", 0
        elif statmod.S_ISLNK(mode):
            kind, size = "link", int(info.st_size)
        else:
            # Regular files, and anything else (fifo/socket/device)
            # under the only remaining enum value; download still
            # refuses non-regular files.
            kind, size = "file", int(info.st_size)
        return {
            "name": name,
            "path": rel,
            "type": kind,
            "size": size,
            "mtime": float(info.st_mtime),
            "mode": oct(statmod.S_IMODE(mode))[2:].rjust(4, "0"),
        }

    def _file_list(self, root: Path, rel: str, hidden: bool) -> dict:
        target = self._jail_file_path(root, rel)
        try:
            info = os.stat(target)
        except (FileNotFoundError, NotADirectoryError):
            raise FileOpError("not_found", "目录不存在")
        except OSError as exc:
            raise FileOpError("io", str(exc))
        if not statmod.S_ISDIR(info.st_mode):
            raise FileOpError("invalid", "不是目录")
        try:
            names = os.listdir(target)
        except OSError as exc:
            raise FileOpError("io", str(exc))
        rows = []
        for name in names:
            if not hidden and name.startswith("."):
                continue
            child_rel = f"{rel}/{name}" if rel else name
            try:
                child_info = os.lstat(target / name)
            except OSError:
                continue  # vanished mid-listing
            entry = self._file_entry(child_rel, name, child_info)
            dir_like = statmod.S_ISDIR(child_info.st_mode)
            if not dir_like and statmod.S_ISLNK(child_info.st_mode):
                # A link to an in-root directory sorts with the
                # directories (its type still reports "link"); an
                # escaping link is shown but never probed further.
                resolved = Path(os.path.realpath(target / name))
                dir_like = self._within_root(root, resolved) \
                    and resolved.is_dir()
            rows.append((dir_like, entry))
        rows.sort(key=lambda row: (not row[0],
                                   row[1]["name"].lower(),
                                   row[1]["name"]))
        truncated = len(rows) > FILE_LIST_LIMIT
        entries = [entry for _, entry in rows[:FILE_LIST_LIMIT]]
        if not rel:
            parent = None
        elif "/" in rel:
            parent = rel.rsplit("/", 1)[0]
        else:
            parent = ""
        return {"path": rel, "parent": parent, "entries": entries,
                "truncated": truncated}

    def _file_stat(self, root: Path, rel: str) -> dict:
        target = self._jail_file_path(root, rel)
        name = rel.rsplit("/", 1)[-1] if rel else ""
        try:
            info = os.lstat(target)
        except (FileNotFoundError, NotADirectoryError):
            # Absence is an answer, not an error.
            return {"name": name, "path": rel, "type": None, "size": 0,
                    "mtime": 0.0, "mode": "0000", "exists": False}
        except OSError as exc:
            raise FileOpError("io", str(exc))
        entry = self._file_entry(rel, name, info)
        entry["exists"] = True
        return entry

    def _file_rename(self, root: Path, rel: str, raw_name) -> dict:
        if not rel:
            raise FileOpError("forbidden", "根目录不可改名")
        name = self._validate_file_name(raw_name)
        target = self._jail_file_path(root, rel)
        try:
            os.lstat(target)
        except (FileNotFoundError, NotADirectoryError):
            raise FileOpError("not_found", "路径不存在")
        except OSError as exc:
            raise FileOpError("io", str(exc))
        parent = rel.rsplit("/", 1)[0] if "/" in rel else ""
        new_rel = f"{parent}/{name}" if parent else name
        if new_rel == rel:
            return {"path": rel, "name": name}  # renaming to itself
        dest = target.with_name(name)
        try:
            os.lstat(dest)
        except FileNotFoundError:
            pass
        except OSError as exc:
            raise FileOpError("io", str(exc))
        else:
            raise FileOpError("conflict", "同名文件已存在")
        try:
            os.rename(target, dest)
        except FileExistsError:
            raise FileOpError("conflict", "同名文件已存在")
        except FileNotFoundError:
            raise FileOpError("not_found", "路径不存在")
        except OSError as exc:
            raise FileOpError("io", str(exc))
        return {"path": new_rel, "name": name}

    @staticmethod
    def _delete_failed(rel: str, code: str, message: str) -> dict:
        # failed[] items are {path, error:<message>, code}: the
        # server aggregates them verbatim into its HTTP response,
        # where error is a display string; code rides along for
        # clients that want the machine-readable reason.
        return {"deleted": [], "failed": [
            {"path": rel, "error": message, "code": code}]}

    def _file_delete(self, root: Path, rel: str,
                     recursive: bool) -> dict:
        """Single path (the server sends one op per path and
        aggregates). Filesystem-level failures are reported in
        data.failed[] with ok=true; malformed/traversing paths, the
        root itself and unknown channels stay top-level errors.
        Deleting an escaping symlink -- even just the link -- is
        refused (conservative), as is recursively deleting a tree
        that contains one: nothing is removed in that case."""
        if not rel:
            raise FileOpError("forbidden", "根目录不可删除")
        target = self._jail_file_path(root, rel, allow_final_escape=True)
        try:
            info = os.lstat(target)
        except (FileNotFoundError, NotADirectoryError):
            return self._delete_failed(rel, "not_found", "路径不存在")
        except OSError as exc:
            return self._delete_failed(rel, "io", str(exc))
        if statmod.S_ISLNK(info.st_mode):
            resolved = Path(os.path.realpath(target))
            if not self._within_root(root, resolved):
                return self._delete_failed(
                    rel, "forbidden", "符号链接指向文件根之外，拒绝删除")
            # Internal link: unlink the link itself, never its target.
            try:
                target.unlink()
            except OSError as exc:
                return self._delete_failed(rel, "io", str(exc))
            return {"deleted": [rel], "failed": []}
        if statmod.S_ISDIR(info.st_mode):
            if not recursive:
                try:
                    target.rmdir()
                except OSError as exc:
                    if exc.errno in (errno.ENOTEMPTY, errno.EEXIST):
                        return self._delete_failed(
                            rel, "conflict", "目录非空，需要递归删除")
                    return self._delete_failed(rel, "io", str(exc))
                return {"deleted": [rel], "failed": []}
            # Pre-scan before removing anything: an escaping symlink
            # anywhere in the tree refuses the whole delete.
            walk_errors: list[OSError] = []
            for dirpath, dirnames, filenames in os.walk(
                    target, onerror=walk_errors.append):
                for entry_name in dirnames + filenames:
                    entry_path = Path(dirpath) / entry_name
                    if entry_path.is_symlink() and not self._within_root(
                            root, Path(os.path.realpath(entry_path))):
                        return self._delete_failed(
                            rel, "forbidden",
                            "目录内含指向文件根之外的符号链接，拒绝删除")
            if walk_errors:
                return self._delete_failed(
                    rel, "io", str(walk_errors[0]))
            try:
                shutil.rmtree(target)
            except OSError as exc:
                return self._delete_failed(rel, "io", str(exc))
            return {"deleted": [rel], "failed": []}
        try:
            target.unlink()
        except OSError as exc:
            return self._delete_failed(rel, "io", str(exc))
        return {"deleted": [rel], "failed": []}

    def _ensure_file_dir(self, root: Path, rel: str) -> Path:
        """Create rel (and missing parents) under root, 0700 for
        created components. Existing directories and in-root links
        to directories are walked through; anything else in the way
        is a conflict. Callers jail-check rel first."""
        current = root
        for part in rel.split("/") if rel else []:
            current = current / part
            try:
                info = os.lstat(current)
            except FileNotFoundError:
                try:
                    os.mkdir(current, 0o700)
                    os.chmod(current, 0o700)
                    continue
                except FileExistsError:
                    raise FileOpError("conflict", "路径已存在")
                except NotADirectoryError:
                    raise FileOpError("conflict", "父路径不是目录")
                except OSError as exc:
                    raise FileOpError("io", str(exc))
            except NotADirectoryError:
                raise FileOpError("conflict", "父路径不是目录")
            except OSError as exc:
                raise FileOpError("io", str(exc))
            if statmod.S_ISDIR(info.st_mode):
                continue
            if statmod.S_ISLNK(info.st_mode) \
                    and self._within_root(
                        root, Path(os.path.realpath(current))) \
                    and current.is_dir():
                continue
            raise FileOpError("conflict", "路径已存在且不是目录")
        return current

    def _file_mkdir(self, root: Path, rel: str,
                    raw_name=None) -> dict:
        # Wire form is mkdir{path:<parent>, name:<new dir>} (the
        # server splits its API path into the two); a frame without
        # name carries the full target path instead. Either way
        # missing parents are created level by level.
        if raw_name is not None:
            name = self._validate_file_name(raw_name)
            rel = f"{rel}/{name}" if rel else name
        if not rel:
            raise FileOpError("conflict", "目录已存在")
        target = self._jail_file_path(root, rel)
        try:
            os.lstat(target)
        except (FileNotFoundError, NotADirectoryError):
            pass
        except OSError as exc:
            raise FileOpError("io", str(exc))
        else:
            raise FileOpError("conflict", "路径已存在")
        self._ensure_file_dir(root, rel)
        return {"path": rel, "name": rel.rsplit("/", 1)[-1]}

    def _file_download(self, root: Path, rel: str, request_id,
                       send) -> dict:
        """Stream the file as 256 KiB file.chunk frames (synchronous
        in the main loop), then return the result data. Oversized
        files answer too_large before any chunk is sent."""
        if not rel:
            raise FileOpError("invalid", "不能下载目录")
        target = self._jail_file_path(root, rel)
        try:
            info = os.stat(target)  # internal links followed
        except (FileNotFoundError, NotADirectoryError):
            raise FileOpError("not_found", "文件不存在")
        except OSError as exc:
            raise FileOpError("io", str(exc))
        if statmod.S_ISDIR(info.st_mode):
            raise FileOpError("invalid", "不能下载目录")
        if not statmod.S_ISREG(info.st_mode):
            raise FileOpError("invalid", "不是普通文件")
        if info.st_size > MAX_FILE_SIZE:
            raise FileOpError(
                "too_large",
                f"文件超过 {MAX_FILE_SIZE // (1024 * 1024)}MiB 上限")
        resolved = Path(os.path.realpath(target))
        if not self._within_root(root, resolved):
            raise FileOpError("forbidden", "符号链接指向文件根之外")
        try:
            fd = os.open(resolved, os.O_RDONLY | os.O_NOFOLLOW
                         | os.O_NONBLOCK)
        except FileNotFoundError:
            raise FileOpError("not_found", "文件不存在")
        except OSError as exc:
            raise FileOpError("io", str(exc))
        digest = hashlib.sha256()
        offset = 0
        with os.fdopen(fd, "rb") as handle:
            opened = os.fstat(handle.fileno())
            if not statmod.S_ISREG(opened.st_mode):
                raise FileOpError("invalid", "不是普通文件")
            if opened.st_size > MAX_FILE_SIZE:
                raise FileOpError(
                    "too_large",
                    f"文件超过 {MAX_FILE_SIZE // (1024 * 1024)}MiB 上限")
            # Read at most the size seen at open: a file growing
            # under us yields a consistent prefix + matching sha.
            remaining = opened.st_size
            while remaining > 0:
                chunk = handle.read(min(FILE_CHUNK_SIZE, remaining))
                if not chunk:
                    break  # shrank under us; report what was sent
                digest.update(chunk)
                send({"type": "file.chunk", "request_id": request_id,
                      "offset": offset,
                      "data": base64.b64encode(chunk).decode("ascii")})
                offset += len(chunk)
                remaining -= len(chunk)
        name = rel.rsplit("/", 1)[-1]
        mime = mimetypes.guess_type(name)[0] \
            or "application/octet-stream"
        return {"size": offset, "sha256": digest.hexdigest(),
                "name": name, "mime": mime}

    @staticmethod
    def _validate_sha256(raw) -> str | None:
        if raw is None:
            return None
        if not isinstance(raw, str) \
                or not re.fullmatch(r"[0-9a-fA-F]{64}", raw):
            raise FileOpError("invalid", "sha256 不合法")
        return raw.lower()

    def _file_upload_begin(self, root: Path, rel: str, frame: dict,
                           request_id: str) -> dict:
        """Open an upload transaction for target rel. The parent
        directory is created when missing (0700, like mkdir);
        overwriting a same-name file is allowed at commit, an
        existing directory is a conflict. A second begin under the
        same request_id replaces (aborts) the previous upload."""
        if not rel:
            raise FileOpError("invalid", "上传目标不能为空")
        size = frame.get("size")
        if isinstance(size, bool) or not isinstance(size, int) \
                or size < 0:
            raise FileOpError("invalid", "size 不合法")
        if size > MAX_FILE_SIZE:
            raise FileOpError(
                "too_large",
                f"文件超过 {MAX_FILE_SIZE // (1024 * 1024)}MiB 上限")
        declared = self._validate_sha256(frame.get("sha256"))
        target = self._jail_file_path(root, rel)
        try:
            info = os.lstat(target)
        except (FileNotFoundError, NotADirectoryError):
            info = None
        except OSError as exc:
            raise FileOpError("io", str(exc))
        if info is not None and statmod.S_ISDIR(info.st_mode):
            raise FileOpError("conflict", "上传目标是已存在的目录")
        parent_rel = rel.rsplit("/", 1)[0] if "/" in rel else ""
        if parent_rel:
            self._ensure_file_dir(root, parent_rel)
            parent = root.joinpath(*parent_rel.split("/"))
        else:
            parent = root
        resolved_parent = Path(os.path.realpath(parent))
        if not self._within_root(root, resolved_parent):
            raise FileOpError("forbidden", "符号链接指向文件根之外")
        # Temp lives in the (resolved) target directory so the
        # commit rename is atomic on one filesystem; hidden name so
        # a plain list never shows a half-uploaded file.
        handle = None
        temp = None
        for _ in range(8):
            candidate = resolved_parent / \
                f".muse-upload-{uuid.uuid4().hex}.tmp"
            try:
                fd = os.open(candidate, os.O_WRONLY | os.O_CREAT
                             | os.O_EXCL, 0o600)
            except FileExistsError:
                continue
            except OSError as exc:
                raise FileOpError("io", f"创建上传临时文件失败：{exc}")
            temp = candidate
            handle = os.fdopen(fd, "wb")
            break
        if handle is None:
            raise FileOpError("io", "创建上传临时文件失败")
        previous = self.file_uploads.get(request_id)
        if previous is not None:
            self._discard_upload(previous)
        self.file_uploads[request_id] = FileUpload(
            request_id=request_id, root=root, rel_path=rel,
            target=target, temp=temp, size=size, handle=handle,
            declared_sha256=declared, last_activity=time.monotonic())
        return {"path": rel, "size": size}

    def _file_upload_finish(self, frame: dict, send,
                            commit: bool) -> dict:
        """upload_commit / upload_abort. The transaction was
        authorised at upload_begin, so path/session are not
        re-checked; a frame carrying channel_id must still name a
        known active channel (unknown/pooled: forbidden) matching
        the upload's root. Abort is idempotent; commit verifies
        received size + sha256, then atomically renames the temp
        over the target. Any commit failure aborts the upload and
        leaves a pre-existing target untouched."""
        request_id = str(frame.get("request_id"))
        upload = self.file_uploads.get(request_id)
        if frame.get("channel_id") is not None:
            root = self._files_root(frame, send)
            if upload is not None and root != upload.root:
                self._discard_upload(upload)
                raise FileOpError(
                    "invalid", "channel_id 与 upload_begin 不一致")
        if upload is None:
            if commit:
                raise FileOpError("invalid", "没有进行中的上传")
            raw_path = frame.get("path")
            return {"path": raw_path if isinstance(raw_path, str)
                    else ""}
        if not commit:
            rel = upload.rel_path
            self._discard_upload(upload)
            return {"path": rel}
        try:
            expected = self._validate_sha256(frame.get("sha256"))
            if expected is not None \
                    and upload.declared_sha256 is not None \
                    and expected != upload.declared_sha256:
                raise FileOpError(
                    "invalid", "sha256 与 upload_begin 声明不一致")
            expected = expected or upload.declared_sha256
            if expected is None:
                raise FileOpError("invalid", "upload_commit 缺少 sha256")
            if upload.received != upload.size:
                raise FileOpError(
                    "invalid",
                    f"上传不完整：收到 {upload.received}/"
                    f"{upload.size} 字节")
            digest = upload.digest.hexdigest()
            if digest != expected:
                raise FileOpError("invalid", "sha256 校验不符")
            # The target may have been swapped since begin (local
            # agent): re-jail before the rename lands anywhere.
            target = self._jail_file_path(upload.root, upload.rel_path)
            try:
                info = os.lstat(target)
            except (FileNotFoundError, NotADirectoryError):
                info = None
            if info is not None and statmod.S_ISDIR(info.st_mode):
                raise FileOpError("conflict", "上传目标是已存在的目录")
            try:
                upload.handle.flush()
                os.fsync(upload.handle.fileno())
                upload.handle.close()
                upload.handle = None
                os.replace(upload.temp, target)
            except OSError as exc:
                raise FileOpError("io", f"上传落盘失败：{exc}")
        except BaseException:
            self._discard_upload(upload)
            raise
        self.file_uploads.pop(request_id, None)
        return {"path": upload.rel_path,
                "name": upload.rel_path.rsplit("/", 1)[-1],
                "size": upload.size, "sha256": digest}

    def handle_channel_create(self, frame: dict, send) -> None:
        """channel.create, completed by the daemon alone from the
        pre-created pool -- no agent round-trip, nothing written to
        control/inbox, no chat woken:

        - already claimed for this request_id -> channel.created again
          (server retries are idempotent);
        - a pooled channel is available -> claim it atomically, send
          `channels` then `channel.created`;
        - pool empty -> queue durably under control/queue/ (no error
          frame) and trigger an emergency replenishment request; the
          poll loop completes it once the pool refills.

        Older queued requests drain first, so a fresh create never
        jumps ahead of one already waiting."""
        request_id = str(frame.get("request_id") or "")
        title = str(frame.get("title") or "")
        if not request_id:
            log.warning("channel.create without request_id rejected")
            send({"type": "channel.error", "request_id": request_id,
                  "error": "缺少 request_id"})
            return
        with self._create_lock:
            # The pool may have been refilled on disk a moment ago.
            self.reload_channels(send)
            existing = self._claimed_for(request_id)
            if existing is not None:
                send({"type": "channel.created",
                      "request_id": request_id,
                      "channel_id": existing.channel_id,
                      "title": existing.title or title})
                # A queue file may linger if an earlier claim persisted
                # but its frames never landed; it is answered now.
                self._discard_queued(request_id)
                return
            if request_id in self._drain_queue(send):
                return  # queued earlier; drain just completed it
            if self._claim_pooled(request_id, title, send) is not None:
                self._discard_queued(request_id)
                return
            self._enqueue_create(request_id, title)
            self._maybe_replenish(emergency=True)

    def _claimed_for(self, request_id: str) -> Channel | None:
        """Active channel already claimed for this request, if any.
        (A pooled entry carrying the request id is not claimed yet;
        _claim_pooled prefers it so it gets activated, not bypassed.)"""
        for channel in self.channels.values():
            if not channel.pooled \
                    and channel.created_by_request == request_id:
                return channel
        return None

    def _claim_pooled(self, request_id: str, title: str, send
                      ) -> Channel | None:
        """Atomically claim one pooled channel for this request.

        Merges into the raw registry JSON (preserving chat_id/hook_id
        and every other field of every entry), writes channels.json
        back atomically at 0600, updates memory, then sends `channels`
        before `channel.created`. Returns None when no pooled channel
        is claimable (empty pool, or an unreadable registry we must
        not overwrite blind). A send failure propagates: the claim is
        already persisted with created_by_request, so the server's
        retry (or the queued copy) completes idempotently.
        Caller holds _create_lock."""
        raw = self._read_raw_registry()
        if raw is None:
            if self.pooled_count():
                log.warning("channels.json unreadable; cannot claim a "
                            "pooled channel safely, queueing instead")
            return None
        candidates = [
            channel_id for channel_id, entry in raw["channels"].items()
            if isinstance(entry, dict) and entry.get("state") == "pooled"
            and CHANNEL_ID_RE.match(str(channel_id))]
        if not candidates:
            # Memory may lag a registry rewritten under us; resync so
            # pooled_count / routing reflect disk before queueing.
            self.channels = self._channels_from_data(raw, warn=False)
            self._registry_sig = self._registry_signature()
            for channel_id in self.channels:
                self._ensure_channel_dirs(channel_id)
            self._note_pool_level()
            return None
        candidates.sort(key=lambda cid: (
            raw["channels"][cid].get("created_by_request") != request_id,
            cid))
        channel_id = candidates[0]
        entry = dict(raw["channels"][channel_id])
        placeholder = entry.get("title")
        final_title = title if title.strip() else (
            placeholder if isinstance(placeholder, str)
            else ("" if placeholder is None else str(placeholder)))
        entry.update(state="active", title=final_title,
                     created_by_request=request_id, title_synced=False)
        raw["channels"][channel_id] = entry
        raw.setdefault("version", 1)
        try:
            self._atomic_write(
                self.registry_path,
                json.dumps(raw, ensure_ascii=False, indent=2) + "\n",
                mode=0o600)
        except OSError as exc:
            log.warning("pool claim write-back failed (%s); queueing "
                        "request_id=%s instead", exc, request_id)
            return None
        self.channels = self._channels_from_data(raw, warn=False)
        self._registry_sig = self._registry_signature()
        self._ensure_channel_dirs(channel_id)
        self._note_pool_level()
        claimed = self.channels[channel_id]
        log.info("channel.create request_id=%s claimed pooled channel "
                 "%s title=%r (pool left=%d)", request_id, channel_id,
                 final_title, self.pooled_count())
        send({"type": "channels", "channels": self.public_channels()})
        send({"type": "channel.created", "request_id": request_id,
              "channel_id": channel_id, "title": claimed.title})
        return claimed

    # -- create queue (pool-empty path) ------------------------------------
    def _enqueue_create(self, request_id: str, title: str) -> None:
        self.control_queue.mkdir(parents=True, exist_ok=True)
        record = {"request_id": request_id, "title": title,
                  "received_at": self._now()}
        path = self.control_queue / f"{safe_stem(request_id)}.json"
        if self._atomic_write_new(
                path, json.dumps(record, ensure_ascii=False, indent=2)):
            log.info("channel.create request_id=%s queued (pool empty) "
                     "-> control/queue/%s", request_id, path.name)
        else:
            log.info("channel.create request_id=%s already queued; "
                     "keeping original queue file", request_id)

    def _discard_queued(self, request_id: str) -> None:
        try:
            (self.control_queue
             / f"{safe_stem(request_id)}.json").unlink()
        except OSError:
            pass

    def _queued_requests(self) -> list[tuple[Path, dict]]:
        """Queued creates in received_at order. Unreadable files move
        to .bad (kept for inspection, cannot spin the poll loop)."""
        queued: list[tuple[float, str, Path, dict]] = []
        if not self.control_queue.is_dir():
            return []
        for path in self.control_queue.glob("*.json"):
            try:
                record = json.loads(path.read_text(encoding="utf-8"))
            except (OSError, ValueError) as exc:
                log.warning("queue file %s unreadable (%s); moved to "
                            ".bad", path, exc)
                self._move_bad(path)
                continue
            if not isinstance(record, dict):
                log.warning("queue file %s is not an object; moved to "
                            ".bad", path)
                self._move_bad(path)
                continue
            received = record.get("received_at")
            if not isinstance(received, (int, float)):
                try:
                    received = path.stat().st_mtime
                except OSError:
                    received = 0.0
            queued.append((float(received), path.name, path, record))
        queued.sort(key=lambda item: (item[0], item[1]))
        return [(path, record) for _r, _n, path, record in queued]

    def _drain_queue(self, send) -> set[str]:
        """Complete queued creates from the pool, oldest first, while
        pooled channels last. Returns the request_ids completed (and
        already answered) here. Queue files are deleted only after
        their frames were sent; a claim persisted before a send
        failure is recognised next time via created_by_request.
        Caller holds _create_lock."""
        completed: set[str] = set()
        for path, record in self._queued_requests():
            request_id = str(record.get("request_id") or path.stem)
            title = str(record.get("title") or "")
            if request_id in completed:
                # Duplicate queue file for a request just answered.
                self._unlink_quiet(path)
                continue
            existing = self._claimed_for(request_id)
            if existing is not None:
                send({"type": "channels",
                      "channels": self.public_channels()})
                send({"type": "channel.created",
                      "request_id": request_id,
                      "channel_id": existing.channel_id,
                      "title": existing.title or title})
            elif self._claim_pooled(request_id, title, send) is None:
                break  # pool empty again; the rest keep waiting
            self._unlink_quiet(path)
            completed.add(request_id)
        return completed

    @staticmethod
    def _unlink_quiet(path: Path) -> None:
        try:
            path.unlink()
        except OSError as exc:
            log.warning("queue cleanup failed %s: %s", path, exc)

    # -- pool replenishment (async, agent-side) -----------------------------
    def _maybe_replenish(self, emergency: bool = False) -> None:
        """Ask the agent to refill the pool when it sits below target.

        Normal path waits until the pool has been below target for
        replenish_delay, so claiming a channel does not instantly wake
        the control chat; a queued create (emergency) asks at once.
        The request is just a file in control/inbox/ -- the daemon
        never waits on it, and hot reload noticing a refilled pool
        stops further requests. Deduped by an unexpired request file;
        expired ones are deleted first so the new file stem can wake
        the control hook again."""
        with self._create_lock:
            self._note_pool_level()
            if self.pool_target <= 0:
                return
            pooled = self.pooled_count()
            if pooled >= self.pool_target:
                return
            now = self._now()
            if not emergency:
                if self._pool_below_since is None:
                    return
                if now - self._pool_below_since < self.replenish_delay:
                    return
            fresh = False
            for path in self.control_inbox.glob("replenish-*.json"):
                try:
                    age = now - path.stat().st_mtime
                except OSError:
                    continue
                if age < REPLENISH_TTL_SECS:
                    fresh = True
                else:
                    self._unlink_quiet(path)
            if fresh:
                return
            record = {"type": "replenish", "pooled": pooled,
                      "target": self.pool_target,
                      "needed": self.pool_target - pooled,
                      "requested_at": now}
            self.control_inbox.mkdir(parents=True, exist_ok=True)
            epoch = int(now)
            try:
                while not self._atomic_write_new(
                        self.control_inbox / f"replenish-{epoch}.json",
                        json.dumps(record, ensure_ascii=False, indent=2)):
                    epoch += 1  # stem collision: next free epoch name
            except OSError as exc:
                log.warning("replenishment request write failed: %s", exc)
                return
            # Restart the delay clock: if the agent consumes the file
            # without refilling, the next ask waits a full delay
            # (emergency asks are still gated by the file dedup above).
            self._pool_below_since = now
            log.info("pool replenishment requested: pooled=%d target=%d "
                     "needed=%d emergency=%s", pooled, self.pool_target,
                     record["needed"], emergency)

    def scan_existing(self) -> None:
        """Rebuild pending jobs from inbox files left by a previous run:
        the main inbox plus every channel inbox. The directory a file
        sits in decides its channel, never the record's own claim.
        Channel directories left on disk are scanned even if the
        registry no longer lists them -- the job was already accepted,
        so finishing it beats orphaning it."""
        self._scan_inbox(self.inbox, None)
        channel_ids = set(self.channels)
        if self.channels_dir.is_dir():
            for child in self.channels_dir.iterdir():
                if child.is_dir() and CHANNEL_ID_RE.match(child.name):
                    channel_ids.add(child.name)
        for channel_id in sorted(channel_ids):
            self._scan_inbox(self._inbox_dir(channel_id), channel_id)
        # Queued creates are durable files; the first poll after
        # reconnect drains them once the pool has channels to claim.
        queued = len(list(self.control_queue.glob("*.json"))) \
            if self.control_queue.is_dir() else 0
        if queued:
            log.info("%d channel.create request(s) still queued for a "
                     "pooled channel", queued)

    def _scan_inbox(self, inbox: Path, channel_id: str | None) -> None:
        if not inbox.is_dir():
            return
        for path in sorted(inbox.glob("*.json")):
            try:
                record = json.loads(path.read_text(encoding="utf-8"))
            except (OSError, ValueError) as exc:
                log.warning("unreadable inbox file %s: %s", path, exc)
                continue
            if not isinstance(record, dict):
                log.warning("inbox file %s is not an object; skipped", path)
                continue
            job_id = str(record.get("id") or path.stem)
            if job_id in self.jobs:
                log.warning("duplicate pending job id=%s in %s; keeping "
                            "first (channel=%s)", job_id, path,
                            self.jobs[job_id].channel_id or "(main)")
                continue
            label = " ".join(str(record.get("text") or "").split())[:60]
            self.jobs[job_id] = Job(
                job_id=job_id,
                session=str(record.get("session") or ""),
                stem=path.stem, label=label, channel_id=channel_id)
            log.info("resumed pending job id=%s session=%s channel=%s",
                     job_id, self.jobs[job_id].session,
                     channel_id or "(main)")

    def resend_states(self, send) -> None:
        for job in list(self.jobs.values()):
            send(self._state_frame(job, running=True))

    # -- outbound ----------------------------------------------------------
    def poll(self, send) -> None:
        """One poll cycle: registry hot reload, legacy control-plane
        results, queued creates drained from the pool, replenishment
        check, agent-initiated channel messages, then job outboxes.
        A send failure propagates (the session reconnects and retries);
        files are only cleaned up after their frame was sent."""
        self.reload_channels(send)
        self.poll_control(send)
        with self._create_lock:
            self._drain_queue(send)
        # Emergency when creates are still queued after draining
        # (pool ran dry mid-queue); delayed trigger otherwise.
        self._maybe_replenish(
            emergency=bool(list(self.control_queue.glob("*.json"))))
        self._expire_file_uploads()
        self.poll_send(send)
        self.poll_outbox(send)

    def poll_control(self, send) -> None:
        """Forward control/outbox/<stem>.done|.error as
        channel.created / channel.error, then clean up the request and
        result files. The stem pairs a result with its request file.
        Legacy path: new creates claim from the pool and never land
        here, but in-flight pre-pool requests still complete this way."""
        if not self.control_outbox.is_dir():
            return
        results = sorted(
            [*self.control_outbox.glob("*.done"),
             *self.control_outbox.glob("*.error")],
            key=lambda p: p.name)
        for path in results:
            is_done = path.name.endswith(".done")
            stem = path.name[:-(len(".done") if is_done else len(".error"))]
            if not stem:
                continue
            inbox_path = self.control_inbox / f"{stem}.json"
            request_id, inbox_title = stem, ""
            try:
                record = json.loads(inbox_path.read_text(encoding="utf-8"))
                if isinstance(record, dict):
                    request_id = str(record.get("request_id") or stem)
                    inbox_title = str(record.get("title") or "")
            except (OSError, ValueError):
                pass  # missing request file: the stem is the request id
            try:
                raw = path.read_text(encoding="utf-8", errors="replace")
            except OSError as exc:
                log.warning("control result unreadable %s: %s", path, exc)
                continue
            if is_done:
                channel_id, title = None, inbox_title
                try:
                    payload = json.loads(raw)
                    if isinstance(payload, dict):
                        candidate = payload.get("channel_id")
                        if isinstance(candidate, str) \
                                and CHANNEL_ID_RE.match(candidate):
                            channel_id = candidate
                        if isinstance(payload.get("title"), str) \
                                and payload["title"]:
                            title = payload["title"]
                except ValueError:
                    pass
                if channel_id is None:
                    log.warning("control result %s has no valid "
                                "channel_id; reporting channel.error", path)
                    send({"type": "channel.error",
                          "request_id": request_id,
                          "error": "控制面结果无效"})
                else:
                    send({"type": "channel.created",
                          "request_id": request_id,
                          "channel_id": channel_id, "title": title})
                    log.info("channel.created request_id=%s channel=%s",
                             request_id, channel_id)
            else:
                error = raw.strip()
                try:
                    payload = json.loads(raw)
                    if isinstance(payload, dict) and payload.get("error"):
                        error = str(payload["error"])
                except ValueError:
                    pass  # plain-text error file
                send({"type": "channel.error", "request_id": request_id,
                      "error": error or "未知错误"})
                log.info("channel.error request_id=%s: %s",
                         request_id, (error or "未知错误")[:200])
            # Only reached after a successful send.
            for done_path in (inbox_path, path):
                try:
                    done_path.unlink()
                except FileNotFoundError:
                    pass
                except OSError as exc:
                    log.warning("control cleanup failed %s: %s",
                                done_path, exc)

    def poll_send(self, send) -> None:
        """Forward agent-initiated messages dropped in
        channels/<cid>/outbox/send/<msg>.json ({session?, id?, text,
        attachments?}) as `message` frames. `attachments` is a path
        list uploaded first (needs `session` for the upload URL);
        per-file failures append a note to the text and never block
        the message. Bad/empty files are moved to .bad so they
        cannot spin the poll loop, but stay on disk for inspection.
        Pooled channels are skipped: unclaimed, they must not emit
        frames for a channel the server has never been told about."""
        for channel_id in sorted(self.channels):
            if self.channels[channel_id].pooled:
                continue
            send_dir = self._outbox_dir(channel_id) / "send"
            if not send_dir.is_dir():
                continue
            for path in sorted(send_dir.glob("*.json")):
                try:
                    record = json.loads(path.read_text(encoding="utf-8"))
                except (OSError, ValueError) as exc:
                    log.warning("send file %s unreadable (%s); moved to "
                                ".bad", path, exc)
                    self._move_bad(path)
                    continue
                text = record.get("text") if isinstance(record, dict) \
                    else None
                raw_attachments = record.get("attachments") \
                    if isinstance(record, dict) else None
                has_attachments = isinstance(raw_attachments, list) \
                    and bool(raw_attachments)
                if not isinstance(text, str):
                    text = "" if has_attachments else None
                if text is None or (not text.strip()
                                    and not has_attachments):
                    log.warning("send file %s has no text; moved to .bad",
                                path)
                    self._move_bad(path)
                    continue
                session = record.get("session")
                session_str = None if session is None else str(session)
                metas: list[dict] = []
                if raw_attachments is not None:
                    metas, failures = self._send_attachments(
                        raw_attachments, session_str or "", channel_id)
                    text = self._append_attachment_failures(
                        text, failures)
                frame = {"type": "message", "channel_id": channel_id,
                         "session": session_str,
                         "id": str(record.get("id") or path.stem),
                         "text": text}
                if metas:
                    frame["attachments"] = metas
                send(frame)
                try:
                    path.unlink()
                except OSError as exc:
                    log.warning("send cleanup failed %s: %s", path, exc)

    @staticmethod
    def _move_bad(path: Path) -> None:
        try:
            os.replace(path, path.with_name(path.name + ".bad"))
        except OSError as exc:
            log.warning("cannot move %s to .bad: %s", path, exc)

    def poll_outbox(self, send) -> None:
        for job in list(self.jobs.values()):
            if job.headless:
                continue  # worker thread owns its frames
            self._poll_job(job, send)

    def _poll_job(self, job: Job, send) -> None:
        outbox = self._outbox_dir(job.channel_id)
        delta_path = outbox / f"{job.stem}.delta"
        done_path = outbox / f"{job.stem}.done"
        error_path = outbox / f"{job.stem}.error"

        if delta_path.exists():
            try:
                size = delta_path.stat().st_size
                if size < job.delta_offset:  # rewritten/truncated: restart
                    job.delta_offset = 0
                    job.decoder.reset()
                if size > job.delta_offset:
                    with delta_path.open("rb") as fh:
                        fh.seek(job.delta_offset)
                        chunk = fh.read()
                    text = job.decoder.decode(chunk)
                    # Advance offset only after a successful send so a
                    # dropped connection replays this increment.
                    if text:
                        send(self._frame("delta", job.channel_id,
                                         session=job.session,
                                         id=job.job_id, text=text))
                    job.delta_offset += len(chunk)
            except OSError as exc:
                log.warning("delta read failed id=%s: %s", job.job_id, exc)
                return

        final = None
        if done_path.exists():
            final = ("done", done_path)
        elif error_path.exists():
            final = ("error", error_path)
        if final is None:
            return
        kind, path = final
        try:
            content = path.read_text(encoding="utf-8", errors="replace")
        except OSError as exc:
            log.warning("final read failed id=%s: %s", job.job_id, exc)
            return
        if kind == "done":
            # Plain text is the legacy shape. A JSON envelope carrying
            # an `attachments` path list ({text, attachments:[...]})
            # opts into attachment upload; JSON without that key is
            # still plain reply text, verbatim.
            text = content
            raw_attachments = None
            stripped = content.strip()
            if stripped.startswith("{"):
                try:
                    payload = json.loads(stripped)
                except ValueError:
                    payload = None
                if isinstance(payload, dict) \
                        and "attachments" in payload:
                    raw_attachments = payload["attachments"]
                    payload_text = payload.get("text")
                    text = payload_text \
                        if isinstance(payload_text, str) else ""
            if not text and delta_path.exists():
                text = delta_path.read_text(encoding="utf-8",
                                            errors="replace")
            frame = self._frame("done", job.channel_id,
                                session=job.session, id=job.job_id,
                                text=text)
            if raw_attachments is not None:
                metas, failures = self._send_attachments(
                    raw_attachments, job.session, job.channel_id)
                frame["text"] = self._append_attachment_failures(
                    text, failures)
                if metas:
                    frame["attachments"] = metas
            send(frame)
            log.info("done id=%s session=%s channel=%s chars=%d "
                     "attachments=%d",
                     job.job_id, job.session, job.channel_id or "(main)",
                     len(frame["text"]),
                     len(frame.get("attachments") or []))
        else:
            send(self._frame("error", job.channel_id, session=job.session,
                             id=job.job_id,
                             error=content.strip() or "unknown error"))
            log.info("error id=%s session=%s channel=%s: %s",
                     job.job_id, job.session, job.channel_id or "(main)",
                     content.strip()[:200])
        send(self._state_frame(job, running=False))
        self._cleanup(job)
        del self.jobs[job.job_id]

    def _cleanup(self, job: Job) -> None:
        for path in (self._inbox_dir(job.channel_id) / f"{job.stem}.json",
                     self._outbox_dir(job.channel_id) / f"{job.stem}.delta",
                     self._outbox_dir(job.channel_id) / f"{job.stem}.done",
                     self._outbox_dir(job.channel_id) / f"{job.stem}.error"):
            try:
                path.unlink()
            except FileNotFoundError:
                pass
            except OSError as exc:
                log.warning("cleanup failed %s: %s", path, exc)

    @staticmethod
    def _atomic_write(path: Path, content: str,
                      mode: int | None = None) -> None:
        FileBridge._atomic_write_bytes(
            path, content.encode("utf-8"), mode=mode)

    @staticmethod
    def _atomic_write_bytes(path: Path, content: bytes,
                            mode: int | None = None) -> None:
        tmp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
        try:
            with tmp.open("wb") as fh:
                fh.write(content)
                fh.flush()
                os.fsync(fh.fileno())
            if mode is not None:
                os.chmod(tmp, mode)
            os.replace(tmp, path)
        except BaseException:
            try:
                tmp.unlink()
            except OSError:
                pass
            raise

    @staticmethod
    def _atomic_write_new(path: Path, content: str) -> bool:
        """Atomically create `path` only if absent (tmp + hard link, so
        readers never see a partial file and an existing file is never
        overwritten). Returns False when the file already existed."""
        tmp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
        with tmp.open("w", encoding="utf-8") as fh:
            fh.write(content)
            fh.flush()
            os.fsync(fh.fileno())
        try:
            os.link(tmp, path)
            return True
        except FileExistsError:
            return False
        finally:
            try:
                tmp.unlink()
            except OSError:
                pass


# --------------------------------------------------------------------------
# Daemon
# --------------------------------------------------------------------------

def resolve_muse_id(env_value: str | None, id_file: Path) -> str:
    """Stable per-Muse registration id.

    Precedence: MUSE_LINK_ID env > ~/.muse-link-id file > freshly generated
    uuid4 persisted to that file (O_EXCL create, so two daemons racing on
    first run converge on the winner's id). An empty/blank file is treated
    as missing and rewritten. If the file cannot be written at all, fall
    back to an ephemeral id for this process (logged) rather than refusing
    to register -- it just will not be stable across restarts.
    """
    env_id = (env_value or "").strip()
    if env_id:
        return env_id
    try:
        existing = id_file.read_text(encoding="utf-8").strip()
    except OSError:
        existing = ""
    if existing:
        return existing
    muse_id = str(uuid.uuid4())
    try:
        fd = os.open(id_file, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    except FileExistsError:
        # Lost the first-run race (or a blank file is in the way): re-read;
        # only rewrite when it is still blank.
        try:
            existing = id_file.read_text(encoding="utf-8").strip()
        except OSError:
            existing = ""
        if existing:
            return existing
        try:
            id_file.write_text(muse_id + "\n", encoding="utf-8")
        except OSError as exc:
            log.warning("cannot persist muse_id to %s (%s); "
                        "using ephemeral id", id_file, exc)
        return muse_id
    except OSError as exc:
        log.warning("cannot persist muse_id to %s (%s); using ephemeral id",
                    id_file, exc)
        return muse_id
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        fh.write(muse_id + "\n")
    log.info("generated muse_id %s -> %s", muse_id, id_file)
    return muse_id


def _env_pool_target(raw: str | None) -> int:
    try:
        return max(0, int(str(raw).strip()))
    except (TypeError, ValueError):
        if raw:
            log.warning("MUSE_LINK_POOL_TARGET=%r invalid; using %d",
                        raw, DEFAULT_POOL_TARGET)
        return DEFAULT_POOL_TARGET


def _env_replenish_delay(raw: str | None) -> float:
    try:
        return max(0.0, float(str(raw).strip()))
    except (TypeError, ValueError):
        if raw:
            log.warning("MUSE_LINK_REPLENISH_DELAY_SECS=%r invalid; "
                        "using %.0f", raw, DEFAULT_REPLENISH_DELAY_SECS)
        return DEFAULT_REPLENISH_DELAY_SECS


@dataclass
class Config:
    url: str
    token: str
    home: Path
    agent: str
    muse_id: str = ""
    name: str = DEFAULT_NAME
    capabilities: tuple = CAPABILITIES
    pool_target: int = DEFAULT_POOL_TARGET
    replenish_delay: float = DEFAULT_REPLENISH_DELAY_SECS
    # Read-only model identity for the Chat model chip (model_label
    # cap, model_switch stays False: no picker, the model is whatever
    # the Muse runtime runs). Static declaration, defaulting to the
    # current runtime model; MUSE_LINK_PROVIDER / MUSE_LINK_MODEL /
    # MUSE_LINK_EFFORT override, and explicitly setting provider and
    # model empty hides the chip. When the runtime model changes,
    # update these defaults (or the env) -- nothing probes it live.
    provider: str = "Muse"
    model: str = "Muse Spark"
    effort: str = ""
    scopes: tuple = SCOPE_KEYS
    headless_enabled: bool = False
    headless_account_id: str = ""
    headless_account_file: str = ""
    headless_worker: tuple = ()
    headless_timeout: float = 600.0

    def hello_frame(self, channels: list[dict] | None = None) -> dict:
        """Registration frame: identity (muse_id/name) + capabilities, so
        the server can tell multiple connected Muses apart and route
        chat/relay work only to Muses that declared support for it.
        ``capabilities`` keeps the legacy routing list; ``chat_capabilities``
        is the unified Chat dict clients gate UI on. ``channels`` is the
        side-chat registry's public shape ([{channel_id, kind, title}],
        always present, empty when no channel is registered); chat_id
        never leaves this machine."""
        frame = {
            "type": "hello",
            "agent": self.agent,
            "version": 1,
            "muse_id": self.muse_id,
            "name": self.name,
            "capabilities": list(self.capabilities),
            "chat_capabilities": dict(CHAT_CAPABILITIES),
            "scopes": {key: key in self.scopes for key in SCOPE_KEYS},
            "channels": list(channels) if channels else [],
        }
        model = {k: v for k, v in (("provider", self.provider),
                                   ("model", self.model),
                                   ("effort", self.effort)) if v}
        if model:
            frame["model"] = model
        return frame

    @classmethod
    def from_env(cls) -> "Config":
        token = read_link_token()
        if token.startswith("twml_"):
            url = urllib.parse.urlsplit(os.environ.get("MUSE_LINK_URL", ""))
            if (url.scheme != "wss" or not url.hostname or url.username is not None
                    or url.query or url.fragment):
                raise SystemExit("set MUSE_LINK_URL to your wss:// server")
            if not os.environ.get("MUSE_LINK_ID", "").strip():
                raise SystemExit("set MUSE_LINK_ID to the issued deployment ID")
        home = Path(os.environ.get(
            "MUSE_LINK_HOME", str(Path.home() / "workspace" / "muse-link"))
        ).expanduser()
        return cls(
            url=os.environ.get("MUSE_LINK_URL", DEFAULT_URL),
            token=token,
            home=home,
            agent=os.environ.get("MUSE_LINK_AGENT", "muse"),
            muse_id=resolve_muse_id(os.environ.get("MUSE_LINK_ID"),
                                    Path.home() / ".muse-link-id"),
            name=(os.environ.get("MUSE_LINK_NAME", "").strip()
                  or DEFAULT_NAME),
            # Present-but-empty env hides that field (see Config.model).
            provider=(os.environ["MUSE_LINK_PROVIDER"].strip()[:80]
                      if "MUSE_LINK_PROVIDER" in os.environ else "Muse"),
            model=(os.environ["MUSE_LINK_MODEL"].strip()[:120]
                   if "MUSE_LINK_MODEL" in os.environ else "Muse Spark"),
            effort=os.environ.get("MUSE_LINK_EFFORT", "").strip()[:40],
            scopes=tuple(
                key for key in SCOPE_KEYS
                if key in {part.strip() for part in
                           os.environ.get("MUSE_LINK_SCOPES", "").split(",")
                           if part.strip()}
            ) if os.environ.get("MUSE_LINK_SCOPES", "").strip()
            else SCOPE_KEYS,
            pool_target=_env_pool_target(
                os.environ.get("MUSE_LINK_POOL_TARGET")),
            replenish_delay=_env_replenish_delay(
                os.environ.get("MUSE_LINK_REPLENISH_DELAY_SECS")),
            headless_enabled=os.environ.get(
                "MUSE_HEADLESS_ENABLED", "").strip() in ("1", "true"),
            headless_account_id=os.environ.get(
                "MUSE_HEADLESS_ACCOUNT_ID", "").strip(),
            headless_account_file=os.environ.get(
                "MUSE_HEADLESS_ACCOUNT_FILE", "").strip(),
            headless_worker=tuple(os.environ.get(
                "MUSE_HEADLESS_WORKER", "").split()),
            headless_timeout=float(os.environ.get(
                "MUSE_HEADLESS_TIMEOUT_SECS") or 600),
        )


class Daemon:
    def __init__(self, config: Config) -> None:
        self.config = config
        self.bridge = FileBridge(
            config.home, pool_target=config.pool_target,
            replenish_delay=config.replenish_delay,
            http_base=http_base_from_ws_url(config.url),
            token=config.token,
            headless_runner=self._headless_runner(config))
        self.stop_event = threading.Event()
        self._conn: WSConnection | None = None


    @staticmethod
    def _headless_runner(config):
        """None unless MUSE_HEADLESS_ENABLED=1 (default off)."""
        if not config.headless_enabled:
            return None
        worker = list(config.headless_worker) or [
            shutil.which("node") or "node",
            str(Path(__file__).resolve().parent
                / "headless" / "worker.mjs")]
        http_base = http_base_from_ws_url(config.url)

        def credential_fn(account_id):
            account_id = account_id or config.headless_account_id
            if config.headless_account_file:
                path = Path(config.headless_account_file).expanduser()
                mode = path.stat().st_mode & 0o777
                if mode & 0o077:
                    log.warning("headless account file %s is %o, "
                                "expected 0600", path, mode)
                return json.loads(path.read_text(encoding="utf-8"))
            if not account_id:
                raise ValueError(
                    "未配置 MUSE_HEADLESS_ACCOUNT_ID / 账号文件")
            url = "%s/api/muse/link/accounts/%s" % (
                http_base, urllib.parse.quote(account_id, safe=""))
            request = urllib.request.Request(url, headers={
                "X-Muse-Link-Token": config.token,
                "X-Muse-Id": config.muse_id})
            opener = _proxy_opener(url)
            with opener.open(request, timeout=15) as response:
                payload = json.loads(response.read().decode())
            return payload["credential"]

        log.info("headless Noise backend enabled (worker=%s)",
                 " ".join(worker))
        return HeadlessRunner(worker, credential_fn,
                              timeout=config.headless_timeout)

    def request_stop(self, *_args) -> None:
        log.info("stop requested")
        self.stop_event.set()
        if self._conn is not None:
            self._conn.close()

    def run(self) -> int:
        self.bridge.scan_existing()
        backoff = BACKOFF_MIN
        while not self.stop_event.is_set():
            started = time.monotonic()
            hello_ok = False
            try:
                hello_ok = self._session()
            except (ConnectionError, OSError, ValueError) as exc:
                if not self.stop_event.is_set():
                    log.warning("session ended: %s", exc)
            if self.stop_event.is_set():
                break
            if hello_ok or time.monotonic() - started > 30:
                backoff = BACKOFF_MIN
            delay = backoff + random.uniform(0, min(1.0, backoff * 0.3))
            log.info("reconnecting in %.1fs", delay)
            self.stop_event.wait(delay)
            backoff = min(BACKOFF_MAX, backoff * 2)
        log.info("daemon stopped")
        return 0

    def _session(self) -> bool:
        """One connection lifetime. Returns True if hello_ok was seen."""
        conn = WSConnection.connect(self.config.url, self.config.token)
        self._conn = conn
        log.info("websocket connected to %s", self.config.url)
        incoming: queue.Queue = queue.Queue()

        def reader() -> None:
            try:
                while True:
                    incoming.put(conn.recv_message())
            except Exception as exc:  # noqa: BLE001 - reported via queue
                incoming.put(exc)

        thread = threading.Thread(target=reader, name="ws-reader", daemon=True)
        thread.start()
        hello_ok = False
        try:
            # Pick up registry changes made while disconnected; the
            # hello itself carries the list, no channels frame needed.
            self.bridge.reload_channels()
            conn.send_json(self.config.hello_frame(
                self.bridge.public_channels()))
            # Resend unfinished state right after hello so the server UI
            # reflects jobs still being worked on across a reconnect.
            self.bridge.resend_states(conn.send_json)
            last_inbound = time.monotonic()
            last_heartbeat = time.monotonic()
            while not self.stop_event.is_set():
                try:
                    item = incoming.get(timeout=POLL_INTERVAL)
                except queue.Empty:
                    item = None
                now = time.monotonic()
                if isinstance(item, Exception):
                    raise ConnectionClosed(str(item)) from item
                if isinstance(item, str):
                    last_inbound = now
                    if self._handle_frame(item, conn):
                        hello_ok = True
                self.bridge.poll(conn.send_json)
                if now - last_heartbeat >= HEARTBEAT_INTERVAL:
                    conn.send_json({"type": "ping"})
                    last_heartbeat = now
                if now - last_inbound >= LIVENESS_TIMEOUT:
                    raise ConnectionClosed(
                        f"no inbound frame for {LIVENESS_TIMEOUT:.0f}s")
        finally:
            # Uploads belong to this connection: a dropped session
            # aborts them (temp removed) rather than leaking handles
            # into the next one.
            self.bridge.abort_file_uploads()
            conn.close()
            self._conn = None
        return hello_ok

    def _handle_frame(self, raw: str, conn: WSConnection) -> bool:
        """Returns True when the frame was hello_ok."""
        try:
            frame = json.loads(raw)
        except ValueError:
            log.warning("non-JSON frame ignored: %.120r", raw)
            return False
        if not isinstance(frame, dict):
            log.warning("non-object frame ignored: %.120r", raw)
            return False
        kind = frame.get("type")
        if kind == "hello_ok":
            log.info("hello_ok queued=%s", frame.get("queued"))
            return True
        if kind == "pong":
            return False
        if kind == "error":
            # Server rejected one of our frames (cross-Muse, unknown
            # session/prompt, channel mismatch): log the code, never
            # retry blindly.
            log.warning("server frame error code=%s session=%s id=%s",
                        frame.get("code"), frame.get("session"),
                        frame.get("id"))
            return False
        if kind == "prompt":
            self.bridge.handle_prompt(frame, conn.send_json)
            return False
        if kind == "cancel":
            self.bridge.handle_cancel(frame, conn.send_json)
            return False
        if kind == "channel.create":
            self.bridge.handle_channel_create(frame, conn.send_json)
            return False
        if kind == "file.op":
            self.bridge.handle_file_op(frame, conn.send_json)
            return False
        if kind == "file.chunk":
            self.bridge.handle_file_chunk(frame, conn.send_json)
            return False
        log.info("unknown frame type ignored: %r", kind)
        return False


# --------------------------------------------------------------------------
# Entry point
# --------------------------------------------------------------------------

def setup_logging(home: Path) -> None:
    home.mkdir(parents=True, exist_ok=True)
    fmt = logging.Formatter("%(asctime)s %(levelname)s %(message)s")
    file_handler = logging.handlers.RotatingFileHandler(
        home / "daemon.log", maxBytes=1_000_000, backupCount=3,
        encoding="utf-8")
    file_handler.setFormatter(fmt)
    stream_handler = logging.StreamHandler(sys.stderr)
    stream_handler.setFormatter(fmt)
    root = logging.getLogger("muse-link")
    root.setLevel(logging.INFO)
    root.handlers = [file_handler, stream_handler]
    root.propagate = False


_lock_fd = None  # kept open for the process lifetime


def acquire_single_instance_lock(home: Path) -> None:
    global _lock_fd
    lock_path = home / "daemon.lock"
    fd = os.open(lock_path, os.O_CREAT | os.O_RDWR, 0o644)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError as exc:
        os.close(fd)
        if exc.errno in (errno.EACCES, errno.EAGAIN):
            raise SystemExit("another muse-link daemon is already running "
                             f"(lock: {lock_path})") from exc
        raise
    os.ftruncate(fd, 0)
    os.write(fd, f"{os.getpid()}\n".encode())
    _lock_fd = fd
    (home / "daemon.pid").write_text(f"{os.getpid()}\n", encoding="utf-8")


def read_link_token() -> str:
    legacy = os.environ.get("MUSE_LINK_TOKEN", "").strip()
    if legacy:
        if legacy.startswith("twml_"):
            raise SystemExit("use --install-token, then unset MUSE_LINK_TOKEN")
        return legacy
    path = Path.home() / ".muse-link-token"
    try:
        with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)) as f:
            info = os.fstat(f.fileno())
            if (not statmod.S_ISREG(info.st_mode) or info.st_uid != os.getuid()
                    or statmod.S_IMODE(info.st_mode) != 0o600):
                raise SystemExit("~/.muse-link-token must be an owned regular file, mode 0600")
            token = f.read(4096).strip()
    except OSError:
        raise SystemExit("missing or unsafe ~/.muse-link-token") from None
    if not token or "\n" in token or "\r" in token:
        raise SystemExit("invalid ~/.muse-link-token")
    return token


def install_link_token():
    import getpass
    import tempfile
    if not sys.stdin.isatty():
        raise SystemExit("run --install-token in a terminal")
    token = getpass.getpass("Muse link token: ").strip()
    if not re.fullmatch(r"twml_[A-Za-z0-9_-]{43}",token):
        raise SystemExit("invalid managed token")
    path = Path.home() / ".muse-link-token"
    with tempfile.TemporaryDirectory(dir=path.parent) as tmp:
        fresh = Path(tmp) / "token"
        with os.fdopen(os.open(fresh, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600),"w") as f:
            os.fchmod(f.fileno(),0o600)
            f.write(token + "\n")
        os.replace(fresh,path)


def main() -> int:
    if sys.argv[1:] == ["--install-token"]:
        install_link_token()
        return 0
    config = Config.from_env()
    setup_logging(config.home)
    acquire_single_instance_lock(config.home)
    daemon = Daemon(config)
    signal.signal(signal.SIGTERM, daemon.request_stop)
    signal.signal(signal.SIGINT, daemon.request_stop)
    log.info("muse-link daemon starting: url=%s home=%s agent=%s "
             "muse_id=%s name=%s pid=%d",
             config.url, config.home, config.agent, config.muse_id,
             config.name, os.getpid())
    try:
        return daemon.run()
    finally:
        try:
            (config.home / "daemon.pid").unlink()
        except OSError:
            pass


if __name__ == "__main__":
    sys.exit(main())
