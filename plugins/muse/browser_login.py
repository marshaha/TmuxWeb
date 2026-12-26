"""Optional server-side browser login: one-time container + noVNC.

Design (owner-specified): each login runs in a disposable container
(headful Chromium + Xvfb + x11vnc + websockify/noVNC, image in
``browser-login/`` beside this module).  The container reaches the
internet through the host proxy on port 7890
(``host.docker.internal:7890`` by default, plugin config
``browser_login_proxy`` overrides).  Flow: start container -> user
personally logs in over embedded noVNC -> export session cookies
via CDP into the plugin's encrypted account store -> destroy the
container (``docker rm -f``, ``--rm``, no volumes, profile on
tmpfs).  The profile is NEVER persisted: the next account starts a
brand-new container with a clean profile.  Stop/timeout/leave also
destroy it.

Evaluation:

* Resource: idle cost zero; one container (memory/pids capped) only
  while a login is open.  One session at a time.
* Security: OFF by default (``browser_login_enabled``); every
  surface owner-authenticated AND tailnet-only (100.64.0.0/10,
  loopback, or config allowlist; forwarded headers never trusted).
  noVNC/CDP ports publish on host 127.0.0.1 only and are proxied by
  the plugin under a one-time session token.  Container runs
  non-root, cap-drop ALL, no-new-privileges, read-only rootfs with
  tmpfs for profile/tmp.  The user types their password into the
  real Muse login page; the server stores only exported cookies,
  encrypted.  Destroying the container destroys the profile.
* Deployment: robo needs docker or podman and the login image
  built once (``docker build -t tmuxweb-muse-login
  plugins/muse/browser-login``; config ``browser_login_image`` /
  ``browser_login_runtime`` override).  Missing runtime/image is
  reported by name; nothing is auto-installed or auto-built.

Session export reads cookies over CDP (host loopback mapped port)
after the user confirms login.  CDP is spoken with a minimal
hand-rolled WebSocket client (stdlib only, like the daemon's).
"""

import base64
import ipaddress
import json
import os
import secrets
import shutil
import socket
import struct
import subprocess
import threading
import time
import urllib.request
from pathlib import Path

LOGIN_URL = "https://muse.ai/"
SESSION_TTL_S = 15 * 60
DEFAULT_IMAGE = "tmuxweb-muse-login:latest"
DEFAULT_PROXY = "http://host.docker.internal:7890"
CONTAINER_NOVNC_PORT = 6080
CONTAINER_CDP_PORT = 9223  # socat -> Chromium CDP (loopback-only)


def is_tailnet_client(host, allowlist=()):
    """True for loopback / Tailscale CGNAT (100.64.0.0/10) clients.

    ``allowlist`` is operator config (exact IPs or CIDRs) for setups
    where a trusted reverse proxy on the tailnet terminates the
    connection.  Forwarded headers are never trusted here.
    """
    if not host:
        return False
    try:
        ip = ipaddress.ip_address(str(host).strip())
    except ValueError:
        return False
    if ip.is_loopback:
        return True
    if ip in ipaddress.ip_network("100.64.0.0/10"):
        return True
    for entry in allowlist or ():
        try:
            if ip in ipaddress.ip_network(str(entry), strict=False):
                return True
        except ValueError:
            continue
    return False


def _run(argv, timeout=30):
    return subprocess.run(argv, capture_output=True, text=True,
                          timeout=timeout)


def capabilities(runtime=None, image=DEFAULT_IMAGE, run=_run):
    """Container runtime + login image presence, by name."""
    runtime = runtime or shutil.which("docker") \
        or shutil.which("podman")
    missing = []
    if not runtime:
        missing.append("docker/podman")
    else:
        try:
            probe = run([runtime, "image", "inspect", image],
                        timeout=15)
            if probe.returncode != 0:
                missing.append("login image %s (docker build -t %s "
                               "plugins/muse/browser-login)"
                               % (image, image))
        except Exception:
            missing.append("container runtime unreachable")
    return {"available": not missing, "missing": missing,
            "runtime": runtime, "image": image}


class BrowserLoginError(RuntimeError):
    def __init__(self, status, detail):
        super().__init__(detail)
        self.status = status
        self.detail = detail


class BrowserLoginManager:
    """One disposable login container at a time; runner injectable."""

    def __init__(self, data_dir=None, now=time.time, caps_fn=None,
                 run=_run, image=DEFAULT_IMAGE, runtime=None,
                 proxy=DEFAULT_PROXY):
        # data_dir kept for call-site compatibility; nothing is
        # persisted there any more (profile dies with the container).
        self.data_dir = Path(data_dir) if data_dir else None
        self._now = now
        self._run = run
        self.image = image
        self.runtime = runtime
        self.proxy = proxy
        self._caps_fn = caps_fn or (
            lambda: capabilities(self.runtime, self.image, self._run))
        self.lock = threading.RLock()
        self.session = None   # dict, see start()

    # -- lifecycle ------------------------------------------------------
    def status(self):
        with self.lock:
            self._expire_locked()
            caps = self._caps_fn()
            session = self.session
            return {
                "available": caps["available"],
                "missing": caps["missing"],
                "active": bool(session),
                "session": self._public(session) if session else None,
            }

    @staticmethod
    def _public(session):
        return {"id": session["id"], "started_at": session["started_at"],
                "expires_at": session["expires_at"],
                "account_name": session.get("account_name") or "",
                "muse_id": session.get("muse_id")}

    def _container_argv(self, runtime, name, login_url):
        proxy = self.proxy or DEFAULT_PROXY
        return [
            runtime, "run", "-d", "--rm",
            "--name", name,
            # Ports publish on host loopback only; the plugin proxies
            # them under owner auth + tailnet + one-time token.
            "-p", "127.0.0.1::%d" % CONTAINER_NOVNC_PORT,
            "-p", "127.0.0.1::%d" % CONTAINER_CDP_PORT,
            # Host proxy on 7890 (egress for the login page).
            "--add-host", "host.docker.internal:host-gateway",
            "-e", "LOGIN_URL=" + login_url,
            "-e", "TZ=America/Los_Angeles",
            "-e", "LANG=en_US.UTF-8",
            "-e", "LC_ALL=en_US.UTF-8",
            "-e", "HTTP_PROXY=" + proxy,
            "-e", "HTTPS_PROXY=" + proxy,
            "-e", "http_proxy=" + proxy,
            "-e", "https_proxy=" + proxy,
            "-e", "NO_PROXY=localhost,127.0.0.1",
            "-e", "no_proxy=localhost,127.0.0.1",
            # Disposable hardening: no volumes at all, profile and
            # scratch on tmpfs, read-only rootfs, capped resources.
            "--read-only",
            "--tmpfs", "/tmp:rw,size=256m",
            "--tmpfs", "/home/chrome:rw,size=512m,uid=1000,gid=1000",
            "--cap-drop", "ALL",
            "--security-opt", "no-new-privileges",
            "--pids-limit", "512",
            "--memory", "1536m",
            "--cpus", "1.5",
            self.image,
        ]

    def _mapped_port(self, runtime, name, container_port):
        result = self._run(
            [runtime, "port", name, "%d/tcp" % container_port],
            timeout=15)
        for line in (result.stdout or "").splitlines():
            host, _, port = line.strip().rpartition(":")
            if host in ("127.0.0.1", "localhost") and port.isdigit():
                return int(port)
        raise BrowserLoginError(
            502, "登录容器端口映射失败（%d）" % container_port)

    def start(self, account_name="", muse_id=None, login_url=LOGIN_URL):
        with self.lock:
            caps = self._caps_fn()
            if not caps["available"]:
                raise BrowserLoginError(
                    501, "服务器浏览器登录缺少组件: "
                    + ", ".join(caps["missing"]))
            # One at a time: the previous container (and its
            # profile) is destroyed before a new one starts.
            self.stop_locked()
            runtime = caps["runtime"]
            name = "tmuxweb-muse-login-" + secrets.token_hex(6)
            result = self._run(
                self._container_argv(runtime, name, login_url),
                timeout=60)
            if result.returncode != 0:
                raise BrowserLoginError(
                    502, "启动登录容器失败: %s"
                    % (result.stderr or result.stdout or "").strip()[:300])
            try:
                ws_port = self._mapped_port(
                    runtime, name, CONTAINER_NOVNC_PORT)
                cdp_port = self._mapped_port(
                    runtime, name, CONTAINER_CDP_PORT)
            except BrowserLoginError:
                self._destroy(runtime, name)
                raise
            now = self._now()
            self.session = {
                "id": secrets.token_hex(8),
                "token": secrets.token_urlsafe(24),
                "container": name, "runtime": runtime,
                "ws_port": ws_port, "cdp_port": cdp_port,
                "started_at": now, "expires_at": now + SESSION_TTL_S,
                "account_name": str(account_name or "")[:120],
                "muse_id": muse_id,
            }
            return {**self._public(self.session),
                    "token": self.session["token"]}

    def _destroy(self, runtime, name):
        # rm -f + --rm: container, writable layer and tmpfs profile
        # all go away.  Nothing to clean on the host.
        try:
            self._run([runtime, "rm", "-f", name], timeout=30)
        except Exception:
            pass

    def stop_locked(self):
        session, self.session = self.session, None
        if session:
            self._destroy(session["runtime"], session["container"])
        return bool(session)

    def stop(self):
        with self.lock:
            return self.stop_locked()

    def _expire_locked(self):
        if self.session and self._now() > self.session["expires_at"]:
            self.stop_locked()

    def session_for(self, session_id, token):
        """The live session iff id+token match and it has not expired."""
        with self.lock:
            self._expire_locked()
            session = self.session
            if not session or session["id"] != session_id:
                return None
            if not token or not secrets.compare_digest(
                    str(token), session["token"]):
                return None
            return session

    # -- session export ---------------------------------------------------
    def export_credential(self, session_id, token):
        """Cookies + web storage via CDP; caller destroys container."""
        session = self.session_for(session_id, token)
        if session is None:
            raise BrowserLoginError(404, "浏览器登录会话不存在或已过期")
        credential = cdp_export(session["cdp_port"])
        if not credential.get("cookies"):
            raise BrowserLoginError(
                409, "还没有可导出的登录会话：请先在浏览器里完成登录，"
                     "再点导出")
        return credential


# -- minimal CDP client (stdlib WebSocket, client-masked frames) ---------

def _ws_connect(url, timeout=10):
    from urllib.parse import urlsplit
    parts = urlsplit(url)
    sock = socket.create_connection((parts.hostname, parts.port),
                                    timeout=timeout)
    key = base64.b64encode(os.urandom(16)).decode()
    path = parts.path + ("?" + parts.query if parts.query else "")
    sock.sendall((
        "GET %s HTTP/1.1\r\nHost: %s:%d\r\nUpgrade: websocket\r\n"
        "Connection: Upgrade\r\nSec-WebSocket-Key: %s\r\n"
        "Sec-WebSocket-Version: 13\r\n\r\n"
        % (path, parts.hostname, parts.port, key)).encode())
    response = b""
    while b"\r\n\r\n" not in response:
        chunk = sock.recv(4096)
        if not chunk:
            raise BrowserLoginError(502, "CDP 连接被关闭")
        response += chunk
    if b" 101" not in response.split(b"\r\n", 1)[0]:
        raise BrowserLoginError(502, "CDP 握手失败")
    return sock


def _ws_send(sock, text):
    payload = text.encode()
    mask = os.urandom(4)
    header = bytearray([0x81])
    if len(payload) < 126:
        header.append(0x80 | len(payload))
    elif len(payload) < 65536:
        header.append(0x80 | 126)
        header += struct.pack(">H", len(payload))
    else:
        header.append(0x80 | 127)
        header += struct.pack(">Q", len(payload))
    masked = bytes(b ^ mask[i % 4] for i, b in enumerate(payload))
    sock.sendall(bytes(header) + mask + masked)


def _ws_recv(sock):
    def read(n):
        data = b""
        while len(data) < n:
            chunk = sock.recv(n - len(data))
            if not chunk:
                raise BrowserLoginError(502, "CDP 连接中断")
            data += chunk
        return data
    while True:
        first, second = read(2)
        opcode = first & 0x0F
        length = second & 0x7F
        if length == 126:
            length = struct.unpack(">H", read(2))[0]
        elif length == 127:
            length = struct.unpack(">Q", read(8))[0]
        if second & 0x80:
            read(4)
        payload = read(length) if length else b""
        if opcode == 1:
            return payload.decode("utf-8", "replace")
        if opcode == 8:
            raise BrowserLoginError(502, "CDP 连接被关闭")
        # ping/binary/continuation of a small reply: keep reading.


def cdp_export(cdp_port, timeout=10):
    """Export cookies + localStorage for the Muse origin via CDP."""
    deadline = time.time() + timeout
    targets = None
    while time.time() < deadline:
        try:
            with urllib.request.urlopen(
                    "http://127.0.0.1:%d/json/list" % cdp_port,
                    timeout=2) as response:
                targets = json.loads(response.read().decode())
            break
        except Exception:
            time.sleep(0.25)
    if not targets:
        raise BrowserLoginError(502, "Chrome 调试端口无响应")
    page = next((t for t in targets if t.get("type") == "page"
                 and t.get("webSocketDebuggerUrl")), None)
    if page is None:
        raise BrowserLoginError(502, "Chrome 里没有可导出的页面")
    sock = _ws_connect(page["webSocketDebuggerUrl"], timeout=timeout)
    counter = [0]

    def call(method, params=None):
        counter[0] += 1
        request_id = counter[0]
        _ws_send(sock, json.dumps({"id": request_id, "method": method,
                                   "params": params or {}}))
        while True:
            message = json.loads(_ws_recv(sock))
            if message.get("id") == request_id:
                if "error" in message:
                    raise BrowserLoginError(
                        502, "CDP %s 失败" % method)
                return message.get("result") or {}

    try:
        cookies = call("Network.getAllCookies").get("cookies") or []
        storage = {}
        evaluated = call("Runtime.evaluate", {
            "expression": "JSON.stringify({local:Object.fromEntries("
                          "Object.entries(localStorage)),"
                          "session:Object.fromEntries("
                          "Object.entries(sessionStorage)),"
                          "href:location.href,ua:navigator.userAgent})",
            "returnByValue": True})
        value = ((evaluated.get("result") or {}).get("value"))
        if isinstance(value, str):
            try:
                storage = json.loads(value)
            except ValueError:
                storage = {}
    finally:
        sock.close()
    return {
        "version": 1,
        "source": "server_browser",
        "origin": storage.get("href") or LOGIN_URL,
        "user_agent": storage.get("ua") or "",
        "cookies": [{
            "name": c.get("name"), "value": c.get("value"),
            "domain": c.get("domain"), "path": c.get("path") or "/",
            "expires": c.get("expires"), "secure": bool(c.get("secure")),
            "httpOnly": bool(c.get("httpOnly")),
            "sameSite": c.get("sameSite"),
        } for c in cookies if c.get("name") and c.get("value")],
        "storage": {"local": storage.get("local") or {},
                    "session": storage.get("session") or {}},
    }
