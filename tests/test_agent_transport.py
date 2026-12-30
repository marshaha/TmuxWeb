"""Agent transport: tokens, the /ws/agent handshake, exec round-trips,
SSH fallback, reconnect, timeout, one-click install, and the core wiring.

The fake agent talks to the real app over a real socket: each test boots
the app once and serves it with uvicorn on 127.0.0.1, then drives a
``websockets`` client in its own thread — the same shape the real agent
program will use. Plain HTTP goes through TestClient on the same app
object, so tokens issued over HTTP verify on the socket server.
"""

import asyncio
import base64
import json
import re
import shlex
import socket
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "plugins" / "agent"))

import websockets  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402
from starlette.websockets import WebSocketDisconnect  # noqa: E402

import remote_hosts  # noqa: E402
import transport as agent_transport  # noqa: E402
from remote_hosts import RemoteHostStore, SSHRunner  # noqa: E402
from test_tmux_web import FakeRemoteStore, FakeSSHRunner, FakeTerminalFactory, FakeTmux  # noqa: E402
from tmux_web import create_app  # noqa: E402

PASSWORD = "agent-test-password"
AGENT_DIR = Path(__file__).resolve().parent.parent / "plugins" / "agent"


def _ok(data: bytes) -> dict:
    return {"ok": True, "stdout_b64": base64.b64encode(data).decode(),
            "stderr_b64": "", "returncode": 0}


def _sweep_exec(op) -> dict:
    """Answer the sweep's two scripts: \\x1e-marked captures, \\x1f-marked statuses."""
    command = op["command"]
    if "TMUXWEB_STATUS_ONLY" in command:
        return _ok(b"\x1f%9 busy\n\x1f%10 idle\n")
    if "capture-pane" in command:
        return _ok(b"\x1e%9\nscreen nine\n\x1e%10\nscreen ten\n")
    return _ok(b"")


def _close_code(exc) -> int | None:
    """The close code the peer sent (``.code`` is deprecated in websockets)."""
    received = getattr(exc, "rcvd", None)
    if received is not None:
        return received.code
    return getattr(exc, "code", None)


def _free_port() -> int:
    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    port = sock.getsockname()[1]
    sock.close()
    return port


def _run(coro):
    loop = asyncio.new_event_loop()
    try:
        return loop.run_until_complete(coro)
    finally:
        loop.close()


class _FakeWS:
    """A stand-in WebSocket for registry unit tests (no server involved)."""

    def __init__(self):
        self.sent = []
        self.closed = False

    async def send_json(self, data):
        self.sent.append(data)

    async def close(self, code=1000):
        self.closed = True


class FakeAgent:
    """A fake agent program: connects, says hello, answers exec ops.

    The default exec handler pretends to be tmux: ``list-panes`` returns
    one canned pane, ``capture-pane`` returns the prompt box (with the
    pasted text until a C-m lands, empty after), ``load-buffer`` stores
    the pasted text, ``dd`` reads from ``self.files``. Pass
    ``silent=True`` for an agent that receives but never answers.
    """

    def __init__(self, ws_url, token, *, silent=False, exec_handler=None,
                 cursor=0, reply_fn=None):
        self.ws_url = ws_url
        self.token = token
        self.silent = silent
        self.exec_handler = exec_handler
        self.cursor = cursor
        # reply_fn(data) overrides _reply: a test can answer with a
        # protocol error (e.g. sequence_gap) instead of a real result.
        self.reply_fn = reply_fn
        self.received = []
        self.acks = []
        self.welcome = None
        self.pasted = ""
        self.submitted = False
        self.files = {}
        self.ready = threading.Event()
        self.closed = threading.Event()
        self._loop = asyncio.new_event_loop()
        self._ws = None
        self._thread = threading.Thread(target=self._run_loop, daemon=True)

    def _run_loop(self):
        asyncio.set_event_loop(self._loop)
        self._loop.run_until_complete(self._main())

    async def _main(self):
        try:
            async with websockets.connect(self.ws_url, open_timeout=5) as ws:
                self._ws = ws
                await ws.send(json.dumps({
                    "type": "hello", "token": self.token,
                    "cursor": self.cursor,
                    "agent": {"version": "1.2.0", "hostname": "fake",
                              "tmux": "/usr/bin/tmux"}}))
                try:
                    self.welcome = json.loads(await asyncio.wait_for(ws.recv(), timeout=5))
                except Exception:
                    return
                finally:
                    self.ready.set()
                await ws.send(json.dumps({"type": "heartbeat", "at": time.time()}))
                async for message in ws:
                    data = json.loads(message)
                    if data.get("type") == "ack":
                        # Acks are not requests: they go to their own
                        # list, so `received` keeps counting batches.
                        self.acks.append(data.get("seq"))
                        continue
                    self.received.append(data)
                    if self.silent:
                        continue
                    reply = (self.reply_fn(data) if self.reply_fn is not None
                             else self._reply(data))
                    if reply is not None:
                        await ws.send(json.dumps(reply))
        except Exception:
            pass
        finally:
            self.ready.set()
            self.closed.set()

    def _reply(self, data):
        results = []
        for op in data.get("ops") or []:
            if op.get("op") != "exec":
                results.append({"ok": False, "error": "unsupported op"})
                continue
            handler = self.exec_handler or self._default_exec
            results.append(handler(op))
        return {"id": data.get("id"), "seq": data.get("seq"),
                "ok": True, "results": results}

    def _default_exec(self, op):
        command = op["command"]
        payload = (base64.b64decode(op.get("input_b64") or "")
                   if op.get("input_b64") else b"")
        if "load-buffer" in command:
            self.pasted = payload.decode(errors="replace")
            self.submitted = False
            return _ok(b"")
        if "list-panes" in command:
            fields = ["%9", "remote:0.0", "remote", "0", "agent", "0", "claude",
                      "Remote Claude", "/srv/work", "1", "100", "30", "0", "1234"]
            return _ok(("<::>".join(fields) + "\n__TMUXWEB_PROCESS_TABLE__\n").encode())
        if "capture-pane" in command:
            screen = ("old output\n❯ \n" if self.submitted
                      else "old output\n❯ %s\n" % self.pasted)
            return _ok(screen.encode())
        if "send-keys" in command and "C-m" in command:
            self.submitted = True
            return _ok(b"")
        if command.startswith("dd if="):
            first = command.split("|")[0]
            parts = shlex.split(first)
            path = next((item[3:] for item in parts if item.startswith("if=")), "")
            match = re.search(r"skip=(\d+)", command)
            index = int(match.group(1)) if match else 0
            data = self.files.get(path, b"")
            return _ok(base64.b64encode(data[index * 1024 * 1024:(index + 1) * 1024 * 1024]))
        if command.startswith("if [ ! -f "):
            # the stream_file existence probe: 44 when the file is not there
            match = re.search(r"\[ ! -f (\S+)", command)
            path = match.group(1).strip("'\"") if match else ""
            if path not in self.files:
                return {"ok": True, "stdout_b64": "",
                        "stderr_b64": base64.b64encode(
                            ("no such file: %s" % path).encode()).decode(),
                        "returncode": 44}
            return _ok(b"")
        return _ok(("out:" + command).encode())

    def start(self):
        self._thread.start()
        if not self.ready.wait(timeout=10):
            raise AssertionError("fake agent never finished its hello")

    def stop(self):
        ws = self._ws
        if ws is not None:
            try:
                asyncio.run_coroutine_threadsafe(ws.close(), self._loop)
            except RuntimeError:
                pass
        self.closed.wait(timeout=5)
        self._thread.join(timeout=5)


class _UvicornServer:
    def _start_server(self, app):
        import uvicorn

        self._port = _free_port()
        config = uvicorn.Config(app, host="127.0.0.1", port=self._port, log_level="error")
        self._server = uvicorn.Server(config)
        self._server_thread = threading.Thread(target=self._server.run, daemon=True)
        self._server_thread.start()
        deadline = time.time() + 10
        while not self._server.started:
            if time.time() > deadline:
                raise RuntimeError("uvicorn did not start")
            time.sleep(0.05)
        self.ws_url = "ws://127.0.0.1:%d/ws/agent" % self._port

    def _stop_server(self):
        server = getattr(self, "_server", None)
        if server is not None:
            server.should_exit = True
            self._server_thread.join(timeout=5)


class AgentTokenStoreTests(unittest.TestCase):
    """The token lifecycle on the real RemoteHostStore (no app involved)."""

    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        self.store = RemoteHostStore(Path(self.dir.name) / "hosts.db",
                                     Path(self.dir.name) / "key")
        self.host = self.store.add_host(
            name="h", hostname="10.0.0.9", port=22, username="u",
            auth_type="agent", credential="", host_key="", fingerprint="")
        self.host_id = self.host["id"]

    def test_issue_then_verify_then_revoke(self):
        token = self.store.issue_agent_token(self.host_id)
        self.assertEqual(self.store.verify_agent_token(token), self.host_id)
        self.assertIsNone(self.store.verify_agent_token("wrong-token"))
        self.assertIsNone(self.store.verify_agent_token(""))
        info = self.store.agent_token_info(self.host_id)
        self.assertIsNotNone(info)
        self.assertIsNone(info["last_seen"])
        self.store.touch_agent_last_seen(self.host_id, 1234.5)
        self.assertEqual(self.store.agent_token_info(self.host_id)["last_seen"], 1234.5)
        self.assertTrue(self.store.revoke_agent_token(self.host_id))
        self.assertIsNone(self.store.verify_agent_token(token))
        self.assertIsNone(self.store.agent_token_info(self.host_id))
        self.assertFalse(self.store.revoke_agent_token(self.host_id))

    def test_rotation_invalidates_the_old_token_at_once(self):
        old = self.store.issue_agent_token(self.host_id)
        new = self.store.issue_agent_token(self.host_id)
        self.assertNotEqual(old, new)
        self.assertIsNone(self.store.verify_agent_token(old))
        self.assertEqual(self.store.verify_agent_token(new), self.host_id)

    def test_issue_for_an_unknown_host_raises(self):
        with self.assertRaises(KeyError):
            self.store.issue_agent_token("0000000000000000")

    def test_transport_defaults_to_ssh_and_rejects_anything_else(self):
        self.assertEqual(self.host["transport"], "ssh")
        agent_host = self.store.add_host(
            name="a", hostname="10.0.0.10", port=22, username="u",
            auth_type="agent", credential="", host_key="", fingerprint="",
            transport="agent")
        self.assertEqual(agent_host["transport"], "agent")
        with self.assertRaises(ValueError):
            self.store.add_host(
                name="b", hostname="10.0.0.11", port=22, username="u",
                auth_type="agent", credential="", host_key="", fingerprint="",
                transport="pigeon")
        updated = self.store.update_host(self.host_id, transport="agent")
        self.assertEqual(updated["transport"], "agent")
        with self.assertRaises(ValueError):
            self.store.update_host(self.host_id, transport="pigeon")
        self.assertEqual(self.store.get_host(self.host_id)["transport"], "agent")

    def test_migration_adds_transport_to_a_database_from_before(self):
        from cryptography.fernet import Fernet

        db_path = Path(self.dir.name) / "old.db"
        key_path = Path(self.dir.name) / "old.key"
        key_path.write_bytes(Fernet.generate_key())
        fernet = Fernet(key_path.read_bytes())
        connection = sqlite3.connect(str(db_path))
        connection.execute(
            "CREATE TABLE remote_hosts (id TEXT PRIMARY KEY, name TEXT NOT NULL,"
            " hostname TEXT NOT NULL, port INTEGER NOT NULL, username TEXT NOT NULL,"
            " auth_type TEXT NOT NULL, credential BLOB NOT NULL, host_key TEXT NOT NULL,"
            " fingerprint TEXT NOT NULL, created_at REAL NOT NULL,"
            " enabled INTEGER NOT NULL DEFAULT 1, position INTEGER NOT NULL DEFAULT 0,"
            " jump_host_id TEXT NOT NULL DEFAULT '', jump_spec TEXT NOT NULL DEFAULT '',"
            " tmux_path TEXT NOT NULL DEFAULT '')")
        connection.execute(
            "INSERT INTO remote_hosts VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            ("aabbccddeeff0011", "old", "10.0.0.9", 22, "u", "agent",
             fernet.encrypt(b""), "", "", 0.0, 1, 0, "", "", ""))
        connection.commit()
        connection.close()
        reopened = RemoteHostStore(db_path, key_path)
        self.assertEqual(reopened.get_host("aabbccddeeff0011")["transport"], "ssh")


class VersionParseTests(unittest.TestCase):
    """The hello version gate: what counts as old, current, or future."""

    def test_parse_agent_version(self):
        # Other transports also contribute a plugin.py to sys.path during discovery.
        from plugins.agent import plugin as agent_plugin

        self.assertEqual(agent_plugin._parse_agent_version("1.2.0"), (1, 2))
        self.assertEqual(agent_plugin._parse_agent_version("1.2"), (1, 2))
        self.assertEqual(agent_plugin._parse_agent_version("1.3.0"), (1, 3))
        self.assertEqual(agent_plugin._parse_agent_version("2.0.0"), (2, 0))
        self.assertEqual(agent_plugin._parse_agent_version("1.1.0"), (1, 1))
        self.assertEqual(agent_plugin._parse_agent_version("1.0.0"), (1, 0))
        for bad in (None, "", "x", "1", "1.x", "-1.2", "1.-2", 12, {"v": 1}):
            self.assertIsNone(agent_plugin._parse_agent_version(bad))
        self.assertGreaterEqual(
            agent_plugin._parse_agent_version("1.3.0"),
            agent_plugin.MIN_AGENT_VERSION)
        self.assertLess(
            agent_plugin._parse_agent_version("1.1.9"),
            agent_plugin.MIN_AGENT_VERSION)


class AgentRegistryUnitTests(unittest.TestCase):
    """The registry on its own: no server, no socket."""

    def setUp(self):
        self.registry = agent_transport.AgentRegistry()

    def test_call_without_a_connection_is_unavailable(self):
        with self.assertRaises(agent_transport.AgentUnavailable):
            self.registry.call("nope", [{"op": "exec", "command": "echo hi"}])

    def test_call_rejects_anything_but_exec(self):
        with self.assertRaises(ValueError):
            self.registry.call("nope", [{"op": "rm", "command": "x"}])
        with self.assertRaises(ValueError):
            self.registry.call("nope", [{"op": "exec"}])

    def test_the_liveness_ping_is_an_allowed_op(self):
        # The console's online/offline handshake: allowed through validation,
        # and with no connection it is still "unavailable" (=> offline).
        with self.assertRaises(agent_transport.AgentUnavailable):
            self.registry.call("nope", [{"op": "ping"}], timeout=1)

    def test_agent_liveness_needs_no_round_trip(self):
        # An open agent socket IS the handshake: asking a question would queue
        # behind a slow transcript pull, which is how a live host used to look
        # offline. The runner only looks at the registry.
        transport = agent_transport.AgentTransport({"id": "h1", "hostname": "x"}, self.registry)
        with self.assertRaises(RuntimeError):
            transport.ping()
        connection = mock.MagicMock()
        connection.alive = True
        self.registry._connections["h1"] = connection
        try:
            self.assertIsNone(transport.ping())
            connection.alive = False
            with self.assertRaises(RuntimeError):
                transport.ping()
        finally:
            self.registry._connections.pop("h1", None)

    def test_status_defaults_for_an_unknown_host(self):
        self.assertEqual(self.registry.status("nope"), {
            "agent_online": False, "agent_last_seen": None,
            "last_transport": None, "last_transport_at": None,
            "agent_version": None, "agent_seq_gap": None})

    def test_sequence_assignment_gap_detection_and_resume(self):
        registry = self.registry
        self.assertEqual(registry.assign_seq("h1"), 1)
        self.assertEqual(registry.assign_seq("h1"), 2)
        self.assertEqual(registry.seq_next("h1"), 3)
        registry.note_sent("h1", 1)
        registry.note_sent("h1", 2)
        # Nothing sent yet on a fresh host is not a gap.
        registry.note_hello("h2", "1.2.0", 5)
        self.assertIsNone(registry.status("h2")["agent_seq_gap"])
        # The agent only got through seq 1 of 2 sent: a gap is recorded.
        registry.note_hello("h1", "1.2.0", 1)
        gap = registry.status("h1")["agent_seq_gap"]
        self.assertEqual(gap["completed_through"], 1)
        self.assertEqual(gap["sent_through"], 2)
        self.assertIsNotNone(gap["at"])
        self.assertEqual(registry.status("h1")["agent_version"], "1.2.0")
        # A later clean reconnect clears it.
        registry.note_hello("h1", "1.2.0", 2)
        self.assertIsNone(registry.status("h1")["agent_seq_gap"])
        # A non-integer cursor is treated as 0, not a crash.
        registry.note_hello("h1", "1.2.0", "all")
        gap = registry.status("h1")["agent_seq_gap"]
        self.assertEqual(gap["completed_through"], 0)
        self.assertEqual(gap["sent_through"], 2)

    def test_deliver_drops_a_reply_with_the_wrong_sequence(self):
        ws = _FakeWS()
        loop = asyncio.new_event_loop()

        async def _go():
            connection = self.registry.register("h1", ws)
            task = asyncio.ensure_future(self.registry._do_call(
                connection, "req-1",
                [{"op": "exec", "command": "echo hi"}], timeout=5))
            await asyncio.sleep(0.05)
            sent = ws.sent[-1]
            self.assertEqual(sent["seq"], 1)
            # A reply echoing the wrong sequence is dropped: the
            # caller is still waiting, and no future is completed.
            self.assertFalse(self.registry.deliver(
                "h1", "req-1",
                {"id": "req-1", "seq": 99, "ok": True, "results": []}))
            self.assertFalse(task.done())
            # The reply with the right sequence delivers.
            self.assertTrue(self.registry.deliver(
                "h1", "req-1",
                {"id": "req-1", "seq": 1, "ok": True, "results": []}))
            self.assertEqual(await asyncio.wait_for(task, timeout=2),
                             {"id": "req-1", "seq": 1, "ok": True,
                              "results": []})
            self.registry.disconnect("h1")
            await asyncio.sleep(0.05)

        loop.run_until_complete(_go())
        loop.close()

    def test_sequence_gap_reply_is_unavailable_not_a_timeout(self):
        ws = _FakeWS()
        loop = asyncio.new_event_loop()

        async def _go():
            connection = self.registry.register("h1", ws)
            task = asyncio.ensure_future(self.registry._do_call(
                connection, "req-1",
                [{"op": "exec", "command": "echo hi"}], timeout=5))
            await asyncio.sleep(0.05)
            self.assertTrue(self.registry.deliver(
                "h1", "req-1",
                {"id": "req-1", "seq": 1, "ok": False,
                 "code": "sequence_gap", "error": "expected 1, got 3"}))
            with self.assertRaises(agent_transport.AgentUnavailable):
                await asyncio.wait_for(task, timeout=2)
            self.registry.disconnect("h1")
            await asyncio.sleep(0.05)

        loop.run_until_complete(_go())
        loop.close()

    def test_call_from_the_connections_own_loop_raises(self):
        ws = _FakeWS()
        loop = asyncio.new_event_loop()

        async def _go():
            self.registry.register("h1", ws)
            with self.assertRaises(RuntimeError):
                self.registry.call("h1", [{"op": "exec", "command": "echo hi"}], timeout=2)
            self.registry.disconnect("h1")
            await asyncio.sleep(0.05)

        loop.run_until_complete(_go())
        loop.close()
        self.assertTrue(ws.closed)

    def test_register_replaces_the_old_connection(self):
        first, second = _FakeWS(), _FakeWS()
        loop = asyncio.new_event_loop()

        async def _go():
            self.registry.register("h1", first)
            current = self.registry.register("h1", second)
            await asyncio.sleep(0.05)
            self.registry.unregister("h1", current)
            await asyncio.sleep(0.05)

        loop.run_until_complete(_go())
        loop.close()
        self.assertTrue(first.closed)
        self.assertTrue(second.closed)
        self.assertFalse(self.registry.is_online("h1"))


class SidebarSearchTransportTests(unittest.TestCase):
    def test_online_agent_on_an_ssh_host_and_disconnect_fallback(self):
        store = FakeRemoteStore()
        host = store.add_host(name="fixture", hostname="fixture.invalid", port=22, username="test",
                              auth_type="agent", credential="", host_key="", fingerprint="", transport="ssh")
        app = create_app(FakeTmux(), password=PASSWORD, session_secret="test", remote_store=store,
                         terminal_factory=FakeTerminalFactory(), share_db=":memory:", home_db=":memory:")
        registry = app.state.plugins.loaded["agent"].registry
        def listing(runner, **kwargs):
            return [{"id":runner.host["id"]+"~%"+str(i), "pane_id":"%"+str(i),
                     "host_id":runner.host["id"], "command":"sh"} for i in range(3)]
        def capture(runner, pane_id, *args, **kwargs):
            return runner.run("fixture read", resolve_tmux=False).stdout.decode()
        def ssh(runner, command, **kwargs):
            runner.used_transports.add("ssh")
            return subprocess.CompletedProcess(command, 0, b"ssh fixture", b"")
        with TestClient(app) as client, mock.patch.object(SSHRunner, "list_panes", listing), \
                mock.patch.object(SSHRunner, "ping", lambda *a, **k: None), \
                mock.patch.object(SSHRunner, "capture", capture), mock.patch.object(SSHRunner, "run", autospec=True, side_effect=ssh) as ssh_call, \
                mock.patch.object(registry, "status", return_value={"agent_online": True}) as status, \
                mock.patch.object(registry, "call") as call:
            client.post("/login", data={"password":PASSWORD})
            client.get("/api/hosts")
            def find(pane, cached=False):
                return client.post("/api/search/pane-content", params={"cached_only":cached},
                                   json=[{"pane":host["id"]+"~%"+str(pane),"terms":["fixture"]}]).json()["results"][0]
            self.assertEqual(find(0, True)["next"], "agent")
            call.assert_not_called()
            call.return_value = {"ok":True, "results":[_ok(b"agent fixture")]}
            self.assertEqual(find(0)["routes"], ["agent"])
            ssh_call.assert_not_called()
            self.assertEqual(find(0, True)["routes"], ["server_cache"])
            call.side_effect = agent_transport.AgentUnavailable("gone")
            self.assertEqual(find(1)["routes"], ["ssh"])
            self.assertEqual(ssh_call.call_count, 1)
            call.side_effect = RuntimeError("timeout")
            self.assertTrue(find(2)["unavailable"])
            self.assertEqual(ssh_call.call_count, 1, "a busy agent must not duplicate work over SSH")
            status.return_value = {"agent_online":False}
            self.assertEqual(find(2, True)["next"], "ssh")
            self.assertEqual(find(2)["routes"], ["ssh"])
            self.assertEqual(store.get_host(host["id"])["transport"], "ssh")


class ChatReadTimeoutTests(unittest.TestCase):
    def test_timeout_retries_chat_reads_over_pinned_ssh_then_rechecks_ws(self):
        host = {"id":"a"*16, "host_key":"pinned"}
        registry = agent_transport.AgentRegistry()
        transport = agent_transport.AgentTransport(host, registry)
        reader = transport.chat_reader()
        ok = subprocess.CompletedProcess([], 0, stdout=b"ok", stderr=b"")
        timeout = agent_transport.AgentReplyTimeout("did not answer")
        with mock.patch.object(registry, "call", side_effect=timeout) as ws, mock.patch.object(SSHRunner, "run", return_value=ok) as ssh:
            self.assertIs(reader.run("read one"), ok)
            self.assertIs(transport.chat_reader().run("read two"), ok)
            self.assertEqual(ws.call_count, 1)
            with self.assertRaises(agent_transport.AgentReplyTimeout):
                transport.run("ordinary operation")
            self.assertEqual(ssh.call_count, 2)
            registry.chat_ssh_until(host["id"], set_until=0)
            ws.side_effect = None
            ws.return_value = {"ok":True, "results":[_ok(b"via ws")]}
            self.assertEqual(reader.run("read three").stdout, b"via ws")
            self.assertEqual(ssh.call_count, 2)
        for config in (dict(host, host_key=""), dict(host, jump_chain=[{"host_key":""}])):
            runner = agent_transport.AgentTransport(config, registry)
            self.assertIs(runner.chat_reader(), runner)

    def test_chat_metadata_requires_exact_id_without_listing_the_host(self):
        host_id = "a"*16
        runner = SSHRunner({"id":host_id})
        line = remote_hosts.FIELD_SEPARATOR.join(["%38","s:0.0","s","0","w","0","kimi","t","/tmp","1","80","24"])
        ok = subprocess.CompletedProcess([], 0, stdout=line.encode(), stderr=b"")
        with mock.patch.object(runner, "run", return_value=ok) as run:
            self.assertEqual(runner.chat_pane("%38")["provider"], "kimi")
            self.assertIn("display-message -p -t %38", run.call_args.args[0])
            # ps rides the same round trip but only runs when the command
            # field names no known agent; kimi is a known prefix.
            self.assertIn("kimi*|", run.call_args.args[0])
            self.assertEqual(run.call_count, 1)
            with self.assertRaises(KeyError):
                runner.chat_pane("%1")
            with self.assertRaises(ValueError):
                runner.chat_pane("bad")
            self.assertEqual(run.call_count, 2)

    def test_chat_metadata_shell_wrapped_agent_resolves_in_one_round_trip(self):
        runner = SSHRunner({"id": "a" * 16})
        fields = ["%38", "s:0.0", "s", "0", "w", "0", "zsh", "t", "/tmp",
                  "1", "80", "24", "1700000000", "4242", "", "my name", "", "", ""]
        line = remote_hosts.FIELD_SEPARATOR.join(fields)
        payload = (line + "\n\n" + remote_hosts.PROCESS_TABLE_MARK +
                   "\n4242 1 -zsh\n4243 4242 claude --resume abc\n9999 1 /usr/libexec/other\n")
        ok = subprocess.CompletedProcess([], 0, stdout=payload.encode(), stderr=b"")
        with mock.patch.object(runner, "run", return_value=ok) as run:
            pane = runner.chat_pane("%38")
        self.assertEqual(run.call_count, 1, "provider lookup must not cost a second round trip")
        self.assertEqual(pane["provider"], "claude")
        self.assertEqual(pane["custom_name"], "my name")
        self.assertEqual(pane["pane_pid"], "4242")


class AgentTransportTests(unittest.TestCase, _UvicornServer):
    """End to end against the real app, served on a real socket."""

    def setUp(self):
        self.tmux = FakeTmux()
        self.store = FakeRemoteStore()
        self.app = create_app(
            self.tmux, password=PASSWORD, session_secret="agent-test-secret",
            terminal_factory=FakeTerminalFactory(), share_db=":memory:",
            home_db=":memory:", remote_store=self.store,
            remote_runner_factory=FakeSSHRunner,
            plugin_state=str(Path(tempfile.mkdtemp()) / "plugins.json"))
        self.client = TestClient(self.app)
        self.client.post("/login", data={"password": PASSWORD}, follow_redirects=False)
        self.host = self.store.add_host(
            name="agent-host", hostname="10.0.0.9", port=22, username="ubuntu",
            auth_type="agent", credential="", host_key="", fingerprint="",
            transport="agent")
        self.host_id = self.host["id"]
        self.host2 = self.store.add_host(
            name="second", hostname="10.0.0.10", port=22, username="ubuntu",
            auth_type="agent", credential="", host_key="", fingerprint="")
        self.plugin = self.app.state.plugins.loaded["agent"]
        self.registry = self.plugin.registry
        # The tests pretend this host's Tailscale IPv4 is fixed, so install
        # and token issue always resolve a tailnet address; the no-tailnet
        # tests unset it (and mock discovery) per test.
        self.plugin.tailscale_ip = "100.64.0.5"
        self._hello_timeout = self.plugin.hello_timeout
        self._agents = []
        FakeSSHRunner.run_calls.clear()
        FakeSSHRunner.upload_calls.clear()
        self._start_server(self.app)

    def tearDown(self):
        for agent in self._agents:
            agent.stop()
        self.plugin.hello_timeout = self._hello_timeout
        self._stop_server()
        remote_hosts._TMUX_BIN_CACHE.clear()
        remote_hosts._TMUX_BIN_FAILED.clear()
        FakeSSHRunner.run_calls.clear()
        FakeSSHRunner.upload_calls.clear()

    # -- helpers -----------------------------------------------------------
    def _issue_token(self, host_id=None):
        response = self.client.post("/api/hosts/%s/agent-token" % (host_id or self.host_id))
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()["token"]

    def _connect_agent(self, token=None, **kwargs):
        agent = FakeAgent(self.ws_url, token or self._issue_token(), **kwargs)
        agent.start()
        self._agents.append(agent)
        return agent

    def _wait_online(self, host_id, online, timeout=5):
        deadline = time.time() + timeout
        while time.time() < deadline:
            if self.registry.is_online(host_id) == online:
                return True
            time.sleep(0.05)
        return self.registry.is_online(host_id) == online

    def _transport(self, host=None):
        host = host or self.store.get_host(self.host_id, include_credential=True)
        return agent_transport.AgentTransport(host, self.registry)

    # -- plugin surface ------------------------------------------------------
    def test_plugin_is_listed_enabled_and_first_party(self):
        rows = {row["name"]: row for row in self.client.get("/api/plugins").json()["plugins"]}
        self.assertIn("agent", rows)
        self.assertTrue(rows["agent"]["enabled"])
        self.assertTrue(rows["agent"]["first_party"])
        self.assertEqual(rows["agent"]["error"], "")

    def test_runner_factory_returns_ssh_for_ssh_hosts_and_agent_for_agent_hosts(self):
        ssh_host = self.store.get_host(self.host2["id"])
        agent_host = self.store.get_host(self.host_id)
        self.assertIsInstance(self.plugin.runner_factory(ssh_host), SSHRunner)
        self.assertNotIsInstance(self.plugin.runner_factory(ssh_host),
                                 agent_transport.AgentTransport)
        self.assertIsInstance(self.plugin.runner_factory(agent_host),
                              agent_transport.AgentTransport)

    # -- tokens ---------------------------------------------------------------
    def test_token_http_issue_verify_rotate_revoke(self):
        first = self._issue_token()
        self.assertEqual(self.store.verify_agent_token(first), self.host_id)
        second = self._issue_token()
        self.assertNotEqual(first, second)
        self.assertIsNone(self.store.verify_agent_token(first))
        self.assertEqual(self.store.verify_agent_token(second), self.host_id)
        response = self.client.delete("/api/hosts/%s/agent-token" % self.host_id)
        self.assertEqual(response.status_code, 200, response.text)
        self.assertIsNone(self.store.verify_agent_token(second))

    def test_token_issue_logs_never_contain_the_plaintext_token(self):
        with self.assertLogs(level="INFO") as captured:
            token = self._issue_token()
        self.assertNotIn(token, "\n".join(captured.output))
        # ...and the stored value is a hash, not the token itself
        self.assertNotIn(token, self.store.agent_tokens[self.host_id]["token_hash"])

    def test_token_endpoints_need_a_host_and_a_login(self):
        self.assertEqual(
            self.client.post("/api/hosts/0000000000000000/agent-token").status_code, 404)
        anonymous = TestClient(self.app)
        self.assertEqual(
            anonymous.post("/api/hosts/%s/agent-token" % self.host_id).status_code, 401)

    # -- the websocket handshake ----------------------------------------------
    def test_ws_welcome_registers_the_host(self):
        agent = self._connect_agent()
        self.assertEqual(agent.welcome["host_id"], self.host_id)
        self.assertEqual(agent.welcome["host_name"], "agent-host")
        self.assertTrue(self.registry.is_online(self.host_id))
        status = self.client.get("/api/hosts/%s/agent-status" % self.host_id).json()
        self.assertEqual(status["transport"], "agent")
        self.assertTrue(status["agent_online"])
        self.assertIsNotNone(status["agent_last_seen"])

    def test_ws_wrong_token_gets_4403(self):
        async def _bad():
            async with websockets.connect(self.ws_url, open_timeout=5) as ws:
                await ws.send(json.dumps({"type": "hello", "token": "wrong",
                                          "agent": {}}))
                try:
                    await ws.recv()
                except websockets.exceptions.ConnectionClosed as exc:
                    return _close_code(exc)
                return None

        self.assertEqual(_run(_bad()), 4403)
        self.assertFalse(self.registry.is_online(self.host_id))

    def test_ws_no_hello_disconnects_quickly(self):
        self.plugin.hello_timeout = 0.5

        async def _silent():
            async with websockets.connect(self.ws_url, open_timeout=5) as ws:
                try:
                    await ws.recv()
                except websockets.exceptions.ConnectionClosed as exc:
                    return _close_code(exc)
                return None

        started = time.time()
        self.assertEqual(_run(_silent()), 4408)
        self.assertLess(time.time() - started, 5)

    def test_a_token_for_one_host_cannot_register_another(self):
        token = self._issue_token(self.host_id)
        agent = self._connect_agent(token=token)
        self.assertEqual(agent.welcome["host_id"], self.host_id)
        self.assertTrue(self.registry.is_online(self.host_id))
        self.assertFalse(self.registry.is_online(self.host2["id"]))

    def test_revoke_disconnects_the_live_agent(self):
        token = self._issue_token()
        agent = self._connect_agent(token=token)
        self.assertTrue(self._wait_online(self.host_id, True))
        response = self.client.delete("/api/hosts/%s/agent-token" % self.host_id)
        self.assertEqual(response.status_code, 200, response.text)
        self.assertTrue(agent.closed.wait(timeout=5), "revoke did not close the agent socket")
        self.assertTrue(self._wait_online(self.host_id, False))

    # -- operations through the agent -----------------------------------------
    @unittest.skipUnless(sys.platform.startswith("linux"), "foreground identity uses procfs")
    def test_menu_worker_reads_and_positions_over_one_ws_request_each(self):
        import os
        import pty
        from types import SimpleNamespace
        from plugins.agent.agent import run_exec
        from tests.test_terminal_selection import question
        import terminal_selection

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            # The worker reads the foreground group from the real pane owner.
            # Give its synthetic screen a private controlling terminal as well.
            master, slave = pty.openpty()
            self.addCleanup(os.close, master)
            self.addCleanup(os.close, slave)
            proc = subprocess.Popen(["/bin/sh", "-c", 'exec <"$1"; echo ready; exec sleep 60',
                                     "fixture", os.ttyname(slave)], start_new_session=True, stdout=subprocess.PIPE)
            self.addCleanup(proc.wait)
            self.addCleanup(proc.terminate)
            self.addCleanup(proc.stdout.close)
            self.assertEqual(proc.stdout.readline(), b"ready\n")
            pid = str(proc.pid)
            for selected in (0, 1):
                (root / f"frame{selected}").write_text(question(selected).replace("%4 123 ", "%4 "+pid+" "))
            wrapper = root / "tmux-fixture"
            wrapper.write_text("#!/usr/bin/env python3\n"
                "from pathlib import Path\nimport sys\n"
                "root=Path(__file__).parent\n"
                "if sys.argv[1]=='display-message':\n"
                "    sys.stdout.write((root/('frame1' if (root/'moved').exists() else 'frame0')).read_text())\n"
                "elif sys.argv[1]=='if-shell' and sys.argv[-2]=='send-keys -t %4 Down':\n"
                "    (root/'moved').touch()\n"
                "else: sys.exit(2)\n")
            wrapper.chmod(0o700)

            def execute(op):
                command = "env HOME=" + shlex.quote(directory) + " " + op["command"]
                return run_exec(dict(op, command=command), SimpleNamespace(path=str(wrapper)))

            agent = self._connect_agent(exec_handler=execute)
            runner = self._transport()
            first = runner.inspect_position("%4", pid, "kimi")
            result = runner.position_menu("%4", pid, "kimi", first["navigation"]["state"],
                                          1, None, terminal_selection.digest("one browser click"))
            self.assertEqual((first["selected"], result["selected"]), (0, 1))
            self.assertEqual(len(agent.received), 2)
            self.assertTrue(all(len(batch["ops"]) == 1 for batch in agent.received))
            self.assertTrue((root/"moved").exists())

    def test_exec_round_trip_and_a_two_op_batch(self):
        agent = self._connect_agent()
        self.assertEqual(agent.welcome["host_id"], self.host_id)
        result = self._transport().run("printf hello", timeout=5)
        self.assertEqual(result.returncode, 0)
        self.assertEqual(result.stdout, b"out:printf hello")
        self.assertEqual(result.stderr, b"")
        self.assertEqual(agent.received[-1]["ops"][0]["op"], "exec")
        packet = self.registry.call(
            self.host_id,
            [{"op": "exec", "command": "one"}, {"op": "exec", "command": "two"}],
            timeout=5)
        self.assertTrue(packet["ok"])
        self.assertEqual(
            [base64.b64decode(item["stdout_b64"]) for item in packet["results"]],
            [b"out:one", b"out:two"])

    # -- batched calls (one agent round trip for several ops) ----------------

    def test_run_many_sends_one_batch_for_many_commands(self):
        agent = self._connect_agent()
        before = len(agent.received)
        results = self._transport().run_many(
            ["printf a", "printf b", "printf c"], timeout=5)
        self.assertEqual([r.stdout for r in results],
                         [b"out:printf a", b"out:printf b", b"out:printf c"])
        self.assertTrue(all(r.returncode == 0 for r in results))
        packets = agent.received[before:]
        self.assertEqual(len(packets), 1)
        self.assertEqual(len(packets[0]["ops"]), 3)
        self.assertTrue(all(op["op"] == "exec" for op in packets[0]["ops"]))

    def test_run_many_one_failed_op_does_not_break_the_others(self):
        def handler(op):
            if op["command"] == "boom":
                return {"ok": False, "error": "boom failed"}
            return _ok(("out:" + op["command"]).encode())

        agent = self._connect_agent(exec_handler=handler)
        before = len(agent.received)
        results = self._transport().run_many(
            ["printf a", "boom", "printf c"], timeout=5)
        self.assertEqual(results[0].stdout, b"out:printf a")
        self.assertEqual(results[0].returncode, 0)
        self.assertEqual(results[1].returncode, 1)
        self.assertIn("boom failed", results[1].stderr.decode())
        self.assertEqual(results[2].stdout, b"out:printf c")
        self.assertEqual(results[2].returncode, 0)
        self.assertEqual(len(agent.received[before:]), 1)

    def test_run_many_falls_back_to_ssh_when_agent_unavailable(self):
        calls = []

        def fake_ssh_run(self, remote_command, *, input_bytes=None, timeout=15,
                         resolve_tmux=True):
            calls.append(remote_command)
            return subprocess.CompletedProcess(args=remote_command, returncode=0,
                                               stdout=b"via-ssh", stderr=b"")

        with mock.patch.object(SSHRunner, "run", fake_ssh_run):
            results = self._transport().run_many(["echo a", "echo b"], timeout=5)
        self.assertEqual([r.stdout for r in results], [b"via-ssh", b"via-ssh"])
        self.assertEqual(calls, ["echo a", "echo b"])
        self.assertEqual(self.registry.status(self.host_id)["last_transport"], "ssh")

    def test_run_many_timeout_propagates_without_ssh_fallback(self):
        self._connect_agent(silent=True)
        self.assertTrue(self._wait_online(self.host_id, True))

        def boom(self, *args, **kwargs):
            raise AssertionError("a timeout must never fall back to SSH")

        started = time.time()
        with mock.patch.object(SSHRunner, "run", boom):
            with self.assertRaises(RuntimeError):
                self._transport().run_many(["echo hi"], timeout=2)
        self.assertLess(time.time() - started, 10)

    def test_capture_with_pane_batches_list_and_capture(self):
        agent = self._connect_agent()
        before = len(agent.received)
        pane, content = self._transport().capture_with_pane("%9")
        self.assertEqual(pane["pane_id"], "%9")
        self.assertIn("old output", content)
        packets = agent.received[before:]
        self.assertEqual(len(packets), 1)
        ops = packets[0]["ops"]
        self.assertEqual(len(ops), 2)
        self.assertIn("list-panes", ops[0]["command"])
        self.assertIn("capture-pane -p -J -e -t %9 -S -500", ops[1]["command"])

    def test_capture_with_pane_missing_pane_raises_keyerror(self):
        def handler(op):
            if "list-panes" in op["command"]:
                return _ok(b"\n__TMUXWEB_PROCESS_TABLE__\n")
            return _ok(b"")

        self._connect_agent(exec_handler=handler)
        with self.assertRaises(KeyError):
            self._transport().capture_with_pane("%9")

    def test_capture_with_pane_failed_capture_raises(self):
        fields = ["%9", "remote:0.0", "remote", "0", "agent", "0", "claude",
                  "Remote Claude", "/srv/work", "1", "100", "30", "0", "1234"]

        def handler(op):
            if "list-panes" in op["command"]:
                return _ok(("<::>".join(fields)
                            + "\n__TMUXWEB_PROCESS_TABLE__\n").encode())
            if "capture-pane" in op["command"]:
                return {"ok": True, "stdout_b64": "",
                        "stderr_b64": base64.b64encode(b"can't find pane").decode(),
                        "returncode": 1}
            return _ok(b"")

        self._connect_agent(exec_handler=handler)
        with self.assertRaises(RuntimeError):
            self._transport().capture_with_pane("%9")

    # -- sweep batch (capture_many + status_many in one agent round trip) -----

    def test_capture_and_status_many_sends_one_batch(self):
        # %9 carries a decision line (busy + outstanding call), %10 a plain
        # 2-token verdict: the 3rd token must survive the batch, and a pane
        # without one decides False (fail closed).
        def handler(op):
            if "TMUXWEB_STATUS_ONLY" in op["command"]:
                return _ok(b"\x1f%9 busy yes\n\x1f%10 idle\n")
            return _sweep_exec(op)

        agent = self._connect_agent(exec_handler=handler)
        before = len(agent.received)
        captures, statuses, decisions = self._transport().capture_and_status_many(
            ["%9", "%10"], status_ids=["%9", "%10"])
        self.assertEqual(captures, {"%9": "screen nine", "%10": "screen ten\n"})
        self.assertEqual(statuses, {"%9": "busy", "%10": "idle"})
        self.assertEqual(decisions, {"%9": True, "%10": False})
        packets = agent.received[before:]
        self.assertEqual(len(packets), 1)
        ops = packets[0]["ops"]
        self.assertEqual(len(ops), 2)
        self.assertIn("capture-pane", ops[0]["command"])
        self.assertIn("TMUXWEB_STATUS_ONLY", ops[1]["command"])

    def test_capture_and_status_many_no_status_ids_sends_one_op(self):
        agent = self._connect_agent(exec_handler=_sweep_exec)
        before = len(agent.received)
        captures, statuses, decisions = self._transport().capture_and_status_many(["%9", "%10"])
        self.assertEqual(captures, {"%9": "screen nine", "%10": "screen ten\n"})
        self.assertEqual(statuses, {})
        self.assertEqual(decisions, {})
        packets = agent.received[before:]
        self.assertEqual(len(packets), 1)
        self.assertEqual(len(packets[0]["ops"]), 1)

    def test_capture_and_status_many_failed_capture_raises(self):
        def handler(op):
            if "capture-pane" in op["command"]:
                return {"ok": False, "error": "tmux died"}
            return _ok(b"\x1f%9 busy\n")

        self._connect_agent(exec_handler=handler)
        with self.assertRaises(RuntimeError):
            self._transport().capture_and_status_many(["%9"], status_ids=["%9"])

    def test_capture_and_status_many_falls_back_to_ssh_when_agent_unavailable(self):
        calls = []

        def fake_ssh_run(self, remote_command, *, input_bytes=None, timeout=15,
                         resolve_tmux=True):
            calls.append(remote_command)
            return subprocess.CompletedProcess(args=remote_command, returncode=0,
                                               stdout=b"via-ssh", stderr=b"")

        with mock.patch.object(SSHRunner, "run", fake_ssh_run):
            captures, statuses, decisions = self._transport().capture_and_status_many(
                ["%9"], status_ids=["%9"])
        self.assertEqual((captures, statuses, decisions), ({}, {}, {}))
        self.assertEqual(len(calls), 2)
        self.assertIn("capture-pane", calls[0])
        self.assertIn("TMUXWEB_STATUS_ONLY", calls[1])
        self.assertEqual(self.registry.status(self.host_id)["last_transport"], "ssh")

    def test_capture_and_status_many_splits_status_into_chunks(self):
        """17 status panes must not pay the per-pane loop serially in one op.

        One batch still (one round trip), but the status script is split
        into parallel ops so the batch no longer waits on a single serial
        loop: 1 capture op + up to 4 status ops, verdicts merged.
        """
        import re

        def handler(op):
            command = op["command"]
            listed = re.search(r"for pane in ([^;]+);", command).group(1)
            panes = re.findall(r"%\d+", listed)
            if "TMUXWEB_STATUS_ONLY" in command:
                lines = "".join("\x1f%s idle\n" % pane for pane in panes)
                return _ok(lines.encode())
            if "capture-pane" in command:
                lines = "".join("\x1e%s\nscreen %s\n" % (pane, pane) for pane in panes)
                return _ok(lines.encode())
            return _ok(b"")

        agent = self._connect_agent(exec_handler=handler)
        ids = ["%%%d" % i for i in range(1, 18)]
        before = len(agent.received)
        captures, statuses, decisions = self._transport().capture_and_status_many(
            ids, status_ids=ids)
        self.assertEqual(len(captures), 17)
        self.assertEqual(len(statuses), 17)
        self.assertTrue(all(state == "idle" for state in statuses.values()))
        # fake status lines carry no decision token: every pane decides False
        self.assertEqual(decisions, {pane: False for pane in ids})
        packets = agent.received[before:]
        self.assertEqual(len(packets), 1)  # still one round trip
        ops = packets[0]["ops"]
        status_ops = [op for op in ops if "TMUXWEB_STATUS_ONLY" in op["command"]]
        self.assertEqual(len(ops), 1 + len(status_ops))
        self.assertGreater(len(status_ops), 1)  # chunked, not one serial loop
        self.assertLessEqual(len(status_ops), 4)
        asked = []
        for op in status_ops:
            listed = re.search(r"for pane in ([^;]+);", op["command"]).group(1)
            asked.extend(re.findall(r"%\d+", listed))
        self.assertEqual(sorted(asked), sorted(ids))  # every pane asked exactly once

    def test_capture_and_status_many_keeps_other_status_chunks_when_one_fails(self):
        """A dead status chunk must not lose the verdicts the other chunks got."""
        import re

        def handler(op):
            command = op["command"]
            listed = re.search(r"for pane in ([^;]+);", command).group(1)
            panes = re.findall(r"%\d+", listed)
            if "TMUXWEB_STATUS_ONLY" in command:
                if "%1" in panes:
                    return {"ok": False, "error": "tmux died"}
                lines = "".join("\x1f%s busy\n" % pane for pane in panes)
                return _ok(lines.encode())
            if "capture-pane" in command:
                lines = "".join("\x1e%s\nscreen %s\n" % (pane, pane) for pane in panes)
                return _ok(lines.encode())
            return _ok(b"")

        agent = self._connect_agent(exec_handler=handler)
        ids = ["%%%d" % i for i in range(1, 18)]
        captures, statuses, decisions = self._transport().capture_and_status_many(
            ids, status_ids=ids)
        self.assertEqual(len(captures), 17)  # capture survives a dead status chunk
        self.assertEqual(len(statuses), 12)  # chunk 0 holds %1..%5
        self.assertEqual(decisions, {pane: False for pane in statuses})
        self.assertNotIn("%1", statuses)
        self.assertEqual(statuses["%17"], "busy")

    def test_capture_many_sends_one_batch_for_many_panes(self):
        # capture_many is a single script, so N panes cost one agent
        # round trip — pin it, so a future refactor cannot silently
        # turn it back into one call per pane.
        agent = self._connect_agent(exec_handler=_sweep_exec)
        before = len(agent.received)
        result = self._transport().capture_many(["%9", "%10"], 40)
        self.assertEqual(result, {"%9": "screen nine", "%10": "screen ten\n"})
        packets = agent.received[before:]
        self.assertEqual(len(packets), 1)
        self.assertEqual(len(packets[0]["ops"]), 1)
        self.assertIn("capture-pane", packets[0]["ops"][0]["command"])

    def test_list_capture_send_go_through_the_agent(self):
        agent = self._connect_agent()
        transport = self._transport()
        panes = transport.list_panes()
        self.assertEqual(len(panes), 1)
        self.assertEqual(panes[0]["pane_id"], "%9")
        self.assertEqual(panes[0]["session"], "remote")
        self.assertEqual(panes[0]["command"], "claude")
        self.assertIn("old output", transport.capture("%9"))
        self.assertTrue(transport.send("%9", "hello agent world", submit=True))
        pasted = [op for packet in agent.received for op in packet["ops"]
                  if "load-buffer" in op["command"]]
        self.assertEqual(len(pasted), 1)
        self.assertEqual(base64.b64decode(pasted[0]["input_b64"]), b"hello agent world")
        self.assertTrue(any("send-keys" in op["command"] and "C-m" in op["command"]
                            for packet in agent.received for op in packet["ops"]))

    def test_stream_file_reads_in_blocks_through_the_agent(self):
        agent = self._connect_agent()
        data = bytes(range(256)) * 10000          # 2.56 MB, so three 1 MB blocks
        agent.files["/home/fake/big.bin"] = data
        chunks = list(self._transport().stream_file("/home/fake/big.bin", 10 * 1024 * 1024))
        self.assertEqual(b"".join(chunks), data)
        dd_calls = [op["command"] for packet in agent.received for op in packet["ops"]
                    if op["command"].startswith("dd if=")]
        self.assertEqual(len(dd_calls), 3)
        with self.assertRaises(RuntimeError):
            list(self._transport().stream_file("/home/fake/nope.bin", 1024))

    # -- fallback and reconnect -----------------------------------------------
    def test_fallback_to_ssh_after_the_agent_disconnects(self):
        agent = self._connect_agent()
        self.assertTrue(self._wait_online(self.host_id, True))
        with mock.patch.object(agent_transport.SSHRunner, "ping") as ssh_ping:
            self._transport().ping()
            ssh_ping.assert_not_called()
            agent.stop()
            self.assertTrue(self._wait_online(self.host_id, False))
            self._transport().ping(timeout=2)
            ssh_ping.assert_called_once_with(timeout=2)
        calls = []

        def fake_ssh_run(self, remote_command, *, input_bytes=None, timeout=15,
                         resolve_tmux=True):
            calls.append(remote_command)
            return subprocess.CompletedProcess(args=remote_command, returncode=0,
                                               stdout=b"via-ssh", stderr=b"")

        with mock.patch.object(SSHRunner, "run", fake_ssh_run):
            result = self._transport().run("echo hi", timeout=5)
        self.assertEqual(result.stdout, b"via-ssh")
        self.assertEqual(calls, ["echo hi"])
        status = self.registry.status(self.host_id)
        self.assertFalse(status["agent_online"])
        self.assertEqual(status["last_transport"], "ssh")

    def test_agent_transport_without_an_agent_falls_back_to_ssh_at_once(self):
        calls = []

        def fake_ssh_run(self, remote_command, *, input_bytes=None, timeout=15,
                         resolve_tmux=True):
            calls.append(remote_command)
            return subprocess.CompletedProcess(args=remote_command, returncode=0,
                                               stdout=b"via-ssh", stderr=b"")

        with mock.patch.object(SSHRunner, "run", fake_ssh_run):
            result = self._transport().run("echo hi", timeout=5)
        self.assertEqual(result.stdout, b"via-ssh")
        self.assertEqual(calls, ["echo hi"])
        self.assertEqual(self.registry.status(self.host_id)["last_transport"], "ssh")

    def test_reconnect_restores_the_agent_transport(self):
        agent = self._connect_agent()
        transport = self._transport()
        self.assertEqual(transport.run("echo one", timeout=5).stdout, b"out:echo one")
        agent.stop()
        self.assertTrue(self._wait_online(self.host_id, False))
        second = self._connect_agent()
        self.assertEqual(transport.run("echo two", timeout=5).stdout, b"out:echo two")
        self.assertTrue(second.received)

    def test_a_silent_agent_times_out_without_falling_back(self):
        self._connect_agent(silent=True)
        self.assertTrue(self._wait_online(self.host_id, True))

        def boom(self, *args, **kwargs):
            raise AssertionError("a timeout must never fall back to SSH")

        started = time.time()
        with mock.patch.object(SSHRunner, "run", boom):
            with self.assertRaises(RuntimeError):
                self._transport().run("echo hi", timeout=2)
        self.assertLess(time.time() - started, 10)

    # -- one-click install ------------------------------------------------------
    def test_install_pushes_the_program_and_the_token_only_as_stdin(self):
        issued = {}
        original_issue = self.store.issue_agent_token

        def spy(host_id):
            token = original_issue(host_id)
            issued["token"] = token
            return token

        module = sys.modules["tmuxweb_plugin_agent"]
        original_factory = module._ssh_runner_factory
        FakeSSHRunner.run_calls.clear()
        FakeSSHRunner.upload_calls.clear()
        try:
            module._ssh_runner_factory = FakeSSHRunner
            with mock.patch.object(self.store, "issue_agent_token", spy):
                response = self.client.post("/api/hosts/%s/agent-install" % self.host_id)
        finally:
            module._ssh_runner_factory = original_factory
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.json(), {"status": "installed", "transport": "agent"})
        token = issued["token"]
        commands = [command for command, _ in FakeSSHRunner.run_calls]
        inputs = [data for _, data in FakeSSHRunner.run_calls]
        self.assertIn(token.encode(), inputs)                    # token went in as stdin
        self.assertFalse(any(token in command for command in commands))
        self.assertFalse(any(token.encode() in data
                              for _, data in FakeSSHRunner.upload_calls))
        self.assertTrue(any("ws://100.64.0.5:8787/ws/agent" in command for command in commands))
        self.assertFalse(any("testserver" in command for command in commands))
        self.assertFalse(any("wss://" in command for command in commands))
        self.assertTrue(any("install" in command and "--token-file" in command
                            for command in commands))
        self.assertEqual(FakeSSHRunner.upload_calls[0][0],
                         "/home/fake/.tmuxweb-agent/agent.py")
        self.assertEqual(FakeSSHRunner.upload_calls[0][1],
                         (AGENT_DIR / "agent.py").read_bytes())
        self.assertEqual(self.store.get_host(self.host_id)["transport"], "agent")

    def test_install_failure_leaves_the_transport_alone(self):
        class FailingSSHRunner:
            def __init__(self, host):
                self.host = host

            def run(self, remote_command, *, input_bytes=None, timeout=15,
                    resolve_tmux=True):
                return subprocess.CompletedProcess(
                    args=remote_command, returncode=0, stdout=b"/home/fake", stderr=b"")

            def upload_file(self, path, data):
                raise RuntimeError("disk full")

        module = sys.modules["tmuxweb_plugin_agent"]
        original_factory = module._ssh_runner_factory
        try:
            module._ssh_runner_factory = FailingSSHRunner
            response = self.client.post("/api/hosts/%s/agent-install" % self.host2["id"])
        finally:
            module._ssh_runner_factory = original_factory
        self.assertEqual(response.status_code, 503, response.text)
        # the host stays on ssh: a failed install never flips the transport
        self.assertEqual(self.store.get_host(self.host2["id"])["transport"], "ssh")

    # -- tailnet-only policy ---------------------------------------------------
    def _plugin_module(self):
        return sys.modules["tmuxweb_plugin_agent"]

    def test_peer_allowed_matrix(self):
        module = self._plugin_module()
        allowed = [
            "100.64.0.5", "100.64.0.1", "100.127.255.255",  # tailnet CIDR
            "127.0.0.1", "127.9.8.7", "::1",                   # loopback
            "::ffff:100.64.0.5",                             # mapped tailnet
        ]
        for host in allowed:
            self.assertTrue(module._peer_allowed(host), host)
        denied = [
            "8.8.8.8", "1.1.1.1",                               # public
            "192.168.1.5", "10.0.0.8", "172.16.0.1",            # private LAN, not tailnet
            "100.128.0.1",                                      # just outside 100.64/10
            "::ffff:8.8.8.8",                                   # mapped public
            None, "", "testclient", "console.example.com",           # unparseable
        ]
        for host in denied:
            self.assertFalse(module._peer_allowed(host), host)

    def test_peer_allowed_custom_cidr_and_invalid_cidr(self):
        module = self._plugin_module()
        self.assertTrue(module._peer_allowed("10.0.0.8", "10.0.0.0/8"))
        self.assertFalse(module._peer_allowed("100.64.0.5", "10.0.0.0/8"))
        # junk CIDR falls back to the Tailscale default instead of denying all
        self.assertTrue(module._peer_allowed("100.64.0.5", "not-a-cidr"))
        self.assertFalse(module._peer_allowed("8.8.8.8", "not-a-cidr"))

    def test_tailscale_ipv4_override_and_discovery(self):
        module = self._plugin_module()
        self.assertEqual(module._tailscale_ipv4("100.64.0.5"), "100.64.0.5")
        with self.assertRaises(ValueError):
            module._tailscale_ipv4("192.168.1.5")     # LAN, not tailnet
        with self.assertRaises(ValueError):
            module._tailscale_ipv4("not-an-ip")
        with self.assertRaises(ValueError):
            module._tailscale_ipv4("8.8.8.8")         # public, not tailnet
        with mock.patch.object(module.subprocess, "run") as run:
            run.return_value = subprocess.CompletedProcess(
                args=["tailscale", "ip", "-4"], returncode=0,
                stdout="100.64.0.9\n", stderr="")
            self.assertEqual(module._tailscale_ipv4(), "100.64.0.9")
        with mock.patch.object(module.subprocess, "run",
                               side_effect=FileNotFoundError("no tailscale")):
            self.assertIsNone(module._tailscale_ipv4())

    def test_token_response_carries_tailnet_urls(self):
        response = self.client.post("/api/hosts/%s/agent-token" % self.host_id)
        self.assertEqual(response.status_code, 200, response.text)
        body = response.json()
        self.assertEqual(body["server"], "ws://100.64.0.5:8787/ws/agent")
        self.assertEqual(body["program_url"],
                         "http://100.64.0.5:8787/agent/agent.py")
        self.assertNotIn("testserver", response.text)
        self.assertNotIn("wss://", response.text)

    def test_token_issue_fails_without_tailnet_and_keeps_old_token(self):
        module = self._plugin_module()
        old_token = self._issue_token()
        with mock.patch.object(module, "_tailscale_ipv4", return_value=None):
            response = self.client.post("/api/hosts/%s/agent-token" % self.host_id)
        self.assertEqual(response.status_code, 503, response.text)
        self.assertIn("Tailscale", response.json()["detail"])
        # the failed issue did not rotate the old token away
        agent = self._connect_agent(token=old_token)
        self.assertEqual(agent.welcome["host_id"], self.host_id)

    def test_install_fails_without_tailnet(self):
        module = self._plugin_module()
        with mock.patch.object(module, "_tailscale_ipv4", return_value=None):
            with mock.patch.object(
                    module, "_ssh_runner_factory",
                    side_effect=AssertionError("install must fail before SSH")):
                response = self.client.post("/api/hosts/%s/agent-install" % self.host_id)
        self.assertEqual(response.status_code, 503, response.text)
        self.assertIn("Tailscale", response.json()["detail"])
        self.assertEqual(self.store.get_host(self.host_id)["transport"], "agent")

    def test_non_tailnet_peer_gets_4403(self):
        # TestClient's peer is "testclient", not an IP: unparseable, denied.
        with self.assertRaises(WebSocketDisconnect) as caught:
            with self.client.websocket_connect("/ws/agent"):
                pass
        self.assertEqual(caught.exception.code, 4403)

    # -- host endpoints and the public program -----------------------------------
    def test_hosts_endpoints_carry_the_transport_field(self):
        payload = {"name": "plain", "hostname": "10.0.0.20", "port": 22,
                   "username": "u", "auth_type": "agent", "credential": "",
                   "host_key": "", "fingerprint": "", "verify": False}
        created = self.client.post("/api/remote-hosts", json=payload)
        self.assertEqual(created.status_code, 201, created.text)
        self.assertEqual(created.json()["transport"], "ssh")     # omitted means ssh
        host_id = created.json()["id"]
        bad = self.client.post("/api/remote-hosts",
                               json={**payload, "transport": "pigeon"})
        self.assertEqual(bad.status_code, 422)
        updated = self.client.put("/api/remote-hosts/%s" % host_id,
                                  json={"transport": "agent", "verify": False})
        self.assertEqual(updated.status_code, 200, updated.text)
        self.assertEqual(updated.json()["transport"], "agent")
        bad_put = self.client.put("/api/remote-hosts/%s" % host_id,
                                  json={"transport": "pigeon"})
        self.assertEqual(bad_put.status_code, 422)
        rows = {row["id"]: row
                for row in self.client.get("/api/remote-hosts").json()["hosts"]}
        self.assertEqual(rows[host_id]["transport"], "agent")
        self.assertFalse(rows[host_id]["agent_online"])
        self.assertIsNone(rows[host_id]["agent_last_seen"])
        self.assertIsNone(rows[host_id]["last_transport"])
        self.assertIsNone(rows[host_id]["last_transport_at"])

    def test_agent_program_is_public_but_never_cached(self):
        anonymous = TestClient(self.app)
        response = anonymous.get("/agent/agent.py")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.headers.get("cache-control"), "no-store")
        self.assertTrue(len(response.text) > 100)
        original = self.plugin.agent_file
        try:
            self.plugin.agent_file = Path(tempfile.mkdtemp()) / "missing.py"
            self.assertEqual(anonymous.get("/agent/agent.py").status_code, 404)
        finally:
            self.plugin.agent_file = original


class AgentSequencingTests(unittest.TestCase, _UvicornServer):
    """Protocol 1.2.0 end to end: seq, ack, cursor resume, 4409, gaps.

    Reuses the AgentTransportTests fixture (real app on a real socket,
    FakeAgent as the counterparty).
    """

    setUp = AgentTransportTests.setUp
    tearDown = AgentTransportTests.tearDown
    # Helpers live on AgentTransportTests; bind them here without
    # inheriting the class (inheriting would re-run all its tests).
    _issue_token = AgentTransportTests._issue_token
    _connect_agent = AgentTransportTests._connect_agent
    _wait_online = AgentTransportTests._wait_online
    _transport = AgentTransportTests._transport

    def _wait_acks(self, agent, wanted, timeout=5):
        deadline = time.time() + timeout
        while time.time() < deadline:
            if agent.acks == wanted:
                return True
            time.sleep(0.05)
        return agent.acks == wanted

    def _hello_with_version(self, version):
        """One raw hello; returns the close code, or the welcome dict."""
        agent_field = {} if version is None else {"version": version}

        async def _go():
            async with websockets.connect(self.ws_url, open_timeout=5) as ws:
                await ws.send(json.dumps({
                    "type": "hello", "token": self._issue_token(),
                    "agent": agent_field}))
                try:
                    message = await asyncio.wait_for(ws.recv(), timeout=5)
                except websockets.exceptions.ConnectionClosed as exc:
                    return _close_code(exc)
                return json.loads(message)

        return _run(_go())

    def test_welcome_carries_protocol_and_next_seq(self):
        agent = self._connect_agent()
        self.assertEqual(agent.welcome["protocol"], "1.2.0")
        self.assertEqual(agent.welcome["next_seq"], 1)
        self.assertEqual(self.registry.status(self.host_id)["agent_version"],
                         "1.2.0")
        self.assertIsNone(self.registry.status(self.host_id)["agent_seq_gap"])
        self._transport().run("printf hello", timeout=5)
        agent.stop()
        self.assertTrue(self._wait_online(self.host_id, False))
        # The next connection resumes the numbering where it left off.
        second = self._connect_agent()
        self.assertEqual(second.welcome["next_seq"], 2)

    def test_requests_carry_increasing_sequences_and_replies_are_acked(self):
        agent = self._connect_agent()
        self._transport().run("printf one", timeout=5)
        self._transport().run("printf two", timeout=5)
        self.assertEqual([packet["seq"] for packet in agent.received], [1, 2])
        self.assertTrue(self._wait_acks(agent, [1, 2]),
                        "server did not ack both replies: %r" % (agent.acks,))

    def test_old_agent_versions_get_4409(self):
        for old in ("1.1.0", "1.0.0", "0.9", "x"):
            self.assertEqual(self._hello_with_version(old), 4409, old)
        self.assertEqual(self._hello_with_version(None), 4409)
        self.assertFalse(self.registry.is_online(self.host_id))
        for ok_version in ("1.2.0", "1.2", "1.3.0", "2.0.0"):
            welcome = self._hello_with_version(ok_version)
            self.assertIsInstance(welcome, dict, ok_version)
            self.assertEqual(welcome["protocol"], "1.2.0", ok_version)

    def test_silent_batch_then_reconnect_records_a_sequence_gap(self):
        silent = self._connect_agent(silent=True)
        self.assertTrue(self._wait_online(self.host_id, True))
        # Seq 1 goes out and is never answered: the caller times out
        # (the agent is alive, so this is a timeout, not a fallback).
        with self.assertRaises(RuntimeError):
            self.registry.call(
                self.host_id, [{"op": "exec", "command": "echo hi"}],
                timeout=2)
        silent.stop()
        self.assertTrue(self._wait_online(self.host_id, False))
        # The agent reconnects having completed nothing: the gap is
        # recorded (completed through 0, sent through 1) and visible
        # in the host status.
        resumed = self._connect_agent(cursor=0)
        self.assertTrue(self._wait_online(self.host_id, True))
        gap = self.registry.status(self.host_id)["agent_seq_gap"]
        self.assertEqual(gap["completed_through"], 0)
        self.assertEqual(gap["sent_through"], 1)
        self.assertIsNotNone(gap["at"])
        # Seq 2 runs fine on the resumed connection.
        result = self._transport().run("printf after", timeout=5)
        self.assertEqual(result.stdout, b"out:printf after")
        resumed.stop()
        self.assertTrue(self._wait_online(self.host_id, False))
        # A reconnect that reports cursor 2 (both batches acked) is a
        # clean resume: the gap clears.
        clean = self._connect_agent(cursor=2)
        self.assertTrue(self._wait_online(self.host_id, True))
        self.assertIsNone(self.registry.status(self.host_id)["agent_seq_gap"])
        self.assertEqual(clean.welcome["next_seq"], 3)

    def test_sequence_gap_reply_falls_back_to_ssh(self):
        def _gap(data):
            return {"id": data.get("id"), "seq": data.get("seq"),
                    "ok": False, "code": "sequence_gap",
                    "error": "expected seq 1, got 3"}

        self._connect_agent(reply_fn=_gap)
        calls = []

        def fake_ssh_run(self, remote_command, *, input_bytes=None, timeout=15,
                         resolve_tmux=True):
            calls.append(remote_command)
            return subprocess.CompletedProcess(args=remote_command, returncode=0,
                                               stdout=b"via-ssh", stderr=b"")

        with mock.patch.object(SSHRunner, "run", fake_ssh_run):
            result = self._transport().run("echo hi", timeout=5)
        # The op provably never ran on the agent, so SSH fallback is
        # safe — and it happened, instead of a timeout error.
        self.assertEqual(result.stdout, b"via-ssh")
        self.assertEqual(calls, ["echo hi"])
        self.assertEqual(self.registry.status(self.host_id)["last_transport"],
                         "ssh")


class AgentCaptureEndpointTests(unittest.TestCase, _UvicornServer):
    """GET /api/panes/{id}/capture costs one agent round trip (list + capture).

    Unlike AgentTransportTests this app keeps the default runner factory,
    so the agent plugin's factory hands the endpoint a real AgentTransport.
    """

    def setUp(self):
        self.tmux = FakeTmux()
        self.store = FakeRemoteStore()
        self.app = create_app(
            self.tmux, password=PASSWORD, session_secret="test-secret",
            terminal_factory=FakeTerminalFactory(), share_db=":memory:",
            home_db=":memory:", remote_store=self.store,
            plugin_state=str(Path(tempfile.mkdtemp()) / "plugins.json"))
        self.client = TestClient(self.app)
        self.client.post("/login", data={"password": PASSWORD}, follow_redirects=False)
        self.host = self.store.add_host(
            name="agent-host", hostname="10.0.0.9", port=22, username="ubuntu",
            auth_type="agent", credential="", host_key="", fingerprint="",
            transport="agent")
        self.host_id = self.host["id"]
        self.plugin = self.app.state.plugins.loaded["agent"]
        self.registry = self.plugin.registry
        self.plugin.tailscale_ip = "100.64.0.5"
        self._agents = []
        self._start_server(self.app)

    def tearDown(self):
        for agent in self._agents:
            agent.stop()
        self._stop_server()
        remote_hosts._TMUX_BIN_CACHE.clear()
        remote_hosts._TMUX_BIN_FAILED.clear()

    def _connect_agent(self, **kwargs):
        token = self.client.post(
            "/api/hosts/%s/agent-token" % self.host_id).json()["token"]
        agent = FakeAgent(self.ws_url, token, **kwargs)
        agent.start()
        self._agents.append(agent)
        return agent

    def test_chat_transcript_and_preview_share_live_lookup_and_recover_from_ws_timeout(self):
        import httpx
        self.store.update_host(self.host_id, host_key="pinned")
        base = "/api/panes/" + self.host_id + "~%2538"
        line = remote_hosts.FIELD_SEPARATOR.join(["%38","s:0.0","s","0","w","0","kimi","t","/tmp","1","80","24"])
        probes = []

        def ssh(runner, command, **kwargs):
            if "display-message -p -t %38" in command:
                probes.append(command)
                time.sleep(0.1)
                output = line
            elif "capture-pane" in command:
                output = "live preview"
            else:
                self.fail("unexpected command in chat preview")
            return subprocess.CompletedProcess([], 0, stdout=output.encode(), stderr=b"")

        async def read():
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=self.app),
                    base_url="http://testserver", cookies=self.client.cookies) as client:
                return await asyncio.gather(client.get(base+"/transcript"), client.get(base+"/tail"))

        sample = {"session_id":"fixture", "provider":"kimi", "messages":[{"id":"1","role":"user","text":"fixture"}]}
        with mock.patch.object(self.registry, "call", side_effect=agent_transport.AgentReplyTimeout("timed out")) as ws, \
                mock.patch.object(SSHRunner, "run", ssh), mock.patch.object(SSHRunner, "transcript", return_value=sample):
            transcript, preview = asyncio.run(read())
        self.assertEqual(transcript.status_code, 200, transcript.text)
        self.assertEqual(transcript.json()["session_id"], "fixture")
        self.assertEqual(preview.status_code, 200, preview.text)
        self.assertEqual(preview.json()["text"], "live preview")
        self.assertEqual(len(probes), 1)
        self.assertEqual(ws.call_count, 1)

    def test_capture_endpoint_uses_one_agent_round_trip(self):
        agent = self._connect_agent()
        response = self.client.get("/api/panes/%s~%%259/capture" % self.host_id)
        self.assertEqual(response.status_code, 200, response.text)
        self.assertIn("old output", response.json()["content"])
        self.assertEqual(len(agent.received), 1)
        self.assertEqual(len(agent.received[0]["ops"]), 2)

    def test_capture_endpoint_missing_pane_is_404(self):
        # %8, not %99: the fake list only has %9, and TestClient decodes
        # %25 twice, so a two-digit pane id would arrive mangled (%99 ->
        # the byte 0x99) instead of as a pane id at all.
        agent = self._connect_agent()
        response = self.client.get("/api/panes/%s~%%258/capture" % self.host_id)
        self.assertEqual(response.status_code, 404, response.text)
        self.assertEqual(len(agent.received), 1)
        self.assertEqual(len(agent.received[0]["ops"]), 2)


if __name__ == "__main__":
    unittest.main()
