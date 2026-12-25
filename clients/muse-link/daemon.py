#!/usr/bin/env python3
"""Muse link daemon: resident bridge between TmuxWeb server and local Muse.

Pure-stdlib WebSocket client (no third-party `websockets` in the sandbox):
handshake + frame codec + ping/pong + fragmentation, optionally tunnelled
through an HTTP CONNECT proxy (HTTPS_PROXY / HTTP_PROXY).

Wire contract (JSON text frames, discriminated by "type"):
  daemon -> server:
    hello {agent, version:1, muse_id, name, capabilities:["chat","relay"]}
    ack   {id}
    state {session, running, label}
    delta {session, id, text}
    done  {session, id, text}
    error {session, id, error}
    ping  {}
  server -> daemon:
    hello_ok {queued}
    prompt   {session, id, text, source, caller}
    pong     {}

File bridge under MUSE_LINK_HOME (default ~/workspace/muse-link):
  inbox/<id>.json    prompt, written atomically by the daemon
  outbox/<id>.delta  agent appends streaming text; daemon forwards increments
  outbox/<id>.done   agent writes final full text (atomically); daemon sends
                     `done`, state running=false, then cleans up all files
  outbox/<id>.error  agent writes error message; same finalisation via `error`

Config (env):
  MUSE_LINK_URL    default wss://tmux.122990.xyz/api/muse/link
  MUSE_LINK_TOKEN  else read ~/.muse-link-token; never logged
  MUSE_LINK_HOME   default ~/workspace/muse-link
  MUSE_LINK_AGENT  default "muse"
  MUSE_LINK_ID     else read ~/.muse-link-id, generating+persisting one
                   (uuid4) on first run; each Muse registers its own id
  MUSE_LINK_NAME   default "巨妍" (display name in hello)
  HTTPS_PROXY / HTTP_PROXY / NO_PROXY honoured for the CONNECT tunnel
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
import os
import queue
import random
import re
import signal
import socket
import ssl
import struct
import sys
import threading
import time
import urllib.parse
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
CAPABILITIES = ("chat", "relay")
# Unified Chat capabilities (0.130.0): the same isomorphic dict every
# chat surface reports (pane / dsh / muse), so clients gate UI on cap
# fields only, never on id prefixes. This daemon declares what the
# file bridge can actually honour: transcript/translate/share/handoff
# are server-side adaptations over the message store, queue+interrupt
# ride the cancel frame, rename/archive are server session ops.
# attachments/files/model_switch stay False until the bridge can carry
# them -- a cap the daemon does not report renders no button at all
# (fail-closed), never a dead one.
CHAT_CAPABILITIES = {
    "terminal": False,
    "transcript": True,
    "translate": True,
    "share": True,
    "handoff_source": True,
    "handoff_target": True,
    "model_label": True,
    "model_switch": False,
    "attachments": False,
    "files": False,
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
    if url.scheme == "wss":
        raw = os.environ.get("HTTPS_PROXY") or os.environ.get("https_proxy")
    else:
        raw = os.environ.get("HTTP_PROXY") or os.environ.get("http_proxy")
    if not raw:
        return None
    if "://" not in raw:
        raw = "http://" + raw
    return urllib.parse.urlparse(raw)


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


@dataclass
class Job:
    job_id: str
    session: str
    stem: str
    label: str = ""
    delta_offset: int = 0
    decoder: codecs.IncrementalDecoder = field(
        default_factory=lambda: codecs.getincrementaldecoder("utf-8")("replace"))


class FileBridge:
    """Owns inbox/outbox and the pending-job table. All send operations go
    through the `send` callable passed in (dict -> None, raises on failure);
    a job is only cleaned up after its final frames were sent."""

    def __init__(self, home: Path) -> None:
        self.home = home
        self.inbox = home / "inbox"
        self.outbox = home / "outbox"
        self.inbox.mkdir(parents=True, exist_ok=True)
        self.outbox.mkdir(parents=True, exist_ok=True)
        self.jobs: dict[str, Job] = {}

    # -- inbound -----------------------------------------------------------
    def handle_prompt(self, frame: dict, send) -> None:
        job_id = str(frame.get("id") or "")
        session = str(frame.get("session") or "")
        if not job_id:
            log.warning("prompt without id ignored (session=%r)", session)
            return
        label = " ".join(str(frame.get("text") or "").split())[:60]
        existing = self.jobs.get(job_id)
        if existing is None:
            job = Job(job_id=job_id, session=session,
                      stem=safe_stem(job_id), label=label)
            record = {
                "id": job_id,
                "session": session,
                "text": frame.get("text") or "",
                "source": frame.get("source"),
                "caller": frame.get("caller"),
                "received_at": time.time(),
            }
            self._atomic_write(self.inbox / f"{job.stem}.json",
                               json.dumps(record, ensure_ascii=False, indent=2))
            self.jobs[job_id] = job
            log.info("prompt id=%s session=%s chars=%d -> inbox/%s.json",
                     job_id, session, len(record["text"]), job.stem)
        else:
            job = existing
            log.info("duplicate prompt id=%s; re-acking only", job_id)
        send({"type": "ack", "id": job_id})
        send({"type": "state", "session": job.session,
              "running": True, "label": job.label})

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
        self._cleanup(job)
        log.info("cancelled id=%s session=%s", job_id, job.session)
        send({"type": "error", "session": job.session, "id": job_id,
              "error": "已取消"})
        send({"type": "state", "session": job.session,
              "running": False, "label": job.label})

    def scan_existing(self) -> None:
        """Rebuild pending jobs from inbox files left by a previous run."""
        for path in sorted(self.inbox.glob("*.json")):
            try:
                record = json.loads(path.read_text(encoding="utf-8"))
            except (OSError, ValueError) as exc:
                log.warning("unreadable inbox file %s: %s", path.name, exc)
                continue
            job_id = str(record.get("id") or path.stem)
            if job_id in self.jobs:
                continue
            label = " ".join(str(record.get("text") or "").split())[:60]
            self.jobs[job_id] = Job(job_id=job_id,
                                    session=str(record.get("session") or ""),
                                    stem=path.stem, label=label)
            log.info("resumed pending job id=%s session=%s",
                     job_id, self.jobs[job_id].session)

    def resend_states(self, send) -> None:
        for job in list(self.jobs.values()):
            send({"type": "state", "session": job.session,
                  "running": True, "label": job.label})

    # -- outbound ----------------------------------------------------------
    def poll_outbox(self, send) -> None:
        for job in list(self.jobs.values()):
            self._poll_job(job, send)

    def _poll_job(self, job: Job, send) -> None:
        delta_path = self.outbox / f"{job.stem}.delta"
        done_path = self.outbox / f"{job.stem}.done"
        error_path = self.outbox / f"{job.stem}.error"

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
                        send({"type": "delta", "session": job.session,
                              "id": job.job_id, "text": text})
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
            if not content and delta_path.exists():
                content = delta_path.read_text(encoding="utf-8",
                                               errors="replace")
            send({"type": "done", "session": job.session,
                  "id": job.job_id, "text": content})
            log.info("done id=%s session=%s chars=%d",
                     job.job_id, job.session, len(content))
        else:
            send({"type": "error", "session": job.session,
                  "id": job.job_id, "error": content.strip() or "unknown error"})
            log.info("error id=%s session=%s: %s",
                     job.job_id, job.session, content.strip()[:200])
        send({"type": "state", "session": job.session,
              "running": False, "label": job.label})
        self._cleanup(job)
        del self.jobs[job.job_id]

    def _cleanup(self, job: Job) -> None:
        for path in (self.inbox / f"{job.stem}.json",
                     self.outbox / f"{job.stem}.delta",
                     self.outbox / f"{job.stem}.done",
                     self.outbox / f"{job.stem}.error"):
            try:
                path.unlink()
            except FileNotFoundError:
                pass
            except OSError as exc:
                log.warning("cleanup failed %s: %s", path, exc)

    @staticmethod
    def _atomic_write(path: Path, content: str) -> None:
        tmp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
        with tmp.open("w", encoding="utf-8") as fh:
            fh.write(content)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, path)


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


@dataclass
class Config:
    url: str
    token: str
    home: Path
    agent: str
    muse_id: str = ""
    name: str = DEFAULT_NAME
    capabilities: tuple = CAPABILITIES
    # Read-only model identity for the Chat model chip; empty strings
    # mean "not reported" and the chip stays hidden (cap model_label
    # alone never invents a label).
    provider: str = ""
    model: str = ""
    effort: str = ""

    def hello_frame(self) -> dict:
        """Registration frame: identity (muse_id/name) + capabilities, so
        the server can tell multiple connected Muses apart and route
        chat/relay work only to Muses that declared support for it.
        ``capabilities`` keeps the legacy routing list; ``chat_capabilities``
        is the unified Chat dict clients gate UI on."""
        frame = {
            "type": "hello",
            "agent": self.agent,
            "version": 1,
            "muse_id": self.muse_id,
            "name": self.name,
            "capabilities": list(self.capabilities),
            "chat_capabilities": dict(CHAT_CAPABILITIES),
        }
        model = {k: v for k, v in (("provider", self.provider),
                                   ("model", self.model),
                                   ("effort", self.effort)) if v}
        if model:
            frame["model"] = model
        return frame

    @classmethod
    def from_env(cls) -> "Config":
        token = os.environ.get("MUSE_LINK_TOKEN", "").strip()
        if not token:
            token_file = Path.home() / ".muse-link-token"
            try:
                token = token_file.read_text(encoding="utf-8").strip()
            except OSError:
                token = ""
        if not token:
            raise SystemExit(
                "no token: set MUSE_LINK_TOKEN or write ~/.muse-link-token")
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
            provider=os.environ.get("MUSE_LINK_PROVIDER", "").strip()[:80],
            model=os.environ.get("MUSE_LINK_MODEL", "").strip()[:120],
            effort=os.environ.get("MUSE_LINK_EFFORT", "").strip()[:40],
        )


class Daemon:
    def __init__(self, config: Config) -> None:
        self.config = config
        self.bridge = FileBridge(config.home)
        self.stop_event = threading.Event()
        self._conn: WSConnection | None = None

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
            conn.send_json(self.config.hello_frame())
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
                self.bridge.poll_outbox(conn.send_json)
                if now - last_heartbeat >= HEARTBEAT_INTERVAL:
                    conn.send_json({"type": "ping"})
                    last_heartbeat = now
                if now - last_inbound >= LIVENESS_TIMEOUT:
                    raise ConnectionClosed(
                        f"no inbound frame for {LIVENESS_TIMEOUT:.0f}s")
        finally:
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
        if kind == "prompt":
            self.bridge.handle_prompt(frame, conn.send_json)
            return False
        if kind == "cancel":
            self.bridge.handle_cancel(frame, conn.send_json)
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


def main() -> int:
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
