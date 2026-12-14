"""TmuxWeb agent transport: the counterparty program that runs on a remote host.

The remote host today is only reachable over SSH. This program is the
optional alternative transport: it runs on the remote host, dials back to
the TmuxWeb host over a persistent WebSocket, and executes the shell
commands the server sends it, so one connection replaces one SSH round
trip per operation.

Protocol (shared with the server-side plugin; do not change unilaterally).
Version 1.2.0 is sequenced (borrowed from Open WebUI's
``TerminalTransport._pump`` in
``backend/open_webui/utils/agents/transport.py``: every frame carries a
``sequence``, output ``sequence != cursor + 1`` means a frame was lost,
every frame is acked, reconnect replays from the cursor):

* JSON over WebSocket text frames.
* After connecting, the agent sends ``hello``::

      {"type": "hello", "token": "<token>", "cursor": <last acked seq>,
       "agent": {"version": "1.2.0", "hostname": "<hostname>",
                 "tmux": "<tmux path or empty string>"}}

  The server replies ``{"type": "welcome", "host_id": ...,
  "host_name": ..., "protocol": "1.2.0", "next_seq": <int>}``; a wrong
  token gets the connection closed with code 4403, an agent older than
  1.2.0 with code 4409 ("upgrade required"). A welcome without
  ``next_seq`` means an old server: the agent exits (code 4) instead
  of silently running unsequenced.
* Server requests are always batch-shaped and carry a per-host
  monotonically increasing ``seq`` (1, 2, 3, ...; assigned by the
  server, resumed across reconnects from the welcome's ``next_seq``)::

      {"id": "<uuid>", "seq": 7,
       "ops": [{"op": "exec", "command": "<shell>",
                "input_b64": "<base64 or empty>",
                "timeout": 15}]}

  v1 sends one op per batch, but a batch may hold several ops and they
  run in order. Reply echoes the sequence::

      {"id": "...", "seq": 7, "ok": true,
       "results": [{"ok": true, "stdout_b64": "...", "stderr_b64": "...",
                    "returncode": 0}]}

  A single failing op is ``{"ok": false, "error": "..."}`` inside
  ``results``; a malformed whole batch is ``{"id": "...", "ok": false,
  "error": "..."}``. A sequence problem is an error reply that is
  never executed, with ``"code": "sequence_gap"`` (a request was
  lost: expected N, got M > N) or ``"code": "sequence_duplicate"``
  (seq <= the last accepted one: a stale re-send).
* The server acks every reply it delivers,
  ``{"type": "ack", "seq": 7}``. The agent's ``cursor`` is the highest
  *contiguous* run of acked sequences: a reply that was sent but never
  acked (connection died in between) does not advance the cursor, so
  the server can tell, on the next hello, which batches have an
  unknown outcome instead of assuming they landed. Batches complete
  out of order (the message pool runs them concurrently), so the
  cursor only moves over the contiguous acked prefix.
* Cursor / resume semantics — what the cursor does and does not mean.
  The agent is a stateless screen reader: there is no session stream
  to replay, and an ``exec`` op (``tmux send-keys``, ``load-buffer``)
  is not idempotent, so a batch whose outcome is unknown is NEVER
  re-run on reconnect. On reconnect the agent sends its cursor, the
  server compares it with the last sequence it actually sent, and:
  equal means a clean resume (numbering just continues); lower means
  the batches in between are recorded as a sequence gap (server log +
  host status), their callers having already failed over to SSH per
  the existing AgentUnavailable rule; a fresh server epoch (welcome
  ``next_seq`` 1) resets the numbering on both sides. Reconnect
  itself is unchanged: exponential backoff 1s..60s, first retry well
  inside Open WebUI's 60s window, and — unlike Open WebUI, which
  gives up after 60s — the daemon keeps retrying, because it is a
  supervised long-lived daemon, not one chat's transport.
* The agent sends ``{"type": "heartbeat", "at": <unix timestamp>}``
  every 30 seconds (Open WebUI heartbeats every 20s; the liveness
  signal here is the server's WebSocket ping, so 30s stands).
* v1 op allowlist is just ``"exec"``. An unknown op yields an error
  result; it never breaks the loop.
* v1.1 adds one more op, ``"needs_input"`` (see the host-side watcher
  below): the server sends ``{"op": "needs_input", "panes": [{"pane_id",
  "provider", "cwd", "title"}]}`` and the agent answers with per-pane
  waiting state ``{"ok": true, "waiting": {"%0": {"waiting": true,
  "source": "hook", "since": <unix ts>, "decision_point": true,
  "control_quiet": true, "hook": true}}, "agent_version": "1.2.0",
  "control_mode": true, "events_seen": 3}``. An agent that does not
  know the op answers with an error result, and the server treats that
  as "no agent signal" (see ``transport.AgentTransport.needs_input_many``)
  — the server-side gate from PR #24 stays the fallback.

Standard library only (Python 3.9+). No third-party imports.

Usage::

    agent.py --server ws://host:8787/agent --token <token> [--tmux /usr/bin/tmux]
    agent.py --config ~/.config/tmuxweb-agent/config.json
    agent.py install --server ... --token ... [--token-file PATH] [--tmux ...]
    agent.py status
    agent.py uninstall

The token is never written to stdout, stderr logs, or any file other
than the 0600 config file ``install`` writes.
"""

from __future__ import annotations

import argparse
import base64
import binascii
import hashlib
import fcntl
import ipaddress
import tempfile
import unicodedata
import urllib.request
import json
import os
import queue
import re
import select
import shutil
import signal
import socket
import ssl
import struct
import subprocess
import sys
import threading
import time
import tty
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from urllib.parse import urlparse

VERSION = "1.3.2"
AGENT_NAME = "tmuxweb-agent"
HEARTBEAT_INTERVAL = 30.0
DEFAULT_EXEC_TIMEOUT = 15.0
MAX_OUTPUT_BYTES = 16 * 1024 * 1024  # per stream (stdout / stderr)
MAX_MESSAGE_BYTES = 64 * 1024 * 1024  # one incoming WebSocket message
BACKOFF_CAP = 60.0
# How many ops of one batch run at once. The batch still returns a
# single reply, in op order; the pool only overlaps the waiting.
_BATCH_MAX_WORKERS = 8
# One fragment of a large outbound message. A fragment is one sendall,
# so a pong (or a close) queued while a big reply is in flight waits at
# most one fragment: at the ~50KB/s a relayed tailnet delivers, 16KB
# costs ~0.3s — far inside the server's 20s ping timeout, where a
# single 3MB sendall cost the whole transfer and starved pings to death.
_SEND_FRAGMENT_BYTES = 16384
# Cap on the socket's send buffer (SO_SNDBUF). Fragmentation alone does
# not save the pong: the sender can copy fragments into the kernel
# faster than a slow link drains them, so a pong written between two
# fragments still queues behind hundreds of KB of reply bytes in the
# kernel and arrives minutes too late — that is exactly what the
# slow-link test caught (pong 9.5s late with fragmentation only).
# Capping the buffer makes the sender pace itself to the drain rate,
# so a pong never has more than one buffer's worth of reply bytes
# ahead of it. Linux doubles the value (64KB effective); macOS uses it
# as-is. Even the smaller end still allows ~160KB/s at a 200ms RTT,
# three times the ~50KB/s the relayed tailnet actually delivers, so
# this costs no throughput where the agent runs — and on a fast link
# the buffer simply stays full and drains at line rate.
_SEND_BUFFER_BYTES = 32768
# Per-fragment socket timeout for the sender thread. A slow link must
# never kill a reply the way the reader's old 5s recv timeout did: a
# fragment that makes no progress for 30s means the peer is gone, not
# merely slow. The reader never touches this timeout (see _read_frame).
_SEND_TIMEOUT = 30.0
# How many messages run at once (see _MessagePool). The pool exists so
# one slow message cannot block the others, not to parallelise CPU
# work: the tmux server itself serialises commands, so more workers
# would only add threads, never speed. Eight covers the shapes the
# server actually sends at once (a sweep batch, transcript polls, a
# capture, a send). Worst-case threads: 8 message workers, each with
# its own op pool of up to 8 threads plus 3 helper threads per exec
# (two drains, one stdin writer) — about 260 transient threads if 8
# full 8-op batches ever overlapped; in practice the server sends at
# most ~5 concurrent messages per host with batches of at most 2 ops,
# so the steady state stays under 30.
_MESSAGE_MAX_WORKERS = 8
WEBSOCKET_GUID = "258EAFA5-E914-47DA-95CA-C5AB0DC85B11"
CONNECT_TIMEOUT = 10.0

# WebSocket opcodes (RFC 6455).
OP_CONTINUATION = 0x0
OP_TEXT = 0x1
OP_BINARY = 0x2
OP_CLOSE = 0x8
OP_PING = 0x9
OP_PONG = 0xA

# Close code the server uses to reject a bad token.
CLOSE_AUTH_FAILED = 4403
# Close code the server uses to reject an agent older than 1.2.0:
# the sequenced protocol cannot run against it, so it is refused
# outright instead of silently served unsequenced.
CLOSE_AGENT_TOO_OLD = 4409
# The protocol version the server must speak (see the welcome frame).
PROTOCOL_VERSION = "1.2.0"


def log(message: str) -> None:
    """One timestamped line to stderr. Never call this with a token."""
    stamp = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime())
    print(f"{stamp} [{AGENT_NAME}] {message}", file=sys.stderr, flush=True)


# ---------------------------------------------------------------------------
# Minimal WebSocket client (RFC 6455, no third-party code)
# ---------------------------------------------------------------------------

class WebSocketError(Exception):
    """Handshake or framing failure."""


class ConnectionClosed(Exception):
    """The peer closed the connection (or the socket died)."""

    def __init__(self, code: int = 1006, reason: str = "") -> None:
        super().__init__(f"connection closed ({code}): {reason or 'no reason'}")
        self.code = code
        self.reason = reason


def encode_frame(payload: bytes, *, opcode: int = OP_TEXT, fin: bool = True,
                 mask: bool = True, mask_key: bytes | None = None) -> bytes:
    """Encode one WebSocket frame. Client frames are masked (RFC 6455)."""
    if len(payload) >= 1 << 63:
        raise ValueError("payload too large for a WebSocket frame")
    header = bytearray()
    header.append((0x80 if fin else 0x00) | (opcode & 0x0F))
    length = len(payload)
    mask_bit = 0x80 if mask else 0x00
    if length < 126:
        header.append(mask_bit | length)
    elif length < 65536:
        header.append(mask_bit | 126)
        header.extend(struct.pack("!H", length))
    else:
        header.append(mask_bit | 127)
        header.extend(struct.pack("!Q", length))
    if mask:
        key = mask_key if mask_key is not None else os.urandom(4)
        if len(key) != 4:
            raise ValueError("mask key must be 4 bytes")
        header.extend(key)
        payload = bytes(b ^ key[i % 4] for i, b in enumerate(payload))
    return bytes(header) + payload


def parse_one_frame(data: bytes, offset: int = 0):
    """Parse one frame at ``offset``.

    Returns ``(fin, opcode, payload, next_offset)``, or ``None`` when
    ``data`` does not yet hold a complete frame. Raises ValueError on a
    structurally invalid frame.
    """
    if len(data) - offset < 2:
        return None
    b1, b2 = data[offset], data[offset + 1]
    fin = bool(b1 & 0x80)
    opcode = b1 & 0x0F
    masked = bool(b2 & 0x80)
    length = b2 & 0x7F
    pos = offset + 2
    if length == 126:
        if len(data) - pos < 2:
            return None
        (length,) = struct.unpack_from("!H", data, pos)
        pos += 2
    elif length == 127:
        if len(data) - pos < 8:
            return None
        (length,) = struct.unpack_from("!Q", data, pos)
        pos += 8
        if length >= 1 << 63:
            raise ValueError("frame length overflows 63 bits")
    if masked:
        if len(data) - pos < 4:
            return None
        mask_key = data[pos:pos + 4]
        pos += 4
    if len(data) - pos < length:
        return None
    payload = bytes(data[pos:pos + length])
    if masked:
        payload = bytes(b ^ mask_key[i % 4] for i, b in enumerate(payload))
    return fin, opcode, payload, pos + length


def decode_frames(data: bytes):
    """Decode every complete frame in ``data``; ValueError if truncated."""
    frames = []
    offset = 0
    while offset < len(data):
        parsed = parse_one_frame(data, offset)
        if parsed is None:
            raise ValueError("truncated frame data")
        fin, opcode, payload, offset = parsed
        frames.append((fin, opcode, payload))
    return frames


def _expected_accept(key: str) -> str:
    digest = hashlib.sha1((key + WEBSOCKET_GUID).encode("ascii")).digest()
    return base64.b64encode(digest).decode("ascii")


class _SendItem:
    """One queued outbound frame for the sender thread.

    ``kind`` is ``"text"`` (a reply, heartbeat or hello — fragmented
    when large) or ``"control"`` (a pong or a close frame, always one
    frame). ``done`` fires when the item was written (or failed), and
    ``error`` carries the failure for the waiting sender.
    """

    __slots__ = ("kind", "opcode", "payload", "fin", "done", "error")

    def __init__(self, kind, opcode, payload, fin=True):
        self.kind = kind
        self.opcode = opcode
        self.payload = payload
        self.fin = fin
        self.done = threading.Event()
        self.error = None


class WSConnection:
    """A blocking WebSocket connection with a buffered frame reader.

    One instance is used from several threads: a reader thread calls
    :meth:`read_message`, message workers and the main loop call
    :meth:`send_text`, and a dedicated sender thread owns every byte
    written to the socket. That split is the whole point: on a slow
    link a big reply used to be one giant ``sendall`` holding the send
    lock, so the reader could not answer a ping for the whole transfer
    — the server's ping timeout fired, the reply was abandoned
    mid-frame (leaving a partial frame that queued every later pong
    behind it in the TCP send queue), and the connection flapped. Now
    a large message goes out as 64KB fragments and a pong or close
    queued mid-transfer is written between two fragments, so the
    connection survives a transfer of any length; and the socket
    timeout the sender uses is a generous per-fragment budget, never
    the reader's short recv timeout. The send buffer is capped as
    well (see _SEND_BUFFER_BYTES): without that, fragments copied
    into the kernel faster than a slow link drains them would still
    queue a pong behind the whole reply.
    """

    def __init__(self, sock: socket.socket) -> None:
        self._sock = sock
        self._buf = bytearray()
        # Bound the kernel send queue (see _SEND_BUFFER_BYTES): without
        # this the sender copies fragments into the kernel faster than
        # a slow link drains them, and a pong written between two
        # fragments still queues behind the whole reply. Setting
        # SO_SNDBUF also locks the size (no autotuning), so the bound
        # holds for the life of the connection. Best effort: if the
        # platform refuses it, fragmentation alone still bounds the
        # sender's busy time per fragment.
        try:
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_SNDBUF,
                            _SEND_BUFFER_BYTES)
        except OSError as exc:
            log(f"could not cap the send buffer: {exc}")
        # Control first, replies second: the sender always drains the
        # control queue between two fragments of a big reply.
        self._control_queue: queue.Queue = queue.Queue()
        self._data_queue: queue.Queue = queue.Queue()
        # Guards "is the sender still alive?" + enqueue, so a send
        # can neither slip in after the sender's final drain (and wait
        # forever) nor race it.
        self._enqueue_lock = threading.Lock()
        self._send_error = None
        self._sender_done = threading.Event()
        self._close_sent = False
        self._sender_thread = threading.Thread(
            target=self._sender_loop, name="tmuxweb-agent-send", daemon=True)
        self._sender_thread.start()

    # -- sender thread --------------------------------------------------
    def _sender_loop(self) -> None:
        """Write queued frames until a close is asked or a write fails.

        Runs on its own thread and is the only code that ever writes
        to the socket, so frames can never interleave and the reader
        never blocks on a send. A write failure is fatal to the
        connection: the socket is shut down (the reader learns it from
        its next read and the daemon reconnects) and every queued item
        fails, so no send_text waits forever.
        """
        try:
            self._sock.settimeout(_SEND_TIMEOUT)
            while True:
                item = self._take_item()
                if item.kind == "control":
                    if item.opcode == OP_CLOSE:
                        self._write_frame(OP_CLOSE, item.payload)
                        item.done.set()
                        self._send_error = ConnectionClosed(
                            1000, "connection closed by request")
                        return
                    self._write_frame(item.opcode, item.payload)
                    item.done.set()
                    continue
                try:
                    self._send_fragmented(item)
                except Exception as exc:  # noqa: BLE001 - item carries it
                    item.error = exc
                    item.done.set()
                    raise
                item.done.set()
        except Exception as exc:  # noqa: BLE001 - sender never dies quietly
            if self._send_error is None:
                self._send_error = exc
        finally:
            self._sender_done.set()
            self._fail_queued()
            self._shutdown_socket()

    def _take_item(self) -> _SendItem:
        """Next item to send: a queued control frame beats a reply."""
        while True:
            try:
                return self._control_queue.get(timeout=0.1)
            except queue.Empty:
                pass
            try:
                return self._data_queue.get_nowait()
            except queue.Empty:
                continue

    def _drain_control(self) -> bool:
        """Send every queued control frame now.

        Runs between two fragments of a big reply, which is how a pong
        gets out while the reply is still in flight. Returns True when
        a close was asked: the current message is abandoned and the
        sender exits.
        """
        while True:
            try:
                item = self._control_queue.get_nowait()
            except queue.Empty:
                return False
            if item.opcode == OP_CLOSE:
                self._write_frame(OP_CLOSE, item.payload)
                item.done.set()
                self._send_error = ConnectionClosed(
                    1000, "connection closed by request")
                return True
            self._write_frame(item.opcode, item.payload)
            item.done.set()

    def _send_fragmented(self, item: _SendItem) -> None:
        """Write a text message as 16KB fragments (RFC 6455 section 5.4).

        Control frames may legally sit between two fragments, so a
        pong queued mid-message is written before the next fragment
        instead of behind the whole message — and the capped send
        buffer (see __init__) means it also has at most one buffer's
        worth of reply bytes ahead of it in the kernel. A fragment
        that makes no progress for _SEND_TIMEOUT raises and kills the
        sender (see _sender_loop): a half-sent fragment on a dead
        connection is better than a hung one, because the daemon
        reconnects and the server fails the op at once instead of
        timing it out.
        """
        payload = item.payload
        offset = 0
        first = True
        while True:
            chunk = payload[offset:offset + _SEND_FRAGMENT_BYTES]
            fin = offset + len(chunk) >= len(payload)
            self._write_frame(
                OP_TEXT if first else OP_CONTINUATION, chunk, fin=fin)
            offset += len(chunk)
            first = False
            if fin:
                return
            if self._drain_control():
                raise ConnectionClosed(1000, "close requested mid-message")

    def _write_frame(self, opcode: int, payload: bytes, fin: bool = True) -> None:
        """One frame onto the socket. Sender thread only: no lock."""
        self._sock.sendall(encode_frame(payload, opcode=opcode, fin=fin, mask=True))

    def _fail_queued(self) -> None:
        """Fail every item still queued, so no send_text waits forever."""
        error = self._send_error
        if error is None:
            error = ConnectionClosed(1006, "sender stopped")
        with self._enqueue_lock:
            for source in (self._control_queue, self._data_queue):
                while True:
                    try:
                        item = source.get_nowait()
                    except queue.Empty:
                        break
                    item.error = error
                    item.done.set()

    def _shutdown_socket(self) -> None:
        """Shutdown + close the socket, ignoring errors. Idempotent."""
        try:
            self._sock.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass
        try:
            self._sock.close()
        except OSError:
            pass

    def _send_error_text(self) -> str:
        if self._send_error is None:
            return "sender stopped"
        return str(self._send_error)

    # -- handshake ------------------------------------------------------
    @classmethod
    def connect(cls, url: str, timeout: float = CONNECT_TIMEOUT) -> "WSConnection":
        parsed = urlparse(url)
        if parsed.scheme not in ("ws", "wss"):
            raise WebSocketError(f"unsupported scheme in server URL: {parsed.scheme!r}")
        host = parsed.hostname
        if not host:
            raise WebSocketError(f"no host in server URL: {url!r}")
        secure = parsed.scheme == "wss"
        port = parsed.port or (443 if secure else 80)
        path = parsed.path or "/"
        if parsed.query:
            path += "?" + parsed.query

        try:
            sock = socket.create_connection((host, port), timeout=timeout)
        except OSError as exc:
            raise WebSocketError(f"cannot connect to {host}:{port}: {exc}") from exc
        if secure:
            try:
                context = ssl.create_default_context()
                sock = context.wrap_socket(sock, server_hostname=host)
            except (ssl.SSLError, OSError) as exc:
                sock.close()
                raise WebSocketError(f"TLS handshake failed: {exc}") from exc
        sock.settimeout(timeout)

        key = base64.b64encode(os.urandom(16)).decode("ascii")
        host_header = host if port in (80, 443) else f"{host}:{port}"
        request = (
            f"GET {path} HTTP/1.1\r\n"
            f"Host: {host_header}\r\n"
            "Upgrade: websocket\r\n"
            "Connection: Upgrade\r\n"
            f"Sec-WebSocket-Key: {key}\r\n"
            "Sec-WebSocket-Version: 13\r\n"
            "\r\n"
        )
        try:
            sock.sendall(request.encode("ascii"))
            raw = b""
            while b"\r\n\r\n" not in raw:
                chunk = sock.recv(4096)
                if not chunk:
                    raise WebSocketError("server closed the connection during handshake")
                raw += chunk
                if len(raw) > 65536:
                    raise WebSocketError("handshake response too large")
        except OSError as exc:
            sock.close()
            raise WebSocketError(f"handshake failed: {exc}") from exc

        head, _, _ = raw.partition(b"\r\n\r\n")
        lines = head.decode("iso-8859-1").split("\r\n")
        try:
            status = int(lines[0].split(" ", 2)[1])
        except (IndexError, ValueError) as exc:
            sock.close()
            raise WebSocketError(f"bad handshake status line: {lines[0]!r}") from exc
        if status != 101:
            sock.close()
            raise WebSocketError(f"handshake rejected with HTTP {status}")
        headers = {}
        for line in lines[1:]:
            if ":" in line:
                name, value = line.split(":", 1)
                # Names are case-insensitive; values are NOT — the
                # Sec-WebSocket-Accept is base64, and lowercasing it
                # breaks the comparison (RFC 6455 section 4.1).
                headers[name.strip().lower()] = value.strip()
        if "websocket" not in headers.get("upgrade", "").lower():
            sock.close()
            raise WebSocketError("handshake response is missing 'Upgrade: websocket'")
        if "upgrade" not in headers.get("connection", "").lower():
            sock.close()
            raise WebSocketError("handshake response is missing 'Connection: Upgrade'")
        if headers.get("sec-websocket-accept") != _expected_accept(key):
            sock.close()
            raise WebSocketError("handshake Sec-WebSocket-Accept mismatch")
        return cls(sock)

    # -- framing --------------------------------------------------------
    def _wait_readable(self) -> bool:
        """True when a recv would return promptly (or the socket died).

        An SSLSocket can hold decrypted bytes ``select`` cannot see,
        so ask it first; a plain socket goes straight to ``select``.
        A closed socket raises OSError/ValueError, which the caller
        turns into ConnectionClosed.
        """
        pending = getattr(self._sock, "pending", None)
        if callable(pending) and pending():
            return True
        readable, _, _ = select.select([self._sock], [], [], 5.0)
        return bool(readable)

    def _read_frame(self):
        """Read one raw frame, reassembling nothing; blocks until it arrives.

        Waits with ``select`` instead of a socket timeout: the sender
        thread owns the socket timeout (a generous per-fragment send
        budget), and this thread must never shrink it to a short recv
        budget — that leak is what used to kill a big reply mid-send.
        """
        while True:
            parsed = parse_one_frame(bytes(self._buf))
            if parsed is not None:
                fin, opcode, payload, consumed = parsed
                del self._buf[:consumed]
                if len(payload) > MAX_MESSAGE_BYTES:
                    raise WebSocketError("incoming frame exceeds the size limit")
                return fin, opcode, payload
            try:
                if not self._wait_readable():
                    continue
            except (OSError, ValueError) as exc:
                raise ConnectionClosed(1006, str(exc)) from exc
            try:
                chunk = self._sock.recv(65536)
            except socket.timeout:
                continue
            except OSError as exc:
                raise ConnectionClosed(1006, str(exc)) from exc
            if not chunk:
                raise ConnectionClosed(1006, "connection closed by peer")
            self._buf += chunk
            if len(self._buf) > MAX_MESSAGE_BYTES + 1024:
                raise WebSocketError("incoming data exceeds the size limit")

    def read_message(self) -> str:
        """Read one complete text message, reassembling fragments.

        Ping frames are answered with pong inline; pong frames are
        ignored; a close frame is echoed and raises ConnectionClosed.
        The pong is only *queued* here — the sender thread writes it,
        so answering a ping never blocks on a reply in flight.
        """
        fragments: list[bytes] = []
        while True:
            fin, opcode, payload = self._read_frame()
            if opcode == OP_PING:
                self.send_frame(OP_PONG, payload)
                continue
            if opcode == OP_PONG:
                continue
            if opcode == OP_CLOSE:
                code, reason = 1005, ""
                if len(payload) >= 2:
                    (code,) = struct.unpack_from("!H", payload, 0)
                    reason = payload[2:].decode("utf-8", "replace")
                if not self._close_sent:
                    try:
                        self.send_frame(OP_CLOSE, payload)
                    except Exception:
                        pass
                    self._close_sent = True
                raise ConnectionClosed(code, reason)
            if opcode in (OP_TEXT, OP_BINARY):
                if fragments:
                    raise WebSocketError("new data frame before previous message finished")
                fragments.append(payload)
                if fin:
                    break
            elif opcode == OP_CONTINUATION:
                if not fragments:
                    raise WebSocketError("continuation frame with no message in progress")
                fragments.append(payload)
                if fin:
                    break
            else:
                raise WebSocketError(f"unsupported opcode {opcode}")
        data = b"".join(fragments)
        if len(data) > MAX_MESSAGE_BYTES:
            raise WebSocketError("incoming message exceeds the size limit")
        try:
            return data.decode("utf-8")
        except UnicodeDecodeError as exc:
            raise WebSocketError(f"incoming message is not valid utf-8: {exc}") from exc

    def send_frame(self, opcode: int, payload: bytes, fin: bool = True) -> None:
        """Queue a control frame (pong / close echo). Never blocks.

        The sender thread writes it — between two fragments of a big
        reply when one is in flight — so answering a ping can never
        stall behind a reply. A frame queued after the sender died is
        dropped: the reader learns the connection is gone from its
        next read, and a pong for a dead connection means nothing.
        """
        item = _SendItem("control", opcode, payload, fin)
        with self._enqueue_lock:
            if self._sender_done.is_set():
                return
            self._control_queue.put(item)

    def send_text(self, text: str) -> None:
        """Queue a text message and wait until the sender wrote it all.

        The wait is per-message: the sender thread sends other
        messages and queued pongs meanwhile, so one slow reply never
        holds up the connection. Raises ConnectionClosed when the
        sender thread is gone or the write failed — the caller must
        answer with an error result instead of dropping the reply
        (see _send_reply).
        """
        item = _SendItem("text", OP_TEXT, text.encode("utf-8"))
        with self._enqueue_lock:
            if self._sender_done.is_set():
                raise ConnectionClosed(1006, self._send_error_text())
            self._data_queue.put(item)
        item.done.wait()
        if item.error is not None:
            raise ConnectionClosed(1006, str(item.error))

    def close(self, code: int = 1000, reason: str = "") -> None:
        """Best-effort close handshake, then close the socket.

        The close frame is queued for the sender thread, so it goes
        out between two fragments of a big reply like a pong does;
        when the sender is already gone the socket is closed directly.
        Never blocks: a close must not wait behind a reply.
        """
        if self._close_sent:
            self._shutdown_socket()
            return
        self._close_sent = True
        payload = struct.pack("!H", code) + reason.encode("utf-8")
        item = _SendItem("control", OP_CLOSE, payload)
        with self._enqueue_lock:
            if self._sender_done.is_set():
                self._shutdown_socket()
                return
            self._control_queue.put(item)


def _close_quietly(conn: WSConnection | None) -> None:
    if conn is not None:
        try:
            conn.close()
        except Exception:
            pass


# ---------------------------------------------------------------------------
# tmux discovery
# ---------------------------------------------------------------------------

# Where to look for tmux, in the same order as the SSH probe
# (remote_hosts.TMUX_PROBE_SCRIPT): PATH first, then the well-known
# locations a non-interactive shell does not have on PATH (macOS keeps
# tmux in /opt/homebrew/bin), then a login shell as a last resort.
TMUX_CANDIDATE_PATHS = (
    "/opt/homebrew/bin/tmux",
    "/usr/local/bin/tmux",
    "/opt/local/bin/tmux",
    "~/bin/tmux",
    "~/.local/bin/tmux",
)

_LOGIN_SHELLS = ("bash", "zsh")
_PROBE_TIMEOUT = 5.0


def _command_v_tmux() -> str:
    """First line of ``command -v tmux`` under /bin/sh, or ""."""
    try:
        proc = subprocess.run(
            ["/bin/sh", "-c", "command -v tmux"],
            capture_output=True, text=True, timeout=_PROBE_TIMEOUT)
    except (OSError, subprocess.SubprocessError):
        return ""
    lines = proc.stdout.strip().splitlines()
    return lines[0].strip() if lines else ""


def _first_executable(candidates) -> str:
    """First candidate that is an executable file, or ""."""
    for candidate in candidates:
        path = os.path.expanduser(candidate)
        if os.path.isfile(path) and os.access(path, os.X_OK):
            return path
    return ""


def _login_shell_tmux() -> str:
    """Ask a login shell where tmux is (its rc files set the real PATH).

    A login shell can hang for ages on a slow host (rc files doing
    network work), so each attempt is bounded; a shell that is not on
    PATH is skipped outright.
    """
    for shell in _LOGIN_SHELLS:
        shell_path = shutil.which(shell)
        if not shell_path:
            continue
        try:
            proc = subprocess.run(
                [shell_path, "-lc", "command -v tmux"],
                capture_output=True, text=True, timeout=_PROBE_TIMEOUT)
        except (OSError, subprocess.SubprocessError):
            continue
        lines = proc.stdout.strip().splitlines()
        if not lines or not lines[0].strip():
            continue
        found = lines[0].strip()
        # `command -v` may name a shell function instead of a binary;
        # only a real executable is usable as TMUX_BIN.
        if os.path.isfile(found) and os.access(found, os.X_OK):
            return found
    return ""


class TmuxResolver:
    """Caches the tmux path, probed in the SSH probe's order.

    PATH first (``command -v tmux``), then the well-known locations,
    then a login shell. ``override`` (from ``--tmux`` / config) is used
    as-is and never re-probed. Otherwise the probe runs at startup and
    again whenever a command returns 127, in case tmux appeared (or
    moved) mid-run.
    """

    def __init__(self, override: str | None = None) -> None:
        self.fixed = bool(override)
        self.path = override or ""

    def refresh(self) -> str:
        if self.fixed:
            return self.path
        self.path = (
            _command_v_tmux()
            or _first_executable(TMUX_CANDIDATE_PATHS)
            or _login_shell_tmux()
        )
        return self.path


def probe_tmux() -> str:
    return TmuxResolver().refresh()


# ---------------------------------------------------------------------------
# exec op
# ---------------------------------------------------------------------------

def _kill_process_group(proc: subprocess.Popen) -> None:
    """Kill the child and anything it spawned (own session: see run_exec)."""
    try:
        os.killpg(proc.pid, signal.SIGKILL)
    except (OSError, ProcessLookupError):
        pass
    try:
        proc.kill()
    except (OSError, ProcessLookupError):
        pass


def run_exec(op: dict, resolver: TmuxResolver) -> dict:
    """Run one ``exec`` op. Never raises: failures become error results."""
    command = op.get("command")
    if not isinstance(command, str) or not command:
        return {"ok": False, "error": "exec op needs a non-empty string 'command'"}
    input_b64 = op.get("input_b64", "")
    if not isinstance(input_b64, str):
        return {"ok": False, "error": "exec op 'input_b64' must be a base64 string"}
    try:
        stdin_data = base64.b64decode(input_b64, validate=True) if input_b64 else b""
    except (binascii.Error, ValueError) as exc:
        return {"ok": False, "error": f"invalid input_b64: {exc}"}
    timeout = op.get("timeout", DEFAULT_EXEC_TIMEOUT)
    try:
        timeout = float(timeout)
    except (TypeError, ValueError):
        return {"ok": False, "error": f"invalid timeout: {timeout!r}"}
    if timeout <= 0 or timeout != timeout or timeout in (float("inf"), float("-inf")):
        return {"ok": False, "error": f"invalid timeout: {timeout!r}"}

    env = dict(os.environ)
    env["TMUX_BIN"] = resolver.path

    try:
        proc = subprocess.Popen(
            command, shell=True, executable="/bin/sh",
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            env=env, start_new_session=True)
    except OSError as exc:
        return {"ok": False, "error": f"cannot start command: {exc}"}

    chunks: dict[str, bytearray] = {"stdout": bytearray(), "stderr": bytearray()}
    overflow: dict[str, bool] = {"stdout": False, "stderr": False}

    def _drain(stream, name: str) -> None:
        # Read until EOF. Past the cap, keep draining (and kill the
        # process) instead of blocking it on a full pipe.
        try:
            while True:
                data = stream.read(65536)
                if not data:
                    break
                if overflow[name]:
                    continue
                if len(chunks[name]) + len(data) > MAX_OUTPUT_BYTES:
                    overflow[name] = True
                    _kill_process_group(proc)
                    continue
                chunks[name] += data
        except (OSError, ValueError):
            pass
        finally:
            try:
                stream.close()
            except (OSError, ValueError):
                pass

    def _feed_stdin() -> None:
        try:
            assert proc.stdin is not None
            view = memoryview(stdin_data)
            while view:
                written = proc.stdin.write(view[:65536])
                if written is None:
                    break
                view = view[written:]
        except (BrokenPipeError, OSError, ValueError):
            pass
        finally:
            try:
                proc.stdin.close()
            except OSError:
                pass

    readers = [
        threading.Thread(target=_drain, args=(proc.stdout, "stdout"), daemon=True),
        threading.Thread(target=_drain, args=(proc.stderr, "stderr"), daemon=True),
    ]
    writer = threading.Thread(target=_feed_stdin, daemon=True)
    workers = [(readers[0], proc.stdout), (readers[1], proc.stderr), (writer, proc.stdin)]
    try:
        for thread, _ in workers:
            thread.start()
    except RuntimeError as exc:
        # Thread exhaustion after Popen must not leave a shell or tmux child alive.
        _kill_process_group(proc)
        for thread, stream in workers:
            if thread.ident is None:
                stream.close()
            else:
                thread.join(timeout=2)
        try:
            proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            return {"ok": False, "error": "command could not be reaped after thread startup failed"}
        return {"ok": False, "error": f"cannot start command I/O thread: {exc}"}

    try:
        returncode = proc.wait(timeout=timeout)
    except subprocess.TimeoutExpired:
        _kill_process_group(proc)
        try:
            returncode = proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            return {"ok": False, "error": f"command timed out after {timeout:g}s (unkillable)"}
        for thread in readers:
            thread.join(timeout=5)
        return {"ok": False, "error": f"command timed out after {timeout:g}s"}
    for thread in readers:
        thread.join(timeout=5)
    writer.join(timeout=2)

    if overflow["stdout"]:
        return {"ok": False, "error": "stdout exceeded the 16MB limit"}
    if overflow["stderr"]:
        return {"ok": False, "error": "stderr exceeded the 16MB limit"}
    if returncode == 127:
        # A tmux invocation that cannot find tmux exits 127; the binary
        # may have appeared since startup, so re-probe for next time.
        resolver.refresh()
    return {
        "ok": True,
        "stdout_b64": base64.b64encode(bytes(chunks["stdout"])).decode("ascii"),
        "stderr_b64": base64.b64encode(bytes(chunks["stderr"])).decode("ascii"),
        "returncode": returncode,
    }


def run_op(op, resolver: TmuxResolver, watcher: HostWatcher | None = None) -> dict:
    """Run one op from a batch. Unknown ops are errors, never crashes."""
    if not isinstance(op, dict):
        return {"ok": False, "error": "op must be an object"}
    if op.get("op") == "needs_input":
        return run_needs_input(op, resolver, watcher)
    if op.get("op") == "ping":
        # Liveness only: no shell, no tmux, no pipes. The console uses this
        # as its online/offline handshake, so it has to answer even while
        # slow work (transcript pulls) keeps the pool busy.
        return {"ok": True, "pong": True}
    if op.get("op") != "exec":
        return {"ok": False, "error": f"unknown op: {op.get('op')!r}"}
    return run_exec(op, resolver)


def _run_op_guarded(op, resolver: TmuxResolver, watcher: HostWatcher | None = None) -> dict:
    """run_op, with a worker crash turned into an error result.

    run_op/run_exec never raise by contract, but a pool worker raising
    would kill the whole batch reply — one bad op must not do that.
    """
    try:
        return run_op(op, resolver, watcher)
    except Exception as exc:  # noqa: BLE001 - see above
        return {"ok": False, "error": f"op failed: {exc}"}


def handle_batch(message: dict, resolver: TmuxResolver,
                 watcher: HostWatcher | None = None) -> dict:
    """Run a batch request; returns the reply dict.

    Ops run in parallel in a thread pool and the results are assembled
    in op order, so a batch of independent reads costs the slowest op,
    not the sum. Each op keeps its own process, pipes and buffers (see
    run_exec), so outputs cannot interleave; the only shared state is
    the resolver's cached tmux path, whose re-probe is idempotent.
    Batches from different messages may overlap (see _MessagePool):
    a single send sequence still cannot overtake itself, because the
    server only sends its next op after the previous reply arrives.
    Replies are sent by the connection's sender thread (see
    WSConnection.send_text), which is the only code that ever writes
    to the socket, so they never interleave on the wire.
    """
    request_id = message.get("id")
    if not isinstance(request_id, str):
        return {"id": "", "ok": False, "error": "request 'id' must be a string"}
    ops = message.get("ops")
    if not isinstance(ops, list):
        return {"id": request_id, "ok": False, "error": "request 'ops' must be a list"}
    if len(ops) <= 1:
        return {"id": request_id, "ok": True,
                "results": [run_op(op, resolver, watcher) for op in ops]}
    with ThreadPoolExecutor(max_workers=min(len(ops), _BATCH_MAX_WORKERS)) as pool:
        results = list(pool.map(
            lambda op: _run_op_guarded(op, resolver, watcher), ops))
    return {"id": request_id, "ok": True, "results": results}


# ---------------------------------------------------------------------------
# Host-side "needs you" watcher (stacks on PR #24's server gate)
# ---------------------------------------------------------------------------
# PR #24's server gate is a three-legged conjunction (decision point +
# stable screen + parsed menu) and it is the fallback. This watcher is
# the precision layer that lives on the host, next to the session files
# and the tmux server, so it sees transitions in seconds instead of at
# sweep cadence (~1 minute). It feeds the same gate: the server merges
# the agent-reported waiting state with its own decision point, the
# agent event winning when present.
#
# Three legs, in order of precision:
#
# 1. Hook events (exact). Hook scripts — one shared stdlib script,
#    ``hooks/tmuxweb-hook.py`` — append one JSON line per event to
#    ``~/.config/tmuxweb-agent/events.jsonl`` (next to config.json) and
#    exit 0. The watcher tails that file. A permission event sets
#    waiting; a result/stop event clears it. Hooks never dial out and
#    never block the agent: write + exit 0, short timeout.
# 2. tmux control mode (screen-quiet). One persistent ``tmux -C``
#    client per session with decision-point panes (capped at 4 by
#    default, see WATCHER_MAX_CONTROL_CLIENTS), sharing one
#    last-%output table, tracks the last ``%output`` time per pane.
#    Each client stays attached to its own session, so the quiet
#    clock is never reset by flapping between sessions. Quiet + a
#    session-file decision point (leg 3) means the agent is sitting
#    at a prompt it did not announce by hook — question prompts and
#    elicitation, which have no permission event. A dead control
#    client degrades to "no control signal", never kills the agent.
# 3. Session files (decision point). High-frequency mtime polling of
#    the same files ``agent_status.py`` reads on the server (Claude
#    ``~/.claude/projects/<dashified-cwd>/*.jsonl``, Codex
#    ``~/.codex/sessions/**/*.jsonl``, Kimi
#    ``~/.kimi-code/sessions/wd_*/session_*/agents/main/wire.jsonl``),
#    with the same outstanding-call predicates and session resolvers
#    the server uses: the agent is deployed as one file and cannot
#    import server modules, so the registry's provider facts are
#    generated into this file (see the GENERATED PROVIDER FACTS block
#    below, from providers/ via scripts/generate_agent_provider_facts.py)
#    and the watcher below it is a small generic engine over that
#    data — no per-provider strings of its own. The drift test fails
#    if the generated block disagrees with the registry.
#
# Hermes has no hook and no usable session-file wait signal (its
# ``verification_required`` finish_reason appears twice in 43314 rows
# and never as a session's latest message), so it stays on the
# server-side gate plus legs 2+3 here only in the sense that leg 3
# cannot fire for it: ``decision_point`` is False for hermes and the
# watcher never reports it waiting. That is fail-closed by design.
#
# Field names are parsed tolerantly on purpose. The verified payloads
# are: Kimi — official docs (kimi.com/code/docs, hooks page): JSON on
# stdin with ``hook_event_name`` / ``session_id`` / ``session_title`` /
# ``cwd``, events ``PermissionRequest`` ("just before waiting for user
# approval"), ``PermissionResult``, ``Stop``; [[hooks]] takes exactly
# ``event`` / ``matcher`` / ``command`` / ``timeout``. Claude — official
# docs (code.claude.com hooks guide): common fields ``session_id`` /
# ``transcript_path`` / ``cwd`` / ``hook_event_name``; ``Notification``
# adds ``message`` / ``title`` / ``notification_type`` with matcher
# ``permission_prompt`` (fires ~6s into the wait) and
# ``elicitation_dialog``; ``Stop`` clears. Codex — no official page was
# reachable from this sandbox; the field names used here
# (``session_id`` / ``transcript_path`` / ``cwd`` /
# ``hook_event_name`` / ``model``, turn events add ``turn_id``,
# ``PermissionRequest`` adds ``tool_name`` / ``tool_input``) are the
# ones several independent sources agree on, and the parser also
# accepts ``sessionId`` / ``thread_id`` aliases, so a rename on
# Codex's side degrades to a cwd match instead of a crash. Where a
# name could not be verified, the hook command itself carries the
# event name as its first argument (see hooks/README.md), so the
# configured event — not a guessed payload field — is authoritative.
# ---------------------------------------------------------------------------

WATCHER_EVENT_TTL_SECONDS = 3600.0  # a permission wait older than this is stale
WATCHER_MAX_EVENTS_BYTES = 256 * 1024  # event file cap; older lines are dropped
WATCHER_MAX_EVENTS_KEPT = 1000
WATCHER_QUIET_SECONDS = 5.0  # no %output for this long == screen quiet
WATCHER_POLL_INTERVAL = 2.0  # background refresh cadence (seconds)
WATCHER_TAIL_BYTES = 65536
# Session-file resolution cache TTL. A pane's session file changes
# identity only when a new session starts in the same cwd — rare
# against the 2s snapshot cadence — so 30s bounds the staleness of
# "which file is newest" while the Codex rglob + first-line scan
# (36ms for 20 files on oracle) runs at most once per pane per 30s
# instead of once per snapshot. The resolved file's mtime is checked
# on every hit, so an appended or replaced file re-resolves at once.
WATCHER_RESOLVE_TTL_SECONDS = 30.0
# A miss (no session file for this pane) is cached only briefly: a
# session file that appears — the pane's agent just started — must
# be found within seconds, not after the full 30s.
WATCHER_RESOLVE_MISS_TTL_SECONDS = 5.0
# Cap on concurrent control-mode clients (one tmux -C process per
# session with decision-point panes). 4 is the default: it bounds
# the tmux -C processes and the %output volume on hosts with 13-18
# sessions (localhost 17, oracle 18, macmini 13) while covering the
# sessions that actually have decision-point panes — the ones the
# sweep is judging right now. Sessions past the cap get no quiet
# signal (fail-closed, same as a host with no client at all).
# Override with TMUXWEB_WATCHER_MAX_CONTROL_CLIENTS; a bad value
# falls back to the default, 0 disables control mode entirely.
WATCHER_MAX_CONTROL_CLIENTS = 4


def _watcher_max_control_clients() -> int:
    """Cap on control-mode clients, from the environment or default."""
    raw = os.environ.get("TMUXWEB_WATCHER_MAX_CONTROL_CLIENTS", "")
    if not raw.strip():
        return WATCHER_MAX_CONTROL_CLIENTS
    try:
        return max(0, int(raw.strip()))
    except ValueError:
        return WATCHER_MAX_CONTROL_CLIENTS

# --- BEGIN GENERATED PROVIDER FACTS (do not edit by hand) ---
# Generated from providers/ by scripts/generate_agent_provider_facts.py.
# Regenerate with: python3 scripts/generate_agent_provider_facts.py
# The drift test (tests/test_provider_registry.py) fails if this
# block differs from what the generator renders from the registry.

PROVIDER_FACTS = {'claude': {'label': 'Claude Code',
            'bins': ('claude',),
            'command_prefixes': ('claude',),
            'model_presets': ('opus', 'sonnet', 'haiku'),
            'model_switch_template': '/model {model}',
            'provider_label': 'Anthropic',
            'hook_template': 'claude-settings.json',
            'hook_waiting': ('permission_prompt', 'elicitation_dialog'),
            'hook_clearing': ('stop',),
            'gated': True,
            'idle_markers': ('"subtype":"turn_duration"', '"subtype":"stop_hook_summary"'),
            'busy_markers': ('"type":"user"', '"type":"assistant"'),
            'resume_template': ('--resume', '{session_id}'),
            'transcript_source': [{'kind': 'jsonl',
                                   'root': '~/.claude/projects',
                                   'layout': '<dashified-cwd>/*.jsonl',
                                   'hint': '*/<session_id>.jsonl'}]},
 'codex': {'label': 'Codex',
           'bins': ('codex',),
           'command_prefixes': ('codex',),
           'model_presets': (),
           'model_switch_template': '/model {model}',
           'provider_label': 'OpenAI',
           'hook_template': 'codex-hooks.json',
           'hook_waiting': ('PermissionRequest',),
           'hook_clearing': ('Stop',),
           'gated': True,
           'idle_markers': ('"type":"task_complete"', '"type":"turn_aborted"'),
           'busy_markers': ('"type":"task_started"',
                            '"type":"item_completed"',
                            '"type":"token_count"'),
           'resume_template': ('resume', '{session_id}'),
           'transcript_source': [{'kind': 'jsonl',
                                  'root': '~/.codex/sessions',
                                  'layout': '**/*.jsonl',
                                  'index': '~/.codex/session_index.jsonl'}]},
 'kimi': {'label': 'Kimi Code',
          'bins': ('kimi',),
          'command_prefixes': ('kimi',),
          'model_presets': (),
          'model_switch_template': '/model',
          'provider_label': 'Kimi Code',
          'hook_template': 'kimi-hooks.toml',
          'hook_waiting': ('PermissionRequest',),
          'hook_clearing': ('PermissionResult', 'Stop'),
          'gated': True,
          'idle_markers': ('"type":"prompt.completed"', '"type":"turn.ended"'),
          'busy_markers': ('"type":"prompt.submitted"',
                           '"type":"llm.request"',
                           '"type":"llm.response"',
                           '"type":"step.start"',
                           '"type":"step.end"',
                           '"type":"tool.call"',
                           '"type":"agent.message.appended"'),
          'resume_template': ('--session', '{session_id}'),
          'transcript_source': [{'kind': 'jsonl',
                                 'root': '~/.kimi-code/sessions',
                                 'layout': 'wd_*/session_*/state.json + agents/main/wire.jsonl'}]},
 'hermes': {'label': 'Hermes',
            'bins': ('hermes',),
            'command_prefixes': ('hermes', 'python'),
            'model_presets': (),
            'model_switch_template': '/model {model}',
            'provider_label': 'Hermes',
            'hook_template': '',
            'hook_waiting': (),
            'hook_clearing': (),
            'gated': False,
            'idle_markers': (),
            'busy_markers': (),
            'resume_template': ('--resume', '{session_id}'),
            'transcript_source': [{'kind': 'sqlite',
                                   'db': '~/.hermes/state.db',
                                   'tables': {'sessions': 'id, cwd, started_at, last_activity_at, '
                                                          'model',
                                              'messages': 'id, session_id, role, content, '
                                                          'timestamp, active'}},
                                  {'kind': 'jsonl',
                                   'root': '~/.hermes/sessions',
                                   'layout': '<session_id>.jsonl'}]}}

def claude_file_contains(path, needle):
    target = needle.encode()
    overlap = max(0, len(target) - 1)
    previous = b""
    with Path(path).open("rb") as handle:
        while True:
            block = handle.read(64 * 1024)
            if not block:
                return False
            data = previous + block
            if target in data:
                return True
            previous = data[-overlap:] if overlap else b""

def claude_outstanding(records):
    """A tool_use id with no tool_result yet. A plain user message after the
    call means the user intervened and the call is abandoned; a turn-end
    marker closes everything before it."""
    pending = set()
    for event in records:
        if not isinstance(event, dict):
            continue
        kind = event.get("type")
        if kind == "assistant":
            content = (event.get("message") or {}).get("content") or []
            if isinstance(content, list):
                for block in content:
                    if (isinstance(block, dict) and block.get("type") == "tool_use"
                            and block.get("id")):
                        pending.add(block["id"])
        elif kind == "user":
            content = (event.get("message") or {}).get("content")
            blocks = content if isinstance(content, list) else []
            results = [block for block in blocks
                       if isinstance(block, dict) and block.get("type") == "tool_result"]
            if results:
                for block in results:
                    pending.discard(block.get("tool_use_id"))
            elif blocks or isinstance(content, str):
                pending.clear()
        elif kind == "system" and event.get("subtype") in ("turn_duration", "stop_hook_summary"):
            pending.clear()
    return bool(pending)

def claude_resolve_session_file(home, cwd, title, screen=None, hint=None):
    """Locate a Claude session file, or None.

    Same rules as transcript_reader._claude_session_path, plus the
    newest-file fallback agent_status used to apply when that raised:
    hint glob first, then a session whose bytes contain the pane title,
    then one whose bytes contain a long on-screen line, then the newest
    file in this cwd's project directory.
    """
    home = Path(home) if home is not None else Path.home()
    projects = home / ".claude" / "projects"
    if hint:
        matches = sorted(projects.glob("*/%s.jsonl" % hint))
        if matches:
            return matches[0]
    project_dir = projects / re.sub(r"[^A-Za-z0-9]", "-", cwd or "")
    candidates = list(project_dir.glob("*.jsonl")) if project_dir.is_dir() else []
    title = re.sub(r"^[^A-Za-z0-9\u4e00-\u9fff]+", "", title or "").strip()
    if title:
        title_matches = []
        for path in candidates:
            try:
                if claude_file_contains(path, title):
                    title_matches.append(path)
            except OSError:
                continue
        if len(title_matches) == 1:
            return title_matches[0]
    text = screen() if callable(screen) else (screen or "")
    probes = [line.strip() for line in str(text).splitlines() if len(line.strip()) >= 24]
    for probe in reversed(probes):
        matches = []
        for path in candidates:
            try:
                if claude_file_contains(path, probe):
                    matches.append(path)
            except OSError:
                continue
        if len(matches) == 1:
            return matches[0]
    if candidates:
        try:
            return max(candidates, key=lambda item: item.stat().st_mtime)
        except OSError:
            return None
    return None

def codex_mtime(path):
    try:
        return path.stat().st_mtime_ns
    except OSError:
        return 0

def codex_outstanding(records):
    """A call item with no matching output item. Codex writes NO explicit
    approval-wait event: the permission/approval lines in a real rollout file
    are approval_policy settings, thread_settings_applied, and content mentions
    inside outputs — settings and quotes, not a wait event."""
    pending = set()
    for event in records:
        if not isinstance(event, dict):
            continue
        if event.get("type") == "event_msg":
            marker = (event.get("payload") or {}).get("type")
            if marker in ("task_complete", "turn_aborted", "task_started"):
                pending.clear()
            continue
        if event.get("type") != "response_item":
            continue
        payload = event.get("payload") or {}
        key = payload.get("call_id") or payload.get("id")
        if not key:
            continue
        if payload.get("type") in ("function_call", "custom_tool_call"):
            pending.add(key)
        elif payload.get("type") in ("function_call_output", "custom_tool_call_output"):
            pending.discard(key)
    return bool(pending)

def codex_resolve_session_file(home, cwd, title, screen=None, hint=None):
    """Locate a Codex rollout file, or None.

    Same rules as transcript_reader._codex_session_path: the pane's own
    argv hint wins, then the title index, then the newest file whose
    first record is a session_meta with this cwd — that first-record
    check is the genuinely code-shaped predicate (a bare glob match
    would land on a sibling session in the same directory).
    """
    home = Path(home) if home is not None else Path.home()
    codex_home = home / ".codex"
    title = (title or "").split(" | ", 1)[0].strip()
    session_id = None
    index_path = codex_home / "session_index.jsonl"
    if index_path.exists() and title:
        for line in index_path.read_text(errors="replace").splitlines():
            try:
                entry = json.loads(line)
            except ValueError:
                continue
            if entry.get("thread_name") == title:
                session_id = entry.get("id")
    files = list((codex_home / "sessions").rglob("*.jsonl"))
    if hint:
        matches = [path for path in files if str(hint) in path.name]
        if matches:
            return max(matches, key=codex_mtime)
    if session_id:
        matches = [path for path in files if session_id in path.name]
        if matches:
            return max(matches, key=codex_mtime)
    # Newest-first so the first cwd match is the same session the scan-heavy
    # implementation would have selected, without reading every session file.
    for path in sorted(files, key=codex_mtime, reverse=True):
        try:
            with path.open(errors="replace") as handle:
                first = json.loads(handle.readline())
        except (OSError, ValueError):
            continue
        payload = first.get("payload") or {}
        if first.get("type") == "session_meta" and payload.get("cwd") == cwd:
            return path
    return None

def kimi_outstanding(records):
    """Kimi has no turn marker for a wait either (state.json lastTurnReason is only
    ever 'completed'): the event stream is the signal. A tool.call opens a
    pending call; the step/turn ending, a new prompt, or the next llm.request
    (which only fires once the tool result is back) closes it."""
    pending = False
    for event in records:
        if not isinstance(event, dict):
            continue
        kind = event.get("type")
        if kind == "tool.call":
            pending = True
        elif kind in ("prompt.completed", "turn.ended", "step.end",
                      "prompt.submitted", "llm.request"):
            pending = False
        elif kind == "context.append_loop_event":
            if (event.get("event") or {}).get("type") == "step.end":
                pending = False
    return pending

def kimi_resolve_session_file(home, cwd, title, screen=None, hint=None):
    """Locate a Kimi wire.jsonl, or None.

    Same rules as transcript_reader._kimi_session_path: sessions with
    this cwd (not archived) whose wire file exists, title-matching ones
    preferred, newest updatedAt wins — several can share a cwd (and a
    title), and the older ones end in an aborted turn with no messages.
    """
    home = Path(home) if home is not None else Path.home()
    sessions_root = home / ".kimi-code" / "sessions"
    candidates = []
    for state_path in sessions_root.glob("wd_*/session_*/state.json"):
        try:
            state = json.loads(state_path.read_text(errors="replace"))
        except (OSError, ValueError):
            continue
        if state.get("archived") or state.get("cwd") != cwd:
            continue
        wire_path = state_path.parent / "agents" / "main" / "wire.jsonl"
        if not wire_path.is_file():
            continue
        stamp = state.get("updatedAt") or state.get("createdAt") or 0
        try:
            stamp = float(stamp) / 1000 if float(stamp) > 10**11 else float(stamp)
        except (TypeError, ValueError):
            stamp = 0.0
        candidates.append((state, wire_path, stamp))
    if not candidates:
        return None
    title = (title or "").strip()
    preferred = [item for item in candidates if item[0].get("title", "").strip() == title]
    # the live session is the newest one: several can share a cwd (and a title),
    # and the older ones end in an aborted turn with no messages
    pool = preferred or candidates
    pool.sort(key=lambda item: item[2], reverse=True)
    return pool[0][1]

def hermes_outstanding(records):
    """Hermes has no decision signal in its session file: never outstanding."""
    return False

def hermes_resolve_session_file(home, cwd, title, screen=None, hint=None):
    """No session *file* for Hermes: sessions live in state.db, so the
    file-based decision point cannot resolve one. Returns None."""
    return None

PROVIDER_OUTSTANDING = {
    'claude': claude_outstanding,
    'codex': codex_outstanding,
    'kimi': kimi_outstanding,
    'hermes': hermes_outstanding,
}

PROVIDER_RESOLVERS = {
    'claude': claude_resolve_session_file,
    'codex': codex_resolve_session_file,
    'kimi': kimi_resolve_session_file,
    'hermes': hermes_resolve_session_file,
}
# --- END GENERATED PROVIDER FACTS ---

def _normalise_hook_event(raw) -> str:
    """``PermissionRequest`` / ``permission_prompt`` -> one canonical key."""
    if not isinstance(raw, str):
        return ""
    return raw.strip().lower().replace("_", "").replace("-", "").replace(" ", "")


# Normalised hook-event kinds. "waiting" events set waiting, "clear"
# events clear it. Anything else is ignored (SessionStart, PreToolUse
# and friends carry no wait signal). The per-provider kinds come from
# the generated PROVIDER_FACTS (providers/ registry); the extras are
# generic, not configured by any provider's hook template:
# "agentneedsinput" is accepted so a future hook can emit it, and the
# clearing extras are turn/session lifecycle events that end any wait.
_HOOK_WAITING = {
    _normalise_hook_event(name)
    for facts in PROVIDER_FACTS.values() for name in facts["hook_waiting"]
} | {"agentneedsinput"}
_HOOK_CLEARING = {
    _normalise_hook_event(name)
    for facts in PROVIDER_FACTS.values() for name in facts["hook_clearing"]
} | {"sessionend", "interrupt", "userpromptsubmit", "turnstarted"}


def parse_hook_event(obj) -> dict | None:
    """One hook payload (any provider) -> a watcher event, or None.

    Tolerant by design: every field has aliases, and a missing
    ``session_id`` falls back to the session id in ``transcript_path``
    (its stem) or to a cwd match. ``event`` is the configured event
    name when the hook command passed one (see hooks/tmuxweb-hook.py);
    otherwise it comes from the payload's own event field, and for a
    Claude ``Notification`` from ``notification_type``.
    """
    if not isinstance(obj, dict):
        return None
    raw_event = (
        obj.get("hook_event_name") or obj.get("event") or obj.get("type")
        or obj.get("notification_type") or ""
    )
    # A Claude Notification names its kind in notification_type, not in
    # the event field ("Notification" itself says nothing): let the
    # kind win whenever it is present.
    if _normalise_hook_event(raw_event) == "notification":
        raw_event = obj.get("notification_type") or raw_event
    kind = _normalise_hook_event(raw_event)
    if kind in _HOOK_WAITING:
        waiting = True
    elif kind in _HOOK_CLEARING:
        waiting = False
    else:
        return None
    session_id = (
        obj.get("session_id") or obj.get("sessionId") or obj.get("thread_id")
        or obj.get("session") or ""
    )
    cwd = obj.get("cwd") or obj.get("working_directory") or ""
    pane_id = obj.get("pane_id") or obj.get("pane") or ""
    transcript = obj.get("transcript_path") or obj.get("transcript") or ""
    if not session_id and transcript:
        stem = os.path.basename(str(transcript))
        session_id = stem[:-6] if stem.endswith(".jsonl") else stem
    try:
        timestamp = float(obj.get("timestamp") or obj.get("at") or time.time())
    except (TypeError, ValueError):
        timestamp = time.time()
    return {
        "event": raw_event, "waiting": waiting,
        "session_id": str(session_id or ""),
        "cwd": str(cwd or ""), "pane_id": str(pane_id or ""),
        "timestamp": timestamp,
    }


def _watcher_tail_lines(path, tail: int = WATCHER_TAIL_BYTES) -> list[str]:
    """Every complete line in the tail of a session file, oldest first."""
    try:
        size = os.path.getsize(path)
        with open(path, "rb") as handle:
            handle.seek(max(0, size - tail))
            chunk = handle.read().decode("utf-8", "replace")
    except OSError:
        return []
    lines = chunk.splitlines()
    if size > tail and lines:
        lines = lines[1:]  # the first line may start mid-record
    return [line.strip() for line in lines if line.strip().endswith("}")]


def _watcher_records(path) -> list[dict]:
    records = []
    for line in _watcher_tail_lines(path):
        try:
            parsed = json.loads(line)
        except ValueError:
            continue
        if isinstance(parsed, dict):
            records.append(parsed)
    return records


def _watcher_outstanding(provider: str, records) -> bool:
    """A tool call was issued and no result has come back — the state a
    permission prompt lives in, because the turn-end marker never
    fires there (0/4008 in real Claude files; see needs_input.py).

    The predicate is the provider's own, from the generated
    PROVIDER_OUTSTANDING (providers/ registry). Providers without a
    decision signal (hermes) report False.
    """
    predicate = PROVIDER_OUTSTANDING.get((provider or "").lower())
    if predicate is None:
        return False
    return bool(predicate(records))


# Turn-end markers, from the generated PROVIDER_FACTS (providers/
# registry). Providers with no markers (hermes) are left out, so the
# `not in` guards below keep their old meaning.
_WATCHER_IDLE_MARKERS = {
    name: facts["idle_markers"] for name, facts in PROVIDER_FACTS.items()
    if facts["idle_markers"]
}
_WATCHER_BUSY_MARKERS = {
    name: facts["busy_markers"] for name, facts in PROVIDER_FACTS.items()
    if facts["busy_markers"]
}
_TIGHTEN = re.compile(r'"[ \t]*:[ \t]*"')


def _watcher_status_for_file(provider: str, path) -> str:
    """busy / idle / unknown for one session file (agent_status.classify_lines)."""
    if provider not in _WATCHER_IDLE_MARKERS:
        return "unknown"
    for record in reversed(_watcher_tail_lines(path)):
        tightened = _TIGHTEN.sub('":"', record)
        if any(m in tightened for m in _WATCHER_IDLE_MARKERS[provider]):
            return "idle"
        if any(m in tightened for m in _WATCHER_BUSY_MARKERS[provider]):
            return "busy"
    return "unknown"


def _watcher_decision_point(provider: str, path) -> bool:
    """Turn ended, or a tool call outstanding — the PR #24 leg-1 signal."""
    if provider not in _WATCHER_IDLE_MARKERS:
        return False
    if _watcher_status_for_file(provider, path) == "idle":
        return True
    try:
        return _watcher_outstanding(provider, _watcher_records(path))
    except OSError:
        return False


def _watcher_resolve_session_file(provider: str, cwd: str, title: str = "",
                                  hint: str = "", home=None):
    """Locate a pane's session file, same rules as the server.

    The resolver is the provider's own, from the generated
    PROVIDER_RESOLVERS (providers/ registry) — the same code
    agent_status uses, so the watcher and the server can never
    disagree about which session is live. None when it cannot be
    found, or when the provider has no session file (hermes).
    """
    resolver = PROVIDER_RESOLVERS.get((provider or "").lower())
    if resolver is None:
        return None
    try:
        return resolver(home, cwd, title, hint=hint or None)
    except OSError:
        return None


def _tmux_argv(binary: str, *args: str) -> list[str]:
    """tmux invocation, honouring a non-default socket for tests.

    ``TMUXWEB_AGENT_TMUX_SOCKET`` is a test seam (and a legitimate
    escape hatch on hosts whose tmux server does not live on the
    default socket): when set, every tmux call the watcher makes uses
    ``-S <socket>``. Unset, tmux uses its default socket as usual.
    """
    argv = [binary]
    socket_path = os.environ.get("TMUXWEB_AGENT_TMUX_SOCKET", "")
    if socket_path:
        argv += ["-S", socket_path]
    argv += list(args)
    return argv


# tmux can miss pipe EOF when its parent dies before attach completes. Give
# the client its own controlling terminal; the agent holds its sole master.
# Check parentage *after* installing the hangup signal and acquiring the tty
# to also cover parent death during startup. exec keeps the tracked PID.
_CONTROL_EXEC = """import fcntl, os, signal, sys, termios
signal.signal(signal.SIGHUP, signal.SIG_DFL)
fcntl.ioctl(0, termios.TIOCSCTTY, 0)
if os.getppid() != int(sys.argv[1]):
    sys.exit(1)
os.execvp(sys.argv[2], sys.argv[2:])
"""


class _ControlModeClient:
    """One persistent ``tmux -C`` client for one session, tracking
    last-%output per pane.

    ``%output %N <text>`` is the only line that matters: it proves the
    pane's screen changed at that moment. Everything else (%begin /
    %end / %session-changed / command replies) is ignored. The client
    only starts when the host actually has tmux sessions — starting
    ``tmux -C`` on a host with no server would create a stray session.
    A dead client degrades to "no control signal" and is restarted
    lazily (at most once per 10s); it never raises into the daemon.

    The watcher owns one client per session (see HostWatcher), and
    the clients share one ``last_output`` dict plus its lock: pane
    ids are server-wide unique, and a client only ever observes
    output for the session it is attached to, so sharing is safe —
    and a restarted client keeps the history its predecessor
    recorded. A standalone client owns its dict.
    """

    _RESTART_MIN_INTERVAL = 10.0

    def __init__(self, tmux_path: str = "", last_output=None, lock=None) -> None:
        self._tmux_path = tmux_path
        self._proc = None
        self._master = None
        self._reader = None
        self._lock = lock if lock is not None else threading.Lock()
        self._last_output: dict[str, float] = (
            last_output if last_output is not None else {})
        self._attached_session: str | None = None
        self._attached_at: float = 0.0
        self._last_start_attempt: float | None = None
        self._started_ok: bool = False

    # -- parsing (pure: unit-testable without tmux) ----------------------
    def handle_line(self, line: str, now: float | None = None, *, source=None) -> None:
        """Record one control-mode line. ``%output %N ...`` updates %N."""
        if not line.startswith("%output "):
            return
        parts = line.split(" ", 2)
        if len(parts) < 2 or not parts[1].startswith("%"):
            return
        with self._lock:
            if source is not None and source is not self._proc:
                return
            self._last_output[parts[1]] = time.time() if now is None else now

    def quiet_seconds(self, pane_id: str, now: float | None = None,
                      session: str | None = None) -> float | None:
        """Seconds since this pane last produced output, or None.

        None means "unknown": the client is not attached to this pane's
        session (or never started), so quiet cannot be judged — the
        caller must not treat that as quiet. ``session`` is the pane's
        session from the watcher's list-panes map; when it is given,
        a pane in any other session reads unknown even if a stale
        ``%output`` entry for it survives from an earlier attachment
        (the client only ever sees output for the session it is
        attached to, so an entry for another session's pane is
        unobserved since — it must not read as quiet). An entry older
        than the current attach likewise counts as "no output while
        attached": quiet since the attach, not since the stale entry.
        Without ``session`` (direct unit-test use) the old behaviour
        holds: a recorded entry wins, else quiet since attach.
        """
        now = time.time() if now is None else now
        with self._lock:
            last = self._last_output.get(pane_id)
            attached_at = self._attached_at
            attached = self._attached_session
        if session is not None:
            if attached is None or attached != session:
                return None
            if last is not None and last >= attached_at:
                return max(0.0, now - last)
            if attached_at:
                return max(0.0, now - attached_at)
            return None
        if last is not None:
            return max(0.0, now - last)
        if attached is not None and attached_at:
            return max(0.0, now - attached_at)
        return None

    @property
    def available(self) -> bool:
        with self._lock:
            proc = self._proc if self._started_ok else None
        return proc is not None and proc.poll() is None

    @property
    def attached_session(self):
        return self._attached_session

    # -- lifecycle ---------------------------------------------------------
    def _reader_loop(self, proc) -> None:
        try:
            assert proc.stdout is not None
            for line in proc.stdout:
                self.handle_line(line.rstrip("\n"), source=proc)
        except (OSError, ValueError):
            pass
        finally:
            proc.stdout.close()
            with self._lock:
                if self._proc is proc:
                    self._started_ok = False

    def ensure_started(self, tmux_path: str = "", session: str = "") -> bool:
        """Called under the watcher's registry lock. Each client owns one session."""
        if self.available:
            return self._attached_session == session
        binary = tmux_path or self._tmux_path
        now = time.monotonic()
        if not session or not binary:
            return False
        if self._last_start_attempt is not None and now - self._last_start_attempt < self._RESTART_MIN_INTERVAL:
            return False
        self._last_start_attempt = now
        if self._proc is not None and not self.stop():
            return False

        # An explicit attach never creates a scratch session. An unknown
        # target exits on its own; use an exact target, even for prefix names.
        argv = _tmux_argv(binary, "-C", "attach-session", "-t", "=" + session)
        try:
            master, slave = os.openpty()
            try:
                self._master = os.fdopen(master, "wb", buffering=0)
                tty.setraw(slave)
                proc = subprocess.Popen(
                    [sys.executable, "-I", "-S", "-c", _CONTROL_EXEC, str(os.getpid()), *argv],
                    stdin=slave, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                    start_new_session=True, text=True, errors="replace", bufsize=1)
            finally:
                os.close(slave)
        except OSError:
            if self._master is not None:
                self._master.close()
                self._master = None
            return False
        with self._lock:
            self._proc = proc
            self._attached_session = session
            self._attached_at = time.time()
            self._started_ok = True
        try:
            reader = threading.Thread(target=self._reader_loop, args=(proc,),
                                      name="tmuxweb-agent-control-mode", daemon=True)
            reader.start()
            self._reader = reader
        except RuntimeError:
            self.stop()
            return False
        return self.available

    def stop(self) -> bool:
        """Reap this client before releasing its registry slot or starting another."""
        with self._lock:
            proc = self._proc
            self._started_ok = False
            self._attached_session = None
        if proc is None:
            return True
        if self._master is not None:
            self._master.close()
            self._master = None
        try:
            proc.terminate()
            try:
                proc.wait(timeout=1)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait(timeout=2)
        except (OSError, subprocess.TimeoutExpired) as exc:
            # Keep ownership until reaped; other sessions still respect the cap.
            log(f"control client {proc.pid} cleanup pending: {exc}")
            return False
        reader = self._reader
        if reader is None:
            proc.stdout.close()
        else:
            reader.join(timeout=2)
        self._reader = None
        with self._lock:
            self._proc = None
        return True


class HostWatcher:
    """Per-pane "needs you" state from hooks + control mode + session files.

    The watcher is cheap to construct and safe to use without its
    background threads: :meth:`snapshot` computes fresh when its
    caches are cold, so a one-shot ``needs_input`` op is fresh even
    if the poll thread never ran. :meth:`start` adds the background
    loop (event tail + control-mode attach + session mtimes every
    :attr:`poll_interval`) so %output times stay warm between server
    sweeps. Every failure mode degrades to "no signal", never to a
    crash: a missing event file, a dead control client, an
    unresolvable session file and an unknown provider all read as
    "not waiting".

    Caching (all fail-open to a fresh read, never to a stale "yes"):
    the snapshot result is cached for one poll interval and keyed on
    the pane set, so a ``needs_input`` op arriving just after the
    poll loop reuses it; session-file resolution is cached per
    (provider, cwd, hint) for 30s (5s for a miss) and invalidated
    when the resolved file's mtime changes; the event file is only
    re-parsed when its mtime/size changed, with the 1h TTL applied
    at use time. Session-file *contents* are never cached — every
    uncached snapshot re-reads the tail — only the "which file"
    answer and the parsed events are.
    """

    def __init__(self, resolver: TmuxResolver, *, home=None, events_path=None,
                 poll_interval: float = WATCHER_POLL_INTERVAL,
                 event_ttl: float = WATCHER_EVENT_TTL_SECONDS,
                 quiet_seconds: float = WATCHER_QUIET_SECONDS,
                 max_control_clients: int | None = None) -> None:
        self._resolver = resolver
        self._home = Path(home) if home is not None else Path.home()
        if events_path is not None:
            self._events_path = Path(events_path)
        else:
            self._events_path = (self._home / ".config" / "tmuxweb-agent"
                                 / "events.jsonl")
        self._poll_interval = max(0.5, float(poll_interval))
        # Snapshot cache freshness window: one poll interval. A
        # needs_input op arriving shortly after the poll loop's
        # snapshot reuses it instead of recomputing; a result older
        # than this is never served. 2s of staleness is the accepted
        # bound — the hook leg (exact, second-scale) and the server
        # gate (the fallback) both cover the gap, and a one-shot op
        # with a cold cache still computes fresh.
        self._snapshot_ttl = self._poll_interval
        self._event_ttl = float(event_ttl)
        self._quiet_seconds = float(quiet_seconds)
        self._max_control_clients = (
            max(0, int(max_control_clients))
            if max_control_clients is not None
            else _watcher_max_control_clients())
        self._lock = threading.Lock()
        self._known: dict[str, dict] = {}  # pane_id -> descriptor
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        # One control-mode client per session (see _ensure_control_
        # client), sharing one %output dict: pane ids are server-wide
        # unique, so the dict is safe to share and a restarted client
        # keeps its predecessor's history.
        self._controls_lock = threading.RLock()
        self._thread_lock = threading.Lock()
        self._controls: dict[str, _ControlModeClient] = {}
        self._shared_output: dict[str, float] = {}
        self._shared_output_lock = threading.Lock()
        self._pane_sessions: dict[str, str] = {}  # pane_id -> session name
        self._pane_sessions_at: float = 0.0
        self._events_seen: int = 0
        # Snapshot cache: (pane-set key, result, monotonic timestamp).
        self._snapshot_cache: tuple | None = None
        # Resolution cache: (provider, cwd, hint) ->
        # (path or None, monotonic timestamp, resolved mtime_ns or None).
        self._resolve_cache: dict = {}
        # Event cache: (parsed events, (mtime_ns, size) signature).
        # The TTL is applied at use time, not at parse time, so a
        # reused parse still expires events on schedule.
        self._events_cache: list[dict] | None = None
        self._events_sig: tuple | None = None

    # -- event file --------------------------------------------------------
    @property
    def events_path(self) -> Path:
        return self._events_path

    @property
    def events_seen(self) -> int:
        return self._events_seen

    def _read_events(self, now: float | None = None) -> list[dict]:
        """Parsed, unexpired hook events, oldest first.

        The file is re-parsed only when its (mtime_ns, size) changed
        since the last read — the poll loop and the op path both call
        this every ~2s, and re-parsing up to 1000 lines each time is
        the cost this avoids. The 1h TTL is applied at use time, so
        a reused parse still lets events expire on schedule; a
        deleted file reads as no events (the cache is dropped).
        """
        now = time.time() if now is None else now
        try:
            stat = self._events_path.stat()
            sig = (stat.st_mtime_ns, stat.st_size)
        except OSError:
            self._events_cache = None
            self._events_sig = None
            self._events_seen = 0
            return []
        if sig != self._events_sig or self._events_cache is None:
            try:
                if stat.st_size > WATCHER_MAX_EVENTS_BYTES:
                    self._rotate_events()
                    stat = self._events_path.stat()
                    sig = (stat.st_mtime_ns, stat.st_size)
                text = self._events_path.read_text(
                    encoding="utf-8", errors="replace")
            except OSError:
                self._events_cache = None
                self._events_sig = None
                self._events_seen = 0
                return []
            parsed = []
            for line in text.splitlines():
                line = line.strip()
                if not line:
                    continue
                try:
                    event = parse_hook_event(json.loads(line))
                except ValueError:
                    continue
                if event is None:
                    continue
                parsed.append(event)
            self._events_cache = parsed
            self._events_sig = sig
        events = [e for e in (self._events_cache or [])
                  if now - e["timestamp"] <= self._event_ttl]
        self._events_seen = len(events)
        return events

    def _rotate_events(self) -> None:
        """Keep only the newest lines when the file grows past the cap."""
        try:
            lines = self._events_path.read_text(
                encoding="utf-8", errors="replace").splitlines()
            kept = lines[-WATCHER_MAX_EVENTS_KEPT:]
            tmp = self._events_path.with_name(self._events_path.name + ".tmp")
            tmp.write_text("\n".join(kept) + ("\n" if kept else ""),
                           encoding="utf-8")
            os.replace(tmp, self._events_path)
        except OSError:
            pass

    def _hook_state(self, pane: dict, events, now: float, unique_cwd=True) -> tuple[bool, float | None]:
        """(waiting, since) from hook events matching this pane.

        A clearing event after the last waiting event wins; events are
        matched by session id, then cwd, then pane id — in that order,
        because a session id is exact and a cwd is shared by panes.
        """
        session_id = (pane.get("session_id") or "").strip()
        cwd = (pane.get("cwd") or "").strip()
        pane_id = (pane.get("pane_id") or "").strip()
        waiting_since: float | None = None
        for event in events:
            if pane_id and event["pane_id"] and event["pane_id"] != pane_id:
                continue
            if session_id and event["session_id"]:
                match = session_id == event["session_id"]
            elif pane_id and event["pane_id"]:
                match = pane_id == event["pane_id"]
            elif unique_cwd and cwd and event["cwd"] == cwd:
                match = True
            else:
                match = False
            if not match:
                continue
            if event["waiting"]:
                if waiting_since is None:
                    waiting_since = event["timestamp"]
            else:
                waiting_since = None
        if waiting_since is None:
            return False, None
        return True, waiting_since

    # -- session files -------------------------------------------------------
    def _session_file(self, pane: dict):
        """A pane's session file, cached per (provider, cwd, hint).

        The resolver ignores ``title``, so it is not part of the key.
        A hit is used only while its TTL holds (30s for a found file,
        5s for a miss) and the resolved file's mtime is unchanged —
        an appended or replaced file re-resolves at once. A brand-new
        session file superseding the cached one for the same cwd is
        picked up when the TTL expires (at most 30s late); the hook
        leg and the server gate cover that window.
        """
        provider = (pane.get("provider") or "").lower()
        cwd = pane.get("cwd") or ""
        hint = pane.get("session_id") or ""
        key = (provider, cwd, hint)
        now_mono = time.monotonic()
        entry = self._resolve_cache.get(key)
        if entry is not None:
            path, cached_at, mtime_ns = entry
            ttl = (WATCHER_RESOLVE_TTL_SECONDS if path is not None
                   else WATCHER_RESOLVE_MISS_TTL_SECONDS)
            if now_mono - cached_at < ttl:
                if path is None:
                    return None
                try:
                    if path.stat().st_mtime_ns == mtime_ns:
                        return path
                except OSError:
                    pass  # the file vanished: re-resolve below
        path = _watcher_resolve_session_file(
            provider, cwd, pane.get("title") or "", hint, home=self._home)
        resolved_mtime = None
        if path is not None:
            try:
                resolved_mtime = path.stat().st_mtime_ns
            except OSError:
                resolved_mtime = None
        self._resolve_cache[key] = (path, now_mono, resolved_mtime)
        return path

    def _decision_point(self, pane: dict) -> tuple[bool, str | None]:
        """(decision_point, session_id) — the file leg, fail-closed."""
        path = self._session_file(pane)
        if path is None:
            return False, None
        provider = (pane.get("provider") or "").lower()
        return _watcher_decision_point(provider, path), path.stem

    # -- control mode --------------------------------------------------------
    def _refresh_pane_sessions(self) -> None:
        """pane_id -> session name, via one list-panes (cached 30s)."""
        now = time.monotonic()
        if now - self._pane_sessions_at < 30 and self._pane_sessions:
            return
        binary = self._resolver.path if self._resolver else ""
        if not binary:
            return
        try:
            proc = subprocess.run(
                _tmux_argv(binary, "list-panes", "-a", "-F", "#{pane_id} #{session_name}"),
                capture_output=True, text=True, timeout=5)
        except (OSError, subprocess.SubprocessError):
            return
        if proc.returncode != 0:
            return
        mapping = {}
        for line in proc.stdout.splitlines():
            parts = line.strip().split(None, 1)
            if len(parts) == 2 and parts[0].startswith("%"):
                mapping[parts[0]] = parts[1]
        self._pane_sessions = mapping
        self._pane_sessions_at = now

    # -- control mode --------------------------------------------------------
    def _ensure_control_client(self, session: str):
        """The client for one session, or None (fail-closed).

        A client is created only for a session that currently has
        decision-point panes, and it stays attached to that session
        for its whole life — so %output for its panes is never mixed
        with another session's, and the quiet clock is never reset by
        flapping between sessions (the old single client re-attached
        on every pane and reset its clock each time). A dead client
        restarts lazily, at most once per 10s (the client's own
        throttle); while it is down the session reads as no signal.
        Past the cap, no client is created and the session reads as
        no signal.
        """
        with self._controls_lock:
            if not session or self._stop.is_set():
                return None
            client = self._controls.get(session)
            if client is None:
                if len(self._controls) >= self._max_control_clients:
                    return None
                client = _ControlModeClient(last_output=self._shared_output, lock=self._shared_output_lock)
                self._controls[session] = client
            binary = self._resolver.path if self._resolver else ""
            return client if client.ensure_started(binary, session) else None

    def _sync_control_clients(self, sessions) -> None:
        """Reap unwanted clients before reusing their slots."""
        wanted = dict.fromkeys(session for session in sessions if session)
        with self._controls_lock:
            for session, client in list(self._controls.items()):
                if session not in wanted and client.stop():
                    del self._controls[session]
            for session in wanted:
                self._ensure_control_client(session)

    def _control_quiet(self, pane: dict, now: float) -> bool:
        """True when control mode proves this pane's screen is quiet.

        The pane's session comes from the cached list-panes map, and
        quiet is judged against the client for that pane's OWN
        session — never against another session's client. A pane
        whose session is unknown to the map, or whose session has no
        client (over the cap, or no decision-point panes), reads as
        not quiet (fail-closed).
        """
        self._refresh_pane_sessions()
        session = self._pane_sessions.get(pane.get("pane_id") or "")
        if not session:
            return False
        client = self._ensure_control_client(session)
        if client is None:
            return False
        quiet = client.quiet_seconds(pane.get("pane_id") or "", now,
                                     session=session)
        return quiet is not None and quiet >= self._quiet_seconds

    # -- snapshot --------------------------------------------------------------
    def snapshot(self, panes, now: float | None = None) -> dict:
        """Per-pane waiting state for the server's ``needs_input`` op.

        ``panes`` is a list of ``{"pane_id", "provider", "cwd", "title",
        "session_id"?}``. Waiting is: a hook event says so (exact), OR
        the session file is at a decision point AND control mode says
        the screen is quiet (inferred — question prompts and
        elicitation, which carry no permission event). A hook event
        alone is enough; a decision point alone is not — that is the
        server gate's job, and this watcher must not duplicate its
        false-positive mode.

        The result is cached for one poll interval, keyed on the pane
        set, so a ``needs_input`` op arriving just after the poll
        loop's snapshot reuses it instead of recomputing. A different
        pane list, or a result older than the window, recomputes; a
        cold cache (the poll thread never ran) computes fresh.
        """
        now = time.time() if now is None else now
        normalized = []
        for raw in panes or []:
            if not isinstance(raw, dict):
                continue
            pane_id = str(raw.get("pane_id") or raw.get("id") or "")
            if not pane_id:
                continue
            normalized.append({
                "pane_id": pane_id,
                "provider": str(raw.get("provider") or "").lower(),
                "cwd": str(raw.get("cwd") or raw.get("path") or ""),
                "title": str(raw.get("title") or ""),
                "session_id": str(raw.get("session_id") or ""),
            })
        key = tuple(sorted(
            (p["pane_id"], p["provider"], p["cwd"], p["title"],
             p["session_id"]) for p in normalized))
        cached = self._snapshot_cache
        if (cached is not None and cached[0] == key
                and time.monotonic() - cached[2] < self._snapshot_ttl):
            return {pid: dict(state) for pid, state in cached[1].items()}
        events = self._read_events(now)
        judged = []
        cwd_counts = {}
        for pane in normalized:
            cwd = pane["cwd"]
            cwd_counts[cwd] = cwd_counts.get(cwd, 0) + 1
        for pane in normalized:
            pane_id = pane["pane_id"]
            with self._lock:
                self._known[pane_id] = pane
            hook_waiting, hook_since = self._hook_state(pane, events, now, cwd_counts[pane["cwd"]] == 1)
            decision, file_session = self._decision_point(pane)
            if not pane["session_id"] and file_session:
                pane["session_id"] = file_session
                hook_waiting, hook_since = self._hook_state(pane, events, now, cwd_counts[pane["cwd"]] == 1)
            judged.append((pane, hook_waiting, hook_since, decision))
        # Clients exist only for sessions with decision-point panes
        # right now, in pane order (so the cap keeps the sessions the
        # sweep is judging). Sessions that lost their decision point
        # — including sessions that no longer exist — lose their
        # client here. Control mode is judged after this, per pane.
        self._refresh_pane_sessions()
        self._sync_control_clients(
            self._pane_sessions.get(pane["pane_id"], "")
            for pane, _, _, decision in judged if decision)
        out: dict[str, dict] = {}
        for pane, hook_waiting, hook_since, decision in judged:
            control_quiet = self._control_quiet(pane, now) if decision else False
            if hook_waiting:
                waiting, source, since = True, "hook", hook_since
            elif decision and control_quiet:
                waiting, source, since = True, "control-mode", now - self._quiet_seconds
            else:
                waiting, source, since = False, None, None
            out[pane["pane_id"]] = {
                "waiting": waiting, "source": source, "since": since,
                "decision_point": decision, "control_quiet": control_quiet,
                "hook": hook_waiting,
            }
        self._snapshot_cache = (key, out, time.monotonic())
        return out

    @property
    def control_mode_available(self) -> bool:
        with self._controls_lock:
            return any(client.available for client in self._controls.values())

    # -- background loop -------------------------------------------------------
    def start(self) -> None:
        with self._thread_lock:
            if self._thread is not None and self._thread.is_alive():
                return
            self._stop.clear()
            self._thread = threading.Thread(target=self._poll_loop,
                                            name="tmuxweb-agent-watcher",
                                            daemon=True)
            self._thread.start()

    def _poll_loop(self) -> None:
        while not self._stop.is_set():
            try:
                with self._lock:
                    panes = list(self._known.values())
                if panes:
                    self.snapshot(panes)
            except Exception:  # noqa: BLE001 - the watcher never kills the agent
                log("host watcher poll failed (continuing)")
            self._stop.wait(self._poll_interval)

    def stop(self) -> None:
        with self._thread_lock:
            self._stop.set()
            self._sync_control_clients(())
            if self._thread is not None:
                self._thread.join(timeout=2)
                if not self._thread.is_alive():
                    self._thread = None


def native_waits(panes, home=None):
    """One read-only query for all panes on this host, shared by the sweep."""
    import sqlite3
    path = (Path(home) if home else Path.home()) / ".config/tmuxweb-agent/interactions.sqlite3"
    if not path.is_file():
        return {}
    identities = {(str(p.get("pane_id")), str(p.get("pane_pid")), p.get("provider"))
                  for p in panes if isinstance(p, dict) and p.get("pane_pid")}
    result = {}
    from contextlib import closing
    try:
        with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=.2)) as db:
            rows = db.execute("SELECT pane,pid,provider,session,request,title,detail FROM waits "
                              "WHERE title != '' AND at > ? AND (provider != 'opencode' OR at > ?) ORDER BY at, request",
                              (time.time() - 3600, time.time() - 40))
            for pane, pid, provider, session, request, title, detail in rows:
                if (pane, pid, provider) in identities:
                    result.setdefault(pane, []).append({"title": title, "detail": detail,
                                                       "id": [session, request]})
    except sqlite3.Error:
        return {}
    return result


def run_needs_input(op: dict, resolver: TmuxResolver,
                    watcher: HostWatcher | None = None) -> dict:
    """Answer one ``needs_input`` op. Never raises: failures become errors."""
    panes = op.get("panes")
    if not isinstance(panes, list):
        return {"ok": False, "error": "needs_input op needs a list 'panes'"}
    own_watcher = watcher is None
    if own_watcher:
        watcher = HostWatcher(resolver)
    assert watcher is not None
    try:
        waiting = watcher.snapshot(panes)
        for pid, notices in native_waits(panes, watcher._home).items():
            waiting.setdefault(pid, {})["notices"] = notices
    except Exception as exc:  # noqa: BLE001 - the op answers, never crashes
        return {"ok": False, "error": f"needs_input failed: {exc}"}
    finally:
        if own_watcher:
            watcher.stop()
    return {"ok": True, "waiting": waiting, "agent_version": VERSION,
            "control_mode": watcher.control_mode_available,
            "events_seen": watcher.events_seen}


# ---------------------------------------------------------------------------
# Daemon main loop
# ---------------------------------------------------------------------------

class AuthFailed(Exception):
    """The server closed the connection with 4403: the token is wrong."""


class ProtocolError(Exception):
    """The sequenced protocol cannot run against this peer.

    Raised when the server closes the connection with 4409 (this agent
    is too old for it — upgrade the agent) or when the welcome frame
    has no ``next_seq`` (the server is too old for this agent —
    upgrade the server). Either way retrying the same pair cannot
    help, so the daemon exits with code 4 instead of reconnecting.
    """


class _Sequencer:
    """Per-host request sequencing for one agent daemon (protocol 1.2.0).

    One instance lives for the life of the daemon, across reconnects:
    the server's numbering resumes where it left off (welcome
    ``next_seq``), and this is what remembers where that is.

    * ``expected`` — the next request ``seq`` to accept. A request
      with a higher seq means one was lost in transit (gap); a lower
      or equal one is a stale re-send (duplicate). Neither is ever
      executed: the caller gets an error reply instead.
    * ``cursor`` — the highest *contiguous* run of acked sequences,
      i.e. the last batch the server confirmed receiving a reply for.
      It is what hello reports, and what the server compares against
      its own last-sent sequence to find the batches whose outcome is
      unknown. Replies complete out of order (the message pool), so
      ``completed`` / ``acked`` are sets and the cursor only moves
      over the contiguous prefix; entries leave the sets as the
      prefix advances, so they stay tiny.

    All methods take the lock: the main loop accepts sequences
    serially at dispatch time, while pool workers mark completions
    and the loop marks acks.
    """

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self.expected = 1
        self._completed: set[int] = set()
        self._completed_prefix = 0
        self._acked: set[int] = set()
        self._acked_prefix = 0
        # acks that arrived before the reply's completion was recorded:
        # the reply goes out from a pool worker, the server acks it the
        # moment it lands, and mark_completed runs a hair later. Dropping
        # those acks made the cursor regress across a reconnect, so the
        # server replayed a batch that had already run.
        self._early_acks: set[int] = set()

    @property
    def cursor(self) -> int:
        """Last contiguous acked sequence (0 when nothing is acked)."""
        with self._lock:
            return self._acked_prefix

    def reset(self, next_seq: int) -> None:
        """Forget everything: a fresh server epoch starts at ``next_seq``."""
        with self._lock:
            self.expected = next_seq
            self._completed.clear()
            self._completed_prefix = 0
            self._acked.clear()
            self._acked_prefix = 0
            self._early_acks.clear()

    def sync(self, next_seq: int) -> str:
        """Adopt the server's ``next_seq`` from a welcome frame.

        Returns what happened, for the log: ``"ok"`` (already in
        step), ``"resumed"`` (the server sent requests this agent
        never saw — their callers already failed over, they will
        never arrive, so skip ahead), or ``"reset"`` (a fresh server
        epoch: ``next_seq`` 1, or the server somehow behind this
        agent — numbering restarts from what the server says).
        """
        with self._lock:
            if next_seq == 1 or next_seq < self.expected:
                self.expected = next_seq
                self._completed.clear()
                self._completed_prefix = 0
                self._acked.clear()
                self._acked_prefix = 0
                return "reset"
            if next_seq == self.expected:
                return "ok"
            skipped = next_seq - self.expected
            self.expected = next_seq
            return "resumed:%d" % skipped

    def accept(self, seq) -> str:
        """Check one incoming request ``seq``.

        Returns ``"ok"`` (and advances ``expected``), ``"gap"``
        (``seq`` is ahead of ``expected``: something was lost), or
        ``"duplicate"`` (``seq`` is behind ``expected``: a stale
        re-send). A non-integer seq is a ``"gap"`` — the frame is not
        sequenced at all, so it is not executed either.
        """
        with self._lock:
            if not isinstance(seq, int) or isinstance(seq, bool) or seq < 1:
                return "gap"
            if seq == self.expected:
                self.expected += 1
                return "ok"
            if seq > self.expected:
                return "gap"
            return "duplicate"

    def mark_completed(self, seq: int) -> None:
        """A reply for ``seq`` was sent. Advances the completed prefix."""
        with self._lock:
            if seq > self._completed_prefix:
                self._completed.add(seq)
                while self._completed_prefix + 1 in self._completed:
                    self._completed_prefix += 1
                    self._completed.discard(self._completed_prefix)
            # 有 ack 比这条完成先到：现在补上
            for pending in [item for item in self._early_acks
                            if item <= self._completed_prefix or item in self._completed]:
                self._early_acks.discard(pending)
                self._apply_ack(pending)

    def mark_acked(self, seq) -> None:
        """The server acked the reply for ``seq``. Advances the cursor."""
        with self._lock:
            if not isinstance(seq, int) or isinstance(seq, bool):
                return
            if seq <= self._acked_prefix:
                return
            if seq > self._completed_prefix and seq not in self._completed:
                # 回复是由 worker 发出去的，"发出去"和"记下已完成"之间有一个缝，
                # 服务器恰好在缝里 ack 很正常 —— 先记着，等 mark_completed 补上，
                # 别丢（丢了 cursor 就退回去，重连时整批会重放）。
                self._early_acks.add(seq)
                if len(self._early_acks) > 256:            # 防御：不至于无限涨
                    self._early_acks = set(sorted(self._early_acks)[-256:])
                return
            self._apply_ack(seq)

    def _apply_ack(self, seq: int) -> None:
        """``seq`` 的回复已经确认发出，可以推进 cursor（调用方持锁）。"""
        if seq <= self._acked_prefix or seq in self._acked:
            return
        self._acked.add(seq)
        while self._acked_prefix + 1 in self._acked:
            self._acked_prefix += 1
            self._acked.discard(self._acked_prefix)


def backoff_delay(failures: int) -> float:
    """1s, 2s, 4s, 8s, 16s, 32s, then capped at 60s."""
    if failures < 0:
        failures = 0
    return min(2.0 ** failures, BACKOFF_CAP)


def server_host(server: str) -> str:
    try:
        return urlparse(server).hostname or server
    except ValueError:
        return server


def _sleep_interruptible(seconds: float, stop_event: threading.Event | None) -> bool:
    """Sleep, returning False promptly if ``stop_event`` is set."""
    if stop_event is None:
        time.sleep(seconds)
        return True
    deadline = time.monotonic() + seconds
    while True:
        if stop_event.is_set():
            return False
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return True
        time.sleep(min(0.1, remaining))


def _send_reply(conn: WSConnection, reply: dict) -> bool:
    """Send a computed reply; on failure, answer with an error result.

    A reply whose send fails must never be dropped silently: the old
    code logged "dropping reply for a message" and moved on, so the
    server-side op waited out its whole timeout instead of failing at
    once. The error reply is best effort — when the connection is
    already gone it fails too, and the server then learns it from the
    disconnect (which fails the pending op immediately instead of
    timing it out). Either way the caller gets an answer, not silence.
    Returns True when a reply went out (so the caller may mark the
    sequence completed); False when nothing could be sent.
    """
    try:
        conn.send_text(json.dumps(reply))
        return True
    except Exception as exc:  # noqa: BLE001 - answer, don't drop
        log(f"reply send failed ({exc!r}); attempting error reply")
        try:
            conn.send_text(json.dumps({
                "id": reply.get("id", ""), "seq": reply.get("seq"),
                "ok": False,
                "error": f"agent could not send reply: {exc}"}))
            return True
        except Exception as exc2:  # noqa: BLE001 - connection is gone
            log(f"error reply also failed, connection is gone: {exc2!r}")
            return False


def _handle_message(conn: WSConnection, text: str, resolver: TmuxResolver,
                    watcher: HostWatcher | None = None) -> bool:
    """Handle one incoming message. Returns True when a reply went out.

    The sequence gate lives in the main loop (see _serve_connection),
    not here: pool workers run concurrently, so only the loop can
    check sequences in arrival order. By the time a batch reaches
    here its sequence was accepted, and the reply it sends echoes
    that sequence.
    """
    try:
        message = json.loads(text)
    except json.JSONDecodeError as exc:
        log(f"ignoring non-JSON message: {exc}")
        return False
    if not isinstance(message, dict):
        log("ignoring non-object message")
        return False
    if message.get("type") == "welcome":
        who = message.get("host_name") or message.get("host_id") or "?"
        log(f"welcome from host {who}")
        return False
    if message.get("type") == "ack":
        # The loop handles acks inline (it owns the sequencer); a pool
        # worker only ever sees one if a test calls this directly.
        return False
    if "ops" in message:
        reply = handle_batch(message, resolver, watcher)
        if isinstance(message.get("seq"), int):
            reply["seq"] = message["seq"]
        return _send_reply(conn, reply)
    log(f"ignoring unknown message type: {message.get('type')!r}")
    return False


class _MessagePool:
    """Bounded pool of daemon threads for concurrent message handling.

    The main loop only reads and dispatches; a worker runs one whole
    message (``_handle_message``, which blocks until its batch is
    done). That is what keeps a slow message — a sweep over dozens of
    panes, a big file read — from holding up the next transcript or
    capture behind it.

    Why daemon threads instead of ``ThreadPoolExecutor``: a worker
    stuck in a slow op must never hold up process exit, and on
    disconnect the queued work must go away at once. ``shutdown()``
    drains the queue (not-yet-started items are dropped) and the
    workers exit after their current item; a worker whose connection
    is already gone gets its reply answered with an error result
    (see _send_reply) or learns it from the disconnect. No deadlock is possible
    between the pools: a message worker only ever waits on its own
    op pool (see ``handle_batch``), never on this pool, and op workers
    never touch this pool.
    """

    def __init__(self, max_workers: int, handler) -> None:
        self._handler = handler
        self._queue: queue.Queue = queue.Queue()
        self._closed = False
        self._lock = threading.Lock()
        self._threads: list[threading.Thread] = []
        for index in range(max_workers):
            thread = threading.Thread(
                target=self._run, name=f"tmuxweb-agent-msg-{index}",
                daemon=True)
            thread.start()
            self._threads.append(thread)

    def submit(self, item) -> bool:
        """Queue ``item`` for a worker; False once the pool is closed."""
        with self._lock:
            if self._closed:
                return False
            self._queue.put(item)
            return True

    def shutdown(self) -> None:
        """Stop accepting work and drop everything still queued.

        In-flight items run to their (bounded) op timeout and then the
        workers exit; this call itself never blocks.
        """
        with self._lock:
            if self._closed:
                return
            self._closed = True
        while True:
            try:
                self._queue.get_nowait()
            except queue.Empty:
                break
        for _ in self._threads:
            self._queue.put(None)

    def _run(self) -> None:
        while True:
            item = self._queue.get()
            if item is None:
                return
            try:
                self._handler(item)
            except Exception as exc:  # noqa: BLE001 - a worker never dies
                log(f"message worker failed: {exc!r}")


# Group-scoped Skills over MCP. The daemon remains a single-file install.
SKILL_PROTOCOL = "2026-07-28"
SKILL_EXTENSION = "io.modelcontextprotocol/skills"
SKILL_MAX_BYTES = 16 * 1024 * 1024
SKILL_NAME = re.compile(r"[a-z0-9]+(?:-[a-z0-9]+)*")
_skill_status = {}


class _NoHubRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


class SkillHub:
    def __init__(self, config):
        self.url = config["url"]
        self.allow_empty = config.get("allow_empty") is True
        url = urlparse(self.url)
        if url.scheme not in ("http", "https") or not url.hostname or url.username or url.password or url.query or url.fragment:
            raise ValueError("invalid Skill Hub URL")
        if url.scheme == "http" and url.hostname != "localhost":
            ip = ipaddress.ip_address(url.hostname)
            private = ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16", "100.64.0.0/10", "fc00::/7")
            if not ip.is_loopback and not any(ip in ipaddress.ip_network(net) for net in private):
                raise ValueError("HTTP requires a private network IP")
        token_path = Path(config["token_file"]).expanduser()
        if token_path.stat().st_mode & 0o077:
            raise ValueError("Skill Hub token file must be private")
        self.token = token_path.read_text().strip()
        if not self.token or any(c.isspace() for c in self.token):
            raise ValueError("invalid Skill Hub credential")
        self.opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), _NoHubRedirect())

    def rpc(self, method, **params):
        headers = {"Authorization": "Bearer " + self.token, "MCP-Protocol-Version": SKILL_PROTOCOL,
                   "Mcp-Method": method, "Accept": "application/json, text/event-stream",
                   "Content-Type": "application/json"}
        if method == "resources/read":
            headers["Mcp-Name"] = params["uri"]
        params["_meta"] = {"io.modelcontextprotocol/protocolVersion": SKILL_PROTOCOL,
                           "io.modelcontextprotocol/clientCapabilities": {"extensions": {SKILL_EXTENSION: {}}}}
        body = json.dumps({"jsonrpc": "2.0", "id": 1, "method": method, "params": params}).encode()
        req = urllib.request.Request(self.url, data=body, headers=headers)
        with self.opener.open(req, timeout=20) as response:
            limit = 2 * SKILL_MAX_BYTES
            raw = response.read(limit + 1)
            if len(raw) > limit:
                raise ValueError("oversize Skill Hub response")
            if response.headers.get_content_type() == "text/event-stream":
                raw = next((line[5:].strip() for line in raw.splitlines() if line.startswith(b"data:") and
                            json.loads(line[5:]).get("id") == 1), b"")
        message = json.loads(raw)
        if message.get("id") != 1 or not isinstance(message.get("result"), dict):
            raise ValueError("Skill Hub rejected " + method)
        return message["result"]

    def catalog(self):
        discovery = self.rpc("server/discover")
        if SKILL_EXTENSION not in discovery.get("capabilities", {}).get("extensions", {}):
            raise ValueError("Skill Hub does not advertise Skills")
        catalog, seen, cursor = {}, set(), None
        while True:
            page = self.rpc("skills/list", **({"cursor": cursor} if cursor else {}))
            if page.get("resultType") != "complete":
                raise ValueError("incomplete Skill catalog")
            for entry in page["skills"]:
                name = entry["frontmatter"]["name"]
                if not SKILL_NAME.fullmatch(name) or len(name) > 64 or name in catalog or len(catalog) >= 128:
                    raise ValueError("invalid or duplicate Skill name")
                uri = entry["uri"]
                if not uri.startswith("skill://") or not uri.endswith("/SKILL.md"):
                    raise ValueError("invalid Skill URI")
                prefix = uri[:-len("SKILL.md")]
                files = {}
                spellings = {}
                for item in entry["resources"]:
                    path = item["uri"]
                    if not path.startswith(prefix):
                        raise ValueError("resource outside Skill")
                    relative = urllib.parse.unquote(path[len(prefix):], errors="strict")
                    if len(relative.encode()) > 1024 or len(relative.split("/")) > 32:
                        raise ValueError("oversize Skill resource path")
                    if (not relative or any(part in ("", ".", "..") or part.startswith(".") for part in relative.split("/"))
                            or "\\" in relative or ":" in relative or any(ord(c) < 32 or ord(c) == 127 for c in relative)):
                        raise ValueError("invalid Skill resource path")
                    parts = relative.split("/")
                    for index in range(len(parts)):
                        component = "/".join(parts[:index + 1])
                        normalized = unicodedata.normalize("NFC", component).casefold()
                        kind = (component, index == len(parts) - 1)
                        if spellings.setdefault(normalized, kind) != kind:
                            raise ValueError("ambiguous Skill resource path")
                    size, digest = item["size"], item["digest"]
                    if (relative in files or len(files) >= 512 or not isinstance(size, int) or size < 0 or
                            not re.fullmatch(r"sha256:[0-9a-f]{64}", digest)):
                        raise ValueError("invalid Skill manifest")
                    files[relative] = (path, size, digest[7:])
                if "SKILL.md" not in files or sum(f[1] for f in files.values()) > SKILL_MAX_BYTES:
                    raise ValueError("incomplete or oversize Skill")
                catalog[name] = files
            cursor = page.get("nextCursor")
            if not cursor:
                break
            if cursor in seen or len(seen) >= 128:
                raise ValueError("invalid Skill pagination")
            seen.add(cursor)
        if not catalog and not self.allow_empty:
            raise ValueError("empty or inaccessible Skill group")
        return catalog

    def read_file(self, uri):
        items = self.rpc("resources/read", uri=uri)["contents"]
        if len(items) != 1 or items[0].get("uri") != uri:
            raise ValueError("mismatched Skill resource")
        item = items[0]
        return item["text"].encode("utf-8") if "text" in item else base64.b64decode(item["blob"], validate=True)


def install_skill_catalog(hub, root, destinations):
    """Switch a verified snapshot atomically. Directory links never replace personal skills."""
    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    with (root / "sync.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        catalog = hub.catalog()
        manifest = [(name, path, size, digest) for name, files in sorted(catalog.items())
                    for path, (_, size, digest) in sorted(files.items())]
        if len(manifest) > 4096 or sum(f[2] for f in manifest) > 64 * 1024 * 1024:
            raise ValueError("Skill group exceeds node budget")
        revision = hashlib.sha256(json.dumps(manifest, separators=(",", ":")).encode()).hexdigest()
        versions = root / "releases"
        versions.mkdir(exist_ok=True)
        release, current = versions / revision, root / "current"
        if current.exists() and not current.is_symlink():
            raise ValueError("current Skill path belongs to another installation")
        previous = current.resolve() if current.is_symlink() else None
        if previous and (previous.parent != versions or not re.fullmatch("[0-9a-f]{64}", previous.name)):
            raise ValueError("invalid managed Skill pointer")
        if release.is_symlink():
            raise ValueError("invalid managed Skill release")
        if release.is_dir():
            expected = {name + "/" + path for name, path, _, _ in manifest}
            actual = set()
            for item in release.rglob("*"):
                if item.is_symlink() or not (item.is_dir() or item.is_file()):
                    raise ValueError("unexpected Skill snapshot entry")
                if item.is_file():
                    actual.add(item.relative_to(release).as_posix())
            if expected != actual:
                raise ValueError("local Skill snapshot differs from manifest")
        for dest in destinations:
            dest.mkdir(parents=True, exist_ok=True)
            for name in catalog:
                link = dest / name
                if os.path.lexists(link) and not (link.is_symlink() and os.readlink(link) == str(current / name)):
                    raise ValueError("existing personal Skill: " + name)
        with tempfile.TemporaryDirectory(dir=root) as tmp:
            stage = Path(tmp) / "snapshot"
            stage.mkdir()
            for name, path, size, digest in manifest:
                cached = (release if release.is_dir() else previous)
                existing = cached / name / path if cached else None
                data = None
                if (existing and existing.is_file() and existing.resolve() == existing
                        and existing.stat().st_size == size):
                    data = existing.read_bytes()
                if data is None or hashlib.sha256(data).hexdigest() != digest:
                    if release.exists():
                        raise ValueError("local Skill snapshot failed verification")
                    data = hub.read_file(catalog[name][path][0])
                    if len(data) != size or hashlib.sha256(data).hexdigest() != digest:
                        raise ValueError("Skill digest mismatch")
                if not release.exists():
                    output = stage / name / path
                    output.parent.mkdir(parents=True, exist_ok=True)
                    output.write_bytes(data)
            if not release.exists():
                stage.rename(release)
            for dest in destinations:
                for name in catalog:
                    link = dest / name
                    if not link.is_symlink():
                        link.symlink_to(current / name)
            if previous != release:
                pointer = Path(tmp) / "current"
                pointer.symlink_to(release)
                pointer.replace(current)
        for dest in destinations:
            for link in dest.iterdir():
                if link.name not in catalog and link.is_symlink() and os.readlink(link) == str(current / link.name):
                    link.unlink()
        for old in versions.iterdir():
            if previous != release and old not in (release, previous) and re.fullmatch("[0-9a-f]{64}", old.name) and not old.is_symlink():
                shutil.rmtree(old)
        return {"version": revision, "count": len(catalog), "checked_at": int(time.time()), "ok": True}


def sync_hub_skills():
    global _skill_status
    config_file = default_config_path().with_name("skill-hub.json")
    if not config_file.exists():
        _skill_status = {}
        return {}
    try:
        config = json.loads(config_file.read_text())
        home = Path.home()
        profile = lambda env, default: Path(os.environ.get(env) or home / default) / "skills"
        folders = {"codex": home / ".agents/skills", "kimi": home / ".agents/skills",
                   "claude": profile("CLAUDE_CONFIG_DIR", ".claude"), "hermes": profile("HERMES_HOME", ".hermes")}
        providers = config["providers"]
        if not isinstance(providers, list) or not providers or any(p not in folders for p in providers):
            raise ValueError("invalid Skill providers")
        _skill_status = install_skill_catalog(SkillHub(config), home / ".local/share/tmuxweb/skills",
                                             {folders[p] for p in providers})
    except Exception as exc:
        # Never include URL, response bodies or credentials in a heartbeat.
        active = Path.home() / ".local/share/tmuxweb/skills/current"
        saved = {}
        try:
            if active.is_symlink():
                target = active.resolve()
                if target.parent == active.parent / "releases" and re.fullmatch("[a-f0-9]{64}", target.name):
                    saved = {"version": target.name, "count": sum(p.is_dir() for p in target.iterdir())}
        except OSError:
            pass
        _skill_status = dict(saved, ok=False, checked_at=int(time.time()), error=type(exc).__name__)
        log("Skill Hub sync failed: " + type(exc).__name__)
    return _skill_status


def skill_sync_loop(stop_event):
    while not stop_event.is_set():
        sync_hub_skills()
        if stop_event.wait(600):
            break


def _serve_connection(conn: WSConnection, token: str, resolver: TmuxResolver,
                      stop_event: threading.Event | None,
                      watcher: HostWatcher | None = None,
                      sequencer: _Sequencer | None = None) -> None:
    """Hello + read loop for one connection. Raises on disconnect.

    The loop owns the sequence gate: it parses each incoming message
    in arrival order, handles welcome/ack inline, checks a batch
    request's ``seq`` against the sequencer, and only then hands the
    batch to the pool. A gap or a duplicate is answered with an error
    reply right here and never executed — the pool runs workers
    concurrently, so it cannot check sequences in order. A worker
    marks its sequence completed after its reply went out, and the
    server's ack (handled inline here) advances the cursor.
    """
    if sequencer is None:
        sequencer = _Sequencer()
    hello = {"type": "hello", "token": token,
             "cursor": sequencer.cursor,
             "agent": {"version": VERSION, "hostname": socket.gethostname(),
                       "tmux": resolver.path}}
    if _skill_status:
        hello["skill_sync"] = _skill_status
    conn.send_text(json.dumps(hello))

    inbox: queue.Queue = queue.Queue()

    def _reader() -> None:
        try:
            while True:
                inbox.put(("message", conn.read_message()))
        except ConnectionClosed as exc:
            inbox.put(("closed", exc))
        except Exception as exc:  # noqa: BLE001 - surface it, don't die silently
            inbox.put(("error", exc))

    thread = threading.Thread(target=_reader, name="tmuxweb-agent-reader", daemon=True)
    thread.start()

    # Messages run on the pool (see _MessagePool), so the loop never
    # blocks on a slow batch: the next message is read and dispatched
    # right away and the heartbeat stays on schedule. Replies are sent
    # from the workers through the connection's sender thread (see
    # WSConnection.send_text) and matched to callers by request_id on
    # the server, so arrival order between messages does not matter.
    # The heartbeat may wait behind a big reply in the sender's queue
    # (same as it waited on the old send lock); liveness is the
    # server's ping, not this heartbeat.
    def _dispatch(item) -> None:
        text, seq = item
        try:
            sent = _handle_message(conn, text, resolver, watcher)
        except Exception as exc:  # noqa: BLE001 - a send failure is
            # answered with an error reply inside _send_reply; anything
            # reaching here is the batch itself failing, which is logged
            # and never takes the worker (or the pool) down with it.
            log(f"message worker failed: {exc!r}")
            return
        if sent and seq is not None:
            sequencer.mark_completed(seq)

    def _sequence_error(message: dict, code: str, detail: str) -> None:
        """Answer a gap/duplicate without executing it. Never raises."""
        log(f"sequence {code}: {detail}")
        _send_reply(conn, {
            "id": message.get("id", "") if isinstance(message.get("id"), str) else "",
            "seq": message.get("seq"),
            "ok": False, "code": code,
            "error": f"agent protocol sequence {code}: {detail}"})

    pool = _MessagePool(_MESSAGE_MAX_WORKERS, _dispatch)
    try:
        last_heartbeat = time.monotonic()
        while True:
            if stop_event is not None and stop_event.is_set():
                return
            try:
                kind, item = inbox.get(timeout=0.5)
            except queue.Empty:
                kind, item = None, None
            if kind == "closed":
                # 连接死了，但队列里可能还压着一条比它更早到的 ack：
                # 服务器"发完 ack 立刻关连接"是真的会发生，丢了这个 ack
                # 就会在下一次 hello 里报旧 cursor，服务端重放已经执行过的批次。
                # 所以先把控制消息（ack/welcome）消化掉，再抛关闭。
                while True:
                    try:
                        pending_kind, pending = inbox.get_nowait()
                    except queue.Empty:
                        break
                    if pending_kind != "message":
                        continue
                    try:
                        parsed_pending = json.loads(pending)
                    except (json.JSONDecodeError, TypeError, ValueError):
                        continue
                    if isinstance(parsed_pending, dict) and parsed_pending.get("type") == "ack":
                        sequencer.mark_acked(parsed_pending.get("seq"))
                if item.code == CLOSE_AUTH_FAILED:
                    raise AuthFailed("server rejected the token (close 4403)")
                if item.code == CLOSE_AGENT_TOO_OLD:
                    raise ProtocolError(
                        "server requires agent >= 1.2.0 (close 4409); "
                        "upgrade this agent and restart it")
                raise item
            if kind == "error":
                raise item
            if kind == "message":
                try:
                    parsed = json.loads(item)
                except (json.JSONDecodeError, TypeError, ValueError):
                    parsed = None
                if isinstance(parsed, dict) and parsed.get("type") == "welcome":
                    next_seq = parsed.get("next_seq")
                    if not isinstance(next_seq, int) or isinstance(next_seq, bool):
                        raise ProtocolError(
                            "server welcome has no next_seq: the server is "
                            "older than agent protocol 1.2.0; upgrade the "
                            "server, this agent will not run unsequenced")
                    outcome = sequencer.sync(next_seq)
                    who = parsed.get("host_name") or parsed.get("host_id") or "?"
                    if outcome == "reset":
                        log(f"welcome from host {who}: sequence reset "
                            f"(server next_seq {next_seq})")
                    elif outcome.startswith("resumed:"):
                        log(f"welcome from host {who}: resumed at seq "
                            f"{next_seq} ({outcome.split(':', 1)[1]} request(s) "
                            f"never arrived)")
                    else:
                        log(f"welcome from host {who}")
                elif isinstance(parsed, dict) and parsed.get("type") == "ack":
                    sequencer.mark_acked(parsed.get("seq"))
                elif isinstance(parsed, dict) and "ops" in parsed:
                    verdict = sequencer.accept(parsed.get("seq"))
                    if verdict == "ok":
                        if not pool.submit((item, parsed.get("seq"))):
                            log("dropping message: connection closing")
                    elif verdict == "gap":
                        _sequence_error(
                            parsed, "sequence_gap",
                            "expected seq %d, got %r"
                            % (sequencer.expected, parsed.get("seq")))
                    else:
                        _sequence_error(
                            parsed, "sequence_duplicate",
                            "seq %r was already accepted (expected %d)"
                            % (parsed.get("seq"), sequencer.expected))
                elif not pool.submit((item, None)):
                    log("dropping message: connection closing")
            if time.monotonic() - last_heartbeat >= HEARTBEAT_INTERVAL:
                conn.send_text(json.dumps({"type": "heartbeat", "at": int(time.time()),
                                           **({"skill_sync": _skill_status} if _skill_status else {})}))
                last_heartbeat = time.monotonic()
    finally:
        pool.shutdown()


def _install_signal_handlers(stop_event: threading.Event) -> None:
    def _handler(signum, _frame):
        stop_event.set()

    for sig in (signal.SIGINT, signal.SIGTERM):
        try:
            signal.signal(sig, _handler)
        except (ValueError, OSError, RuntimeError):
            pass  # not the main thread (e.g. under test): nothing to do


def run_daemon(server: str, token: str, *, tmux: str | None = None,
               stop_event: threading.Event | None = None) -> int:
    """Connect, hello, serve, reconnect with backoff until stopped.

    Returns 0 on a clean stop, 3 when the server rejects the token
    (4403: retrying with the same token cannot help), 4 when the
    sequenced protocol cannot run against the server (4409, or a
    welcome without ``next_seq``: upgrade the agent or the server,
    retrying the same pair cannot help).
    """
    if stop_event is None:
        stop_event = threading.Event()
    _install_signal_handlers(stop_event)

    resolver = TmuxResolver(override=tmux)
    resolver.refresh()
    log(f"tmuxweb-agent {VERSION} starting (tmux={resolver.path or 'not found'})")

    # The host watcher lives for the life of the daemon, across
    # reconnects: its hook state and control-mode client survive a
    # dropped WebSocket, and it stops only when the daemon stops.
    watcher = HostWatcher(resolver)
    watcher.start()
    if default_config_path().with_name("skill-hub.json").exists():
        threading.Thread(target=skill_sync_loop, args=(stop_event,), daemon=True, name="skill-hub").start()
    # The sequencer likewise lives for the life of the daemon, across
    # reconnects: the cursor it reports in hello is what lets the
    # server tell a clean resume from a lost batch.
    sequencer = _Sequencer()
    failures = 0
    try:
        while not stop_event.is_set():
            try:
                conn = WSConnection.connect(server)
            except Exception as exc:
                log(f"connect to {server_host(server)} failed: {exc}")
                if not _sleep_interruptible(backoff_delay(failures), stop_event):
                    break
                failures += 1
                continue
            failures = 0
            log(f"connected to {server_host(server)}")
            try:
                _serve_connection(conn, token, resolver, stop_event, watcher,
                                  sequencer)
            except AuthFailed as exc:
                log(f"authentication failed: {exc}; not retrying")
                _close_quietly(conn)
                return 3
            except ProtocolError as exc:
                log(f"protocol mismatch: {exc}; not retrying")
                _close_quietly(conn)
                return 4
            except ConnectionClosed as exc:
                log(f"disconnected: {exc}")
            except Exception as exc:  # noqa: BLE001 - reconnect, don't die
                log(f"connection error: {exc!r}")
            finally:
                _close_quietly(conn)
            if stop_event.is_set():
                break
            if not _sleep_interruptible(backoff_delay(failures), stop_event):
                break
            failures += 1
    finally:
        watcher.stop()
    log("tmuxweb-agent stopped")
    return 0


# ---------------------------------------------------------------------------
# Paths, config, install / status / uninstall
# ---------------------------------------------------------------------------

def agent_dir() -> Path:
    return Path.home() / ".config" / "tmuxweb-agent"


def default_config_path() -> Path:
    return agent_dir() / "config.json"


def unit_path() -> Path:
    return Path.home() / ".config" / "systemd" / "user" / "tmuxweb-agent.service"


def run_sh_path() -> Path:
    return agent_dir() / "run.sh"


def log_path() -> Path:
    return agent_dir() / "tmuxweb-agent.log"


def events_path() -> Path:
    """Hook events land here (see the host watcher in this file)."""
    return agent_dir() / "events.jsonl"


def pid_path() -> Path:
    return agent_dir() / "tmuxweb-agent.pid"


def loop_pid_path() -> Path:
    return agent_dir() / "tmuxweb-agent-loop.pid"


def python_command() -> str:
    """The python3 to put in generated units/scripts."""
    return shutil.which("python3") or sys.executable


def load_config_file(path: Path) -> dict:
    """Read a JSON config file. Raises ValueError on bad JSON."""
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise ValueError(f"invalid config file {path}: {exc}") from exc
    if not isinstance(data, dict):
        raise ValueError(f"invalid config file {path}: top level must be an object")
    return data


def write_config(path: Path, server: str, token: str, tmux: str) -> None:
    """Write the config (server/token/tmux only) with mode 0600."""
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        os.chmod(path.parent, 0o700)
    except OSError:
        pass
    payload = json.dumps(
        {"server": server, "token": token, "tmux": tmux or ""}, indent=2) + "\n"
    tmp = path.with_name(path.name + ".tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    try:
        os.write(fd, payload.encode("utf-8"))
    finally:
        os.close(fd)
    try:
        os.chmod(tmp, 0o600)
    except OSError:
        pass
    os.replace(tmp, path)


def _run_quiet(argv: list[str], timeout: float = 30.0):
    """Run a helper command, swallowing failures; returns CompletedProcess or None."""
    try:
        return subprocess.run(argv, stdout=subprocess.DEVNULL,
                              stderr=subprocess.DEVNULL, timeout=timeout)
    except (OSError, subprocess.SubprocessError):
        return None


def _systemd_user_available() -> bool:
    """True only when a user bus answers -- not just when the binary exists.

    ``systemctl --user daemon-reload`` is a harmless no-op probe: in a
    container without a user bus it fails ("Failed to connect to bus"),
    which is exactly the case where the nohup fallback must be used.
    """
    if shutil.which("systemctl") is None:
        return False
    result = _run_quiet(["systemctl", "--user", "daemon-reload"], timeout=15)
    return result is not None and result.returncode == 0


def _pid_alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError:
        return False
    return True


def _read_pid(path: Path) -> int | None:
    try:
        return int(path.read_text(encoding="utf-8").strip())
    except (OSError, ValueError):
        return None


def _stop_pid_file(path: Path, timeout: float = 3.0) -> None:
    """SIGTERM, then SIGKILL, one pid from a pid file; removes the file."""
    pid = _read_pid(path)
    if pid is None:
        return
    try:
        os.kill(pid, signal.SIGTERM)
    except (ProcessLookupError, PermissionError, OSError):
        pass
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline and _pid_alive(pid):
        time.sleep(0.1)
    if _pid_alive(pid):
        try:
            os.kill(pid, signal.SIGKILL)
        except (ProcessLookupError, PermissionError, OSError):
            pass
    try:
        path.unlink()
    except OSError:
        pass


def _stop_nohup() -> None:
    """Stop a nohup-installed loop (and its agent child) if one is running."""
    _stop_pid_file(loop_pid_path())   # loop first, so it cannot restart the agent
    _stop_pid_file(pid_path())


def _is_running() -> tuple[bool, str]:
    """(running, detail). Prefers the systemd unit when one is installed."""
    if unit_path().is_file() and _systemd_user_available():
        result = _run_quiet(
            ["systemctl", "--user", "is-active", "--quiet", "tmuxweb-agent.service"],
            timeout=15)
        if result is not None and result.returncode == 0:
            return True, " (systemd)"
        return False, " (systemd)"
    pid = _read_pid(pid_path())
    if pid is not None and _pid_alive(pid):
        return True, f" (pid {pid})"
    loop_pid = _read_pid(loop_pid_path())
    if loop_pid is not None and _pid_alive(loop_pid):
        return True, " (restarting)"
    return False, ""


def _raise_fd_limit(target: int = 8192) -> int:
    """Best-effort raise of RLIMIT_NOFILE for the long-lived agent process.

    macOS hands a shell the soft limit of 256. An agent that runs for days
    and starts a process per operation (each one costs three pipes) burns
    through that, then every exec fails with ``[Errno 24] Too many open
    files`` and the host looks offline. The hard limit is usually far
    higher (10240 on macOS, 1M on Linux), so raising the soft limit is
    enough. Returns the soft limit the process ends up with (0 when the
    platform has no ``resource`` module).
    """
    try:
        import resource
    except ImportError:  # pragma: no cover - not on Windows
        return 0
    try:
        soft, hard = resource.getrlimit(resource.RLIMIT_NOFILE)
    except (OSError, ValueError):  # pragma: no cover - exotic sandboxes
        return 0
    unlimited = (resource.RLIM_INFINITY, -1)
    if soft in unlimited:
        return 0  # already unlimited: nothing to raise, nothing to lower
    want = target if hard in unlimited else min(target, int(hard))
    if int(soft) >= want:
        return int(soft)
    try:
        resource.setrlimit(resource.RLIMIT_NOFILE, (want, hard))
    except (OSError, ValueError):  # pragma: no cover - hard limit refused
        return int(soft)
    return want


def _unit_content(agent_abs: str, config_abs: str) -> str:
    return (
        "[Unit]\n"
        "Description=TmuxWeb agent transport\n"
        "After=network-online.target\n"
        "Wants=network-online.target\n"
        "\n"
        "[Service]\n"
        "Type=simple\n"
        f"ExecStart={python_command()} {agent_abs} --config {config_abs}\n"
        # One process per operation costs three pipes; the shipped default
        # (1024) is thin for a bridge that stays up for weeks.
        "LimitNOFILE=8192\n"
        "Restart=on-failure\n"
        "RestartSec=5\n"
        "\n"
        "[Install]\n"
        "WantedBy=default.target\n"
    )


def _run_sh_content(agent_abs: str, config_abs: str) -> str:
    return (
        "#!/bin/sh\n"
        "# TmuxWeb agent keep-alive loop (no systemd --user here).\n"
        "# Managed by `agent.py install`; re-running install replaces this file.\n"
        f"AGENT=\"{agent_abs}\"\n"
        f"CONFIG=\"{config_abs}\"\n"
        f"SELF=\"{run_sh_path()}\"\n"
        f"PID_FILE=\"{pid_path()}\"\n"
        f"LOOP_PID_FILE=\"{loop_pid_path()}\"\n"
        f"LOG_FILE=\"{log_path()}\"\n"
        f"PYTHON=\"{python_command()}\"\n"
        # `sleep` must be found whatever PATH the installer was started with:
        # a loop that cannot sleep restarts the agent as fast as it can fork.
        "PATH=\"${PATH:+$PATH:}/usr/bin:/bin\"\n"
        "export PATH\n"
        # Stopping the loop stops the agent it started. The stop can arrive
        # after the agent was started and before its pid was noted: `$!`
        # already names it then, and differs from the last agent seen (`seen`).
        # It is asked twice: a signal that reaches the new process before it
        # has become the agent (still a copy of this shell) is lost.
        "child=\n"
        "seen=\n"
        "trap 'pid=$child; if [ -z \"$pid\" ] && [ \"$!\" != \"$seen\" ]; then pid=$!; fi; "
        "if [ -n \"$pid\" ]; then kill \"$pid\" 2>/dev/null; sleep 0.3 2>/dev/null; kill \"$pid\" 2>/dev/null; fi; "
        "exit 0' TERM INT HUP\n"
        # macOS soft limit is 256 by default: raise it before the loop so a
        # long-lived agent cannot run out of descriptors mid-week.
        "ulimit -n 4096 2>/dev/null || true\n"
        "echo $$ > \"$LOOP_PID_FILE\" || exit 1\n"
        "delay=1\n"
        "while true; do\n"
        # The installed files are gone (uninstall, or the directory was
        # cleaned away under us): there is nothing left to keep alive. A shell
        # goes on running a deleted script, so it has to notice by itself.
        "    [ -f \"$SELF\" ] && [ -f \"$CONFIG\" ] && [ -f \"$AGENT\" ] || exit 0\n"
        # A later install started its own loop: one loop per install.
        "    owner=\n"
        "    read -r owner < \"$LOOP_PID_FILE\" 2>/dev/null || true\n"
        "    [ \"$owner\" = \"$$\" ] || exit 0\n"
        "    \"$PYTHON\" \"$AGENT\" --config \"$CONFIG\" >> \"$LOG_FILE\" 2>&1 &\n"
        "    child=$!\n"
        "    echo \"$child\" > \"$PID_FILE\"\n"
        "    wait \"$child\"\n"
        "    seen=$child\n"
        "    child=\n"
        # Never a busy loop: if the pause itself cannot run, stop.
        "    sleep \"$delay\" || exit 1\n"
        "    if [ \"$delay\" -lt 60 ]; then\n"
        "        delay=$((delay * 2))\n"
        "        if [ \"$delay\" -gt 60 ]; then delay=60; fi\n"
        "    fi\n"
        "done\n"
    )


def _wait_for_running(timeout: float = 5.0) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        running, _ = _is_running()
        if running:
            return True
        time.sleep(0.2)
    running, _ = _is_running()
    return running


def cmd_install(args: argparse.Namespace) -> int:
    server = args.server or os.environ.get("TMUXWEB_AGENT_SERVER") or ""
    token = ""
    if args.token_file:
        try:
            token = Path(args.token_file).read_text(encoding="utf-8").strip()
        except OSError as exc:
            print(f"cannot read token file: {exc}", file=sys.stderr)
            return 2
    if not token:
        token = args.token or os.environ.get("TMUXWEB_AGENT_TOKEN") or ""
    if not server:
        print("missing server: pass --server or set TMUXWEB_AGENT_SERVER",
              file=sys.stderr)
        return 2
    if not token:
        print("missing token: pass --token, --token-file, or set TMUXWEB_AGENT_TOKEN",
              file=sys.stderr)
        return 2

    config_path = Path(args.config) if args.config else default_config_path()
    if args.tmux:
        tmux = args.tmux
    else:
        tmux = TmuxResolver().refresh()
        if not tmux:
            # A fresh probe that finds nothing must not wipe a tmux path
            # a previous install (or a manual fix) already recorded:
            # with "" every agent op fails, with the old path the agent
            # keeps working. Only overwrite when the probe finds one.
            try:
                tmux = load_config_file(config_path).get("tmux") or ""
            except (OSError, ValueError):
                tmux = ""
    write_config(config_path, server, token, tmux)
    agent_abs = str(Path(__file__).resolve())
    config_abs = str(config_path.resolve())

    if _systemd_user_available():
        _stop_nohup()  # never leave a nohup copy running next to the unit
        unit = unit_path()
        unit.parent.mkdir(parents=True, exist_ok=True)
        unit.write_text(_unit_content(agent_abs, config_abs), encoding="utf-8")
        for argv in (
            ["systemctl", "--user", "daemon-reload"],
            ["systemctl", "--user", "enable", "tmuxweb-agent.service"],
            ["systemctl", "--user", "restart", "tmuxweb-agent.service"],
        ):
            result = _run_quiet(argv, timeout=30)
            if result is None or result.returncode != 0:
                print(f"systemctl failed: {' '.join(argv)}", file=sys.stderr)
                return 1
        print(f"installed (systemd): server={server}")
    else:
        _stop_nohup()  # idempotent: the old loop is gone before the new one starts
        script = run_sh_path()
        script.parent.mkdir(parents=True, exist_ok=True)
        script.write_text(_run_sh_content(agent_abs, config_abs), encoding="utf-8")
        os.chmod(script, 0o755)
        proc = subprocess.Popen(
            ["/bin/sh", str(script)], stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            start_new_session=True, close_fds=True)
        loop_pid_path().write_text(str(proc.pid), encoding="utf-8")
        print(f"installed (nohup): server={server}")

    running, detail = _is_running()
    if not running:
        running = _wait_for_running(timeout=5.0)
        _, detail = _is_running()
    print(f"status: {'running' if running else 'not running'}{detail}")
    if not running:
        print("warning: the agent does not appear to be running; "
              "check the log or run `agent.py status`", file=sys.stderr)
        return 1
    return 0


def cmd_status(args: argparse.Namespace) -> int:
    config_path = Path(args.config) if args.config else default_config_path()
    server = "(not configured)"
    if config_path.is_file():
        try:
            server = load_config_file(config_path).get("server") or "(not configured)"
        except ValueError as exc:
            print(f"config error: {exc}", file=sys.stderr)
    running, detail = _is_running()
    print(f"server: {server}")
    print(f"status: {'running' if running else 'not running'}{detail}")
    return 0 if running else 1


def cmd_uninstall(args: argparse.Namespace) -> int:
    config_path = Path(args.config) if args.config else default_config_path()
    removed: list[str] = []
    unit = unit_path()
    if unit.is_file():
        if _systemd_user_available():
            _run_quiet(["systemctl", "--user", "disable", "--now",
                        "tmuxweb-agent.service"], timeout=30)
            try:
                unit.unlink()
            except OSError:
                pass
            _run_quiet(["systemctl", "--user", "daemon-reload"], timeout=15)
        else:
            try:
                unit.unlink()
            except OSError:
                pass
        removed.append("unit")
    _stop_nohup()
    for path in (config_path, run_sh_path(), log_path(), events_path()):
        try:
            path.unlink()
            removed.append(path.name)
        except FileNotFoundError:
            pass
        except OSError:
            pass
    for directory in (agent_dir(), unit.parent):
        try:
            directory.rmdir()  # only when already empty
        except OSError:
            pass
    if removed:
        print(f"uninstalled ({', '.join(sorted(set(removed)))})")
    else:
        print("not installed (nothing to remove)")
    return 0


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------

def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="agent.py",
        description="TmuxWeb agent transport: dial back to the TmuxWeb host "
                    "over WebSocket and run the shell commands it sends.")
    parser.add_argument("--version", action="version", version=f"tmuxweb-agent {VERSION}")
    parser.add_argument("--server", default=None,
                        help="WebSocket URL of the TmuxWeb host, "
                             "e.g. wss://tmux.example.com/agent "
                             "(or TMUXWEB_AGENT_SERVER)")
    parser.add_argument("--token", default=None,
                        help="per-host token (or TMUXWEB_AGENT_TOKEN)")
    parser.add_argument("--config", default=None,
                        help="JSON config file with server/token/tmux "
                             "(default: ~/.config/tmuxweb-agent/config.json)")
    parser.add_argument("--tmux", default=None,
                        help="path to the tmux binary (default: probe with "
                             "`command -v tmux`)")
    sub = parser.add_subparsers(dest="command")

    install = sub.add_parser("install", help="install the agent (systemd --user or nohup)")
    install.add_argument("--server", default=None)
    install.add_argument("--token", default=None, help="token (manual install)")
    install.add_argument("--token-file", default=None,
                         help="read the token from this file, so it never "
                              "appears on a command line")
    install.add_argument("--tmux", default=None)
    install.add_argument("--config", default=None)

    sub.add_parser("sync-skills", help="sync the configured MCPHub Skill group once")
    status = sub.add_parser("status", help="show whether the agent is running")
    status.add_argument("--config", default=None)

    uninstall = sub.add_parser("uninstall", help="stop the agent and remove its files")
    uninstall.add_argument("--config", default=None)
    return parser


def _load_daemon_config(args: argparse.Namespace) -> dict:
    """Config for a foreground run: --config if given, else the default path."""
    if args.config:
        path = Path(args.config)
        if not path.is_file():
            print(f"config file not found: {path}", file=sys.stderr)
            raise SystemExit(2)
        try:
            return load_config_file(path)
        except ValueError as exc:
            print(f"config error: {exc}", file=sys.stderr)
            raise SystemExit(2)
    default = default_config_path()
    if default.is_file():
        try:
            return load_config_file(default)
        except ValueError as exc:
            print(f"config error: {exc}", file=sys.stderr)
            raise SystemExit(2)
    return {}


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.command == "sync-skills":
        result = sync_hub_skills()
        print(json.dumps(result))
        return 0 if result.get("ok") else 1
    if args.command == "install":
        return cmd_install(args)
    if args.command == "status":
        return cmd_status(args)
    if args.command == "uninstall":
        return cmd_uninstall(args)

    config = _load_daemon_config(args)
    server = args.server or os.environ.get("TMUXWEB_AGENT_SERVER") \
        or config.get("server") or ""
    token = args.token or os.environ.get("TMUXWEB_AGENT_TOKEN") \
        or config.get("token") or ""
    tmux = args.tmux or config.get("tmux") or None
    if not server:
        parser.error("missing server: pass --server, --config, or set "
                     "TMUXWEB_AGENT_SERVER")
    if not token:
        parser.error("missing token: pass --token, --config, or set "
                     "TMUXWEB_AGENT_TOKEN")
    limit = _raise_fd_limit()
    if limit:
        print(f"fd limit: {limit}", flush=True)
    return run_daemon(server, token, tmux=tmux)


if __name__ == "__main__":
    raise SystemExit(main())
