#!/usr/bin/env python3
"""Self-tests for muse-link daemon: frame codec, multi-Muse registration
(hello muse_id/name/capabilities + id persistence), file-bridge integration.

Run:  python3 -m unittest discover -s clients/muse-link/tests -v
  or: python3 clients/muse-link/tests/test_daemon.py
"""

import base64
import hashlib
import http.server
import importlib.util
import json
import os
import shutil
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
        # Attachments ride HTTP beside the WS connection; the files
        # browser rides file.op frames on the connection itself.
        self.assertTrue(caps["attachments"])
        self.assertTrue(caps["files"])
        # Read-only model label: shown by default, never switchable.
        self.assertTrue(caps["model_label"])
        self.assertFalse(caps["model_switch"])
        self.assertEqual(frame["model"], {"provider": "Muse",
                                          "model": "Muse Spark"})
        # No channels registered: hello still carries an empty list.
        self.assertEqual(frame["channels"], [])

    def test_model_label_env_override_and_hide(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = {"HOME": tmp, "MUSE_LINK_TOKEN": "t",
                    "MUSE_LINK_HOME": str(Path(tmp) / "home")}
            env = {**base, "MUSE_LINK_PROVIDER": "Other",
                   "MUSE_LINK_MODEL": "Other Model",
                   "MUSE_LINK_EFFORT": "high"}
            with unittest.mock.patch.dict(os.environ, env, clear=True):
                frame = daemon.Config.from_env().hello_frame()
            self.assertEqual(frame["model"],
                             {"provider": "Other", "model": "Other Model",
                              "effort": "high"})
            # Explicitly empty provider+model hides the chip entirely.
            env = {**base, "MUSE_LINK_PROVIDER": "",
                   "MUSE_LINK_MODEL": ""}
            with unittest.mock.patch.dict(os.environ, env, clear=True):
                frame = daemon.Config.from_env().hello_frame()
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
            self.assertEqual(first.pool_target, 3)
            self.assertEqual(first.replenish_delay, 120.0)
            uuid.UUID(first.muse_id)
            self.assertEqual(second.muse_id, first.muse_id)
            self.assertEqual(
                (Path(tmp) / ".muse-link-id").read_text(
                    encoding="utf-8").strip(), first.muse_id)

    def test_from_env_id_and_name_override(self):
        with tempfile.TemporaryDirectory() as tmp:
            env = {"HOME": tmp, "MUSE_LINK_TOKEN": "t",
                   "MUSE_LINK_HOME": str(Path(tmp) / "home"),
                   "MUSE_LINK_ID": "muse-peer", "MUSE_LINK_NAME": "伙伴妍",
                   "MUSE_LINK_POOL_TARGET": "5",
                   "MUSE_LINK_REPLENISH_DELAY_SECS": "30"}
            with unittest.mock.patch.dict(os.environ, env, clear=True):
                config = daemon.Config.from_env()
            self.assertEqual(config.muse_id, "muse-peer")
            self.assertEqual(config.name, "伙伴妍")
            self.assertEqual(config.pool_target, 5)
            self.assertEqual(config.replenish_delay, 30.0)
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
                "MUSE_LINK_POOL_TARGET": "0",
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


class ChannelHelpers:
    CHAT_ID = "chat-secret-local-only"

    def write_registry(self, home, channels):
        path = Path(home) / "channels.json"
        path.write_text(json.dumps({"version": 1, "channels": channels}),
                        encoding="utf-8")
        self.bump_mtime(path)
        return path

    @staticmethod
    def bump_mtime(path):
        # Guarantee a signature change even for same-size rewrites
        # inside one filesystem timestamp tick.
        stat = path.stat()
        os.utime(path, ns=(stat.st_atime_ns,
                           stat.st_mtime_ns + 1_000_000_000))

    def channel_entry(self, **overrides):
        entry = {"kind": "side_chat", "chat_id": self.CHAT_ID,
                 "title": "旁聊一", "hook_id": "hook-1"}
        entry.update(overrides)
        return entry

    def pooled_entry(self, **overrides):
        entry = self.channel_entry(title="预创建占位", state="pooled",
                                   title_synced=True)
        entry.update(overrides)
        return entry

    def make_bridge(self, home, channels=None, **kwargs):
        if channels is not None:
            self.write_registry(home, channels)
        return daemon.FileBridge(Path(home), **kwargs)

    @staticmethod
    def read_registry(home):
        return json.loads((Path(home) / "channels.json")
                          .read_text(encoding="utf-8"))["channels"]

    @staticmethod
    def control_inbox_names(home):
        return sorted(p.name for p in
                      (Path(home) / "control" / "inbox").glob("*.json"))

    @staticmethod
    def replenish_files(home):
        return sorted((Path(home) / "control" / "inbox")
                      .glob("replenish-*.json"))

    @staticmethod
    def queue_files(home):
        return sorted((Path(home) / "control" / "queue").glob("*.json"))


class FakeClock:
    """Injectable epoch clock for pool timing tests. Starts at real
    time so file-mtime ages line up with fake advances."""

    def __init__(self):
        self.now = time.time()

    def __call__(self):
        return self.now

    def advance(self, secs):
        self.now += secs


class ChannelTest(ChannelHelpers, unittest.TestCase):
    """Side-chat channels: registry, routing, control plane, send/."""

    def test_channel_prompt_routes_to_channel_inbox(self):
        with tempfile.TemporaryDirectory() as tmp:
            bridge = self.make_bridge(tmp, {"chan-1": self.channel_entry()})
            sent = []
            bridge.handle_prompt(
                {"id": "job-1", "session": "sess-c", "text": "旁聊问题",
                 "channel_id": "chan-1"}, sent.append)
            inbox_file = (Path(tmp) / "channels" / "chan-1" / "inbox"
                          / "job-1.json")
            self.assertTrue(inbox_file.exists())
            self.assertFalse((Path(tmp) / "inbox" / "job-1.json").exists())
            record = json.loads(inbox_file.read_text(encoding="utf-8"))
            self.assertEqual(record["channel_id"], "chan-1")
            self.assertEqual([f["type"] for f in sent], ["ack", "state"])
            for frame in sent:
                self.assertEqual(frame["channel_id"], "chan-1")
            self.assertNotIn(self.CHAT_ID, json.dumps(sent))

            # Delta/done from the channel outbox carry channel_id too,
            # and cleanup stays inside the channel directories.
            outbox = Path(tmp) / "channels" / "chan-1" / "outbox"
            (outbox / "job-1.delta").write_text("流式", encoding="utf-8")
            sent.clear()
            bridge.poll(sent.append)
            self.assertEqual(sent[0]["type"], "delta")
            self.assertEqual(sent[0]["channel_id"], "chan-1")
            (outbox / "job-1.done").write_text("流式全文", encoding="utf-8")
            sent.clear()
            bridge.poll(sent.append)
            self.assertEqual([f["type"] for f in sent], ["done", "state"])
            for frame in sent:
                self.assertEqual(frame["channel_id"], "chan-1")
            self.assertFalse(inbox_file.exists())
            self.assertEqual(bridge.jobs, {})

    def test_channel_cancel_frames_carry_channel_id(self):
        with tempfile.TemporaryDirectory() as tmp:
            bridge = self.make_bridge(tmp, {"chan-1": self.channel_entry()})
            sent = []
            bridge.handle_prompt(
                {"id": "job-1", "session": "s", "text": "x",
                 "channel_id": "chan-1"}, sent.append)
            sent.clear()
            bridge.handle_cancel({"id": "job-1"}, sent.append)
            self.assertEqual([f["type"] for f in sent], ["error", "state"])
            for frame in sent:
                self.assertEqual(frame["channel_id"], "chan-1")
            self.assertFalse((Path(tmp) / "channels" / "chan-1" / "inbox"
                              / "job-1.json").exists())

    def test_unknown_channel_fail_closed(self):
        with tempfile.TemporaryDirectory() as tmp:
            bridge = self.make_bridge(tmp, {"chan-1": self.channel_entry()})
            for bad in ("nope", "../escape", "", ["unhashable"]):
                sent = []
                bridge.handle_prompt(
                    {"id": "job-x", "session": "sess", "text": "hi",
                     "channel_id": bad}, sent.append)
                self.assertEqual(sent, [{
                    "type": "error", "session": "sess", "id": "job-x",
                    "channel_id": bad, "error": "未知通道"}])
            # Nothing landed anywhere, no job was created, and the
            # traversal attempt created no directory outside channels/.
            self.assertEqual(bridge.jobs, {})
            self.assertEqual(list((Path(tmp) / "inbox").glob("*.json")), [])
            self.assertEqual(
                list((Path(tmp) / "channels" / "chan-1" / "inbox")
                     .glob("*.json")), [])
            self.assertFalse((Path(tmp) / "escape").exists())

    def test_main_chat_path_unchanged(self):
        with tempfile.TemporaryDirectory() as tmp:
            bridge = self.make_bridge(tmp, {"chan-1": self.channel_entry()})
            sent = []
            bridge.handle_prompt(
                {"id": "job-1", "session": "main", "text": "主聊问题"},
                sent.append)
            record = json.loads((Path(tmp) / "inbox" / "job-1.json")
                                .read_text(encoding="utf-8"))
            self.assertNotIn("channel_id", record)
            for frame in sent:
                self.assertNotIn("channel_id", frame)
            (Path(tmp) / "outbox" / "job-1.done").write_text(
                "答", encoding="utf-8")
            sent.clear()
            bridge.poll(sent.append)
            self.assertEqual([f["type"] for f in sent], ["done", "state"])
            for frame in sent:
                self.assertNotIn("channel_id", frame)

    def test_hello_channels_excludes_chat_id(self):
        with tempfile.TemporaryDirectory() as tmp:
            bridge = self.make_bridge(tmp, {"chan-1": self.channel_entry()})
            config = daemon.Config(url="ws://127.0.0.1/", token="t",
                                   home=Path(tmp), agent="muse",
                                   muse_id="muse-a", name="巨妍")
            frame = config.hello_frame(bridge.public_channels())
            self.assertEqual(frame["channels"], [{
                "channel_id": "chan-1", "kind": "side_chat",
                "title": "旁聊一"}])
            dumped = json.dumps(frame, ensure_ascii=False)
            self.assertNotIn("chat_id", dumped)
            self.assertNotIn(self.CHAT_ID, dumped)
            self.assertNotIn("hook_id", dumped)

    def test_managed_link_route_and_secure_install(self):
        import hashlib
        from unittest.mock import patch
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, {"HOME":tmp},clear=True):
            token = "twml_"+"a"*43
            bridge = self.make_bridge(tmp, {"chan":self.channel_entry()}, token=token)
            public = bridge.public_channels()
            self.assertEqual(public[0]["route_tag"],hashlib.sha256(self.CHAT_ID.encode()).hexdigest())
            self.assertNotIn(self.CHAT_ID,json.dumps(public))
            with patch("sys.stdin.isatty",return_value=True), patch("getpass.getpass",return_value=token):
                daemon.install_link_token()
            self.assertEqual(daemon.read_link_token(),token)
            with patch.dict(os.environ, MUSE_LINK_ID="mars", MUSE_LINK_URL=""):
                with self.assertRaises(SystemExit):
                    daemon.Config.from_env()
                os.environ["MUSE_LINK_URL"]="ws://example.test/api/muse/link"
                with self.assertRaises(SystemExit):
                    daemon.Config.from_env()
                os.environ["MUSE_LINK_URL"]="wss://example.test/api/muse/link"
                self.assertEqual(daemon.Config.from_env().muse_id,"mars")
            (Path(tmp)/".muse-link-token").chmod(0o644)
            with self.assertRaises(SystemExit):
                daemon.read_link_token()

    def test_registry_hot_reload_sends_channels_frame(self):
        with tempfile.TemporaryDirectory() as tmp:
            bridge = daemon.FileBridge(Path(tmp))  # no registry file
            sent = []
            bridge.poll(sent.append)
            self.assertEqual(sent, [])

            self.write_registry(tmp, {"chan-1": self.channel_entry()})
            bridge.poll(sent.append)
            self.assertEqual(sent, [{
                "type": "channels",
                "channels": [{"channel_id": "chan-1", "kind": "side_chat",
                              "title": "旁聊一"}]}])
            self.assertNotIn(self.CHAT_ID, json.dumps(sent))
            # Channel directories were created on load.
            for sub in ("inbox", "outbox", "sessions"):
                self.assertTrue((Path(tmp) / "channels" / "chan-1" / sub)
                                .is_dir())
            sent.clear()
            bridge.poll(sent.append)  # unchanged: no repeat frame
            self.assertEqual(sent, [])

            # Corrupt registry: old one is kept, warning logged, no frame,
            # and routing to the known channel still works.
            registry = Path(tmp) / "channels.json"
            registry.write_text("{not json", encoding="utf-8")
            self.bump_mtime(registry)
            with self.assertLogs("muse-link", level="WARNING"):
                bridge.poll(sent.append)
            self.assertEqual(sent, [])
            self.assertIn("chan-1", bridge.channels)

            # Removing the file unregisters everything via a frame.
            registry.unlink()
            bridge.poll(sent.append)
            self.assertEqual(sent, [{"type": "channels", "channels": []}])
            self.assertEqual(bridge.channels, {})

    def test_registry_invalid_entries_ignored(self):
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertLogs("muse-link", level="WARNING"):
                bridge = self.make_bridge(tmp, {
                    "../bad": self.channel_entry(),
                    "bad id!": self.channel_entry(),
                    "not-a-dict": "side_chat",
                    "ok_1": self.channel_entry(),
                })
            self.assertEqual(sorted(bridge.channels), ["ok_1"])

    def test_control_create_idempotent_via_created_by_request(self):
        with tempfile.TemporaryDirectory() as tmp:
            bridge = self.make_bridge(tmp, {
                "chan-1": self.channel_entry(created_by_request="req-1")})
            sent = []
            bridge.handle_channel_create(
                {"request_id": "req-1", "title": "旁聊一"}, sent.append)
            self.assertEqual(sent, [{
                "type": "channel.created", "request_id": "req-1",
                "channel_id": "chan-1", "title": "旁聊一"}])
            # No control request was written for the duplicate.
            self.assertEqual(
                list((Path(tmp) / "control" / "inbox").glob("*.json")), [])

    def test_control_legacy_done_and_error_forwarded_and_cleaned(self):
        # Pre-pool in-flight requests: the request file already sits in
        # control/inbox (new creates never write one -- they claim from
        # the pool or queue), and control/outbox answers still forward.
        with tempfile.TemporaryDirectory() as tmp:
            bridge = daemon.FileBridge(Path(tmp))
            sent = []
            request_file = Path(tmp) / "control" / "inbox" / "req-2.json"
            request_file.write_text(json.dumps(
                {"request_id": "req-2", "title": "新旁聊",
                 "received_at": time.time()}), encoding="utf-8")

            done_file = Path(tmp) / "control" / "outbox" / "req-2.done"
            done_file.write_text(json.dumps(
                {"channel_id": "chan-2", "title": "新旁聊"}),
                encoding="utf-8")
            bridge.poll(sent.append)
            self.assertEqual(sent, [{
                "type": "channel.created", "request_id": "req-2",
                "channel_id": "chan-2", "title": "新旁聊"}])
            self.assertFalse(request_file.exists())
            self.assertFalse(done_file.exists())

            # Error result: JSON and plain-text forms both forward.
            (Path(tmp) / "control" / "inbox" / "req-3.json").write_text(
                json.dumps({"request_id": "req-3", "title": "x"}),
                encoding="utf-8")
            (Path(tmp) / "control" / "outbox" / "req-3.error").write_text(
                json.dumps({"error": "建不了"}), encoding="utf-8")
            sent.clear()
            bridge.poll(sent.append)
            self.assertEqual(sent, [{
                "type": "channel.error", "request_id": "req-3",
                "error": "建不了"}])
            self.assertFalse(
                (Path(tmp) / "control" / "inbox" / "req-3.json").exists())

            (Path(tmp) / "control" / "inbox" / "req-4.json").write_text(
                json.dumps({"request_id": "req-4", "title": "x"}),
                encoding="utf-8")
            (Path(tmp) / "control" / "outbox" / "req-4.error").write_text(
                "plain failure\n", encoding="utf-8")
            sent.clear()
            bridge.poll(sent.append)
            self.assertEqual(sent[0]["error"], "plain failure")

    def test_control_send_failure_keeps_files_for_retry(self):
        with tempfile.TemporaryDirectory() as tmp:
            bridge = daemon.FileBridge(Path(tmp))
            (Path(tmp) / "control" / "inbox" / "req-5.json").write_text(
                json.dumps({"request_id": "req-5", "title": "x"}),
                encoding="utf-8")
            done_file = Path(tmp) / "control" / "outbox" / "req-5.done"
            done_file.write_text(json.dumps(
                {"channel_id": "chan-5", "title": "x"}), encoding="utf-8")

            def failing_send(_frame):
                raise ConnectionError("dropped")

            with self.assertRaises(ConnectionError):
                bridge.poll(failing_send)
            self.assertTrue(done_file.exists())
            self.assertTrue(
                (Path(tmp) / "control" / "inbox" / "req-5.json").exists())
            sent = []
            bridge.poll(sent.append)
            self.assertEqual(sent[0]["type"], "channel.created")
            self.assertFalse(done_file.exists())

    def test_channel_create_without_request_id(self):
        with tempfile.TemporaryDirectory() as tmp:
            bridge = daemon.FileBridge(Path(tmp))
            sent = []
            bridge.handle_channel_create({"title": "x"}, sent.append)
            self.assertEqual(sent, [{
                "type": "channel.error", "request_id": "",
                "error": "缺少 request_id"}])

    def test_send_message_forwarded_and_deleted(self):
        with tempfile.TemporaryDirectory() as tmp:
            bridge = self.make_bridge(tmp, {"chan-1": self.channel_entry()})
            send_dir = (Path(tmp) / "channels" / "chan-1" / "outbox"
                        / "send")
            (send_dir / "msg-1.json").write_text(
                json.dumps({"text": "主动消息"}), encoding="utf-8")
            (send_dir / "msg-2.json").write_text(json.dumps(
                {"session": "sess-c", "id": "custom-id", "text": "第二条"}),
                encoding="utf-8")
            sent = []
            bridge.poll(sent.append)
            self.assertEqual(sent, [
                {"type": "message", "channel_id": "chan-1",
                 "session": None, "id": "msg-1", "text": "主动消息"},
                {"type": "message", "channel_id": "chan-1",
                 "session": "sess-c", "id": "custom-id", "text": "第二条"},
            ])
            self.assertEqual(list(send_dir.glob("*.json")), [])

    def test_send_bad_files_moved_to_bad(self):
        with tempfile.TemporaryDirectory() as tmp:
            bridge = self.make_bridge(tmp, {"chan-1": self.channel_entry()})
            send_dir = (Path(tmp) / "channels" / "chan-1" / "outbox"
                        / "send")
            (send_dir / "broken.json").write_text("{oops", encoding="utf-8")
            (send_dir / "empty.json").write_text(
                json.dumps({"text": "  "}), encoding="utf-8")
            sent = []
            with self.assertLogs("muse-link", level="WARNING"):
                bridge.poll(sent.append)
            self.assertEqual(sent, [])
            self.assertTrue((send_dir / "broken.json.bad").exists())
            self.assertTrue((send_dir / "empty.json.bad").exists())
            # Next poll does not spin on them again.
            bridge.poll(sent.append)
            self.assertEqual(sent, [])

    def test_scan_existing_recovers_channel_job(self):
        with tempfile.TemporaryDirectory() as tmp:
            self.write_registry(tmp, {"chan-1": self.channel_entry()})
            chan_inbox = Path(tmp) / "channels" / "chan-1" / "inbox"
            chan_inbox.mkdir(parents=True)
            # Record claims a different channel; the directory wins.
            (chan_inbox / "job-c.json").write_text(json.dumps({
                "id": "job-c", "session": "sess-c", "text": "未完成",
                "channel_id": "lying"}), encoding="utf-8")
            main_inbox = Path(tmp) / "inbox"
            main_inbox.mkdir(parents=True, exist_ok=True)
            (main_inbox / "job-m.json").write_text(json.dumps({
                "id": "job-m", "session": "main", "text": "主聊未完成",
                "channel_id": "chan-1"}), encoding="utf-8")

            bridge = daemon.FileBridge(Path(tmp))
            bridge.scan_existing()
            self.assertEqual(bridge.jobs["job-c"].channel_id, "chan-1")
            self.assertIsNone(bridge.jobs["job-m"].channel_id)

            sent = []
            bridge.resend_states(sent.append)
            by_session = {f["session"]: f for f in sent}
            self.assertEqual(by_session["sess-c"]["channel_id"], "chan-1")
            self.assertNotIn("channel_id", by_session["main"])

            outbox = Path(tmp) / "channels" / "chan-1" / "outbox"
            (outbox / "job-c.done").write_text("补完", encoding="utf-8")
            sent.clear()
            bridge.poll(sent.append)
            self.assertEqual(sent[0]["type"], "done")
            self.assertEqual(sent[0]["channel_id"], "chan-1")
            self.assertFalse((chan_inbox / "job-c.json").exists())

    def test_daemon_dispatches_channel_create(self):
        with tempfile.TemporaryDirectory() as tmp:
            config = daemon.Config(url="ws://127.0.0.1/", token="t",
                                   home=Path(tmp), agent="muse",
                                   muse_id="muse-a", name="巨妍")
            instance = daemon.Daemon(config)
            sent = []

            class FakeConn:
                send_json = staticmethod(sent.append)

            instance._handle_frame(json.dumps(
                {"type": "channel.create", "request_id": "req-9",
                 "title": "旁聊九"}), FakeConn())
            # Empty pool: queued for later claiming, never handed to
            # the control plane as a create request (only the async
            # replenishment ask lands in control/inbox).
            self.assertEqual(sent, [])
            self.assertTrue(
                (Path(tmp) / "control" / "queue" / "req-9.json").exists())
            self.assertNotIn("req-9.json", self.control_inbox_names(tmp))
            self.assertEqual(len(self.replenish_files(tmp)), 1)


class ChannelPoolTest(ChannelHelpers, unittest.TestCase):
    """Pre-created pool: daemon-only channel.create, queue, replenish."""

    def test_pooled_not_advertised(self):
        with tempfile.TemporaryDirectory() as tmp:
            bridge = self.make_bridge(tmp, {
                "chan-1": self.channel_entry(),
                "pool-1": self.pooled_entry(),
            })
            self.assertEqual(bridge.public_channels(), [{
                "channel_id": "chan-1", "kind": "side_chat",
                "title": "旁聊一"}])
            config = daemon.Config(url="ws://127.0.0.1/", token="t",
                                   home=Path(tmp), agent="muse",
                                   muse_id="muse-a", name="巨妍")
            hello = config.hello_frame(bridge.public_channels())
            self.assertEqual([c["channel_id"] for c in hello["channels"]],
                             ["chan-1"])
            self.assertNotIn("pool-1", json.dumps(hello))
            # Hot-adding another pooled channel changes nothing the
            # server may see: no channels frame at all.
            sent = []
            self.write_registry(tmp, {
                "chan-1": self.channel_entry(),
                "pool-1": self.pooled_entry(),
                "pool-2": self.pooled_entry(title="占位二"),
            })
            bridge.poll(sent.append)
            self.assertEqual(sent, [])
            self.assertEqual(bridge.pooled_count(), 2)

    def test_claim_success_writeback_and_frame_order(self):
        with tempfile.TemporaryDirectory() as tmp:
            bridge = self.make_bridge(tmp, {
                "chan-1": self.channel_entry(custom="keep-me"),
                "pool-1": self.pooled_entry(chat_id="chat-pool-1",
                                            hook_id="hook-pool-1",
                                            custom_pool={"nested": 1}),
            })
            sent = []
            bridge.handle_channel_create(
                {"request_id": "req-1", "title": "新旁聊"}, sent.append)
            # channels update first, then channel.created; nothing else.
            self.assertEqual([f["type"] for f in sent],
                             ["channels", "channel.created"])
            self.assertEqual(sent[0]["channels"], [
                {"channel_id": "chan-1", "kind": "side_chat",
                 "title": "旁聊一"},
                {"channel_id": "pool-1", "kind": "side_chat",
                 "title": "新旁聊"}])
            self.assertEqual(sent[1], {
                "type": "channel.created", "request_id": "req-1",
                "channel_id": "pool-1", "title": "新旁聊"})
            self.assertNotIn("chat-pool-1", json.dumps(sent))
            # Registry write-back: claimed entry flipped, local-only
            # fields and every other entry preserved verbatim.
            channels = self.read_registry(tmp)
            claimed = channels["pool-1"]
            self.assertEqual(claimed["state"], "active")
            self.assertEqual(claimed["title"], "新旁聊")
            self.assertEqual(claimed["created_by_request"], "req-1")
            self.assertIs(claimed["title_synced"], False)
            self.assertEqual(claimed["chat_id"], "chat-pool-1")
            self.assertEqual(claimed["hook_id"], "hook-pool-1")
            self.assertEqual(claimed["custom_pool"], {"nested": 1})
            self.assertEqual(channels["chan-1"]["custom"], "keep-me")
            self.assertEqual(channels["chan-1"]["chat_id"], self.CHAT_ID)
            registry = Path(tmp) / "channels.json"
            self.assertEqual(oct(registry.stat().st_mode & 0o777), "0o600")
            # Memory agrees, and no agent was involved: no control
            # request, no queue file, no replenish wake (delayed).
            self.assertFalse(bridge.channels["pool-1"].pooled)
            self.assertFalse(bridge.channels["pool-1"].title_synced)
            self.assertEqual(self.control_inbox_names(tmp), [])
            self.assertEqual(self.queue_files(tmp), [])

    def test_claim_empty_title_keeps_placeholder(self):
        with tempfile.TemporaryDirectory() as tmp:
            bridge = self.make_bridge(
                tmp, {"pool-1": self.pooled_entry(title="占位标题")})
            sent = []
            bridge.handle_channel_create(
                {"request_id": "req-1", "title": ""}, sent.append)
            self.assertEqual(sent[-1]["title"], "占位标题")
            claimed = self.read_registry(tmp)["pool-1"]
            self.assertEqual(claimed["title"], "占位标题")
            self.assertIs(claimed["title_synced"], False)

    def test_concurrent_claims_never_double_claim(self):
        with tempfile.TemporaryDirectory() as tmp:
            bridge = self.make_bridge(tmp, {
                f"pool-{i}": self.pooled_entry(chat_id=f"chat-{i}",
                                               hook_id=f"hook-{i}")
                for i in range(3)})
            results = {}

            def create(i):
                sent = []
                bridge.handle_channel_create(
                    {"request_id": f"req-{i}", "title": f"旁聊{i}"},
                    sent.append)
                results[i] = sent

            threads = [threading.Thread(target=create, args=(i,))
                       for i in range(3)]
            for thread in threads:
                thread.start()
            for thread in threads:
                thread.join()
            claimed_ids = []
            for i in range(3):
                created = [f for f in results[i]
                           if f["type"] == "channel.created"]
                self.assertEqual(len(created), 1)
                self.assertEqual(created[0]["request_id"], f"req-{i}")
                claimed_ids.append(created[0]["channel_id"])
            self.assertEqual(sorted(claimed_ids),
                             ["pool-0", "pool-1", "pool-2"])
            channels = self.read_registry(tmp)
            self.assertEqual(
                sorted(c["created_by_request"]
                       for c in channels.values()),
                ["req-0", "req-1", "req-2"])
            self.assertTrue(all(c["state"] == "active"
                                for c in channels.values()))
            self.assertEqual(self.queue_files(tmp), [])

    def test_idempotent_resend_does_not_claim_again(self):
        with tempfile.TemporaryDirectory() as tmp:
            bridge = self.make_bridge(tmp, {
                "pool-1": self.pooled_entry(),
                "pool-2": self.pooled_entry(title="占位二"),
            })
            sent = []
            bridge.handle_channel_create(
                {"request_id": "req-1", "title": "旁聊"}, sent.append)
            first = sent[-1]["channel_id"]
            sent.clear()
            bridge.handle_channel_create(
                {"request_id": "req-1", "title": "改名重试"}, sent.append)
            self.assertEqual(sent, [{
                "type": "channel.created", "request_id": "req-1",
                "channel_id": first, "title": "旁聊"}])
            channels = self.read_registry(tmp)
            self.assertEqual(channels["pool-2"]["state"], "pooled")
            self.assertNotIn("created_by_request", channels["pool-2"])
            self.assertEqual(self.queue_files(tmp), [])
            self.assertEqual(self.control_inbox_names(tmp), [])

    def test_pool_empty_queues_then_poll_completes_after_refill(self):
        with tempfile.TemporaryDirectory() as tmp:
            clock = FakeClock()
            bridge = self.make_bridge(tmp, now_fn=clock,
                                      replenish_delay=9999)
            sent = []
            bridge.handle_channel_create(
                {"request_id": "req-1", "title": "排队旁聊"}, sent.append)
            self.assertEqual(sent, [])  # no error frame, just queued
            queue = self.queue_files(tmp)
            self.assertEqual([p.name for p in queue], ["req-1.json"])
            record = json.loads(queue[0].read_text(encoding="utf-8"))
            self.assertEqual(record["request_id"], "req-1")
            self.assertEqual(record["title"], "排队旁聊")
            self.assertIn("received_at", record)
            # Emergency replenishment despite the huge delay; the
            # create itself never lands in control/inbox.
            self.assertEqual(self.control_inbox_names(tmp),
                             [self.replenish_files(tmp)[0].name])
            # Resend while queued: still one queue file, title kept.
            bridge.handle_channel_create(
                {"request_id": "req-1", "title": "改名了"}, sent.append)
            self.assertEqual(len(self.queue_files(tmp)), 1)
            record = json.loads(queue[0].read_text(encoding="utf-8"))
            self.assertEqual(record["title"], "排队旁聊")
            self.assertEqual(len(self.replenish_files(tmp)), 1)
            # Agent refills the pool (and consumes the request file);
            # the next poll claims and completes the queued create.
            self.replenish_files(tmp)[0].unlink()
            self.write_registry(tmp, {"pool-1": self.pooled_entry()})
            bridge.poll(sent.append)
            self.assertEqual([f["type"] for f in sent],
                             ["channels", "channel.created"])
            self.assertEqual(sent[-1], {
                "type": "channel.created", "request_id": "req-1",
                "channel_id": "pool-1", "title": "排队旁聊"})
            self.assertEqual(self.queue_files(tmp), [])
            claimed = self.read_registry(tmp)["pool-1"]
            self.assertEqual(claimed["state"], "active")
            self.assertEqual(claimed["created_by_request"], "req-1")

    def test_queue_drains_in_received_order(self):
        with tempfile.TemporaryDirectory() as tmp:
            clock = FakeClock()
            bridge = self.make_bridge(tmp, now_fn=clock)
            sent = []
            bridge.handle_channel_create(
                {"request_id": "req-b", "title": "先到"}, sent.append)
            clock.advance(5)
            bridge.handle_channel_create(
                {"request_id": "req-a", "title": "后到"}, sent.append)
            self.write_registry(tmp, {
                "pool-1": self.pooled_entry(),
                "pool-2": self.pooled_entry(title="占位二"),
            })
            bridge.poll(sent.append)
            created = [f for f in sent if f["type"] == "channel.created"]
            self.assertEqual([f["request_id"] for f in created],
                             ["req-b", "req-a"])
            self.assertEqual(len({f["channel_id"] for f in created}), 2)
            self.assertEqual(self.queue_files(tmp), [])

    def test_queue_survives_restart(self):
        with tempfile.TemporaryDirectory() as tmp:
            bridge = self.make_bridge(tmp)
            bridge.handle_channel_create(
                {"request_id": "req-1", "title": "重启旁聊"}, [].append)
            self.assertEqual(len(self.queue_files(tmp)), 1)
            # Daemon restarts; pool was refilled meanwhile. scan + poll
            # recover the queued create without a server resend.
            self.write_registry(tmp, {"pool-1": self.pooled_entry()})
            restarted = daemon.FileBridge(Path(tmp))
            restarted.scan_existing()
            sent = []
            restarted.poll(sent.append)
            self.assertEqual([f["type"] for f in sent],
                             ["channels", "channel.created"])
            self.assertEqual(sent[-1]["request_id"], "req-1")
            self.assertEqual(sent[-1]["title"], "重启旁聊")
            self.assertEqual(self.queue_files(tmp), [])

    def test_replenish_dedup_and_expiry_rewrite(self):
        with tempfile.TemporaryDirectory() as tmp:
            clock = FakeClock()
            bridge = self.make_bridge(tmp, now_fn=clock, pool_target=3)
            sent = []
            bridge.handle_channel_create(
                {"request_id": "req-1", "title": "x"}, sent.append)
            files = self.replenish_files(tmp)
            self.assertEqual(len(files), 1)
            record = json.loads(files[0].read_text(encoding="utf-8"))
            self.assertEqual(record["type"], "replenish")
            self.assertEqual(record["pooled"], 0)
            self.assertEqual(record["target"], 3)
            self.assertEqual(record["needed"], 3)
            self.assertIn("requested_at", record)
            # Unexpired request suppresses duplicates across polls and
            # further queued creates.
            clock.advance(60)
            bridge.poll(sent.append)
            bridge.handle_channel_create(
                {"request_id": "req-2", "title": "y"}, sent.append)
            self.assertEqual([p.name for p in self.replenish_files(tmp)],
                             [files[0].name])
            # Past the 15min TTL the stale file is deleted and a fresh
            # stem written, so the control hook can wake again.
            clock.advance(15 * 60)
            bridge.poll(sent.append)
            files_after = self.replenish_files(tmp)
            self.assertEqual(len(files_after), 1)
            self.assertNotEqual(files_after[0].name, files[0].name)
            record = json.loads(files_after[0].read_text(encoding="utf-8"))
            self.assertAlmostEqual(record["requested_at"], clock.now,
                                   delta=1)

    def test_replenish_delayed_until_below_target_sustained(self):
        with tempfile.TemporaryDirectory() as tmp:
            clock = FakeClock()
            bridge = self.make_bridge(
                tmp, {"pool-1": self.pooled_entry()}, now_fn=clock,
                pool_target=2, replenish_delay=10)
            sent = []
            bridge.poll(sent.append)  # below target, timer running
            self.assertEqual(self.replenish_files(tmp), [])
            clock.advance(9)
            bridge.poll(sent.append)
            self.assertEqual(self.replenish_files(tmp), [])
            clock.advance(2)  # 11s below target: ask now
            bridge.poll(sent.append)
            files = self.replenish_files(tmp)
            self.assertEqual(len(files), 1)
            record = json.loads(files[0].read_text(encoding="utf-8"))
            self.assertEqual((record["pooled"], record["target"],
                              record["needed"]), (1, 2, 1))
            # Pool refills to target: no further requests, ever.
            files[0].unlink()
            self.write_registry(tmp, {
                "pool-1": self.pooled_entry(),
                "pool-2": self.pooled_entry(title="占位二"),
            })
            clock.advance(3600)
            bridge.poll(sent.append)
            self.assertEqual(self.replenish_files(tmp), [])

    def test_claim_does_not_instantly_wake_control(self):
        with tempfile.TemporaryDirectory() as tmp:
            clock = FakeClock()
            bridge = self.make_bridge(
                tmp, {"pool-1": self.pooled_entry()}, now_fn=clock,
                pool_target=1, replenish_delay=10)
            sent = []
            bridge.handle_channel_create(
                {"request_id": "req-1", "title": "旁聊"}, sent.append)
            bridge.poll(sent.append)
            self.assertEqual(self.replenish_files(tmp), [])
            clock.advance(11)
            bridge.poll(sent.append)
            self.assertEqual(len(self.replenish_files(tmp)), 1)

    def test_pool_target_zero_disables_replenish(self):
        with tempfile.TemporaryDirectory() as tmp:
            clock = FakeClock()
            bridge = self.make_bridge(tmp, now_fn=clock, pool_target=0,
                                      replenish_delay=0)
            sent = []
            bridge.handle_channel_create(
                {"request_id": "req-1", "title": "x"}, sent.append)
            clock.advance(3600)
            bridge.poll(sent.append)
            self.assertEqual(self.replenish_files(tmp), [])
            self.assertEqual(len(self.queue_files(tmp)), 1)  # still queued

    def test_pooled_prompt_fail_closed(self):
        with tempfile.TemporaryDirectory() as tmp:
            bridge = self.make_bridge(
                tmp, {"pool-1": self.pooled_entry()})
            sent = []
            bridge.handle_prompt(
                {"id": "job-1", "session": "sess", "text": "hi",
                 "channel_id": "pool-1"}, sent.append)
            self.assertEqual(sent, [{
                "type": "error", "session": "sess", "id": "job-1",
                "channel_id": "pool-1", "error": "未知通道"}])
            self.assertEqual(bridge.jobs, {})
            self.assertEqual(list((Path(tmp) / "inbox").glob("*.json")), [])
            chan_inbox = (Path(tmp) / "channels" / "pool-1" / "inbox")
            self.assertEqual(list(chan_inbox.glob("*.json")), [])

    def test_claim_hot_added_pooled_no_extra_channels_frame(self):
        with tempfile.TemporaryDirectory() as tmp:
            bridge = self.make_bridge(tmp)
            self.write_registry(tmp, {"pool-1": self.pooled_entry()})
            sent = []
            bridge.handle_channel_create(
                {"request_id": "req-1", "title": "旁聊"}, sent.append)
            self.assertEqual([f["type"] for f in sent],
                             ["channels", "channel.created"])

    def test_claim_send_failure_recovers_via_queue(self):
        with tempfile.TemporaryDirectory() as tmp:
            bridge = self.make_bridge(tmp)
            bridge.handle_channel_create(
                {"request_id": "req-1", "title": "旁聊"}, [].append)
            self.write_registry(tmp, {"pool-1": self.pooled_entry()})

            def failing_send(_frame):
                raise ConnectionError("dropped")

            with self.assertRaises(ConnectionError):
                bridge.poll(failing_send)
            # Claim persisted, queue file kept for the retry.
            self.assertEqual(self.read_registry(tmp)["pool-1"]["state"],
                             "active")
            self.assertEqual(len(self.queue_files(tmp)), 1)
            sent = []
            bridge.poll(sent.append)
            self.assertEqual([f["type"] for f in sent],
                             ["channels", "channel.created"])
            self.assertEqual(sent[-1]["channel_id"], "pool-1")
            self.assertEqual(self.queue_files(tmp), [])

    def test_legacy_registry_defaults_active(self):
        with tempfile.TemporaryDirectory() as tmp:
            bridge = self.make_bridge(tmp, {"chan-1": self.channel_entry()})
            channel = bridge.channels["chan-1"]
            self.assertEqual(channel.state, "active")
            self.assertFalse(channel.pooled)
            self.assertTrue(channel.title_synced)
            self.assertEqual(
                [c["channel_id"] for c in bridge.public_channels()],
                ["chan-1"])


@unittest.skipUnless(shutil.which("jq"), "hook.sh fallback needs jq")
class HookTest(unittest.TestCase):
    HOOK_SH = HERE.parent / "hook.sh"

    def run_hook(self, home, extra_env):
        env = dict(os.environ)
        env.update({
            "MUSE_LINK_HOME": str(home),
            # Force the standalone fallback and never revive a daemon.
            "HATCH_HOOK_RUNTIME": "/nonexistent/hatch_hook_runtime.sh",
            "MUSE_LINK_RUN_SH": "/nonexistent/run.sh",
        })
        env.pop("MUSE_LINK_INBOX_DIR", None)
        env.pop("MUSE_LINK_CHANNEL_ID", None)
        env.update(extra_env)
        proc = subprocess.run(["bash", str(self.HOOK_SH)], env=env,
                              capture_output=True, text=True, timeout=30)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        for line in proc.stdout.splitlines():
            if line.startswith("HATCH_HOOK_RESULT:"):
                return json.loads(line[len("HATCH_HOOK_RESULT:"):])
        self.fail(f"no HATCH_HOOK_RESULT in hook output: {proc.stdout!r} "
                  f"stderr: {proc.stderr!r}")

    def test_hook_watches_channel_inbox_dir(self):
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp) / "muse-link"
            (home / "inbox").mkdir(parents=True)
            (home / ".stop").write_text("", encoding="utf-8")
            chan_inbox = home / "channels" / "chan-1" / "inbox"
            chan_inbox.mkdir(parents=True)
            (chan_inbox / "job-1.json").write_text("{}", encoding="utf-8")
            # A main-chat prompt must not wake the channel hook.
            (home / "inbox" / "job-main.json").write_text(
                "{}", encoding="utf-8")
            env = {"MUSE_LINK_INBOX_DIR": str(chan_inbox),
                   "MUSE_LINK_CHANNEL_ID": "chan-1",
                   "HATCH_HOOK_STATE_DIR": str(Path(tmp) / "state"),
                   "HATCH_HOOK_ID": "muse-link-chan-1"}
            result = self.run_hook(home, env)
            self.assertEqual(result["decision"], "wake")
            self.assertEqual(result["payload"]["ids"], ["job-1"])
            self.assertEqual(result["payload"]["inbox"], str(chan_inbox))
            self.assertEqual(result["payload"]["channel_id"], "chan-1")
            self.assertEqual(result["payload"]["files"],
                             [str(chan_inbox / "job-1.json")])
            # Second poll: already woken, stays silent.
            result = self.run_hook(home, env)
            self.assertEqual(result["decision"], "silent")

    def test_hook_default_inbox_unchanged(self):
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp) / "muse-link"
            (home / "inbox").mkdir(parents=True)
            (home / ".stop").write_text("", encoding="utf-8")
            (home / "inbox" / "job-1.json").write_text("{}", encoding="utf-8")
            result = self.run_hook(home, {
                "HATCH_HOOK_STATE_DIR": str(Path(tmp) / "state"),
                "HATCH_HOOK_ID": "muse-link"})
            self.assertEqual(result["decision"], "wake")
            self.assertEqual(result["payload"]["inbox"],
                             str(home / "inbox"))
            self.assertNotIn("channel_id", result["payload"])


class AttachmentTest(ChannelHelpers, unittest.TestCase):
    """Attachments both ways: HTTP transfer beside the WS connection,
    verified inbound landing, outbound upload + failure notes."""

    @staticmethod
    def meta(data, name="pic.png", mime="image/png", aid="att-1"):
        return {"id": aid, "name": name, "mime": mime,
                "size": len(data),
                "sha256": hashlib.sha256(data).hexdigest()}

    def make_bridge(self, home, channels=None, download_fn=None,
                    upload_fn=None):
        if channels is not None:
            self.write_registry(home, channels)
        return daemon.FileBridge(
            Path(home), pool_target=0,
            download_fn=download_fn, upload_fn=upload_fn)

    # -- derivation / sanitising / wiring ---------------------------------
    def test_http_base_derivation(self):
        cases = {
            "wss://tmux.example.test/api/muse/link/ws":
                "https://tmux.example.test",
            "ws://127.0.0.1:8080/api/muse/link/ws":
                "http://127.0.0.1:8080",
            "wss://tmux.example.test/prefix/api/muse/link/ws":
                "https://tmux.example.test/prefix",
            "wss://tmux.example.test/api/muse/link/ws/":
                "https://tmux.example.test",
            # Legacy default URL (no /ws) derives to the same base.
            "wss://tmux.122990.xyz/api/muse/link":
                "https://tmux.122990.xyz",
            "ws://[::1]:9000/api/muse/link/ws": "http://[::1]:9000",
        }
        for url, expected in cases.items():
            with self.subTest(url=url):
                self.assertEqual(daemon.http_base_from_ws_url(url),
                                 expected)
        for bad in ("https://x.test/api/muse/link/ws", "ftp://x.test/",
                    "ws:///api/muse/link/ws"):
            with self.subTest(url=bad):
                with self.assertRaises(ValueError):
                    daemon.http_base_from_ws_url(bad)

    def test_daemon_wires_http_base_and_token(self):
        with tempfile.TemporaryDirectory() as tmp:
            config = daemon.Config(
                url="wss://tmux.example.test/api/muse/link/ws",
                token="link-token", home=Path(tmp), agent="muse",
                muse_id="muse-a", name="巨妍")
            instance = daemon.Daemon(config)
            self.assertEqual(instance.bridge.attachment_http_base,
                             "https://tmux.example.test")
            self.assertEqual(instance.bridge._attachment_token,
                             "link-token")

    def test_sanitize_attachment_name(self):
        self.assertEqual(
            daemon.sanitize_attachment_name("../../etc/passwd"),
            "passwd")
        self.assertEqual(
            daemon.sanitize_attachment_name("a/b/c.png"), "c.png")
        self.assertEqual(
            daemon.sanitize_attachment_name("a\\b\\c.png"), "c.png")
        self.assertEqual(
            daemon.sanitize_attachment_name("报告.pdf"), "报告.pdf")
        for bad in ("..", ".", "", "dir/", "bad\x01name", "a\nb",
                    None, 42):
            with self.subTest(name=bad):
                with self.assertRaises(ValueError):
                    daemon.sanitize_attachment_name(bad)

    # -- inbound -----------------------------------------------------------
    def test_inbound_main_chat_lands_under_home_attachments(self):
        with tempfile.TemporaryDirectory() as tmp:
            data = b"\x89PNG-fake"
            calls = []

            def download(session, aid):
                calls.append((session, aid))
                return data

            bridge = self.make_bridge(tmp, download_fn=download)
            sent = []
            bridge.handle_prompt(
                {"id": "job-1", "session": "sess-1", "text": "看图",
                 "attachments": [self.meta(data)]}, sent.append)
            self.assertEqual(calls, [("sess-1", "att-1")])
            landed = Path(tmp) / "attachments" / "job-1" / "pic.png"
            self.assertEqual(landed.read_bytes(), data)
            record = json.loads((Path(tmp) / "inbox" / "job-1.json")
                                .read_text(encoding="utf-8"))
            self.assertEqual(record["attachments"], [{
                "name": "pic.png", "mime": "image/png",
                "size": len(data),
                "sha256": hashlib.sha256(data).hexdigest(),
                "path": str(landed)}])
            # Like pane sessions, the landed path is in the prompt
            # text itself so the agent sees it in the conversation.
            self.assertEqual(
                record["text"],
                f"user uploaded file “{landed}”\n看图")
            self.assertEqual([f["type"] for f in sent], ["ack", "state"])
            for frame in sent:
                self.assertNotIn("channel_id", frame)

    def test_inbound_channel_lands_under_channel_attachments(self):
        with tempfile.TemporaryDirectory() as tmp:
            data = b"channel-bytes"
            bridge = self.make_bridge(
                tmp, {"chan-1": self.channel_entry()},
                download_fn=lambda session, aid: data)
            sent = []
            bridge.handle_prompt(
                {"id": "job-1", "session": "sess-c", "text": "看附件",
                 "channel_id": "chan-1",
                 "attachments": [self.meta(data, name="a.txt",
                                           mime="text/plain")]},
                sent.append)
            landed = (Path(tmp) / "channels" / "chan-1" / "attachments"
                      / "job-1" / "a.txt")
            self.assertEqual(landed.read_bytes(), data)
            self.assertFalse((Path(tmp) / "attachments").exists())
            record = json.loads(
                (Path(tmp) / "channels" / "chan-1" / "inbox"
                 / "job-1.json").read_text(encoding="utf-8"))
            self.assertEqual(record["attachments"][0]["path"],
                             str(landed))
            self.assertEqual(
                record["text"],
                f"user uploaded file “{landed}”\n看附件")

    def test_inbound_attachment_only_text_is_path_lines(self):
        with tempfile.TemporaryDirectory() as tmp:
            data = b"x"
            bridge = self.make_bridge(
                tmp, download_fn=lambda session, aid: data)
            bridge.handle_prompt(
                {"id": "job-1", "session": "s", "text": "",
                 "attachments": [self.meta(data, name="a & b.txt",
                                           mime="text/plain")]},
                [].append)
            record = json.loads((Path(tmp) / "inbox" / "job-1.json")
                                .read_text(encoding="utf-8"))
            landed = (Path(tmp) / "attachments" / "job-1"
                      / "a & b.txt")
            self.assertEqual(record["text"],
                             f"user uploaded file “{landed}”")

    def test_inbound_no_attachments_shape_unchanged(self):
        with tempfile.TemporaryDirectory() as tmp:
            bridge = self.make_bridge(tmp)
            sent = []
            bridge.handle_prompt(
                {"id": "job-1", "session": "s", "text": "hi"},
                sent.append)
            record = json.loads((Path(tmp) / "inbox" / "job-1.json")
                                .read_text(encoding="utf-8"))
            self.assertNotIn("attachments", record)
            (Path(tmp) / "outbox" / "job-1.done").write_text(
                "答", encoding="utf-8")
            sent.clear()
            bridge.poll(sent.append)
            self.assertEqual(sent[0]["type"], "done")
            self.assertNotIn("attachments", sent[0])
            # An explicit empty list is also "no attachments".
            bridge.handle_prompt(
                {"id": "job-2", "session": "s", "text": "hi",
                 "attachments": []}, sent.append)
            record = json.loads((Path(tmp) / "inbox" / "job-2.json")
                                .read_text(encoding="utf-8"))
            self.assertNotIn("attachments", record)

    def test_inbound_duplicate_names_deduped_and_traversal_stripped(self):
        with tempfile.TemporaryDirectory() as tmp:
            blobs = {"a1": b"one", "a2": b"two", "a3": b"three"}
            bridge = self.make_bridge(
                tmp, download_fn=lambda session, aid: blobs[aid])
            sent = []
            bridge.handle_prompt(
                {"id": "job-1", "session": "s", "text": "x",
                 "attachments": [
                     self.meta(b"one", name="../../a.txt",
                               mime="text/plain", aid="a1"),
                     self.meta(b"two", name="a.txt",
                               mime="text/plain", aid="a2"),
                     self.meta(b"three", name="dir\\a.txt",
                               mime="text/plain", aid="a3"),
                 ]}, sent.append)
            dest = Path(tmp) / "attachments" / "job-1"
            self.assertEqual(sorted(p.name for p in dest.iterdir()),
                             ["a-1.txt", "a-2.txt", "a.txt"])
            self.assertEqual((dest / "a.txt").read_bytes(), b"one")
            self.assertEqual((dest / "a-1.txt").read_bytes(), b"two")
            self.assertEqual((dest / "a-2.txt").read_bytes(), b"three")
            record = json.loads((Path(tmp) / "inbox" / "job-1.json")
                                .read_text(encoding="utf-8"))
            self.assertEqual(
                [a["name"] for a in record["attachments"]],
                ["a.txt", "a-1.txt", "a-2.txt"])

    def test_inbound_sha_mismatch_fail_closed(self):
        with tempfile.TemporaryDirectory() as tmp:
            data = b"real-bytes"
            calls = []

            def download(session, aid):
                calls.append(aid)
                return data

            bridge = self.make_bridge(tmp, download_fn=download)
            meta = self.meta(data)
            meta["sha256"] = hashlib.sha256(b"other").hexdigest()
            sent = []
            bridge.handle_prompt(
                {"id": "job-1", "session": "sess-1", "text": "x",
                 "attachments": [meta]}, sent.append)
            self.assertEqual(len(sent), 1)
            self.assertEqual(sent[0]["type"], "error")
            self.assertEqual(sent[0]["session"], "sess-1")
            self.assertEqual(sent[0]["id"], "job-1")
            self.assertIn("sha256 校验不符", sent[0]["error"])
            self.assertNotIn("channel_id", sent[0])
            # Retried once, then rejected: no inbox, no job, no file.
            self.assertEqual(len(calls), 2)
            self.assertEqual(bridge.jobs, {})
            self.assertEqual(list((Path(tmp) / "inbox").glob("*.json")),
                             [])
            self.assertFalse(
                (Path(tmp) / "attachments" / "job-1").exists())

    def test_inbound_size_mismatch_and_second_failure_cleans_first(self):
        with tempfile.TemporaryDirectory() as tmp:
            blobs = {"a1": b"one", "a2": b"two"}
            bridge = self.make_bridge(
                tmp, download_fn=lambda session, aid: blobs[aid])
            bad = self.meta(b"two", name="b.txt", mime="text/plain",
                            aid="a2")
            bad["size"] = 99
            sent = []
            bridge.handle_prompt(
                {"id": "job-1", "session": "s", "text": "x",
                 "channel_id": None,
                 "attachments": [
                     self.meta(b"one", name="a.txt",
                               mime="text/plain", aid="a1"),
                     bad]}, sent.append)
            self.assertEqual([f["type"] for f in sent], ["error"])
            self.assertIn("大小校验不符", sent[0]["error"])
            self.assertEqual(bridge.jobs, {})
            self.assertEqual(list((Path(tmp) / "inbox").glob("*.json")),
                             [])
            # The first, good file was removed again with the job.
            self.assertFalse(
                (Path(tmp) / "attachments" / "job-1").exists())

    def test_inbound_over_limits_rejected_without_download(self):
        with tempfile.TemporaryDirectory() as tmp:
            calls = []
            bridge = self.make_bridge(
                tmp,
                download_fn=lambda s, a: calls.append(a) or b"x")
            sent = []
            many = [self.meta(b"x", name=f"f{i}.txt",
                              mime="text/plain", aid=f"a{i}")
                    for i in range(daemon.MAX_ATTACHMENTS + 1)]
            bridge.handle_prompt(
                {"id": "job-1", "session": "s", "text": "x",
                 "attachments": many}, sent.append)
            self.assertEqual([f["type"] for f in sent], ["error"])
            self.assertIn("超过数量上限", sent[0]["error"])
            big = self.meta(b"x")
            big["size"] = daemon.MAX_ATTACHMENT_SIZE + 1
            sent.clear()
            bridge.handle_prompt(
                {"id": "job-2", "session": "s", "text": "x",
                 "attachments": [big]}, sent.append)
            self.assertEqual([f["type"] for f in sent], ["error"])
            self.assertIn("超过大小上限", sent[0]["error"])
            self.assertEqual(calls, [])
            self.assertEqual(bridge.jobs, {})
            self.assertEqual(list((Path(tmp) / "inbox").glob("*.json")),
                             [])

    def test_inbound_bad_name_rejected_without_download(self):
        with tempfile.TemporaryDirectory() as tmp:
            calls = []
            bridge = self.make_bridge(
                tmp,
                download_fn=lambda s, a: calls.append(a) or b"x")
            for name in ("..", "bad\x01name"):
                sent = []
                bridge.handle_prompt(
                    {"id": "job-1", "session": "s", "text": "x",
                     "attachments": [self.meta(b"x", name=name)]},
                    sent.append)
                self.assertEqual([f["type"] for f in sent], ["error"])
                self.assertIn("文件名不合法", sent[0]["error"])
            self.assertEqual(calls, [])
            self.assertEqual(list((Path(tmp) / "inbox").glob("*.json")),
                             [])

    def test_inbound_download_retry_then_success_and_failure(self):
        with tempfile.TemporaryDirectory() as tmp:
            data = b"flaky"
            attempts = []

            def flaky(session, aid):
                attempts.append(aid)
                if len(attempts) == 1:
                    raise daemon.AttachmentError("HTTP 502")
                return data

            bridge = self.make_bridge(tmp, download_fn=flaky)
            sent = []
            bridge.handle_prompt(
                {"id": "job-1", "session": "s", "text": "x",
                 "attachments": [self.meta(data)]}, sent.append)
            self.assertEqual([f["type"] for f in sent],
                             ["ack", "state"])
            self.assertEqual(len(attempts), 2)

            def always_fail(session, aid):
                raise daemon.AttachmentError("HTTP 404")

            bridge = self.make_bridge(tmp, download_fn=always_fail)
            sent.clear()
            bridge.handle_prompt(
                {"id": "job-2", "session": "s", "text": "x",
                 "attachments": [self.meta(data)]}, sent.append)
            self.assertEqual([f["type"] for f in sent], ["error"])
            self.assertIn("下载失败", sent[0]["error"])
            self.assertIn("HTTP 404", sent[0]["error"])
            self.assertFalse((Path(tmp) / "inbox" / "job-2.json")
                             .exists())

    # -- outbound ----------------------------------------------------------
    def test_outbound_done_json_uploads_and_assembles_meta(self):
        with tempfile.TemporaryDirectory() as tmp:
            uploads = []

            def upload(session, aid, name, data, mime):
                uploads.append((session, aid, name, data, mime))
                return {}

            bridge = self.make_bridge(tmp, upload_fn=upload)
            sent = []
            bridge.handle_prompt(
                {"id": "job-1", "session": "sess-1", "text": "画图"},
                sent.append)
            pic = Path(tmp) / "out.png"
            pic.write_bytes(b"png-bytes")
            note = Path(tmp) / "note.txt"
            note.write_text("说明", encoding="utf-8")
            (Path(tmp) / "outbox" / "job-1.done").write_text(
                json.dumps({"text": "好了",
                            "attachments": [str(pic), "note.txt"]},
                           ensure_ascii=False), encoding="utf-8")
            sent.clear()
            bridge.poll(sent.append)
            self.assertEqual([f["type"] for f in sent],
                             ["done", "state"])
            done = sent[0]
            self.assertEqual(done["text"], "好了")
            self.assertEqual(len(done["attachments"]), 2)
            first, second = done["attachments"]
            uuid.UUID(first["id"])  # aid is a uuid4 string
            self.assertEqual(first["name"], "out.png")
            self.assertEqual(first["mime"], "image/png")
            self.assertEqual(first["size"], len(b"png-bytes"))
            self.assertEqual(first["sha256"],
                             hashlib.sha256(b"png-bytes").hexdigest())
            self.assertEqual(second["name"], "note.txt")
            self.assertEqual(second["mime"], "text/plain")
            # Relative path resolved against the daemon home.
            self.assertEqual([u[0] for u in uploads],
                             ["sess-1", "sess-1"])
            self.assertEqual(uploads[1][3], "说明".encode())
            self.assertEqual(uploads[0][1], first["id"])
            self.assertEqual(bridge.jobs, {})

    def test_outbound_server_meta_merged_mime_stays_local(self):
        with tempfile.TemporaryDirectory() as tmp:
            def upload(session, aid, name, data, mime):
                return {"id": "server-id", "name": "srv.png",
                         "mime": "text/plain", "size": 999,
                         "sha256": "a" * 64}

            bridge = self.make_bridge(tmp, upload_fn=upload)
            sent = []
            bridge.handle_prompt(
                {"id": "job-1", "session": "s", "text": "x"},
                sent.append)
            pic = Path(tmp) / "out.png"
            pic.write_bytes(b"png")
            (Path(tmp) / "outbox" / "job-1.done").write_text(
                json.dumps({"text": "t",
                            "attachments": [str(pic)]}),
                encoding="utf-8")
            sent.clear()
            bridge.poll(sent.append)
            self.assertEqual(sent[0]["attachments"], [{
                "id": "server-id", "name": "srv.png",
                "mime": "image/png", "size": 999, "sha256": "a" * 64}])

    def test_outbound_channel_relative_paths(self):
        with tempfile.TemporaryDirectory() as tmp:
            uploads = []

            def upload(session, aid, name, data, mime):
                uploads.append((name, data))
                return {}

            bridge = self.make_bridge(
                tmp, {"chan-1": self.channel_entry()},
                upload_fn=upload)
            chan_dir = Path(tmp) / "channels" / "chan-1"
            (chan_dir / "both.txt").write_text("channel",
                                               encoding="utf-8")
            (Path(tmp) / "both.txt").write_text("home",
                                                encoding="utf-8")
            (Path(tmp) / "home-only.txt").write_text("home-only",
                                                     encoding="utf-8")
            sent = []
            bridge.handle_prompt(
                {"id": "job-1", "session": "sess-c", "text": "x",
                 "channel_id": "chan-1"}, sent.append)
            (chan_dir / "outbox" / "job-1.done").write_text(
                json.dumps({"text": "t", "attachments": [
                    "both.txt", "home-only.txt"]}), encoding="utf-8")
            sent.clear()
            bridge.poll(sent.append)
            done = sent[0]
            self.assertEqual(done["channel_id"], "chan-1")
            self.assertEqual(len(done["attachments"]), 2)
            # Channel dir wins for the shared name; home is the
            # fallback for names only present there.
            self.assertEqual(uploads, [("both.txt", b"channel"),
                                       ("home-only.txt",
                                        b"home-only")])

    def test_outbound_failures_note_and_done_still_sent(self):
        with tempfile.TemporaryDirectory() as tmp:
            upload_calls = []

            def upload(session, aid, name, data, mime):
                upload_calls.append(name)
                raise RuntimeError("boom")

            bridge = self.make_bridge(tmp, upload_fn=upload)
            sent = []
            bridge.handle_prompt(
                {"id": "job-1", "session": "s", "text": "x"},
                sent.append)
            big = Path(tmp) / "big.bin"
            with big.open("wb") as fh:
                fh.truncate(daemon.MAX_ATTACHMENT_SIZE + 1)
            present = Path(tmp) / "present.txt"
            present.write_text("here", encoding="utf-8")
            (Path(tmp) / "outbox" / "job-1.done").write_text(
                json.dumps({"text": "正文", "attachments": [
                    "missing.txt", str(big), str(present)]}),
                encoding="utf-8")
            sent.clear()
            bridge.poll(sent.append)
            self.assertEqual([f["type"] for f in sent],
                             ["done", "state"])
            done = sent[0]
            self.assertNotIn("attachments", done)  # all failed
            self.assertTrue(done["text"].startswith("正文"))
            self.assertIn("[附件发送失败：missing.txt"
                          "（文件不存在或不可读）]", done["text"])
            self.assertIn("超过单个附件 32MiB 上限", done["text"])
            self.assertIn("上传失败：boom", done["text"])
            # Only the present file reached upload, retried once.
            self.assertEqual(upload_calls,
                             ["present.txt", "present.txt"])
            self.assertEqual(bridge.jobs, {})

    def test_outbound_mixed_success_and_failure(self):
        with tempfile.TemporaryDirectory() as tmp:
            bridge = self.make_bridge(
                tmp, upload_fn=lambda *args: {})
            sent = []
            bridge.handle_prompt(
                {"id": "job-1", "session": "s", "text": "x"},
                sent.append)
            good = Path(tmp) / "good.txt"
            good.write_text("ok", encoding="utf-8")
            (Path(tmp) / "outbox" / "job-1.done").write_text(
                json.dumps({"text": "正文", "attachments": [
                    str(good), "nope.txt"]}), encoding="utf-8")
            sent.clear()
            bridge.poll(sent.append)
            done = sent[0]
            self.assertEqual(len(done["attachments"]), 1)
            self.assertEqual(done["attachments"][0]["name"],
                             "good.txt")
            self.assertTrue(done["text"].endswith(
                "[附件发送失败：nope.txt（文件不存在或不可读）]"))

    def test_outbound_over_count_limit_skips_excess(self):
        with tempfile.TemporaryDirectory() as tmp:
            uploads = []
            bridge = self.make_bridge(
                tmp,
                upload_fn=lambda s, a, n, d, m: uploads.append(n)
                or {})
            sent = []
            bridge.handle_prompt(
                {"id": "job-1", "session": "s", "text": "x"},
                sent.append)
            paths = []
            for i in range(daemon.MAX_ATTACHMENTS + 1):
                path = Path(tmp) / f"f{i}.txt"
                path.write_text(str(i), encoding="utf-8")
                paths.append(str(path))
            (Path(tmp) / "outbox" / "job-1.done").write_text(
                json.dumps({"text": "t", "attachments": paths}),
                encoding="utf-8")
            sent.clear()
            bridge.poll(sent.append)
            done = sent[0]
            self.assertEqual(len(done["attachments"]),
                             daemon.MAX_ATTACHMENTS)
            self.assertEqual(len(uploads), daemon.MAX_ATTACHMENTS)
            self.assertIn("超过最多 8 个附件上限", done["text"])

    def test_outbound_invalid_attachments_value_noted(self):
        with tempfile.TemporaryDirectory() as tmp:
            bridge = self.make_bridge(tmp, upload_fn=lambda *a: {})
            sent = []
            bridge.handle_prompt(
                {"id": "job-1", "session": "s", "text": "x"},
                sent.append)
            (Path(tmp) / "outbox" / "job-1.done").write_text(
                json.dumps({"text": "正文",
                            "attachments": "not-a-list"}),
                encoding="utf-8")
            sent.clear()
            bridge.poll(sent.append)
            self.assertNotIn("attachments", sent[0])
            self.assertIn("attachments 必须是路径数组",
                          sent[0]["text"])

    # -- proactive send ------------------------------------------------------
    def test_send_with_attachments_uploads_first(self):
        with tempfile.TemporaryDirectory() as tmp:
            uploads = []

            def upload(session, aid, name, data, mime):
                uploads.append((session, name, data, mime))
                return {}

            bridge = self.make_bridge(
                tmp, {"chan-1": self.channel_entry()},
                upload_fn=upload)
            chan_dir = Path(tmp) / "channels" / "chan-1"
            (chan_dir / "chart.png").write_bytes(b"chart")
            send_dir = chan_dir / "outbox" / "send"
            (send_dir / "msg-1.json").write_text(json.dumps({
                "session": "sess-c", "text": "看图",
                "attachments": ["chart.png"]}), encoding="utf-8")
            # Attachment-only send (empty text) is allowed too.
            (send_dir / "msg-2.json").write_text(json.dumps({
                "session": "sess-c",
                "attachments": ["chart.png"]}), encoding="utf-8")
            sent = []
            bridge.poll(sent.append)
            self.assertEqual([f["type"] for f in sent],
                             ["message", "message"])
            self.assertEqual(sent[0]["text"], "看图")
            self.assertEqual(len(sent[0]["attachments"]), 1)
            self.assertEqual(sent[0]["attachments"][0]["name"],
                             "chart.png")
            self.assertEqual(sent[0]["attachments"][0]["mime"],
                             "image/png")
            self.assertEqual(sent[1]["text"], "")
            self.assertEqual(len(sent[1]["attachments"]), 1)
            self.assertEqual(uploads[0],
                             ("sess-c", "chart.png", b"chart",
                              "image/png"))
            self.assertEqual(list(send_dir.glob("*.json")), [])

    def test_send_attachment_failure_noted_message_still_sent(self):
        with tempfile.TemporaryDirectory() as tmp:
            bridge = self.make_bridge(
                tmp, {"chan-1": self.channel_entry()},
                upload_fn=lambda *args: {})
            send_dir = (Path(tmp) / "channels" / "chan-1" / "outbox"
                        / "send")
            # No session: the upload URL cannot be built, so the file
            # is skipped with a note; the message still goes out.
            (send_dir / "msg-1.json").write_text(json.dumps({
                "text": "主动消息",
                "attachments": ["chart.png"]}), encoding="utf-8")
            sent = []
            bridge.poll(sent.append)
            self.assertEqual(len(sent), 1)
            self.assertEqual(sent[0]["type"], "message")
            self.assertNotIn("attachments", sent[0])
            self.assertIn("缺少 session，无法上传附件",
                          sent[0]["text"])
            self.assertEqual(list(send_dir.glob("*.json")), [])

    # -- real HTTP transfer (local fake server / proxy) ----------------------
    def test_http_transfer_against_local_server(self):
        seen = []

        class Handler(http.server.BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_GET(self):
                seen.append(("GET", self.path,
                             self.headers.get("X-Muse-Link-Token")))
                if "missing" in self.path:
                    self.send_response(404)
                    self.end_headers()
                    self.wfile.write(b"nope")
                    return
                body = b"hello-bytes"
                self.send_response(200)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def do_PUT(self):
                length = int(self.headers.get("Content-Length") or 0)
                body = self.rfile.read(length)
                seen.append(("PUT", self.path,
                             self.headers.get("X-Muse-Link-Token"),
                             self.headers.get("Content-Type"), body))
                payload = json.dumps({
                    "id": "srv-id", "name": "a b.png",
                    "mime": "image/png", "size": len(body),
                    "sha256": hashlib.sha256(body).hexdigest(),
                }).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(payload)))
                self.end_headers()
                self.wfile.write(payload)

        server = http.server.ThreadingHTTPServer(("127.0.0.1", 0),
                                                 Handler)
        thread = threading.Thread(target=server.serve_forever,
                                  daemon=True)
        thread.start()
        env = {"HTTPS_PROXY": "", "https_proxy": "",
               "HTTP_PROXY": "", "http_proxy": "",
               "NO_PROXY": "127.0.0.1", "no_proxy": "127.0.0.1"}
        try:
            base = f"http://127.0.0.1:{server.server_address[1]}"
            with unittest.mock.patch.dict(os.environ, env):
                data = daemon.download_attachment(
                    base, "tok-1", "sess 1", "att-1")
                self.assertEqual(data, b"hello-bytes")
                meta = daemon.upload_attachment(
                    base, "tok-1", "sess 1", "aid-1", "a b.png",
                    b"png-data", "image/png")
                self.assertEqual(meta["id"], "srv-id")
                self.assertEqual(meta["size"], len(b"png-data"))
                with self.assertRaises(daemon.AttachmentError) as ctx:
                    daemon.download_attachment(
                        base, "tok-1", "sess-1", "missing")
                self.assertIn("HTTP 404", str(ctx.exception))
        finally:
            server.shutdown()
            server.server_close()
        self.assertEqual(
            seen[0],
            ("GET", "/api/muse/link/attachments/sess%201/att-1",
             "tok-1"))
        self.assertEqual(seen[1][0], "PUT")
        self.assertEqual(
            seen[1][1],
            "/api/muse/link/attachments/sess%201/aid-1"
            "?name=a%20b.png")
        self.assertEqual(seen[1][2], "tok-1")
        self.assertEqual(seen[1][3], "image/png")
        self.assertEqual(seen[1][4], b"png-data")

    def test_http_transfer_uses_same_proxy_as_websocket(self):
        seen = []

        class ProxyHandler(http.server.BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_GET(self):
                # A proxied plain-HTTP request arrives in absolute
                # form; a direct one would never reach this server.
                seen.append((self.path,
                             self.headers.get("X-Muse-Link-Token")))
                body = b"via-proxy"
                self.send_response(200)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

        server = http.server.ThreadingHTTPServer(("127.0.0.1", 0),
                                                 ProxyHandler)
        thread = threading.Thread(target=server.serve_forever,
                                  daemon=True)
        thread.start()
        proxy = f"http://127.0.0.1:{server.server_address[1]}"
        env = {"HTTPS_PROXY": "", "https_proxy": "",
               "HTTP_PROXY": proxy, "http_proxy": "",
               "NO_PROXY": "", "no_proxy": ""}
        try:
            with unittest.mock.patch.dict(os.environ, env):
                data = daemon.download_attachment(
                    "http://attachments.example.test", "tok-2",
                    "sess-1", "att-9")
            self.assertEqual(data, b"via-proxy")
        finally:
            server.shutdown()
            server.server_close()
        self.assertEqual(seen, [(
            "http://attachments.example.test/api/muse/link/"
            "attachments/sess-1/att-9", "tok-2")])


class FileOpTest(ChannelHelpers, unittest.TestCase):
    """Session files: file.op/file.chunk against the jailed
    per-session root (virtual sessions/<sid>/files, channel
    channels/<cid>/files)."""

    def run_op(self, bridge, sent, **frame):
        frame.setdefault("request_id", "req-1")
        frame.setdefault("session", "sess-1")
        sent.clear()
        bridge.handle_file_op(frame, sent.append)
        results = [f for f in sent if f["type"] == "file.result"]
        chunks = [f for f in sent if f["type"] == "file.chunk"]
        if frame.get("op") == "upload_begin" and not results:
            return None, chunks  # begin success is silent
        self.assertEqual(len(results), 1, sent)
        self.assertEqual(results[0]["request_id"], frame["request_id"])
        return results[0], chunks

    def assert_ok(self, result):
        self.assertTrue(result["ok"], result)
        self.assertNotIn("error", result)
        return result["data"]

    def assert_err(self, result, code):
        self.assertFalse(result["ok"], result)
        self.assertEqual(result["error"]["code"], code, result)
        self.assertTrue(result["error"]["message"])

    def upload(self, bridge, sent, path, data, chunk_size=7, **extra):
        result, _ = self.run_op(
            bridge, sent, op="upload_begin", path=path,
            size=len(data), **extra)
        self.assertIsNone(result)  # begin is silent; commit answers
        offset = 0
        while offset < len(data):
            piece = data[offset:offset + chunk_size]
            sent.clear()
            bridge.handle_file_chunk(
                {"request_id": "req-1", "offset": offset,
                 "data": base64.b64encode(piece).decode()}, sent.append)
            self.assertEqual(sent, [])  # chunk success is silent
            offset += len(piece)
        result, _ = self.run_op(
            bridge, sent, op="upload_commit", path=path,
            sha256=hashlib.sha256(data).hexdigest(), **extra)
        return self.assert_ok(result)

    @staticmethod
    def virtual_root(home, session="sess-1"):
        return Path(home) / "sessions" / daemon.safe_stem(session) \
            / "files"

    def test_list_stat_mkdir_rename_delete_roundtrip(self):
        with tempfile.TemporaryDirectory() as tmp:
            bridge = daemon.FileBridge(Path(tmp))
            sent = []
            # Root is created on first use, 0700, empty listing.
            result, _ = self.run_op(bridge, sent, op="list", path="")
            data = self.assert_ok(result)
            self.assertEqual(data, {"path": "", "parent": None,
                                    "entries": [], "truncated": False})
            root = self.virtual_root(tmp)
            self.assertEqual(oct(root.stat().st_mode & 0o777), "0o700")
            # mkdir creates parents; re-mkdir conflicts. Both wire
            # forms work: full path, and path=<parent> + name (the
            # form the server sends).
            result, _ = self.run_op(bridge, sent, op="mkdir",
                                    path="docs/sub")
            self.assertEqual(self.assert_ok(result),
                             {"path": "docs/sub", "name": "sub"})
            result, _ = self.run_op(bridge, sent, op="mkdir", path="",
                                    name="top")
            self.assertEqual(self.assert_ok(result),
                             {"path": "top", "name": "top"})
            result, _ = self.run_op(bridge, sent, op="mkdir",
                                    path="top", name="sub2")
            self.assertEqual(self.assert_ok(result)["path"],
                             "top/sub2")
            result, _ = self.run_op(bridge, sent, op="mkdir",
                                    path="top", name="../evil")
            self.assert_err(result, "invalid")
            result, _ = self.run_op(bridge, sent, op="mkdir",
                                    path="docs/sub")
            self.assert_err(result, "conflict")
            result, _ = self.run_op(bridge, sent, op="mkdir", path="")
            self.assert_err(result, "conflict")
            (root / "docs" / "b.txt").write_bytes(b"bb")
            (root / "docs" / "a.txt").write_bytes(b"a")
            (root / "docs" / ".hidden").write_bytes(b"h")
            # Dirs first, then name order; dotfiles hidden by default.
            result, _ = self.run_op(bridge, sent, op="list", path="docs")
            data = self.assert_ok(result)
            self.assertEqual(data["path"], "docs")
            self.assertEqual(data["parent"], "")
            self.assertEqual([e["name"] for e in data["entries"]],
                             ["sub", "a.txt", "b.txt"])
            self.assertEqual(data["entries"][0]["type"], "dir")
            self.assertEqual(data["entries"][0]["path"], "docs/sub")
            self.assertEqual(data["entries"][1]["size"], 1)
            self.assertRegex(data["entries"][1]["mode"], r"^0[0-7]{3}$")
            self.assertGreater(data["entries"][1]["mtime"], 0)
            result, _ = self.run_op(bridge, sent, op="list", path="docs",
                                    hidden=True)
            self.assertIn(".hidden", [e["name"] for e in
                                      self.assert_ok(result)["entries"]])
            result, _ = self.run_op(bridge, sent, op="list",
                                    path="docs/sub")
            self.assertEqual(self.assert_ok(result)["parent"], "docs")
            # stat: existing, root, and absent (ok + exists=false).
            result, _ = self.run_op(bridge, sent, op="stat",
                                    path="docs/a.txt")
            data = self.assert_ok(result)
            self.assertTrue(data["exists"])
            self.assertEqual((data["name"], data["type"], data["size"]),
                             ("a.txt", "file", 1))
            result, _ = self.run_op(bridge, sent, op="stat", path="")
            data = self.assert_ok(result)
            self.assertEqual((data["type"], data["exists"]), ("dir", True))
            result, _ = self.run_op(bridge, sent, op="stat",
                                    path="docs/nope.txt")
            data = self.assert_ok(result)
            self.assertFalse(data["exists"])
            self.assertIsNone(data["type"])
            result, _ = self.run_op(bridge, sent, op="list",
                                    path="docs/nope")
            self.assert_err(result, "not_found")
            result, _ = self.run_op(bridge, sent, op="list",
                                    path="docs/a.txt")
            self.assert_err(result, "invalid")
            # rename: same-dir, no overwrite, self-rename is a no-op.
            result, _ = self.run_op(bridge, sent, op="rename",
                                    path="docs/a.txt", name="b.txt")
            self.assert_err(result, "conflict")
            result, _ = self.run_op(bridge, sent, op="rename",
                                    path="docs/a.txt", name="a.txt")
            self.assert_ok(result)
            result, _ = self.run_op(bridge, sent, op="rename",
                                    path="docs/a.txt", name="c.txt")
            self.assertEqual(self.assert_ok(result),
                             {"path": "docs/c.txt", "name": "c.txt"})
            self.assertTrue((root / "docs" / "c.txt").exists())
            result, _ = self.run_op(bridge, sent, op="rename",
                                    path="docs/nope.txt", name="x.txt")
            self.assert_err(result, "not_found")
            result, _ = self.run_op(bridge, sent, op="rename", path="",
                                    name="x")
            self.assert_err(result, "forbidden")  # root is immovable
            # delete: non-empty dir needs recursive; failures land in
            # data.failed[] with ok=true (server aggregates per op).
            result, _ = self.run_op(bridge, sent, op="delete",
                                    path="docs")
            data = self.assert_ok(result)
            self.assertEqual(data["deleted"], [])
            self.assertEqual(data["failed"][0]["path"], "docs")
            self.assertEqual(data["failed"][0]["code"],
                             "conflict")
            result, _ = self.run_op(bridge, sent, op="delete",
                                    path="docs/nope.txt")
            data = self.assert_ok(result)
            self.assertEqual(data["failed"][0]["code"],
                             "not_found")
            result, _ = self.run_op(bridge, sent, op="delete",
                                    path="docs/c.txt")
            self.assertEqual(self.assert_ok(result),
                             {"deleted": ["docs/c.txt"], "failed": []})
            result, _ = self.run_op(bridge, sent, op="delete",
                                    path="docs", recursive=True)
            self.assertEqual(self.assert_ok(result)["deleted"], ["docs"])
            self.assertFalse((root / "docs").exists())
            result, _ = self.run_op(bridge, sent, op="delete", path="")
            self.assert_err(result, "forbidden")  # root is undeletable

    def test_list_truncated_at_limit(self):
        with tempfile.TemporaryDirectory() as tmp:
            bridge = daemon.FileBridge(Path(tmp))
            sent = []
            self.run_op(bridge, sent, op="list", path="")
            root = self.virtual_root(tmp)
            for index in range(5):
                (root / f"f{index}.txt").write_bytes(b"x")
            with unittest.mock.patch.object(daemon, "FILE_LIST_LIMIT", 3):
                result, _ = self.run_op(bridge, sent, op="list", path="")
            data = self.assert_ok(result)
            self.assertTrue(data["truncated"])
            self.assertEqual(len(data["entries"]), 3)

    def test_download_chunks_sha_and_empty(self):
        with tempfile.TemporaryDirectory() as tmp:
            bridge = daemon.FileBridge(Path(tmp))
            sent = []
            self.run_op(bridge, sent, op="list", path="")
            root = self.virtual_root(tmp)
            payload = bytes(range(256)) * 3000  # 768000 > 2 chunks
            (root / "big.bin").write_bytes(payload)
            result, chunks = self.run_op(bridge, sent, op="download",
                                         path="big.bin")
            data = self.assert_ok(result)
            self.assertEqual([c["offset"] for c in chunks],
                             [0, daemon.FILE_CHUNK_SIZE,
                              2 * daemon.FILE_CHUNK_SIZE])
            joined = b"".join(base64.b64decode(c["data"])
                               for c in chunks)
            self.assertEqual(joined, payload)
            self.assertEqual(data["size"], len(payload))
            self.assertEqual(data["sha256"],
                             hashlib.sha256(payload).hexdigest())
            self.assertEqual(data["name"], "big.bin")
            self.assertEqual(data["mime"], "application/octet-stream")
            # Empty file: no chunks, sha of empty.
            (root / "empty.txt").write_bytes(b"")
            result, chunks = self.run_op(bridge, sent, op="download",
                                         path="empty.txt")
            data = self.assert_ok(result)
            self.assertEqual(chunks, [])
            self.assertEqual(data["size"], 0)
            self.assertEqual(data["sha256"],
                             hashlib.sha256(b"").hexdigest())
            self.assertEqual(data["mime"], "text/plain")
            result, chunks = self.run_op(bridge, sent, op="download",
                                         path="nope.bin")
            self.assert_err(result, "not_found")
            self.assertEqual(chunks, [])

    def test_download_and_upload_too_large(self):
        with tempfile.TemporaryDirectory() as tmp:
            bridge = daemon.FileBridge(Path(tmp))
            sent = []
            self.run_op(bridge, sent, op="list", path="")
            root = self.virtual_root(tmp)
            with open(root / "huge.bin", "wb") as handle:
                handle.truncate(daemon.MAX_FILE_SIZE + 1)  # sparse
            result, chunks = self.run_op(bridge, sent, op="download",
                                         path="huge.bin")
            self.assert_err(result, "too_large")
            self.assertEqual(chunks, [])  # no chunk precedes the error
            result, _ = self.run_op(
                bridge, sent, op="upload_begin", path="huge2.bin",
                size=daemon.MAX_FILE_SIZE + 1)
            self.assert_err(result, "too_large")
            self.assertEqual(bridge.file_uploads, {})

    def test_upload_roundtrip_overwrite_and_parent_autocreate(self):
        with tempfile.TemporaryDirectory() as tmp:
            bridge = daemon.FileBridge(Path(tmp))
            sent = []
            payload = b"upload me " * 100
            # Parent dirs do not exist yet: auto-created.
            data = self.upload(bridge, sent, "new/deep/a.txt", payload)
            self.assertEqual(data, {
                "path": "new/deep/a.txt", "name": "a.txt",
                "size": len(payload),
                "sha256": hashlib.sha256(payload).hexdigest()})
            root = self.virtual_root(tmp)
            self.assertEqual((root / "new" / "deep" / "a.txt")
                             .read_bytes(), payload)
            # Overwriting a same-name file is allowed.
            payload2 = b"second version"
            self.upload(bridge, sent, "new/deep/a.txt", payload2)
            self.assertEqual((root / "new" / "deep" / "a.txt")
                             .read_bytes(), payload2)
            # No temp files left behind.
            self.assertEqual(
                list(root.rglob(".muse-upload-*.tmp")), [])
            # Upload onto an existing directory conflicts.
            result, _ = self.run_op(bridge, sent, op="upload_begin",
                                    path="new/deep", size=1)
            self.assert_err(result, "conflict")

    def test_upload_sha_mismatch_preserves_existing(self):
        with tempfile.TemporaryDirectory() as tmp:
            bridge = daemon.FileBridge(Path(tmp))
            sent = []
            self.upload(bridge, sent, "a.txt", b"original")
            result, _ = self.run_op(bridge, sent, op="upload_begin",
                                    path="a.txt", size=3)
            self.assertIsNone(result)
            bridge.handle_file_chunk(
                {"request_id": "req-1", "offset": 0,
                 "data": base64.b64encode(b"new").decode()}, sent.append)
            result, _ = self.run_op(
                bridge, sent, op="upload_commit", path="a.txt",
                sha256=hashlib.sha256(b"other").hexdigest())
            self.assert_err(result, "invalid")
            root = self.virtual_root(tmp)
            self.assertEqual((root / "a.txt").read_bytes(), b"original")
            self.assertEqual(list(root.rglob(".muse-upload-*.tmp")), [])
            self.assertEqual(bridge.file_uploads, {})

    def test_upload_out_of_order_and_oversize_chunk_abort(self):
        with tempfile.TemporaryDirectory() as tmp:
            bridge = daemon.FileBridge(Path(tmp))
            sent = []
            result, _ = self.run_op(bridge, sent, op="upload_begin",
                                    path="a.txt", size=10)
            self.assertIsNone(result)
            sent.clear()
            bridge.handle_file_chunk(
                {"request_id": "req-1", "offset": 5,
                 "data": base64.b64encode(b"12345").decode()},
                sent.append)
            self.assertEqual(len(sent), 1)
            self.assert_err(sent[0], "invalid")
            self.assertEqual(bridge.file_uploads, {})  # aborted
            root = self.virtual_root(tmp)
            self.assertEqual(list(root.rglob(".muse-upload-*.tmp")), [])
            self.assertFalse((root / "a.txt").exists())
            # Commit after the abort: no transaction anymore.
            result, _ = self.run_op(
                bridge, sent, op="upload_commit", path="a.txt",
                sha256=hashlib.sha256(b"0123456789").hexdigest())
            self.assert_err(result, "invalid")
            # A chunk running past the declared size also aborts.
            result, _ = self.run_op(bridge, sent, op="upload_begin",
                                    path="b.txt", size=2)
            self.assertIsNone(result)
            sent.clear()
            bridge.handle_file_chunk(
                {"request_id": "req-1", "offset": 0,
                 "data": base64.b64encode(b"toolong").decode()},
                sent.append)
            self.assert_err(sent[0], "invalid")
            self.assertEqual(bridge.file_uploads, {})

    def test_upload_abort_and_unknown_transactions(self):
        with tempfile.TemporaryDirectory() as tmp:
            bridge = daemon.FileBridge(Path(tmp))
            sent = []
            result, _ = self.run_op(bridge, sent, op="upload_begin",
                                    path="a.txt", size=4)
            self.assertIsNone(result)
            bridge.handle_file_chunk(
                {"request_id": "req-1", "offset": 0,
                 "data": base64.b64encode(b"ab").decode()}, sent.append)
            result, _ = self.run_op(bridge, sent, op="upload_abort",
                                    path="a.txt")
            self.assertEqual(self.assert_ok(result), {"path": "a.txt"})
            root = self.virtual_root(tmp)
            self.assertFalse((root / "a.txt").exists())
            self.assertEqual(list(root.rglob(".muse-upload-*.tmp")), [])
            # Abort is idempotent; commit/chunk without begin are not.
            result, _ = self.run_op(bridge, sent, op="upload_abort",
                                    path="a.txt")
            self.assert_ok(result)
            result, _ = self.run_op(
                bridge, sent, op="upload_commit", path="a.txt",
                sha256=hashlib.sha256(b"abcd").hexdigest())
            self.assert_err(result, "invalid")
            sent.clear()
            bridge.handle_file_chunk(
                {"request_id": "req-x", "offset": 0,
                 "data": base64.b64encode(b"ab").decode()}, sent.append)
            self.assert_err(sent[0], "invalid")
            # Incomplete upload cannot commit.
            result, _ = self.run_op(bridge, sent, op="upload_begin",
                                    path="c.txt", size=4)
            self.assertIsNone(result)
            result, _ = self.run_op(
                bridge, sent, op="upload_commit", path="c.txt",
                sha256=hashlib.sha256(b"abcd").hexdigest())
            self.assert_err(result, "invalid")
            self.assertEqual(bridge.file_uploads, {})

    def test_upload_expiry_via_poll(self):
        with tempfile.TemporaryDirectory() as tmp:
            bridge = daemon.FileBridge(Path(tmp))
            sent = []
            result, _ = self.run_op(bridge, sent, op="upload_begin",
                                    path="a.txt", size=4)
            self.assertIsNone(result)
            upload = bridge.file_uploads["req-1"]
            temp = upload.temp
            upload.last_activity -= daemon.FILE_UPLOAD_TTL_SECS + 1
            bridge.poll(sent.append)
            self.assertEqual(bridge.file_uploads, {})
            self.assertFalse(temp.exists())

    def test_path_traversal_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            bridge = daemon.FileBridge(Path(tmp))
            sent = []
            for path, code in (("../etc", "forbidden"),
                               ("a/../../etc", "forbidden"),
                               ("/etc/passwd", "forbidden"),
                               ("a//b", "invalid"),
                               ("a/./b", "invalid"),
                               ("a/", "invalid"),
                               ("a\x01b", "invalid")):
                for op in ("list", "stat", "delete", "mkdir",
                           "download"):
                    result, _ = self.run_op(bridge, sent, op=op,
                                            path=path)
                    self.assert_err(result, code)
                result, _ = self.run_op(bridge, sent,
                                        op="upload_begin", path=path,
                                        size=1)
                self.assert_err(result, code)
            # Rename target name cannot escape its directory either.
            self.upload(bridge, sent, "a.txt", b"x")
            for name in ("../evil", "sub/evil", "", "..", "."):
                result, _ = self.run_op(bridge, sent, op="rename",
                                        path="a.txt", name=name)
                self.assert_err(result, "invalid")
            # Nothing was created outside the root.
            self.assertFalse((Path(tmp) / "etc").exists())
            self.assertEqual(bridge.file_uploads, {})

    def test_symlink_escape_rejected_internal_link_ok(self):
        with tempfile.TemporaryDirectory() as tmp:
            bridge = daemon.FileBridge(Path(tmp))
            sent = []
            self.run_op(bridge, sent, op="list", path="")
            root = self.virtual_root(tmp)
            outside = Path(tmp) / "outside.txt"
            outside.write_bytes(b"secret")
            (root / "escape.txt").symlink_to(outside)
            (root / "real.txt").write_bytes(b"real")
            (root / "inside.txt").symlink_to(root / "real.txt")
            outside_dir = Path(tmp) / "outside-dir"
            outside_dir.mkdir()
            (outside_dir / "x.txt").write_bytes(b"x")
            (root / "escape-dir").symlink_to(outside_dir)
            # Escaping links are visible in list as type link...
            result, _ = self.run_op(bridge, sent, op="list", path="")
            entries = {e["name"]: e
                       for e in self.assert_ok(result)["entries"]}
            self.assertEqual(entries["escape.txt"]["type"], "link")
            self.assertEqual(entries["inside.txt"]["type"], "link")
            # ...but every op through them is forbidden.
            for op, extra in (("stat", {}), ("download", {}),
                              ("list", {}),
                              ("rename", {"name": "y.txt"})):
                result, chunks = self.run_op(
                    bridge, sent, op=op, path="escape.txt", **extra)
                self.assert_err(result, "forbidden")
                self.assertEqual(chunks, [])
            result, _ = self.run_op(bridge, sent, op="list",
                                    path="escape-dir")
            self.assert_err(result, "forbidden")
            result, _ = self.run_op(bridge, sent, op="stat",
                                    path="escape-dir/x.txt")
            self.assert_err(result, "forbidden")
            # Deleting the escaping link itself is refused too
            # (conservative), reported in failed[].
            result, _ = self.run_op(bridge, sent, op="delete",
                                    path="escape.txt")
            data = self.assert_ok(result)
            self.assertEqual(data["deleted"], [])
            self.assertEqual(data["failed"][0]["code"],
                             "forbidden")
            self.assertTrue((root / "escape.txt").is_symlink())
            # Recursive delete of a tree containing one: refused
            # wholesale, outside content untouched.
            (root / "tree").mkdir()
            (root / "tree" / "keep.txt").write_bytes(b"k")
            (root / "tree" / "bad").symlink_to(outside)
            result, _ = self.run_op(bridge, sent, op="delete",
                                    path="tree", recursive=True)
            data = self.assert_ok(result)
            self.assertEqual(data["failed"][0]["code"],
                             "forbidden")
            self.assertTrue((root / "tree" / "keep.txt").exists())
            self.assertEqual(outside.read_bytes(), b"secret")
            # Recursive delete with only internal links removes the
            # links, never their targets.
            (root / "keepdir").mkdir()
            (root / "keepdir" / "f.txt").write_bytes(b"keep")
            (root / "tree2").mkdir()
            (root / "tree2" / "linkdir").symlink_to(root / "keepdir")
            result, _ = self.run_op(bridge, sent, op="delete",
                                    path="tree2", recursive=True)
            self.assertEqual(self.assert_ok(result)["deleted"], ["tree2"])
            self.assertEqual((root / "keepdir" / "f.txt").read_bytes(),
                             b"keep")
            # Internal link: stat reports link, download follows,
            # delete unlinks the link only.
            result, _ = self.run_op(bridge, sent, op="stat",
                                    path="inside.txt")
            data = self.assert_ok(result)
            self.assertEqual((data["type"], data["exists"]),
                             ("link", True))
            result, chunks = self.run_op(bridge, sent, op="download",
                                         path="inside.txt")
            self.assert_ok(result)
            self.assertEqual(
                b"".join(base64.b64decode(c["data"]) for c in chunks),
                b"real")
            result, _ = self.run_op(bridge, sent, op="delete",
                                    path="inside.txt")
            self.assertEqual(self.assert_ok(result)["deleted"],
                             ["inside.txt"])
            self.assertEqual((root / "real.txt").read_bytes(), b"real")
            # Upload/mkdir through an escaping directory link too.
            result, _ = self.run_op(bridge, sent, op="upload_begin",
                                    path="escape-dir/new.txt", size=1)
            self.assert_err(result, "forbidden")
            result, _ = self.run_op(bridge, sent, op="mkdir",
                                    path="escape-dir/sub")
            self.assert_err(result, "forbidden")
            self.assertFalse((outside_dir / "new.txt").exists())
            self.assertFalse((outside_dir / "sub").exists())
            # A planted symlink at the root itself is refused: the
            # jail never anchors outside the daemon home.
            planted = Path(tmp) / "sessions" / "sess-2"
            planted.mkdir(parents=True)
            (planted / "files").symlink_to(outside_dir)
            result, _ = self.run_op(bridge, sent, op="list", path="",
                                    session="sess-2")
            self.assert_err(result, "forbidden")
            # Upload over an escaping link is forbidden; over an
            # internal link it replaces the link itself.
            result, _ = self.run_op(bridge, sent, op="upload_begin",
                                    path="escape.txt", size=1)
            self.assert_err(result, "forbidden")
            (root / "inside2.txt").symlink_to(root / "real.txt")
            self.upload(bridge, sent, "inside2.txt", b"new")
            self.assertFalse((root / "inside2.txt").is_symlink())
            self.assertEqual((root / "inside2.txt").read_bytes(), b"new")
            self.assertEqual((root / "real.txt").read_bytes(), b"real")

    def test_channel_and_virtual_roots_isolated(self):
        with tempfile.TemporaryDirectory() as tmp:
            bridge = self.make_bridge(tmp, {
                "chan-1": self.channel_entry(),
                "pool-1": self.pooled_entry(),
            })
            sent = []
            self.upload(bridge, sent, "docs/c.txt", b"channel",
                        channel_id="chan-1")
            # Same session id, no channel: a different, empty root.
            result, _ = self.run_op(bridge, sent, op="list", path="")
            self.assertEqual(self.assert_ok(result)["entries"], [])
            result, _ = self.run_op(bridge, sent, op="list", path="",
                                    channel_id="chan-1")
            self.assertEqual([e["name"] for e in
                              self.assert_ok(result)["entries"]],
                             ["docs"])
            channel_root = Path(tmp) / "channels" / "chan-1" / "files"
            self.assertEqual((channel_root / "docs" / "c.txt")
                             .read_bytes(), b"channel")
            self.assertEqual(
                oct(channel_root.stat().st_mode & 0o777), "0o700")
            self.assertFalse((self.virtual_root(tmp) / "docs").exists())
            # Unknown / pooled / empty channel: fail closed, and no
            # directory is created for the unknown one.
            for channel_id in ("nope", "pool-1", ""):
                result, _ = self.run_op(bridge, sent, op="list", path="",
                                        channel_id=channel_id)
                self.assert_err(result, "forbidden")
            self.assertFalse((Path(tmp) / "channels" / "nope").exists())

    def test_virtual_session_id_sanitised(self):
        with tempfile.TemporaryDirectory() as tmp:
            bridge = daemon.FileBridge(Path(tmp))
            sent = []
            result, _ = self.run_op(bridge, sent, op="list", path="",
                                    session="a/b:c d")
            self.assert_ok(result)
            self.assertTrue((Path(tmp) / "sessions" / "a_b_c_d"
                             / "files").is_dir())
            result, _ = self.run_op(bridge, sent, op="list", path="",
                                    session="../../etc")
            self.assert_ok(result)
            root = Path(tmp) / "sessions" / "_.._etc" / "files"
            self.assertTrue(root.is_dir())
            self.assertFalse((Path(tmp) / "etc").exists())
            # No session and no channel: invalid, no root guessed.
            sent.clear()
            bridge.handle_file_op(
                {"type": "file.op", "request_id": "r", "op": "list",
                 "path": ""}, sent.append)
            self.assert_err(sent[0], "invalid")

    def test_unknown_op_and_missing_request_id(self):
        with tempfile.TemporaryDirectory() as tmp:
            bridge = daemon.FileBridge(Path(tmp))
            sent = []
            result, _ = self.run_op(bridge, sent, op="chmod", path="")
            self.assert_err(result, "invalid")
            sent.clear()
            bridge.handle_file_op(
                {"type": "file.op", "session": "sess-1", "op": "list",
                 "path": ""}, sent.append)
            self.assertEqual(sent[0]["request_id"], "")
            self.assert_err(sent[0], "invalid")

    def test_daemon_dispatches_file_frames(self):
        with tempfile.TemporaryDirectory() as tmp:
            config = daemon.Config(url="ws://127.0.0.1/", token="t",
                                   home=Path(tmp), agent="muse")
            instance = daemon.Daemon(config)

            class FakeConn:
                def __init__(self):
                    self.sent = []

                def send_json(self, obj):
                    self.sent.append(obj)

            conn = FakeConn()
            instance._handle_frame(json.dumps(
                {"type": "file.op", "request_id": "r1",
                 "session": "sess-1", "op": "list", "path": ""}), conn)
            self.assertEqual(conn.sent[0]["type"], "file.result")
            self.assertTrue(conn.sent[0]["ok"])
            instance._handle_frame(json.dumps(
                {"type": "file.chunk", "request_id": "r1", "offset": 0,
                 "data": base64.b64encode(b"x").decode()}), conn)
            self.assertEqual(conn.sent[1]["type"], "file.result")
            self.assertFalse(conn.sent[1]["ok"])


if __name__ == "__main__":
    unittest.main(verbosity=2)
