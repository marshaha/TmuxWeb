"""Tests for the agent program itself (plugins/agent/agent.py).

The program is stdlib-only, so these tests exercise it directly: the
hand-rolled WebSocket framing against a minimal socket server, the exec
op and batch handling, the reconnect backoff, and the install / status /
uninstall commands (with HOME pointed at a temp dir, so nothing on the
real machine is touched).

No network beyond 127.0.0.1 is used, and no real pane is ever touched:
the exec tests only run shell commands like ``echo`` in this sandbox.
"""

import base64
import json
import os
import shutil
import signal
import socket
import stat
import struct
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "plugins" / "agent"))

import agent as agent_program  # noqa: E402


# ---------------------------------------------------------------------------
# A minimal one-connection WebSocket server, for the client-side tests
# ---------------------------------------------------------------------------

class _MiniConn:
    """One accepted socket, with frame helpers built on the agent's codec."""

    def __init__(self, sock):
        self.sock = sock
        self.sock.settimeout(10.0)
        self.buf = bytearray()

    def read_http_request(self):
        raw = b""
        while b"\r\n\r\n" not in raw:
            chunk = self.sock.recv(4096)
            if not chunk:
                raise ConnectionError("client closed during handshake")
            raw += chunk
            if len(raw) > 65536:
                raise ValueError("handshake request too large")
        head, rest = raw.split(b"\r\n\r\n", 1)
        self.buf += rest
        return head.decode("iso-8859-1")

    def read_frame(self):
        """One frame (unmasking client frames), or None on clean EOF."""
        parsed = self.read_frame_full()
        if parsed is None:
            return None
        _, opcode, payload = parsed
        return opcode, payload

    def read_frame_full(self):
        """One frame as ``(fin, opcode, payload)``, or None on clean EOF."""
        while True:
            parsed = agent_program.parse_one_frame(bytes(self.buf))
            if parsed is not None:
                fin, opcode, payload, consumed = parsed
                del self.buf[:consumed]
                return fin, opcode, payload
            chunk = self.sock.recv(65536)
            if not chunk:
                return None
            self.buf += chunk

    def send_frame(self, payload: bytes, opcode: int = agent_program.OP_TEXT):
        self.sock.sendall(agent_program.encode_frame(
            payload, opcode=opcode, mask=False))

    def send_text(self, text: str):
        self.send_frame(text.encode("utf-8"))

    def send_close(self, code: int):
        self.send_frame(struct.pack("!H", code), opcode=agent_program.OP_CLOSE)


class _MiniWS:
    """Listens on 127.0.0.1, serves one connection through ``handler``."""

    def __init__(self, handler):
        self.handler = handler
        self.sock = socket.socket()
        self.sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self.sock.bind(("127.0.0.1", 0))
        self.port = self.sock.getsockname()[1]
        self.sock.listen(1)
        self.sock.settimeout(15.0)
        self.error = None
        self.thread = threading.Thread(target=self._serve, daemon=True)

    def _serve(self):
        try:
            conn, _ = self.sock.accept()
            try:
                self.handler(_MiniConn(conn))
            finally:
                conn.close()
        except Exception as exc:  # noqa: BLE001 - surfaced to the test
            self.error = exc
        finally:
            self.sock.close()

    def __enter__(self):
        self.thread.start()
        return self

    def __exit__(self, *exc):
        self.thread.join(timeout=15)
        if self.error is not None:
            raise self.error
        return False


def _accept_key(request_text: str) -> str:
    for line in request_text.split("\r\n"):
        if line.lower().startswith("sec-websocket-key:"):
            key = line.split(":", 1)[1].strip()
            return agent_program._expected_accept(key)
    raise AssertionError("handshake request has no Sec-WebSocket-Key")


def _handshake_101(conn: _MiniConn) -> str:
    """Answer the upgrade with 101; returns the request text."""
    request = conn.read_http_request()
    accept = _accept_key(request)
    conn.sock.sendall((
        "HTTP/1.1 101 Switching Protocols\r\n"
        "Upgrade: websocket\r\n"
        "Connection: Upgrade\r\n"
        f"Sec-WebSocket-Accept: {accept}\r\n"
        "\r\n"
    ).encode("ascii"))
    return request


def _welcome(conn: _MiniConn, next_seq: int = 1) -> None:
    """Send a protocol-1.2.0 welcome, as the real server does."""
    conn.send_text(json.dumps({
        "type": "welcome", "host_id": "h1", "host_name": "h1",
        "protocol": "1.2.0", "next_seq": next_seq}))


class _MiniWSMulti:
    """Like _MiniWS, but serves several connections in turn.

    The reconnect tests need the daemon to dial twice: the first
    handler runs the first connection, the second handler the next
    one, and so on. Each handler gets its own _MiniConn.
    """

    def __init__(self, handlers):
        self.handlers = list(handlers)
        self.sock = socket.socket()
        self.sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self.sock.bind(("127.0.0.1", 0))
        self.port = self.sock.getsockname()[1]
        self.sock.listen(len(self.handlers))
        self.sock.settimeout(20.0)
        self.error = None
        self.thread = threading.Thread(target=self._serve, daemon=True)

    def _serve(self):
        try:
            for handler in self.handlers:
                conn, _ = self.sock.accept()
                try:
                    handler(_MiniConn(conn))
                finally:
                    conn.close()
        except Exception as exc:  # noqa: BLE001 - surfaced to the test
            self.error = exc
        finally:
            self.sock.close()

    def __enter__(self):
        self.thread.start()
        return self

    def __exit__(self, *exc):
        self.thread.join(timeout=25)
        if self.error is not None:
            raise self.error
        return False


class _PacedReader:
    """Reads WebSocket frames off a socket at ~``rate_bps``.

    The agent's send is throttled by the server's slow reads plus a tiny
    receive buffer — what a relayed tailnet looks like to the sender:
    the kernel buffers cannot absorb a whole big reply, so every send
    waits on the peer draining. ``read_frame`` returns one frame as
    ``(fin, opcode, payload)``, or None on EOF.
    """

    def __init__(self, conn, rate_bps=50 * 1024, chunk=8192):
        self.conn = conn
        self.rate_bps = rate_bps
        self.chunk = chunk
        self.buf = bytearray()

    def read_frame(self):
        while True:
            parsed = agent_program.parse_one_frame(bytes(self.buf))
            if parsed is not None:
                fin, opcode, payload, consumed = parsed
                del self.buf[:consumed]
                return fin, opcode, payload
            data = self.conn.sock.recv(self.chunk)
            if not data:
                return None
            self.buf += data
            time.sleep(len(data) / self.rate_bps)


# ---------------------------------------------------------------------------
# Framing
# ---------------------------------------------------------------------------

class FrameTests(unittest.TestCase):
    def test_masked_frame_round_trips_with_a_fixed_key(self):
        payload = b"hello agent"
        framed = agent_program.encode_frame(
            payload, mask=True, mask_key=b"\x01\x02\x03\x04")
        parsed = agent_program.parse_one_frame(framed)
        self.assertIsNotNone(parsed)
        fin, opcode, out, consumed = parsed
        self.assertTrue(fin)
        self.assertEqual(opcode, agent_program.OP_TEXT)
        self.assertEqual(out, payload)
        self.assertEqual(consumed, len(framed))

    def test_unmasked_frame_round_trips(self):
        payload = b"plain"
        framed = agent_program.encode_frame(payload, mask=False)
        _, opcode, out, _ = agent_program.parse_one_frame(framed)
        self.assertEqual(opcode, agent_program.OP_TEXT)
        self.assertEqual(out, payload)

    def test_126_and_127_length_forms(self):
        for size in (200, 70000):
            payload = b"x" * size
            framed = agent_program.encode_frame(payload, mask=False)
            _, _, out, consumed = agent_program.parse_one_frame(framed)
            self.assertEqual(out, payload)
            self.assertEqual(consumed, len(framed))

    def test_fin_flag_and_opcode_survive(self):
        framed = agent_program.encode_frame(b"part", fin=False,
                                            opcode=agent_program.OP_CONTINUATION,
                                            mask=False)
        fin, opcode, out, _ = agent_program.parse_one_frame(framed)
        self.assertFalse(fin)
        self.assertEqual(opcode, agent_program.OP_CONTINUATION)
        self.assertEqual(out, b"part")

    def test_truncated_frame_returns_none(self):
        framed = agent_program.encode_frame(b"hello world", mask=False)
        self.assertIsNone(agent_program.parse_one_frame(framed[:-3]))
        self.assertIsNone(agent_program.parse_one_frame(b"\x81"))
        self.assertIsNone(agent_program.parse_one_frame(b""))

    def test_oversized_length_raises(self):
        bad = b"\x81\xff" + struct.pack("!Q", 1 << 63)
        with self.assertRaises(ValueError):
            agent_program.parse_one_frame(bad)

    def test_bad_mask_key_length_raises(self):
        with self.assertRaises(ValueError):
            agent_program.encode_frame(b"x", mask_key=b"\x01\x02")

    def test_decode_frames_handles_a_concatenated_pair(self):
        first = agent_program.encode_frame(b"one", mask=False)
        second = agent_program.encode_frame(b"two", mask=False)
        frames = agent_program.decode_frames(first + second)
        self.assertEqual([(True, 1, b"one"), (True, 1, b"two")], frames)

    def test_decode_frames_rejects_a_trailing_truncation(self):
        first = agent_program.encode_frame(b"one", mask=False)
        with self.assertRaises(ValueError):
            agent_program.decode_frames(first + b"\x81\x05hel")


# ---------------------------------------------------------------------------
# WSConnection against the minimal server
# ---------------------------------------------------------------------------

class WSConnectionTests(unittest.TestCase):
    def test_connect_read_and_send_text(self):
        seen = {}

        def handler(conn):
            request = _handshake_101(conn)
            seen["upgrade"] = "Upgrade: websocket" in request
            opcode, payload = conn.read_frame()
            seen["hello"] = json.loads(payload.decode("utf-8"))
            conn.send_text(json.dumps({"type": "welcome", "host_id": "h1"}))

        with _MiniWS(handler) as server:
            ws = agent_program.WSConnection.connect(
                f"ws://127.0.0.1:{server.port}/ws/agent")
            try:
                ws.send_text(json.dumps({"type": "hello", "token": "t"}))
                self.assertEqual(
                    json.loads(ws.read_message()),
                    {"type": "welcome", "host_id": "h1"})
            finally:
                ws.close()
        self.assertTrue(seen["upgrade"])
        self.assertEqual(seen["hello"]["type"], "hello")

    def test_ping_is_answered_and_the_next_message_is_returned(self):
        def handler(conn):
            _handshake_101(conn)
            conn.read_frame()  # hello
            conn.send_frame(b"ping", opcode=agent_program.OP_PING)
            conn.send_text("after-ping")
            opcode, payload = conn.read_frame()
            self.assertEqual(opcode, agent_program.OP_PONG)
            self.assertEqual(payload, b"ping")

        with _MiniWS(handler) as server:
            ws = agent_program.WSConnection.connect(
                f"ws://127.0.0.1:{server.port}/ws/agent")
            try:
                ws.send_text("{}")
                self.assertEqual(ws.read_message(), "after-ping")
            finally:
                ws.close()

    def test_close_frame_raises_with_its_code(self):
        def handler(conn):
            _handshake_101(conn)
            conn.read_frame()  # hello
            conn.send_close(4403)

        with _MiniWS(handler) as server:
            ws = agent_program.WSConnection.connect(
                f"ws://127.0.0.1:{server.port}/ws/agent")
            try:
                ws.send_text("{}")
                with self.assertRaises(agent_program.ConnectionClosed) as ctx:
                    ws.read_message()
                self.assertEqual(ctx.exception.code, 4403)
            finally:
                ws.close()

    def test_non_101_handshake_is_rejected(self):
        def handler(conn):
            conn.read_http_request()
            conn.sock.sendall(b"HTTP/1.1 403 Forbidden\r\nContent-Length: 0\r\n\r\n")

        with _MiniWS(handler) as server:
            with self.assertRaises(agent_program.WebSocketError):
                agent_program.WSConnection.connect(
                    f"ws://127.0.0.1:{server.port}/ws/agent")

    def test_wrong_accept_key_is_rejected(self):
        def handler(conn):
            conn.read_http_request()
            conn.sock.sendall((
                "HTTP/1.1 101 Switching Protocols\r\n"
                "Upgrade: websocket\r\n"
                "Connection: Upgrade\r\n"
                "Sec-WebSocket-Accept: wrong\r\n"
                "\r\n"
            ).encode("ascii"))

        with _MiniWS(handler) as server:
            with self.assertRaises(agent_program.WebSocketError):
                agent_program.WSConnection.connect(
                    f"ws://127.0.0.1:{server.port}/ws/agent")

    def test_unsupported_scheme_and_missing_host(self):
        with self.assertRaises(agent_program.WebSocketError):
            agent_program.WSConnection.connect("http://127.0.0.1:1/agent")
        with self.assertRaises(agent_program.WebSocketError):
            agent_program.WSConnection.connect("ws:///agent")


# ---------------------------------------------------------------------------
# The sender thread: a big reply must not stall the connection
# ---------------------------------------------------------------------------

class FragmentationTests(unittest.TestCase):
    """A large send goes out as bounded fragments, never one giant frame.

    One giant ``sendall`` is what lets a slow peer stall the connection
    for the whole send: the reader's pong blocks on the send lock, the
    server's ping timeout fires, and the reply is abandoned mid-frame
    (see the slow-link daemon test below). Fragments bound each send to
    16KB, and the capped send buffer bounds what the kernel can hold
    ahead of a pong, so a pong can always interleave between two of them.
    """

    def test_large_send_is_fragmented_into_bounded_frames(self):
        message = b"y" * 200000
        frames = []
        done = threading.Event()

        def handler(conn):
            _handshake_101(conn)
            total = 0
            while total < len(message):
                frame = conn.read_frame_full()
                if frame is None:
                    break
                fin, opcode, payload = frame
                frames.append((fin, opcode, payload))
                total += len(payload)
            done.set()

        with _MiniWS(handler) as server:
            ws = agent_program.WSConnection.connect(
                f"ws://127.0.0.1:{server.port}/ws/agent")
            try:
                ws.send_text(message.decode("ascii"))
            finally:
                ws.close()
        self.assertTrue(done.wait(timeout=10))
        self.assertGreater(len(frames), 1)
        for fin, opcode, payload in frames:
            self.assertLessEqual(len(payload), 16384)
        self.assertEqual(frames[0][1], agent_program.OP_TEXT)
        self.assertFalse(frames[0][0])
        for fin, opcode, _ in frames[1:-1]:
            self.assertEqual(opcode, agent_program.OP_CONTINUATION)
            self.assertFalse(fin)
        self.assertEqual(frames[-1][1], agent_program.OP_CONTINUATION)
        self.assertTrue(frames[-1][0])
        self.assertEqual(b"".join(p for _, _, p in frames), message)

    def test_sender_thread_exists_while_connected_and_exits_on_close(self):
        def _senders():
            return [t for t in threading.enumerate()
                    if t.name == "tmuxweb-agent-send"]

        def handler(conn):
            _handshake_101(conn)
            conn.read_frame()  # hello
            conn.send_close(agent_program.CLOSE_AUTH_FAILED)

        with _MiniWS(handler) as server:
            ws = agent_program.WSConnection.connect(
                f"ws://127.0.0.1:{server.port}/ws/agent")
            try:
                ws.send_text("{}")
                self.assertEqual(len(_senders()), 1)
            finally:
                ws.close()
            deadline = time.monotonic() + 5
            while _senders() and time.monotonic() < deadline:
                time.sleep(0.05)
            self.assertEqual(_senders(), [])


class SendReplyTests(unittest.TestCase):
    """A reply whose send fails is answered with an error, never dropped.

    The old ``_dispatch`` logged "dropping reply for a message" and moved
    on, so the server-side op timed out instead of failing at once.
    """

    class _FlakyConn:
        def __init__(self, failures=1):
            self.failures = failures
            self.sent = []

        def send_text(self, text):
            if self.failures > 0:
                self.failures -= 1
                raise agent_program.ConnectionClosed(1006, "boom")
            self.sent.append(json.loads(text))

    def test_failed_reply_send_attempts_an_error_reply(self):
        conn = self._FlakyConn(failures=1)
        reply = {"id": "r1", "ok": True, "results": [{"ok": True}]}
        agent_program._send_reply(conn, reply)
        self.assertEqual(len(conn.sent), 1)
        error = conn.sent[0]
        self.assertEqual(error["id"], "r1")
        self.assertEqual(error["ok"], False)
        self.assertIn("boom", error["error"])

    def test_error_reply_failure_does_not_raise(self):
        conn = self._FlakyConn(failures=10)
        reply = {"id": "r2", "ok": True, "results": []}
        agent_program._send_reply(conn, reply)  # must not raise
        self.assertEqual(conn.sent, [])

    def test_successful_reply_sends_nothing_else(self):
        conn = self._FlakyConn(failures=0)
        reply = {"id": "r3", "ok": True, "results": []}
        agent_program._send_reply(conn, reply)
        self.assertEqual(conn.sent, [reply])


# ---------------------------------------------------------------------------
# exec / batch
# ---------------------------------------------------------------------------

class ExecTests(unittest.TestCase):
    def setUp(self):
        self.resolver = agent_program.TmuxResolver(override="/nonexistent/tmux")

    def test_io_thread_start_failure_reaps_the_command(self):
        spawned = []
        popen = subprocess.Popen
        start = threading.Thread.start
        def capture(*args, **kwargs):
            proc = popen(*args, **kwargs)
            spawned.append(proc)
            return proc
        for failure_at in (1, 2, 3):
            attempts = 0
            def fail_once(thread):
                nonlocal attempts
                attempts += 1
                if attempts == failure_at:
                    raise RuntimeError("fixture thread limit")
                start(thread)
            with mock.patch.object(subprocess, "Popen", side_effect=capture), \
                 mock.patch.object(threading.Thread, "start", fail_once):
                result = agent_program.run_exec({"command":"exec sleep 30"}, self.resolver)
            self.assertFalse(result["ok"])
            proc = spawned[-1]
            self.assertIsNotNone(proc.returncode)
            self.assertTrue(all(stream.closed for stream in (proc.stdin, proc.stdout, proc.stderr)))

    def test_echo_returns_stdout_and_zero(self):
        result = agent_program.run_exec(
            {"op": "exec", "command": "echo hello-agent", "timeout": 5},
            self.resolver)
        self.assertEqual(result["ok"], True)
        self.assertEqual(base64.b64decode(result["stdout_b64"]), b"hello-agent\n")
        self.assertEqual(result["stderr_b64"], "")
        self.assertEqual(result["returncode"], 0)

    def test_stderr_and_nonzero_exit_come_back(self):
        result = agent_program.run_exec(
            {"op": "exec", "command": "echo out; echo err >&2; exit 3",
             "timeout": 5}, self.resolver)
        self.assertEqual(result["ok"], True)
        self.assertEqual(base64.b64decode(result["stdout_b64"]), b"out\n")
        self.assertEqual(base64.b64decode(result["stderr_b64"]), b"err\n")
        self.assertEqual(result["returncode"], 3)

    def test_stdin_arrives_through_input_b64(self):
        stdin = base64.b64encode(b"via stdin\n").decode()
        result = agent_program.run_exec(
            {"op": "exec", "command": "cat", "input_b64": stdin, "timeout": 5},
            self.resolver)
        self.assertEqual(result["ok"], True)
        self.assertEqual(base64.b64decode(result["stdout_b64"]), b"via stdin\n")

    def test_bad_ops_are_errors_not_crashes(self):
        for op in ({}, {"op": "exec"}, {"op": "exec", "command": ""},
                   {"op": "exec", "command": "echo x", "input_b64": "!!!"},
                   {"op": "exec", "command": "echo x", "timeout": 0},
                   {"op": "exec", "command": "echo x", "timeout": -1},
                   {"op": "exec", "command": "echo x", "timeout": "soon"}):
            result = agent_program.run_exec(op, self.resolver)
            self.assertEqual(result["ok"], False, op)
            self.assertIn("error", result)

    def test_a_hanging_command_times_out(self):
        started = time.monotonic()
        result = agent_program.run_exec(
            {"op": "exec", "command": "sleep 30", "timeout": 0.3},
            self.resolver)
        self.assertEqual(result["ok"], False)
        self.assertIn("timed out", result["error"])
        self.assertLess(time.monotonic() - started, 15)

    def test_run_op_rejects_unknown_ops(self):
        self.assertEqual(
            agent_program.run_op({"op": "reboot"}, self.resolver)["ok"], False)
        self.assertEqual(
            agent_program.run_op("exec", self.resolver)["ok"], False)
        self.assertEqual(
            agent_program.run_op(None, self.resolver)["ok"], False)

    def test_handle_batch_runs_in_order(self):
        reply = agent_program.handle_batch(
            {"id": "req-1", "ops": [
                {"op": "exec", "command": "echo first", "timeout": 5},
                {"op": "exec", "command": "echo second", "timeout": 5},
                {"op": "unknown"},
            ]}, self.resolver)
        self.assertEqual(reply["id"], "req-1")
        self.assertEqual(reply["ok"], True)
        self.assertEqual(len(reply["results"]), 3)
        self.assertEqual(base64.b64decode(reply["results"][0]["stdout_b64"]),
                         b"first\n")
        self.assertEqual(base64.b64decode(reply["results"][1]["stdout_b64"]),
                         b"second\n")
        self.assertEqual(reply["results"][2]["ok"], False)

    def test_handle_batch_rejects_malformed_requests(self):
        self.assertEqual(
            agent_program.handle_batch({"ops": []}, self.resolver)["ok"], False)
        self.assertEqual(
            agent_program.handle_batch({"id": "x", "ops": "echo hi"},
                                       self.resolver)["ok"], False)
        self.assertEqual(
            agent_program.handle_batch({"id": 7, "ops": []},
                                       self.resolver)["ok"], False)

    def test_handle_batch_runs_slow_ops_in_parallel(self):
        # Four half-second sleeps that would take 2s one after another
        # must finish in about the time of the slowest one, not the sum:
        # the batch runs its ops in a thread pool, not one by one.
        started = time.monotonic()
        reply = agent_program.handle_batch(
            {"id": "par-1", "ops": [
                {"op": "exec", "command": "sleep 0.5; echo one", "timeout": 5},
                {"op": "exec", "command": "sleep 0.5; echo two", "timeout": 5},
                {"op": "exec", "command": "sleep 0.5; echo three", "timeout": 5},
                {"op": "exec", "command": "sleep 0.5; echo four", "timeout": 5},
            ]}, self.resolver)
        elapsed = time.monotonic() - started
        self.assertEqual(reply["ok"], True)
        self.assertEqual(len(reply["results"]), 4)
        # Serial would be 2.0s + spawn overhead; parallel is ~0.5s.
        self.assertLess(elapsed, 1.5)
        outs = [base64.b64decode(r["stdout_b64"]) for r in reply["results"]]
        self.assertEqual(outs, [b"one\n", b"two\n", b"three\n", b"four\n"])

    def test_handle_batch_results_stay_in_order_when_ops_finish_out_of_order(self):
        # The slow op is first and finishes last; its result must still
        # come back first — results are assembled in op order.
        reply = agent_program.handle_batch(
            {"id": "ord-1", "ops": [
                {"op": "exec", "command": "sleep 0.4; echo slow", "timeout": 5},
                {"op": "exec", "command": "echo fast", "timeout": 5},
            ]}, self.resolver)
        self.assertEqual(reply["ok"], True)
        outs = [base64.b64decode(r["stdout_b64"]) for r in reply["results"]]
        self.assertEqual(outs, [b"slow\n", b"fast\n"])

    def test_handle_batch_outputs_do_not_interleave(self):
        # Each op's stdout/stderr belong to that op alone, even when the
        # ops run at the same time.
        reply = agent_program.handle_batch(
            {"id": "mix-1", "ops": [
                {"op": "exec", "command": "printf 'a1\\na2\\na3\\n'", "timeout": 5},
                {"op": "exec", "command": "printf 'b1\\nb2\\nb3\\n'", "timeout": 5},
            ]}, self.resolver)
        outs = [base64.b64decode(r["stdout_b64"]) for r in reply["results"]]
        self.assertEqual(outs, [b"a1\na2\na3\n", b"b1\nb2\nb3\n"])

    def test_handle_message_blocks_until_its_batch_is_done(self):
        # _handle_message itself still blocks until its whole batch —
        # pool included — has finished. (It now runs on a message-pool
        # worker instead of the main loop, so the loop can dispatch the
        # next message meanwhile; but one message's own reply is only
        # sent once its batch is done, and a send sequence still cannot
        # overtake itself on the agent.)
        sent = []

        class _CaptureConn:
            def send_text(self, text):
                sent.append(json.loads(text))

        conn = _CaptureConn()
        started = time.monotonic()
        agent_program._handle_message(
            conn, json.dumps({"id": "m-1", "ops": [
                {"op": "exec", "command": "sleep 0.5; echo first",
                 "timeout": 5}]}),
            self.resolver)
        self.assertGreaterEqual(time.monotonic() - started, 0.5)
        agent_program._handle_message(
            conn, json.dumps({"id": "m-2", "ops": [
                {"op": "exec", "command": "echo second", "timeout": 5}]}),
            self.resolver)
        self.assertEqual([m["id"] for m in sent], ["m-1", "m-2"])
        self.assertEqual(
            base64.b64decode(sent[0]["results"][0]["stdout_b64"]), b"first\n")
        self.assertEqual(
            base64.b64decode(sent[1]["results"][0]["stdout_b64"]), b"second\n")


def _write_executable(path: Path, content: str = "#!/bin/sh\nexit 0\n") -> Path:
    """Create an executable file (a stand-in tmux / shell binary)."""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")
    path.chmod(0o755)
    return path


class TmuxResolverTests(unittest.TestCase):
    def test_override_is_used_as_is_and_never_reprobed(self):
        resolver = agent_program.TmuxResolver(override="/opt/bin/tmux")
        self.assertTrue(resolver.fixed)
        self.assertEqual(resolver.refresh(), "/opt/bin/tmux")
        self.assertEqual(resolver.path, "/opt/bin/tmux")

    def test_refresh_finds_tmux_on_path_and_empty_when_absent(self):
        # Wherever tmux lives on this machine (never assume the sandbox
        # layout): with only its directory on PATH it must be found.
        found = shutil.which("tmux")
        if found:
            with mock.patch.dict(os.environ, {"PATH": str(Path(found).parent)}):
                self.assertTrue(agent_program.TmuxResolver().refresh())
        with mock.patch.dict(os.environ, {"PATH": "/nonexistent-dir"}):
            self.assertEqual(agent_program.TmuxResolver().refresh(), "")

    def test_probe_tmux_returns_a_string(self):
        self.assertIsInstance(agent_program.probe_tmux(), str)

    def test_candidate_list_matches_ssh_probe_order(self):
        # The agent must look in the same places the SSH probe does
        # (remote_hosts.TMUX_PROBE_SCRIPT): PATH first, then the
        # well-known locations in this order, then a login shell.
        self.assertEqual(
            list(agent_program.TMUX_CANDIDATE_PATHS),
            ["/opt/homebrew/bin/tmux", "/usr/local/bin/tmux",
             "/opt/local/bin/tmux", "~/bin/tmux", "~/.local/bin/tmux"])

    def test_refresh_finds_tmux_in_well_known_location(self):
        # macmini: tmux is /opt/homebrew/bin/tmux, not on PATH.
        with __import__("tempfile").TemporaryDirectory() as tmp:
            fake = _write_executable(Path(tmp) / "tmux")
            with mock.patch.dict(os.environ, {"PATH": "/nonexistent-dir"}), \
                    mock.patch.object(agent_program, "TMUX_CANDIDATE_PATHS",
                                     [str(fake)]):
                self.assertEqual(
                    agent_program.TmuxResolver().refresh(), str(fake))

    def test_refresh_finds_tmux_under_home_bin(self):
        with __import__("tempfile").TemporaryDirectory() as tmp:
            home = Path(tmp)
            fake = _write_executable(home / "bin" / "tmux")
            with mock.patch.dict(os.environ, {
                    "PATH": "/nonexistent-dir", "HOME": str(home)}):
                self.assertEqual(
                    agent_program.TmuxResolver().refresh(), str(fake))

    def test_refresh_finds_tmux_via_login_shell(self):
        # Only a login shell knows about tmux: a fake bash on PATH
        # answers `command -v tmux` with a real executable path.
        with __import__("tempfile").TemporaryDirectory() as tmp:
            root = Path(tmp)
            found = _write_executable(root / "login-tmux")
            bindir = root / "bin"
            _write_executable(
                bindir / "bash", "#!/bin/sh\necho " + str(found) + "\n")
            empty_home = root / "home"
            empty_home.mkdir()
            with mock.patch.dict(os.environ, {
                    "PATH": str(bindir), "HOME": str(empty_home)}):
                self.assertEqual(
                    agent_program.TmuxResolver().refresh(), str(found))

    def test_refresh_returns_empty_when_tmux_is_nowhere(self):
        with __import__("tempfile").TemporaryDirectory() as tmp:
            with mock.patch.dict(os.environ, {
                    "PATH": "/nonexistent-dir", "HOME": tmp}):
                self.assertEqual(agent_program.TmuxResolver().refresh(), "")


# ---------------------------------------------------------------------------
# Backoff / helpers
# ---------------------------------------------------------------------------

class BackoffTests(unittest.TestCase):
    def test_backoff_doubles_then_caps(self):
        self.assertEqual(agent_program.backoff_delay(0), 1.0)
        self.assertEqual(agent_program.backoff_delay(1), 2.0)
        self.assertEqual(agent_program.backoff_delay(5), 32.0)
        self.assertEqual(agent_program.backoff_delay(6), 60.0)
        self.assertEqual(agent_program.backoff_delay(100), 60.0)
        self.assertEqual(agent_program.backoff_delay(-3), 1.0)

    def test_server_host_parses_urls(self):
        self.assertEqual(
            agent_program.server_host("wss://tmux.example.com/ws/agent"),
            "tmux.example.com")
        self.assertEqual(
            agent_program.server_host("ws://127.0.0.1:8787/ws/agent"),
            "127.0.0.1")
        self.assertEqual(agent_program.server_host("not a url"), "not a url")


# ---------------------------------------------------------------------------
# Config files
# ---------------------------------------------------------------------------

class ConfigTests(unittest.TestCase):
    def test_write_then_load_round_trips_with_mode_0600(self):
        import tempfile
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "config.json"
            agent_program.write_config(path, "wss://h/ws/agent", "sekret", "/usr/bin/tmux")
            self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)
            self.assertEqual(stat.S_IMODE(path.parent.stat().st_mode), 0o700)
            data = agent_program.load_config_file(path)
            self.assertEqual(data, {"server": "wss://h/ws/agent",
                                    "token": "sekret", "tmux": "/usr/bin/tmux"})

    def test_load_rejects_bad_json_and_non_objects(self):
        import tempfile
        with tempfile.TemporaryDirectory() as tmp:
            bad = Path(tmp) / "bad.json"
            bad.write_text("{nope", encoding="utf-8")
            with self.assertRaises(ValueError):
                agent_program.load_config_file(bad)
            arr = Path(tmp) / "arr.json"
            arr.write_text("[1, 2]", encoding="utf-8")
            with self.assertRaises(ValueError):
                agent_program.load_config_file(arr)

    def test_unit_and_run_sh_contents_name_the_files(self):
        unit = agent_program._unit_content("/home/u/.tmuxweb-agent/agent.py",
                                           "/home/u/.config/tmuxweb-agent/config.json")
        self.assertIn("ExecStart=", unit)
        self.assertIn("agent.py", unit)
        self.assertIn("config.json", unit)
        self.assertIn("Restart=on-failure", unit)
        script = agent_program._run_sh_content(
            "/home/u/.tmuxweb-agent/agent.py",
            "/home/u/.config/tmuxweb-agent/config.json")
        self.assertIn("while true", script)
        self.assertIn("agent.py", script)
        self.assertIn("config.json", script)

    def test_the_ping_op_answers_without_a_shell(self):
        # The console's handshake must be cheap: no process, no tmux, no
        # pipes — only an answer, so a busy agent still reports "online".
        self.assertEqual(agent_program.run_op({"op": "ping"}, resolver=None),
                         {"ok": True, "pong": True})

    def test_both_wrappers_raise_the_descriptor_limit(self):
        # macOS gives a launchd/nohup shell 256 descriptors. The agent starts
        # a process per operation and each one costs three pipes, so a bridge
        # that stays up for weeks hits EMFILE and every exec starts failing
        # with "cannot start command: [Errno 24] Too many open files".
        unit = agent_program._unit_content("/a/agent.py", "/a/config.json")
        self.assertIn("LimitNOFILE=8192", unit)
        script = agent_program._run_sh_content("/a/agent.py", "/a/config.json")
        self.assertIn("ulimit -n 4096", script)
        # And it has to run before the keep-alive loop starts the agent.
        self.assertLess(script.index("ulimit -n"), script.index("while true"))

    def test_raise_fd_limit_never_lowers_the_soft_limit(self):
        import resource
        before_soft, hard = resource.getrlimit(resource.RLIMIT_NOFILE)
        after = agent_program._raise_fd_limit()
        soft = resource.getrlimit(resource.RLIMIT_NOFILE)[0]
        self.assertGreaterEqual(soft, before_soft)
        # The helper reports what the process ended up with, clamped by the
        # hard limit; a soft limit that already exceeded the target stays put.
        if before_soft == resource.RLIM_INFINITY:
            self.assertEqual(after, 0)  # already unlimited: nothing to do
        else:
            want = 8192 if hard == resource.RLIM_INFINITY else min(8192, int(hard))
            self.assertEqual(after, max(int(before_soft), want))
            self.assertEqual(soft, after)

    def test_raise_fd_limit_tolerates_a_refusing_kernel(self):
        # Container runtimes can refuse setrlimit even below the hard limit;
        # the agent must start anyway rather than crash before connecting.
        import resource
        with mock.patch.object(resource, "setrlimit",
                               side_effect=ValueError("nope")):
            with mock.patch.object(resource, "getrlimit",
                                   return_value=(64, 1024)):
                self.assertEqual(agent_program._raise_fd_limit(), 64)


# ---------------------------------------------------------------------------
# install / status / uninstall (HOME pointed at a temp dir)
# ---------------------------------------------------------------------------

class InstallTests(unittest.TestCase):
    def setUp(self):
        self._tmp = __import__("tempfile").TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.home = Path(self._tmp.name)
        self._patcher = mock.patch.dict(os.environ, {"HOME": str(self.home)})
        self._patcher.start()
        self.addCleanup(self._patcher.stop)
        # No systemd user bus in the sandbox: a real probe runs
        # `systemctl --user daemon-reload` and burns its 15s timeout
        # before failing, so pin the answer — the nohup path below is
        # what these tests exercise. The probe logic itself is covered
        # by SystemdProbeTests with mocked helpers.
        self._probe = mock.patch.object(
            agent_program, "_systemd_user_available", return_value=False)
        self._probe.start()
        self.addCleanup(self._probe.stop)
        # unittest runs cleanups last-in-first-out. Uninstall while HOME and
        # the systemd probe still point at this individual test's sandbox.
        self.addCleanup(agent_program.cmd_uninstall, self._args(["uninstall"]))

    def _args(self, argv):
        return agent_program.build_parser().parse_args(argv)

    def test_install_needs_a_server_and_a_token(self):
        self.assertEqual(
            agent_program.cmd_install(self._args(["install"])), 2)
        self.assertEqual(
            agent_program.cmd_install(
                self._args(["install", "--server", "ws://127.0.0.1:9/agent"])), 2)
        self.assertEqual(
            agent_program.cmd_install(
                self._args(["install", "--server", "ws://127.0.0.1:9/agent",
                            "--token-file", str(self.home / "no-such-token")])), 2)

    def test_install_status_uninstall_round_trip_over_nohup(self):
        token_path = self.home / "token.txt"
        token_path.write_text("test-token-abc", encoding="utf-8")
        import io
        from contextlib import redirect_stdout, redirect_stderr
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = agent_program.cmd_install(self._args([
                "install", "--server", "ws://127.0.0.1:9/ws/agent",
                "--token-file", str(token_path)]))
        self.assertEqual(code, 0, out.getvalue() + err.getvalue())
        # The token never appears on stdout/stderr.
        self.assertNotIn("test-token-abc", out.getvalue())
        self.assertNotIn("test-token-abc", err.getvalue())
        config = agent_program.load_config_file(
            self.home / ".config" / "tmuxweb-agent" / "config.json")
        self.assertEqual(config["server"], "ws://127.0.0.1:9/ws/agent")
        self.assertEqual(config["token"], "test-token-abc")
        self.assertEqual(
            stat.S_IMODE((self.home / ".config" / "tmuxweb-agent"
                          / "config.json").stat().st_mode), 0o600)
        self.assertTrue((self.home / ".config" / "tmuxweb-agent"
                         / "run.sh").stat().st_mode & 0o111)

        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = agent_program.cmd_status(self._args(["status"]))
        self.assertEqual(code, 0, out.getvalue() + err.getvalue())
        self.assertIn("running", out.getvalue())
        self.assertIn("ws://127.0.0.1:9/ws/agent", out.getvalue())

        # Re-install is idempotent: same files, still running, one loop.
        with redirect_stdout(out), redirect_stderr(err):
            code = agent_program.cmd_install(self._args([
                "install", "--server", "ws://127.0.0.1:9/ws/agent",
                "--token-file", str(token_path)]))
        self.assertEqual(code, 0, out.getvalue() + err.getvalue())

        with redirect_stdout(out), redirect_stderr(err):
            code = agent_program.cmd_uninstall(self._args(["uninstall"]))
        self.assertEqual(code, 0, out.getvalue() + err.getvalue())
        self.assertFalse((self.home / ".config" / "tmuxweb-agent"
                          / "config.json").exists())
        self.assertFalse((self.home / ".config" / "tmuxweb-agent"
                          / "run.sh").exists())

        with redirect_stdout(out), redirect_stderr(err):
            code = agent_program.cmd_status(self._args(["status"]))
        self.assertEqual(code, 1)
        self.assertIn("not running", out.getvalue())

    def _loop(self, agent_body, path=None):
        """Start the generated keep-alive loop around a stand-in agent; returns (process, agent dir)."""
        folder = self.home / ".config" / "tmuxweb-agent"
        folder.mkdir(parents=True)
        agent = self.home / "agent.py"
        agent.write_text(agent_body, encoding="utf-8")
        config = folder / "config.json"
        config.write_text("{}", encoding="utf-8")
        script = folder / "run.sh"
        script.write_text(agent_program._run_sh_content(str(agent), str(config)), encoding="utf-8")
        env = dict(os.environ, HOME=str(self.home))
        if path is not None:
            env["PATH"] = path
        process = subprocess.Popen(["/bin/sh", str(script)], env=env, stdin=subprocess.DEVNULL,
                                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
        self.addCleanup(lambda: process.poll() is None and process.kill())
        return process, folder

    def _starts(self, folder):
        log = folder / "starts.log"
        return len(log.read_text(encoding="utf-8").splitlines()) if log.exists() else 0

    def test_the_loop_ends_when_its_files_are_cleaned_away(self):
        # A test run or a cache sweep deletes the directory under a running
        # loop. The shell keeps executing the deleted script; left alone it
        # restarts an agent that can no longer start, for ever (631 of them
        # once held 48 cores at load 327).
        process, folder = self._loop(
            "import pathlib, sys\n"
            "with open(pathlib.Path(sys.argv[2]).with_name('starts.log'), 'a') as log: log.write('x\\n')\n")
        deadline = time.monotonic() + 10
        while self._starts(folder) < 2 and time.monotonic() < deadline:
            time.sleep(0.1)
        self.assertGreaterEqual(self._starts(folder), 2, "the loop restarts an agent that exits")
        self.assertEqual((folder / "tmuxweb-agent-loop.pid").read_text().strip(), str(process.pid))
        shutil.rmtree(folder)
        self.assertEqual(process.wait(timeout=10), 0)

    def test_the_loop_pauses_between_restarts_even_without_a_usable_path(self):
        # Installed from a shell whose PATH has no `sleep`, the loop used to
        # restart the agent as fast as it could fork.
        process, folder = self._loop(
            "import pathlib, sys\n"
            "with open(pathlib.Path(sys.argv[2]).with_name('starts.log'), 'a') as log: log.write('x\\n')\n",
            path="/nonexistent-dir")
        time.sleep(4)
        starts = self._starts(folder)
        self.assertIsNone(process.poll(), "still keeping the agent alive")
        # Pauses of 1, 2, 4 seconds: three or four starts in four seconds, not thousands.
        self.assertTrue(2 <= starts <= 5, starts)
        (folder / "config.json").unlink()
        self.assertEqual(process.wait(timeout=10), 0)

    def test_stopping_the_loop_stops_its_agent_and_a_newer_loop_replaces_an_older_one(self):
        process, folder = self._loop("import time\ntime.sleep(60)\n")
        pid_file = folder / "tmuxweb-agent.pid"
        deadline = time.monotonic() + 10
        while not pid_file.exists() and time.monotonic() < deadline:
            time.sleep(0.05)
        child = int(pid_file.read_text().strip())
        self.assertTrue(agent_program._pid_alive(child))
        # Another install's loop takes the pid file: this one must not start a second agent.
        (folder / "tmuxweb-agent-loop.pid").write_text("1\n", encoding="utf-8")
        os.kill(child, signal.SIGTERM)
        self.assertEqual(process.wait(timeout=10), 0)
        # And a loop that is told to stop takes its agent with it.
        shutil.rmtree(folder)
        process, folder = self._loop("import time\ntime.sleep(60)\n")
        pid_file = folder / "tmuxweb-agent.pid"
        deadline = time.monotonic() + 10
        while not pid_file.exists() and time.monotonic() < deadline:
            time.sleep(0.05)
        child = int(pid_file.read_text().strip())
        process.terminate()
        self.assertEqual(process.wait(timeout=10), 0)
        deadline = time.monotonic() + 5
        while agent_program._pid_alive(child) and time.monotonic() < deadline:
            time.sleep(0.05)
        self.assertFalse(agent_program._pid_alive(child))

    def test_uninstall_when_nothing_is_installed(self):
        import io
        from contextlib import redirect_stdout
        out = io.StringIO()
        with redirect_stdout(out):
            code = agent_program.cmd_uninstall(self._args(["uninstall"]))
        self.assertEqual(code, 0)
        self.assertIn("not installed", out.getvalue())

    def test_reinstall_keeps_existing_tmux_when_probe_finds_nothing(self):
        # A reinstall on a host whose tmux is not on PATH (macmini) must
        # not wipe the tmux path a previous install already recorded.
        import io
        from contextlib import redirect_stdout, redirect_stderr
        config_path = (self.home / ".config" / "tmuxweb-agent"
                       / "config.json")
        agent_program.write_config(
            config_path, "ws://127.0.0.1:9/ws/agent", "test-token-abc",
            "/opt/homebrew/bin/tmux")
        token_path = self.home / "token.txt"
        token_path.write_text("test-token-abc", encoding="utf-8")
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err), \
                mock.patch.dict(os.environ, {"PATH": "/nonexistent-dir"}):
            code = agent_program.cmd_install(self._args([
                "install", "--server", "ws://127.0.0.1:9/ws/agent",
                "--token-file", str(token_path)]))
        self.assertEqual(code, 0, out.getvalue() + err.getvalue())
        config = agent_program.load_config_file(config_path)
        self.assertEqual(config["tmux"], "/opt/homebrew/bin/tmux")

    def test_reinstall_overwrites_tmux_when_probe_finds_new_path(self):
        # ... but when the fresh probe does find tmux, the new value wins.
        import io
        from contextlib import redirect_stdout, redirect_stderr
        config_path = (self.home / ".config" / "tmuxweb-agent"
                       / "config.json")
        agent_program.write_config(
            config_path, "ws://127.0.0.1:9/ws/agent", "test-token-abc",
            "/old/tmux")
        fake = _write_executable(self.home / "fakebin" / "tmux")
        token_path = self.home / "token.txt"
        token_path.write_text("test-token-abc", encoding="utf-8")
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err), \
                mock.patch.dict(os.environ, {
                    "PATH": str(fake.parent) + os.pathsep
                    + os.environ["PATH"]}):
            code = agent_program.cmd_install(self._args([
                "install", "--server", "ws://127.0.0.1:9/ws/agent",
                "--token-file", str(token_path)]))
        self.assertEqual(code, 0, out.getvalue() + err.getvalue())
        config = agent_program.load_config_file(config_path)
        self.assertEqual(config["tmux"], str(fake))


# ---------------------------------------------------------------------------
# systemd probe logic (helpers mocked: the real probe needs a user bus)
# ---------------------------------------------------------------------------

class InstallIsolationTests(unittest.TestCase):
    def test_cleanup_sees_only_the_original_temporary_home(self):
        observed = []
        def observe_home(_args):
            observed.append((Path.home(), Path.home().is_dir()))
            return 0

        case = InstallTests("test_install_needs_a_server_and_a_token")
        result = unittest.TestResult()
        with mock.patch.object(agent_program, "cmd_uninstall", side_effect=observe_home):
            case.run(result)
        self.assertTrue(result.wasSuccessful(), result.errors + result.failures)
        self.assertEqual(observed, [(case.home, True)])
        self.assertFalse(case.home.exists())


class SystemdProbeTests(unittest.TestCase):
    def _ok(self, returncode=0):
        return mock.Mock(returncode=returncode)

    def test_no_systemctl_binary_means_unavailable(self):
        with mock.patch.object(agent_program.shutil, "which", return_value=None):
            self.assertFalse(agent_program._systemd_user_available())

    def test_daemon_reload_zero_means_available(self):
        with mock.patch.object(agent_program.shutil, "which", return_value="/usr/bin/systemctl"), \
                mock.patch.object(agent_program, "_run_quiet",
                                  return_value=self._ok(0)):
            self.assertTrue(agent_program._systemd_user_available())

    def test_daemon_reload_failing_or_erroring_means_unavailable(self):
        with mock.patch.object(agent_program.shutil, "which", return_value="/usr/bin/systemctl"), \
                mock.patch.object(agent_program, "_run_quiet",
                                  return_value=self._ok(1)):
            self.assertFalse(agent_program._systemd_user_available())
        with mock.patch.object(agent_program.shutil, "which", return_value="/usr/bin/systemctl"), \
                mock.patch.object(agent_program, "_run_quiet", return_value=None):
            self.assertFalse(agent_program._systemd_user_available())


# ---------------------------------------------------------------------------
# run_daemon against the minimal server
# ---------------------------------------------------------------------------

class DaemonTests(unittest.TestCase):
    def test_auth_rejection_stops_the_daemon_with_code_3(self):
        def handler(conn):
            _handshake_101(conn)
            opcode, payload = conn.read_frame()
            hello = json.loads(payload.decode("utf-8"))
            self.assertEqual(hello["type"], "hello")
            conn.send_close(agent_program.CLOSE_AUTH_FAILED)

        with _MiniWS(handler) as server:
            code = agent_program.run_daemon(
                f"ws://127.0.0.1:{server.port}/ws/agent", "bad-token")
        self.assertEqual(code, 3)

    def test_exec_round_trip_through_the_daemon(self):
        seen = {}

        def handler(conn):
            _handshake_101(conn)
            opcode, payload = conn.read_frame()
            seen["hello"] = json.loads(payload.decode("utf-8"))
            _welcome(conn)
            conn.send_text(json.dumps({
                "id": "req-1", "seq": 1,
                "ops": [{"op": "exec", "command": "echo hello-agent",
                         "timeout": 5}]}))
            opcode, payload = conn.read_frame()
            seen["reply"] = json.loads(payload.decode("utf-8"))
            conn.send_close(agent_program.CLOSE_AUTH_FAILED)

        with _MiniWS(handler) as server:
            code = agent_program.run_daemon(
                f"ws://127.0.0.1:{server.port}/ws/agent", "good-token")
        self.assertEqual(code, 3)
        self.assertEqual(seen["hello"]["type"], "hello")
        self.assertEqual(seen["hello"]["token"], "good-token")
        self.assertEqual(seen["hello"]["cursor"], 0)
        self.assertEqual(seen["hello"]["agent"]["version"], agent_program.VERSION)
        reply = seen["reply"]
        self.assertEqual(reply["id"], "req-1")
        self.assertEqual(reply["seq"], 1)
        self.assertEqual(reply["ok"], True)
        self.assertEqual(
            base64.b64decode(reply["results"][0]["stdout_b64"]), b"hello-agent\n")
        self.assertEqual(reply["results"][0]["returncode"], 0)

    def test_connect_failure_then_stop_returns_zero(self):
        stop = threading.Event()
        threading.Timer(0.5, stop.set).start()
        code = agent_program.run_daemon(
            "ws://127.0.0.1:1/ws/agent", "any-token", stop_event=stop)
        self.assertEqual(code, 0)


# ---------------------------------------------------------------------------
# Message-level concurrency: the bounded pool _serve_connection dispatches to
# ---------------------------------------------------------------------------

class MessagePoolTests(unittest.TestCase):
    """The pool itself: bounded workers, daemon threads, clean shutdown."""

    def _pool_threads(self, pool):
        # Another connection can still be draining its in-flight message.
        return [thread for thread in pool._threads if thread.is_alive()]

    def _wait_for_no_pool_threads(self, pool, timeout=5.0):
        deadline = time.monotonic() + timeout
        remaining = self._pool_threads(pool)
        while remaining and time.monotonic() < deadline:
            time.sleep(0.05)
            remaining = self._pool_threads(pool)
        return remaining

    def test_pool_runs_at_most_max_workers(self):
        # Ten slow tasks on an 8-worker pool: at most 8 message workers
        # ever exist, and all ten tasks still complete.
        done = []
        pool = agent_program._MessagePool(
            agent_program._MESSAGE_MAX_WORKERS,
            lambda item: (time.sleep(1), done.append(item)))
        try:
            for index in range(10):
                self.assertTrue(pool.submit(index))
            time.sleep(0.3)
            self.assertEqual(len(self._pool_threads(pool)),
                             agent_program._MESSAGE_MAX_WORKERS)
            deadline = time.monotonic() + 5
            while len(done) < 10 and time.monotonic() < deadline:
                time.sleep(0.05)
            self.assertEqual(sorted(done), list(range(10)))
        finally:
            pool.shutdown()
        self.assertEqual(self._wait_for_no_pool_threads(pool), [])

    def test_a_failing_task_does_not_kill_the_pool(self):
        done = []

        def handler(item):
            if item == "boom":
                raise RuntimeError("boom")
            done.append(item)

        pool = agent_program._MessagePool(2, handler)
        try:
            pool.submit("boom")
            pool.submit("ok")
            deadline = time.monotonic() + 5
            while "ok" not in done and time.monotonic() < deadline:
                time.sleep(0.05)
            self.assertEqual(done, ["ok"])
            self.assertEqual(len(self._pool_threads(pool)), 2)
        finally:
            pool.shutdown()
        self.assertEqual(self._wait_for_no_pool_threads(pool), [])

    def test_shutdown_drops_queued_work(self):
        # Two workers, ten short tasks, shutdown at once: only the tasks
        # that already started may finish; the queued ones are dropped
        # and never run. (Broken shutdown would run all ten.)
        done = []

        def handler(item):
            time.sleep(0.2)
            done.append(item)

        pool = agent_program._MessagePool(2, handler)
        try:
            for index in range(10):
                pool.submit(index)
            pool.shutdown()
            time.sleep(3)
            self.assertLess(len(done), 10)
        finally:
            pool.shutdown()
        self.assertEqual(self._wait_for_no_pool_threads(pool), [])


class ConcurrentDaemonTests(unittest.TestCase):
    """The daemon serves messages concurrently (see _serve_connection)."""

    def _run_daemon(self, handler):
        with _MiniWS(handler) as server:
            return agent_program.run_daemon(
                f"ws://127.0.0.1:{server.port}/ws/agent", "good-token")

    def test_fast_message_returns_while_slow_message_is_in_flight(self):
        # The core acceptance: a 5s slow batch must not hold up a fast
        # one behind it. On the old one-message-at-a-time loop the fast
        # reply only arrives after ~5s.
        arrivals = {}

        def handler(conn):
            _handshake_101(conn)
            opcode, payload = conn.read_frame()
            self.assertEqual(json.loads(payload.decode("utf-8"))["type"],
                             "hello")
            _welcome(conn)
            sent_at = time.monotonic()
            conn.send_text(json.dumps({"id": "slow-1", "seq": 1, "ops": [
                {"op": "exec", "command": "sleep 5; echo slow",
                 "timeout": 10}]}))
            conn.send_text(json.dumps({"id": "fast-1", "seq": 2, "ops": [
                {"op": "exec", "command": "echo fast", "timeout": 5}]}))
            deadline = sent_at + 10
            while len(arrivals) < 2 and time.monotonic() < deadline:
                frame = conn.read_frame()
                if frame is None:
                    break
                opcode, payload = frame
                if opcode != agent_program.OP_TEXT:
                    continue
                msg = json.loads(payload.decode("utf-8"))
                if "id" in msg:
                    arrivals[msg["id"]] = time.monotonic() - sent_at
            conn.send_close(agent_program.CLOSE_AUTH_FAILED)

        code = self._run_daemon(handler)
        self.assertEqual(code, 3)
        self.assertIn("fast-1", arrivals)
        self.assertIn("slow-1", arrivals)
        self.assertLess(arrivals["fast-1"], 2.0)
        self.assertGreaterEqual(arrivals["slow-1"], 4.5)

    def test_concurrent_replies_are_matched_by_request_id(self):
        # Five batches with different sleeps and distinct outputs, sent
        # back-to-back: each reply must carry its own id and its own
        # output, even though they finish out of order.
        jobs = [("j1", 0.5, "one"), ("j2", 0.1, "two"), ("j3", 0.3, "three"),
                ("j4", 0.0, "four"), ("j5", 0.2, "five")]
        replies = {}

        def handler(conn):
            _handshake_101(conn)
            conn.read_frame()  # hello
            _welcome(conn)
            for seq, (job_id, delay, word) in enumerate(jobs, start=1):
                conn.send_text(json.dumps({"id": job_id, "seq": seq, "ops": [
                    {"op": "exec",
                     "command": f"sleep {delay}; echo {word}",
                     "timeout": 5}]}))
            deadline = time.monotonic() + 10
            while len(replies) < len(jobs) and time.monotonic() < deadline:
                frame = conn.read_frame()
                if frame is None:
                    break
                opcode, payload = frame
                if opcode != agent_program.OP_TEXT:
                    continue
                msg = json.loads(payload.decode("utf-8"))
                if "id" in msg:
                    replies[msg["id"]] = msg
            conn.send_close(agent_program.CLOSE_AUTH_FAILED)

        code = self._run_daemon(handler)
        self.assertEqual(code, 3)
        self.assertEqual(set(replies), {job_id for job_id, _, _ in jobs})
        for job_id, _, word in jobs:
            out = base64.b64decode(
                replies[job_id]["results"][0]["stdout_b64"])
            self.assertEqual(out, (word + "\n").encode())

    def test_heartbeat_continues_while_a_message_is_in_flight(self):
        # While a 3s batch runs, the main loop must still emit
        # heartbeats on schedule instead of blocking behind the batch.
        # The interval is patched down so the test can observe it.
        heartbeats = []
        old_interval = agent_program.HEARTBEAT_INTERVAL
        agent_program.HEARTBEAT_INTERVAL = 0.5
        try:
            def handler(conn):
                _handshake_101(conn)
                conn.read_frame()  # hello
                _welcome(conn)
                conn.send_text(json.dumps({"id": "slow-hb", "seq": 1, "ops": [
                    {"op": "exec", "command": "sleep 3; echo slow",
                     "timeout": 5}]}))
                deadline = time.monotonic() + 2.5
                while time.monotonic() < deadline:
                    frame = conn.read_frame()
                    if frame is None:
                        break
                    opcode, payload = frame
                    if opcode != agent_program.OP_TEXT:
                        continue
                    msg = json.loads(payload.decode("utf-8"))
                    if msg.get("type") == "heartbeat":
                        heartbeats.append(time.monotonic())
                conn.send_close(agent_program.CLOSE_AUTH_FAILED)

            code = self._run_daemon(handler)
            self.assertEqual(code, 3)
            self.assertGreaterEqual(len(heartbeats), 1)
        finally:
            agent_program.HEARTBEAT_INTERVAL = old_interval

    def test_send_sequence_order_is_preserved(self):
        # A dependent chain sent one op at a time (each after the
        # previous reply, as the server's registry.call does) executes
        # in order even with a slow message running alongside it.
        tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, tmp, True)
        marker = os.path.join(tmp, "chain.txt")
        seen = {}

        def handler(conn):
            _handshake_101(conn)
            conn.read_frame()  # hello
            _welcome(conn)
            conn.send_text(json.dumps({"id": "slow-chain", "seq": 1, "ops": [
                {"op": "exec", "command": "sleep 1; echo slow",
                 "timeout": 5}]}))
            for seq, (step, word) in enumerate(
                    (("c1", "one"), ("c2", "two")), start=2):
                conn.send_text(json.dumps({"id": step, "seq": seq, "ops": [
                    {"op": "exec",
                     "command": f"printf '%s\\n' {word} >> '{marker}'",
                     "timeout": 5}]}))
                while step not in seen:
                    frame = conn.read_frame()
                    if frame is None:
                        raise AssertionError("connection closed mid-chain")
                    opcode, payload = frame
                    if opcode != agent_program.OP_TEXT:
                        continue
                    msg = json.loads(payload.decode("utf-8"))
                    if "id" in msg:
                        seen[msg["id"]] = msg
            conn.send_text(json.dumps({"id": "c3", "seq": 4, "ops": [
                {"op": "exec", "command": f"cat '{marker}'",
                 "timeout": 5}]}))
            while "c3" not in seen:
                frame = conn.read_frame()
                if frame is None:
                    break
                opcode, payload = frame
                if opcode != agent_program.OP_TEXT:
                    continue
                msg = json.loads(payload.decode("utf-8"))
                if "id" in msg:
                    seen[msg["id"]] = msg
            conn.send_close(agent_program.CLOSE_AUTH_FAILED)

        code = self._run_daemon(handler)
        self.assertEqual(code, 3)
        out = base64.b64decode(seen["c3"]["results"][0]["stdout_b64"])
        self.assertEqual(out, b"one\ntwo\n")

    def test_bad_message_does_not_break_later_messages(self):
        replies = {}

        def handler(conn):
            _handshake_101(conn)
            conn.read_frame()  # hello
            _welcome(conn)
            conn.send_text(json.dumps({"id": "bad-1", "seq": 1, "ops": "not-a-list"}))
            conn.send_text(json.dumps({"id": "good-1", "seq": 2, "ops": [
                {"op": "exec", "command": "echo good", "timeout": 5}]}))
            deadline = time.monotonic() + 10
            while len(replies) < 2 and time.monotonic() < deadline:
                frame = conn.read_frame()
                if frame is None:
                    break
                opcode, payload = frame
                if opcode != agent_program.OP_TEXT:
                    continue
                msg = json.loads(payload.decode("utf-8"))
                if "id" in msg:
                    replies[msg["id"]] = msg
            conn.send_close(agent_program.CLOSE_AUTH_FAILED)

        code = self._run_daemon(handler)
        self.assertEqual(code, 3)
        self.assertEqual(replies["bad-1"]["ok"], False)
        self.assertEqual(replies["good-1"]["ok"], True)
        out = base64.b64decode(
            replies["good-1"]["results"][0]["stdout_b64"])
        self.assertEqual(out, b"good\n")

    def test_daemon_returns_promptly_on_stop_with_a_message_in_flight(self):
        # Stop mid-batch: the main loop must notice at once instead of
        # waiting out the 5s op. (The worker itself is a daemon thread
        # and keeps running its op; it just cannot hold up the return.)
        stop = threading.Event()

        def handler(conn):
            _handshake_101(conn)
            conn.read_frame()  # hello
            _welcome(conn)
            conn.send_text(json.dumps({"id": "slow-stop", "seq": 1, "ops": [
                {"op": "exec", "command": "sleep 5; echo slow",
                 "timeout": 10}]}))
            deadline = time.monotonic() + 10
            while time.monotonic() < deadline:
                frame = conn.read_frame()
                if frame is None:
                    return

        with _MiniWS(handler) as server:
            threading.Timer(0.5, stop.set).start()
            started = time.monotonic()
            code = agent_program.run_daemon(
                f"ws://127.0.0.1:{server.port}/ws/agent", "good-token",
                stop_event=stop)
            elapsed = time.monotonic() - started
        self.assertEqual(code, 0)
        self.assertLess(elapsed, 2.0)

    def test_disconnect_leaves_no_pool_threads(self):
        # The server closes mid-batch: the daemon returns at once, and
        # no message-pool thread lingers past the in-flight op's time.
        # The handler keeps the socket open a while after the close
        # frame: on the old serial loop the in-flight reply must still
        # be deliverable, or the send fails and the daemon reconnects
        # forever instead of returning.
        def handler(conn):
            _handshake_101(conn)
            conn.read_frame()  # hello
            _welcome(conn)
            conn.send_text(json.dumps({"id": "slow-disc", "seq": 1, "ops": [
                {"op": "exec", "command": "sleep 3; echo slow",
                 "timeout": 5}]}))
            time.sleep(0.2)  # let the agent pick the message up
            conn.send_close(agent_program.CLOSE_AUTH_FAILED)
            time.sleep(5)  # keep the socket open for the in-flight reply

        with _MiniWS(handler) as server:
            started = time.monotonic()
            code = agent_program.run_daemon(
                f"ws://127.0.0.1:{server.port}/ws/agent", "good-token")
            elapsed = time.monotonic() - started
        self.assertEqual(code, 3)
        self.assertLess(elapsed, 2.0)
        deadline = time.monotonic() + 5
        remaining = [t for t in threading.enumerate()
                     if t.name.startswith("tmuxweb-agent-msg")]
        while remaining and time.monotonic() < deadline:
            time.sleep(0.05)
            remaining = [t for t in threading.enumerate()
                         if t.name.startswith("tmuxweb-agent-msg")]
        self.assertEqual(remaining, [])

    def test_big_reply_does_not_starve_pings(self):
        # A 300KB stdout (~400KB reply) over a ~50KB/s link takes ~8s
        # to send. A ping sent 1s into the transfer must be answered
        # within 4s, and the reply must still arrive intact: on the old
        # single-sendall loop the reader blocks on the send lock for
        # the whole transfer, so the pong only arrives once the send
        # finally finishes (~8s), and the reply itself can die at the
        # 5s socket timeout the reader's recv loop sets on the shared
        # socket. The tiny receive buffer plus the paced reads are what
        # make the link slow: without them the kernel absorbs the whole
        # reply in one burst and nothing can starve.
        events = {}

        def handler(conn):
            _handshake_101(conn)
            conn.sock.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 4096)
            opcode, payload = conn.read_frame()
            self.assertEqual(json.loads(payload.decode("utf-8"))["type"],
                             "hello")
            _welcome(conn)
            conn.send_text(json.dumps({"id": "big-1", "seq": 1, "ops": [
                {"op": "exec",
                 "command": "python3 -c \"import sys; "
                            "sys.stdout.write('x'*300000)\"",
                 "timeout": 30}]}))
            sent_at = time.monotonic()
            ping_sent: list[float] = []

            def _send_ping():
                conn.send_frame(b"ping-slow",
                                opcode=agent_program.OP_PING)
                ping_sent.append(time.monotonic())

            threading.Timer(1.0, _send_ping).start()
            reader = _PacedReader(conn)
            pong_at = None
            reply_parts: list[bytes] = []
            reply_done = None
            deadline = sent_at + 30
            while time.monotonic() < deadline:
                frame = reader.read_frame()
                if frame is None:
                    break
                fin, opcode, payload = frame
                if opcode == agent_program.OP_PONG:
                    pong_at = time.monotonic()
                elif opcode == agent_program.OP_CLOSE:
                    events["close"] = True
                    break
                elif opcode in (agent_program.OP_TEXT,
                                agent_program.OP_CONTINUATION):
                    reply_parts.append(payload)
                    if fin:
                        reply_done = time.monotonic()
                if reply_done is not None and pong_at is not None:
                    break
            if reply_parts:
                events["reply"] = json.loads(
                    b"".join(reply_parts).decode("utf-8"))
            events["ping_sent"] = ping_sent[0] if ping_sent else None
            events["pong_at"] = pong_at
            conn.send_close(agent_program.CLOSE_AUTH_FAILED)

        code = self._run_daemon(handler)
        self.assertEqual(code, 3)
        self.assertNotIn("close", events)
        self.assertIsNotNone(events.get("ping_sent"))
        self.assertIsNotNone(events.get("pong_at"))
        self.assertLess(events["pong_at"] - events["ping_sent"], 4.0)
        reply = events["reply"]
        self.assertEqual(reply["id"], "big-1")
        self.assertTrue(reply["ok"])
        out = base64.b64decode(reply["results"][0]["stdout_b64"])
        self.assertEqual(out, b"x" * 300000)


# ---------------------------------------------------------------------------
# Sequencing (protocol 1.2.0): the sequencer, and the daemon's gate
# ---------------------------------------------------------------------------

class SequencerAckOrderTests(unittest.TestCase):
    def test_an_ack_that_beats_its_completion_still_moves_the_cursor(self):
        """回复由 worker 发、完成记录晚一点：这中间到的 ack 不许丢。

        丢了 cursor 就会退回去，重连时服务端把已经执行过的批次再放一遍。
        """
        seq = agent_program._Sequencer()
        self.assertEqual(seq.accept(1), "ok")
        seq.mark_acked(1)                       # ack 先到，完成还没记
        self.assertEqual(seq.cursor, 0, "还没完成就不能算确认")
        seq.mark_completed(1)
        self.assertEqual(seq.cursor, 1, "完成补上之后，那条早到的 ack 要生效")

    def test_an_ack_for_a_sequence_that_never_completes_stays_out_of_the_cursor(self):
        seq = agent_program._Sequencer()
        self.assertEqual(seq.accept(1), "ok")
        self.assertEqual(seq.accept(2), "ok")
        seq.mark_acked(2)                       # 2 没完成
        seq.mark_completed(1)
        seq.mark_acked(1)
        self.assertEqual(seq.cursor, 1, "1 之后的空洞不能跳过")

    def test_a_fresh_epoch_forgets_early_acks(self):
        seq = agent_program._Sequencer()
        seq.accept(1)
        seq.mark_acked(1)
        seq.reset(1)
        seq.mark_completed(1)
        self.assertEqual(seq.cursor, 0, "reset 之后旧的 ack 不能复活")


class SequencerTests(unittest.TestCase):
    def test_accept_in_order_then_duplicate_then_gap(self):
        seq = agent_program._Sequencer()
        self.assertEqual(seq.cursor, 0)
        self.assertEqual(seq.accept(1), "ok")
        self.assertEqual(seq.accept(1), "duplicate")
        self.assertEqual(seq.accept(3), "gap")
        self.assertEqual(seq.expected, 2)
        self.assertEqual(seq.accept(2), "ok")
        self.assertEqual(seq.accept(3), "ok")
        self.assertEqual(seq.expected, 4)

    def test_accept_rejects_unsequenced_frames(self):
        seq = agent_program._Sequencer()
        for bad in (None, "1", 0, -2, True, 1.5):
            self.assertEqual(seq.accept(bad), "gap")
        self.assertEqual(seq.expected, 1)

    def test_cursor_moves_only_over_the_contiguous_acked_prefix(self):
        seq = agent_program._Sequencer()
        for number in (1, 2, 3):
            self.assertEqual(seq.accept(number), "ok")
        seq.mark_completed(3)
        seq.mark_completed(1)
        self.assertEqual(seq.cursor, 0)  # 2 is missing: nothing is acked yet
        seq.mark_acked(3)
        self.assertEqual(seq.cursor, 0)  # acked 3, but 1-2 are not acked
        seq.mark_acked(1)
        self.assertEqual(seq.cursor, 1)
        seq.mark_completed(2)
        seq.mark_acked(2)
        self.assertEqual(seq.cursor, 3)

    def test_ack_for_an_uncompleted_reply_is_ignored(self):
        seq = agent_program._Sequencer()
        self.assertEqual(seq.accept(1), "ok")
        seq.mark_acked(1)  # no reply was ever completed for seq 1
        self.assertEqual(seq.cursor, 0)
        seq.mark_completed(1)
        seq.mark_acked(1)
        self.assertEqual(seq.cursor, 1)

    def test_sync_resumes_skips_and_resets(self):
        seq = agent_program._Sequencer()
        self.assertEqual(seq.sync(1), "reset")  # fresh epoch
        self.assertEqual(seq.accept(1), "ok")
        self.assertEqual(seq.sync(2), "ok")
        # The server sent seq 2-4 while this agent was away: skip ahead.
        self.assertEqual(seq.sync(5), "resumed:3")
        self.assertEqual(seq.accept(5), "ok")
        self.assertEqual(seq.accept(6), "ok")
        # A fresh server epoch resets everything, cursor included.
        seq.mark_completed(5)
        seq.mark_acked(5)
        self.assertEqual(seq.sync(1), "reset")
        self.assertEqual(seq.cursor, 0)
        self.assertEqual(seq.accept(1), "ok")


class SequencingDaemonTests(unittest.TestCase):
    """Gap / duplicate / 4409 / old-server / cursor resume, end to end."""

    def _run_daemon(self, handler):
        with _MiniWS(handler) as server:
            return agent_program.run_daemon(
                f"ws://127.0.0.1:{server.port}/ws/agent", "good-token")

    def _collect_replies(self, conn, wanted, timeout=10):
        replies = {}
        deadline = time.monotonic() + timeout
        while len(replies) < len(wanted) and time.monotonic() < deadline:
            frame = conn.read_frame()
            if frame is None:
                break
            opcode, payload = frame
            if opcode != agent_program.OP_TEXT:
                continue
            msg = json.loads(payload.decode("utf-8"))
            if "id" in msg:
                replies[msg["id"]] = msg
        return replies

    def test_gap_is_an_error_and_never_executes(self):
        tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, tmp, True)
        marker = os.path.join(tmp, "gap.txt")
        replies = {}

        def handler(conn):
            _handshake_101(conn)
            conn.read_frame()  # hello
            _welcome(conn)
            conn.send_text(json.dumps({"id": "g1", "seq": 1, "ops": [
                {"op": "exec", "command": "echo one", "timeout": 5}]}))
            conn.send_text(json.dumps({"id": "g2", "seq": 3, "ops": [
                {"op": "exec",
                 "command": f"printf 'x\\n' >> '{marker}'",
                 "timeout": 5}]}))
            conn.send_text(json.dumps({"id": "g3", "seq": 2, "ops": [
                {"op": "exec", "command": "echo two", "timeout": 5}]}))
            conn.send_text(json.dumps({"id": "g4", "seq": 3, "ops": [
                {"op": "exec",
                 "command": f"printf 'x\\n' >> '{marker}'",
                 "timeout": 5}]}))
            replies.update(self._collect_replies(
                conn, {"g1", "g2", "g3", "g4"}))
            conn.send_close(agent_program.CLOSE_AUTH_FAILED)

        code = self._run_daemon(handler)
        self.assertEqual(code, 3)
        self.assertEqual(replies["g1"]["ok"], True)
        self.assertEqual(replies["g1"]["seq"], 1)
        self.assertEqual(replies["g2"]["ok"], False)
        self.assertEqual(replies["g2"]["code"], "sequence_gap")
        self.assertEqual(replies["g2"]["seq"], 3)
        self.assertEqual(replies["g3"]["ok"], True)
        self.assertEqual(replies["g4"]["ok"], True)
        # The gapped batch never ran: the marker has exactly the one
        # line the re-sent seq 3 wrote, not two.
        with open(marker, "rb") as handle:
            self.assertEqual(handle.read(), b"x\n")

    def test_duplicate_is_an_error_and_runs_only_once(self):
        tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, tmp, True)
        marker = os.path.join(tmp, "dup.txt")
        replies = {}

        def handler(conn):
            _handshake_101(conn)
            conn.read_frame()  # hello
            _welcome(conn)
            append = {"op": "exec",
                      "command": f"printf 'x\\n' >> '{marker}'",
                      "timeout": 5}
            conn.send_text(json.dumps(
                {"id": "d1", "seq": 1, "ops": [append]}))
            conn.send_text(json.dumps(
                {"id": "d2", "seq": 1, "ops": [append]}))
            conn.send_text(json.dumps({"id": "d3", "seq": 2, "ops": [
                {"op": "exec", "command": "echo after", "timeout": 5}]}))
            replies.update(self._collect_replies(conn, {"d1", "d2", "d3"}))
            conn.send_close(agent_program.CLOSE_AUTH_FAILED)

        code = self._run_daemon(handler)
        self.assertEqual(code, 3)
        self.assertEqual(replies["d1"]["ok"], True)
        self.assertEqual(replies["d2"]["ok"], False)
        self.assertEqual(replies["d2"]["code"], "sequence_duplicate")
        self.assertEqual(replies["d3"]["ok"], True)
        with open(marker, "rb") as handle:
            self.assertEqual(handle.read(), b"x\n")

    def test_unsequenced_request_is_a_gap_not_an_execution(self):
        replies = {}

        def handler(conn):
            _handshake_101(conn)
            conn.read_frame()  # hello
            _welcome(conn)
            conn.send_text(json.dumps({"id": "u1", "ops": [
                {"op": "exec", "command": "echo no-seq", "timeout": 5}]}))
            conn.send_text(json.dumps({"id": "u2", "seq": 1, "ops": [
                {"op": "exec", "command": "echo seq-one", "timeout": 5}]}))
            replies.update(self._collect_replies(conn, {"u1", "u2"}))
            conn.send_close(agent_program.CLOSE_AUTH_FAILED)

        code = self._run_daemon(handler)
        self.assertEqual(code, 3)
        self.assertEqual(replies["u1"]["ok"], False)
        self.assertEqual(replies["u1"]["code"], "sequence_gap")
        self.assertEqual(replies["u2"]["ok"], True)
        out = base64.b64decode(replies["u2"]["results"][0]["stdout_b64"])
        self.assertEqual(out, b"seq-one\n")

    def test_server_closing_with_4409_stops_the_daemon_with_code_4(self):
        def handler(conn):
            _handshake_101(conn)
            conn.read_frame()  # hello
            conn.send_close(agent_program.CLOSE_AGENT_TOO_OLD)

        code = self._run_daemon(handler)
        self.assertEqual(code, 4)

    def test_welcome_without_next_seq_stops_the_daemon_with_code_4(self):
        def handler(conn):
            _handshake_101(conn)
            conn.read_frame()  # hello
            # An old server's welcome: no next_seq, no protocol.
            conn.send_text(json.dumps({"type": "welcome", "host_id": "h1"}))

        code = self._run_daemon(handler)
        self.assertEqual(code, 4)

    def test_ack_advances_the_cursor_across_a_reconnect(self):
        hellos = {}

        def first(conn):
            _handshake_101(conn)
            opcode, payload = conn.read_frame()
            hellos["first"] = json.loads(payload.decode("utf-8"))
            _welcome(conn)
            conn.send_text(json.dumps({"id": "r1", "seq": 1, "ops": [
                {"op": "exec", "command": "echo resumed", "timeout": 5}]}))
            opcode, payload = conn.read_frame()
            reply = json.loads(payload.decode("utf-8"))
            self.assertEqual(reply["id"], "r1")
            self.assertEqual(reply["seq"], 1)
            # The server acks the reply; the connection then dies.
            conn.send_text(json.dumps({"type": "ack", "seq": 1}))
            # Returning closes the socket: the daemon must reconnect
            # (first retry after ~1s) and report cursor 1 in hello.

        def second(conn):
            _handshake_101(conn)
            opcode, payload = conn.read_frame()
            hellos["second"] = json.loads(payload.decode("utf-8"))
            conn.send_close(agent_program.CLOSE_AGENT_TOO_OLD)

        with _MiniWSMulti([first, second]) as server:
            code = agent_program.run_daemon(
                f"ws://127.0.0.1:{server.port}/ws/agent", "good-token")
        self.assertEqual(code, 4)
        self.assertEqual(hellos["first"]["cursor"], 0)
        self.assertEqual(hellos["second"]["cursor"], 1)
        self.assertEqual(hellos["second"]["agent"]["version"], agent_program.VERSION)


if __name__ == "__main__":
    unittest.main()
