"""Private-socket tmux and authenticated HTTP fixtures for manually started harnesses."""
import json
from pathlib import Path
import shlex
import shutil
import subprocess
import socket
import threading
import time
from urllib.parse import quote

from fastapi.testclient import TestClient

from remote_hosts import SSHRunner
from tests.test_federation import federation_app, make_client, memory_stores
from tests.test_tmux_web import FakeTmux
from tmux_web import TmuxBackend


def wait(read, timeout=15):
    until = time.monotonic() + timeout
    while time.monotonic() < until:
        value = read()
        if value:
            return value
        time.sleep(.1)
    raise AssertionError("timed out waiting for fixture")


class PrivateTerminal:
    def __init__(self, root, env, argv, provider, cols=95, *, worker=False, command_name=None, browser_width=None, federated=False):
        self.env = dict(env)
        self.tmux = [shutil.which("tmux"), "-S", str(root / "fixture.sock"), "-f", "/dev/null"]
        self.app = None
        self.server = self.server_thread = self.listener = None
        self.worker_writes = 0
        self.browser_width = browser_width
        self.browser = None
        self.worker = worker
        self.pane, pid = self.command("new-session", "-dP", "-F", "#{pane_id} #{pane_pid}",
                                      "-x", str(cols), "-y", "40", "-c", str(root), shlex.join(argv)).split()
        try:
            class Backend(FakeTmux):
                _run = staticmethod(self.command)
                capture = TmuxBackend.capture
                capture_ansi = TmuxBackend.capture_ansi

            backend = Backend()
            if worker:
                wrapper = root / "fixture-tmux"
                wrapper.write_text("#!/bin/sh\nexec " + shlex.join(self.tmux) + ' "$@"\n')
                wrapper.chmod(0o700)
                self.env["TMUX_BIN"] = str(wrapper)
                backend.inspect_position = SSHRunner.inspect_position.__get__(backend)
                backend.run = self.worker_run
                backend._position_worker = SSHRunner._position_worker.__get__(backend)
                backend.position_menu = SSHRunner.position_menu.__get__(backend)
            backend.panes[0].update(id=self.pane, pane_id=self.pane, pane_pid=pid, command=command_name or provider, provider=provider)
            nodes, grants = memory_stores()
            self.app = TestClient(federation_app(backend, nodes, grants))
            self.app.post("/login", data={"password":"unit-test-admin-password"}).raise_for_status()
            self.chat_pane = self.pane
            if federated:
                self.serve_child(grants)
            self.base = "/api/panes/" + quote(self.chat_pane, safe="")
        except BaseException:
            self.close()
            raise

    def serve_child(self, grants):
        import uvicorn
        self.app.post("/api/fed/policy", json={"input":True}).raise_for_status()
        token = grants.issue("fixture parent", ["view", "input"], [self.pane], 600)["token"]
        self.listener = socket.socket()
        self.listener.bind(("127.0.0.1", 0))
        self.listener.listen()
        self.server = uvicorn.Server(uvicorn.Config(self.app.app, log_level="error", lifespan="off"))
        self.server_thread = threading.Thread(target=self.server.run, kwargs={"sockets":[self.listener]}, daemon=True)
        self.server_thread.start()
        wait(lambda: self.server.started)
        self.app.close()
        self.app, nodes, _ = make_client()
        self.app.post("/login", data={"password":"unit-test-admin-password"}).raise_for_status()
        nodes.add("fixture", "fixture", f"http://127.0.0.1:{self.listener.getsockname()[1]}", "", token)
        self.chat_pane = nodes.listing()[0]["id"] + "~" + self.pane

    def close(self):
        if self.browser:
            self.browser.close()
        if self.server:
            self.server.should_exit = True
            self.server_thread.join(timeout=5)
            self.listener.close()
        subprocess.run([*self.tmux, "kill-server"], env=self.env, capture_output=True, timeout=5)
        if self.app:
            self.app.close()

    def command(self, *parts, timeout=5):
        return subprocess.check_output([*self.tmux, *parts], text=True, env=self.env, timeout=timeout)

    def worker_run(self, cmd, *, input_bytes, timeout):
        if json.loads(shlex.split(cmd)[-1])["action"] == "position":
            self.worker_writes += 1
        return subprocess.run(["/bin/sh", "-c", cmd], input=input_bytes, capture_output=True,
                              timeout=timeout, env=self.env)

    def screen(self):
        return self.command("capture-pane", "-p", "-t", self.pane)

    def card(self, title):
        def read():
            fragment = self.app.get(self.base + "/tail?color=1").json()
            notice = fragment.get("cursor_menu_notice") or {}
            return notice if notice.get("hint") == title and notice.get("navigation") else None
        try:
            return wait(read)
        except AssertionError as exc:
            raise AssertionError((title, self.screen())) from exc

    def position(self, menu, **intent):
        before = time.monotonic()
        writes = self.worker_writes
        # Older fixtures exercise positioning only, even if the UI now offers submission.
        if self.browser_width and (intent.get("confirm_cache") or not menu["navigation"].get("confirm_cache")):
            from terminal_browser import BrowserPosition
            if self.browser is None:
                self.browser = BrowserPosition(self.app, self.chat_pane, self.browser_width)
            notice = self.browser.apply(menu, intent)
        else:
            nav = menu["navigation"]
            reply = self.app.post(self.base + "/position", json={"snapshot":nav["snapshot"], "state":nav["state"], **intent})
            if not reply.is_success:
                raise AssertionError((reply.status_code, reply.text, self.screen()))
            if intent.get("confirm_cache"):
                assert reply.json()["confirmed"] is True
                notice = reply.json()
            else:
                notice = reply.json()["notice"]
        if self.worker:
            assert self.worker_writes == writes + 1, "direct transport must perform exactly one write"
        print(f"{menu['hint']} {intent} verified in {time.monotonic()-before:.3f}s", flush=True)
        return notice

    def native(self, key):
        self.command("send-keys", "-t", self.pane, key)

    def type_command(self, text):
        self.command("send-keys", "-t", self.pane, "-l", text)
        wait(lambda: text in self.screen())
        time.sleep(.3)
        self.native("Enter")
