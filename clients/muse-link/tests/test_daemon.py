#!/usr/bin/env python3
"""Self-tests for muse-link daemon: frame codec, multi-Muse registration
(hello muse_id/name/capabilities + id persistence), file-bridge integration.

Run:  python3 -m unittest discover -s clients/muse-link/tests -v
  or: python3 clients/muse-link/tests/test_daemon.py
"""

import base64
import hashlib
import importlib.util
import json
import os
import socket
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import unittest.mock
import uuid
from pathlib import Path

HERE = Path(__file__).resolve().parent
DAEMON_PY = HERE.parent / "daemon.py"

spec = importlib.util.spec_from_file_location("muse_link_daemon", DAEMON_PY)
daemon = importlib.util.module_from_spec(spec)
sys.modules["muse_link_daemon"] = daemon  # dataclasses resolve via sys.modules
spec.loader.exec_module(daemon)

MASK = b"\x01\x02\x03\x04"


class FrameCodecTest(unittest.TestCase):
    def roundtrip(self, opcode, payload, mask_key=MASK):
        wire = daemon.encode_frame(opcode, payload, mask_key=mask_key)
        frames = daemon.FrameParser().feed(wire)
        self.assertEqual(len(frames), 1)
        self.assertTrue(frames[0].fin)
        self.assertEqual(frames[0].opcode, opcode)
        self.assertEqual(frames[0].payload, payload)
        return wire

    def test_small_text_masked(self):
        wire = self.roundtrip(daemon.OP_TEXT, b"hello")
        self.assertTrue(wire[1] & 0x80)  # client frames are masked

    def test_unmasked_server_frame(self):
        wire = self.roundtrip(daemon.OP_TEXT, b"hello", mask_key=None)
        self.assertFalse(wire[1] & 0x80)

    def test_length_tiers(self):
        for size in (0, 1, 125, 126, 1000, 65535, 65536, 200000):
            with self.subTest(size=size):
                self.roundtrip(daemon.OP_BINARY, b"x" * size)

    def test_incremental_feed_byte_by_byte(self):
        wire = daemon.encode_frame(daemon.OP_TEXT, "你好世界".encode(),
                                   mask_key=MASK)
        parser = daemon.FrameParser()
        frames = []
        for i in range(len(wire)):
            frames += parser.feed(wire[i:i + 1])
        self.assertEqual(len(frames), 1)
        self.assertEqual(frames[0].payload.decode(), "你好世界")

    def test_two_frames_one_feed(self):
        wire = (daemon.encode_frame(daemon.OP_TEXT, b"a", mask_key=MASK)
                + daemon.encode_frame(daemon.OP_TEXT, b"b", mask_key=MASK))
        frames = daemon.FrameParser().feed(wire)
        self.assertEqual([f.payload for f in frames], [b"a", b"b"])

    def test_fragmentation_with_interleaved_ping(self):
        asm = daemon.MessageAssembler()
        parser = daemon.FrameParser()
        wire = b"".join([
            daemon.encode_frame(daemon.OP_TEXT, b"hel", fin=False,
                                mask_key=MASK),
            daemon.encode_frame(daemon.OP_PING, b"hb", mask_key=MASK),
            daemon.encode_frame(daemon.OP_CONTINUATION, b"lo", fin=True,
                                mask_key=MASK),
        ])
        events = [asm.feed(f) for f in parser.feed(wire)]
        self.assertEqual(events[0], None)
        self.assertEqual(events[1], ("ping", daemon.OP_PING, b"hb"))
        self.assertEqual(events[2], ("message", daemon.OP_TEXT, b"hello"))

    def test_continuation_without_start_rejected(self):
        asm = daemon.MessageAssembler()
        with self.assertRaises(ValueError):
            asm.feed(daemon.Frame(True, daemon.OP_CONTINUATION, b"x"))

    def test_oversized_control_frame_rejected(self):
        with self.assertRaises(ValueError):
            daemon.encode_frame(daemon.OP_PING, b"x" * 126, mask_key=MASK)


class RegistrationTest(unittest.TestCase):
    """Multi-Muse registration: stable muse_id + name + capabilities."""

    def test_env_id_wins_and_file_untouched(self):
        with tempfile.TemporaryDirectory() as tmp:
            id_file = Path(tmp) / ".muse-link-id"
            self.assertEqual(
                daemon.resolve_muse_id("  muse-a  ", id_file), "muse-a")
            self.assertFalse(id_file.exists())

    def test_generated_id_persisted_and_reused(self):
        with tempfile.TemporaryDirectory() as tmp:
            id_file = Path(tmp) / ".muse-link-id"
            first = daemon.resolve_muse_id(None, id_file)
            uuid.UUID(first)  # generated ids are uuid4 strings
            self.assertEqual(id_file.read_text(encoding="utf-8").strip(),
                             first)
            self.assertEqual(oct(id_file.stat().st_mode & 0o777), "0o600")
            # Restart (no env) reuses the persisted id, never regenerates.
            self.assertEqual(daemon.resolve_muse_id("", id_file), first)
            self.assertEqual(daemon.resolve_muse_id("   ", id_file), first)

    def test_existing_file_id_read_stripped(self):
        with tempfile.TemporaryDirectory() as tmp:
            id_file = Path(tmp) / ".muse-link-id"
            id_file.write_text("  muse-b\n", encoding="utf-8")
            self.assertEqual(daemon.resolve_muse_id(None, id_file), "muse-b")

    def test_blank_file_regenerated(self):
        with tempfile.TemporaryDirectory() as tmp:
            id_file = Path(tmp) / ".muse-link-id"
            id_file.write_text("  \n", encoding="utf-8")
            muse_id = daemon.resolve_muse_id(None, id_file)
            uuid.UUID(muse_id)
            self.assertEqual(id_file.read_text(encoding="utf-8").strip(),
                             muse_id)

    def test_unwritable_id_file_falls_back_ephemeral(self):
        with tempfile.TemporaryDirectory() as tmp:
            id_file = Path(tmp) / "missing-dir" / ".muse-link-id"
            muse_id = daemon.resolve_muse_id(None, id_file)  # must not raise
            uuid.UUID(muse_id)

    def test_hello_frame_shape(self):
        config = daemon.Config(url="ws://127.0.0.1/", token="t",
                               home=Path("/tmp"), agent="muse",
                               muse_id="muse-a", name="巨妍")
        frame = config.hello_frame()
        self.assertEqual(frame["type"], "hello")
        self.assertEqual(frame["capabilities"], ["chat", "relay"])
        caps = frame["chat_capabilities"]
        self.assertFalse(caps["terminal"])
        self.assertTrue(caps["interrupt"])
        self.assertFalse(caps["attachments"])
        self.assertNotIn("model", frame)

    def test_from_env_defaults_generate_and_persist(self):
        with tempfile.TemporaryDirectory() as tmp:
            env = {"HOME": tmp, "MUSE_LINK_TOKEN": "t",
                   "MUSE_LINK_HOME": str(Path(tmp) / "home")}
            with unittest.mock.patch.dict(os.environ, env, clear=True):
                first = daemon.Config.from_env()
                second = daemon.Config.from_env()
            self.assertEqual(first.name, "巨妍")
            self.assertEqual(first.capabilities, ("chat", "relay"))
            uuid.UUID(first.muse_id)
            self.assertEqual(second.muse_id, first.muse_id)
            self.assertEqual(
                (Path(tmp) / ".muse-link-id").read_text(
                    encoding="utf-8").strip(), first.muse_id)

    def test_from_env_id_and_name_override(self):
        with tempfile.TemporaryDirectory() as tmp:
            env = {"HOME": tmp, "MUSE_LINK_TOKEN": "t",
                   "MUSE_LINK_HOME": str(Path(tmp) / "home"),
                   "MUSE_LINK_ID": "muse-peer", "MUSE_LINK_NAME": "伙伴妍"}
            with unittest.mock.patch.dict(os.environ, env, clear=True):
                config = daemon.Config.from_env()
            self.assertEqual(config.muse_id, "muse-peer")
            self.assertEqual(config.name, "伙伴妍")
            self.assertFalse((Path(tmp) / ".muse-link-id").exists())


class FakeServer:
    """Minimal WS server speaking the muse-link contract, for integration."""

    def __init__(self):
        self.sock = socket.socket()
        self.sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self.sock.bind(("127.0.0.1", 0))
        self.sock.listen(1)
        self.port = self.sock.getsockname()[1]
        self.conn = None
        self.parser = daemon.FrameParser()
        self.assembler = daemon.MessageAssembler()
        self.received = []          # decoded JSON frames from daemon
        self._lock = threading.Lock()
        self.handshake_headers = ""
        self._thread = threading.Thread(target=self._serve, daemon=True)

    def start(self):
        self._thread.start()

    def _serve(self):
        self.conn, _ = self.sock.accept()
        self.conn.settimeout(10)
        data = b""
        while b"\r\n\r\n" not in data:
            chunk = self.conn.recv(4096)
            if not chunk:
                return
            data += chunk
        head, _, rest = data.partition(b"\r\n\r\n")
        self.handshake_headers = head.decode("latin-1")
        key = ""
        for line in self.handshake_headers.split("\r\n"):
            if line.lower().startswith("sec-websocket-key:"):
                key = line.split(":", 1)[1].strip()
        accept = base64.b64encode(hashlib.sha1(
            (key + daemon.WS_GUID).encode()).digest()).decode()
        self.conn.sendall((
            "HTTP/1.1 101 Switching Protocols\r\n"
            "Upgrade: websocket\r\nConnection: Upgrade\r\n"
            f"Sec-WebSocket-Accept: {accept}\r\n\r\n").encode())
        if rest:
            self._feed(rest)
        try:
            while True:
                chunk = self.conn.recv(65536)
                if not chunk:
                    return
                self._feed(chunk)
        except OSError:
            return

    def _feed(self, data):
        for frame in self.parser.feed(data):
            event = self.assembler.feed(frame)
            if event is None:
                continue
            kind, _op, payload = event
            if kind == "ping":
                self.send_raw(daemon.OP_PONG, payload)
            elif kind == "message":
                with self._lock:
                    self.received.append(json.loads(payload.decode()))

    def send_raw(self, opcode, payload=b"", fin=True):
        self.conn.sendall(daemon.encode_frame(opcode, payload, fin=fin))

    def send_json(self, obj):
        self.send_raw(daemon.OP_TEXT, json.dumps(obj).encode())

    def wait_for(self, predicate, timeout=10.0, desc="frame"):
        deadline = time.time() + timeout
        while time.time() < deadline:
            with self._lock:
                snapshot = list(self.received)
            for frame in snapshot:
                if predicate(frame):
                    return frame
            time.sleep(0.05)
        with self._lock:
            snapshot = list(self.received)
        raise AssertionError(f"timed out waiting for {desc}; got {snapshot}")

    def frames_of(self, kind):
        with self._lock:
            return [f for f in self.received if f.get("type") == kind]

    def close(self):
        for s in (self.conn, self.sock):
            try:
                if s:
                    s.close()
            except OSError:
                pass


class FileBridgeIntegrationTest(unittest.TestCase):
    def test_prompt_inbox_delta_done_roundtrip(self):
        server = FakeServer()
        server.start()
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp) / "muse-link"
            env = dict(os.environ)
            env.update({
                "MUSE_LINK_URL": f"ws://127.0.0.1:{server.port}/api/muse/link",
                "MUSE_LINK_TOKEN": "test-token-not-real",
                "MUSE_LINK_HOME": str(home),
                "MUSE_LINK_AGENT": "test-agent",
                "MUSE_LINK_ID": "test-muse-1",
                "MUSE_LINK_NAME": "测试妍",
                "HOME": tmp,
                "HTTPS_PROXY": "", "https_proxy": "",
                "HTTP_PROXY": "", "http_proxy": "",
                "NO_PROXY": "127.0.0.1",
            })
            proc = subprocess.Popen(
                [sys.executable, str(DAEMON_PY)],
                env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                text=True)
            try:
                hello = server.wait_for(lambda f: f.get("type") == "hello",
                                        desc="hello")
                self.assertEqual(hello["agent"], "test-agent")
                self.assertEqual(hello["version"], 1)
                self.assertEqual(hello["muse_id"], "test-muse-1")
                self.assertEqual(hello["name"], "测试妍")
                self.assertEqual(hello["capabilities"], ["chat", "relay"])
                # Env id wins: no ~/.muse-link-id generated under HOME.
                self.assertFalse((Path(tmp) / ".muse-link-id").exists())
                self.assertIn("X-Muse-Link-Token: test-token-not-real",
                              server.handshake_headers)
                server.send_json({"type": "hello_ok", "queued": 1})

                server.send_json({
                    "type": "prompt", "session": "sess-1", "id": "job-1",
                    "text": "你好，测试一下", "source": "tmuxweb",
                    "caller": "tester",
                })
                ack = server.wait_for(lambda f: f.get("type") == "ack",
                                      desc="ack")
                self.assertEqual(ack["id"], "job-1")
                state = server.wait_for(
                    lambda f: f.get("type") == "state" and f.get("running"),
                    desc="state running=true")
                self.assertEqual(state["session"], "sess-1")

                inbox_file = home / "inbox" / "job-1.json"
                deadline = time.time() + 5
                while not inbox_file.exists() and time.time() < deadline:
                    time.sleep(0.05)
                record = json.loads(inbox_file.read_text(encoding="utf-8"))
                self.assertEqual(record["text"], "你好，测试一下")
                self.assertEqual(record["session"], "sess-1")
                self.assertEqual(record["caller"], "tester")

                # Agent streams deltas, then finalises with .done.
                outbox = home / "outbox"
                with (outbox / "job-1.delta").open("a", encoding="utf-8") as fh:
                    fh.write("第一段")
                server.wait_for(
                    lambda f: f.get("type") == "delta"
                    and f.get("text") == "第一段", desc="delta 1")
                with (outbox / "job-1.delta").open("a", encoding="utf-8") as fh:
                    fh.write("第二段")
                server.wait_for(
                    lambda f: f.get("type") == "delta"
                    and f.get("text") == "第二段", desc="delta 2")

                tmp_done = outbox / ".job-1.done.tmp"
                tmp_done.write_text("第一段第二段（全文）", encoding="utf-8")
                os.replace(tmp_done, outbox / "job-1.done")

                done = server.wait_for(lambda f: f.get("type") == "done",
                                       desc="done")
                self.assertEqual(done["id"], "job-1")
                self.assertEqual(done["session"], "sess-1")
                self.assertEqual(done["text"], "第一段第二段（全文）")
                server.wait_for(
                    lambda f: f.get("type") == "state"
                    and f.get("running") is False,
                    desc="state running=false")

                # Cleanup: inbox + outbox files all gone.
                deadline = time.time() + 5
                while time.time() < deadline and (
                        inbox_file.exists()
                        or (outbox / "job-1.delta").exists()
                        or (outbox / "job-1.done").exists()):
                    time.sleep(0.05)
                self.assertFalse(inbox_file.exists())
                self.assertFalse((outbox / "job-1.delta").exists())
                self.assertFalse((outbox / "job-1.done").exists())

                # Error path: second prompt finalised via .error.
                server.send_json({
                    "type": "prompt", "session": "sess-1", "id": "job-2",
                    "text": "会失败的", "source": "tmuxweb", "caller": "tester",
                })
                server.wait_for(
                    lambda f: f.get("type") == "ack" and f.get("id") == "job-2",
                    desc="ack job-2")
                (outbox / "job-2.error").write_text("boom", encoding="utf-8")
                err = server.wait_for(lambda f: f.get("type") == "error",
                                      desc="error")
                self.assertEqual(err["id"], "job-2")
                self.assertEqual(err["error"], "boom")

                # WS-level ping from server is answered (no crash), and the
                # daemon log never contains the token.
                server.send_raw(daemon.OP_PING, b"hb")
                time.sleep(0.5)
                self.assertIsNone(proc.poll(), "daemon died unexpectedly")
            finally:
                proc.terminate()
                try:
                    out, _ = proc.communicate(timeout=10)
                except subprocess.TimeoutExpired:
                    proc.kill()
                    out, _ = proc.communicate()
                server.close()
            self.assertNotIn("test-token-not-real", out)
            log_text = (home / "daemon.log").read_text(encoding="utf-8")
            self.assertNotIn("test-token-not-real", log_text)


class CancelTest(unittest.TestCase):
    def test_cancel_drops_job_files_and_finalises(self):
        with tempfile.TemporaryDirectory() as tmp:
            bridge = daemon.FileBridge(Path(tmp))
            sent = []
            bridge.handle_prompt(
                {"id": "job-1", "session": "main", "text": "问题"},
                sent.append)
            self.assertTrue((Path(tmp) / "inbox" / "job-1.json").exists())
            sent.clear()
            bridge.handle_cancel({"id": "job-1"}, sent.append)
            self.assertFalse((Path(tmp) / "inbox" / "job-1.json").exists())
            self.assertEqual([f["type"] for f in sent], ["error", "state"])
            self.assertEqual(sent[0]["error"], "已取消")
            # Unknown id is a no-op.
            sent.clear()
            bridge.handle_cancel({"id": "nope"}, sent.append)
            self.assertEqual(sent, [])


if __name__ == "__main__":
    unittest.main(verbosity=2)
