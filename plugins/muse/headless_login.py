"""Headless Muse login sessions: identifier + one-time code.

The owner starts a login from the account settings; the server
spawns ``clients/muse-link/headless/login-worker.mjs`` (vendored
Playwright core, clean Chromium profile, egress via the same
``_headless_proxy`` route account sends use), the worker drives the
muse.ai sign-in flow, and the only thing the client is asked for
mid-flight is the one-time code the user received.  On success the
worker returns the session export on stdout and the plugin stores
it through the encrypted account store (create with
``source="headless_login"``, or patch the named account in place
for a re-login).  This replaces neither import nor the optional
noVNC browser login; it is the no-browser path.

Secret hygiene, same rules as the Noise worker: the identifier and
codes travel on the worker's stdin only -- never argv, never logs,
never audit, never disk, never a response.  The session registry
below deliberately has no field for either.  Worker stderr is
discarded (Playwright errors can echo page/input content).

One login at a time (a Chromium per login, and one code prompt to
keep straight): starting a new one cancels the previous, mirroring
BrowserLoginManager.  Finished sessions stay readable for a while
so a polling client sees the terminal state.
"""

import asyncio
from contextlib import suppress
import glob
import json
import os
from pathlib import Path
import re
import secrets
import shutil
import time
from urllib.parse import urlsplit

from plugins.muse.accounts import AccountError, validate_credential

SESSION_TTL_S = 10 * 60          # active login hard cap
FINISHED_KEEP_S = 10 * 60        # terminal tombstone readability
MAX_SESSIONS = 16
DEFAULT_TIMEOUT_MS = 300_000     # worker/core deadline (incl. OTP wait)
OTP_RE = re.compile(r"[A-Za-z0-9]{4,12}")
TERMINAL = ("done", "error", "cancelled")

# Worker stage -> client-facing detail (progress label only).
STAGE_DETAIL = {
    "browser-launched": "浏览器已启动",
    "open-login": "正在打开 Muse 登录页",
    "identifier": "正在填写账号",
    "identifier-filled": "正在提交账号",
    "identifier-submitted": "已提交，等待验证码步骤",
    "identifier-after-restart": "登录页重启，重新填写账号",
    "identifier-resubmitted-after-restart": "已重新提交账号",
    "waiting-code": "等待验证码",
    "code-required": "请输入验证码",
    "code-filled": "正在提交验证码",
    "code-submit-result": "验证码已提交",
    "code-auth-result": "正在确认登录结果",
    "export": "登录成功，正在导出会话",
    "session-context-ready": "会话已导出",
    "complete": "完成",
}


class HeadlessLoginError(RuntimeError):
    def __init__(self, status, detail):
        super().__init__(detail)
        self.status = status
        self.detail = detail


def _playwright_cache_dirs(env=None):
    env = os.environ if env is None else env
    dirs = []
    configured = env.get("PLAYWRIGHT_BROWSERS_PATH")
    if configured:
        dirs.append(Path(configured))
    home = Path(env.get("HOME") or Path.home())
    dirs.append(home / ".cache" / "ms-playwright")
    dirs.append(home / "Library" / "Caches" / "ms-playwright")
    return dirs


def find_chrome_path(configured=None, env=None):
    """Chromium executable for the login worker, or None.

    Order: explicit plugin config (``headless_login_chrome_path``),
    env (``MUSE_HEADLESS_CHROME_PATH`` / ``CHROME_PATH``), the
    Playwright browser cache (newest revision first, full Chromium
    before headless shell -- the login flow wants a real browser
    build), then a system Chrome/Chromium on PATH.  A configured
    path that does not exist is returned as-is so the failure names
    what the operator set instead of silently picking another.
    """
    env = os.environ if env is None else env
    for candidate in (configured, env.get("MUSE_HEADLESS_CHROME_PATH"),
                      env.get("CHROME_PATH")):
        if isinstance(candidate, str) and candidate.strip():
            return candidate.strip()
    patterns = (
        "chromium-*/chrome-linux64/chrome",
        "chromium-*/chrome-linux/chrome",
        "chromium-*/chrome-mac/Chromium.app/Contents/MacOS/Chromium",
        "chromium_headless_shell-*/chrome-headless-shell-linux64/"
        "chrome-headless-shell",
        "chromium_headless_shell-*/chrome-linux/headless_shell",
    )
    for base in _playwright_cache_dirs(env):
        for pattern in patterns:
            hits = sorted(glob.glob(str(base / pattern)), reverse=True)
            for hit in hits:
                if os.path.isfile(hit) and os.access(hit, os.X_OK):
                    return hit
    for name in ("google-chrome", "google-chrome-stable", "chromium",
                 "chromium-browser"):
        found = shutil.which(name)
        if found:
            return found
    return None


def validate_login_credential(credential):
    """Session export -> storable credential, or raise AccountError.

    Beyond the account store's own checks, a headless-login export
    must carry the full gateway context the Noise core needs
    (gatewayUrl on *.metaaivm.com, vmId, nodeId) and the muse.ai
    session cookie -- anything less would store an account that can
    never connect, so it fails the login instead.
    """
    credential = validate_credential(credential)
    gateway = credential.get("gateway") \
        if isinstance(credential.get("gateway"), dict) else {}
    gateway_url = credential.get("gatewayUrl") \
        or gateway.get("gatewayUrl") or ""
    host = (urlsplit(str(gateway_url)).hostname or "").lower()
    if not host.endswith(".metaaivm.com"):
        raise AccountError(
            422, "登录导出的 gateway 域名不在白名单: %s" % (host or "缺失"))
    if not (credential.get("vmId") or gateway.get("vmId")):
        raise AccountError(422, "登录导出缺 vmId")
    if not credential.get("nodeId"):
        raise AccountError(422, "登录导出缺 nodeId")
    cookies = credential.get("cookies") or []
    if not any(isinstance(c, dict) and c.get("name") == "hatch_sess"
               and c.get("value") for c in cookies):
        raise AccountError(422, "登录导出缺 muse.ai 会话 cookie")
    return credential


class HeadlessLoginManager:
    """Login session registry + worker process owner.

    ``on_done(session, credential)`` persists the account and
    returns its public row; ``on_event(action, session, detail)``
    audits.  Both are plugin callbacks so this module stays free of
    account/audit policy.  ``worker_cmd`` is a callable returning
    the argv list (or None when node/the worker is missing).
    """

    def __init__(self, *, worker_cmd, proxy_for, chrome_path,
                 on_done, on_event, timeout_ms=DEFAULT_TIMEOUT_MS,
                 now=time.time):
        self._worker_cmd = worker_cmd
        self._proxy_for = proxy_for
        self._chrome_path = chrome_path
        self._on_done = on_done
        self._on_event = on_event
        self.timeout_ms = timeout_ms
        self._now = now
        self.sessions = {}       # id -> session dict (no secrets)
        self._active_id = None

    # -- public shape ---------------------------------------------------
    @staticmethod
    def public(session):
        return {
            "id": session["id"],
            "session_id": session["id"],
            "state": session["state"],
            "status": session["state"],
            "stage": session.get("stage"),
            "detail": session.get("detail") or "",
            "attempt": session.get("attempt") or 0,
            "name": session.get("name") or "",
            "account_id": session.get("account_id"),
            "muse_id": session.get("muse_id"),
            "relogin": bool(session.get("relogin")),
            "account": session.get("account"),
            "error": session.get("error"),
            "created_at": session["created_at"],
            "expires_at": session["expires_at"],
        }

    def get(self, session_id):
        self._prune()
        session = self.sessions.get(session_id)
        return self.public(session) if session else None

    # -- lifecycle --------------------------------------------------------
    async def start(self, *, name, identifier, account_id, relogin,
                    muse_id=None):
        cmd = self._worker_cmd()
        if not cmd:
            raise HeadlessLoginError(
                501, "headless 登录 worker 不可用（node 或 "
                     "clients/muse-link/headless/login-worker.mjs 缺失）")
        chrome_path = self._chrome_path()
        if not chrome_path:
            raise HeadlessLoginError(
                501, "未找到 Chromium（Playwright 缓存为空且无系统 "
                     "Chrome；可配置 headless_login_chrome_path）")
        await self._cancel_active("被新的登录取代")
        now = self._now()
        session = {
            "id": secrets.token_hex(8),
            "state": "starting",
            "stage": "launch",
            "detail": "正在启动登录",
            "attempt": 0,
            "name": str(name or "")[:120],
            # Owner asked account info to show the email in full;
            # only an email-shaped identifier is kept, phone is not.
            "email": identifier.strip()
                     if "@" in identifier and "." in identifier
                     and not any(c.isspace() for c in identifier)
                     else None,
            "account_id": account_id,
            "relogin": bool(relogin),
            "muse_id": muse_id,
            "account": None,
            "error": None,
            "created_at": now,
            "expires_at": now + SESSION_TTL_S,
            "proc": None,
            "task": None,
        }
        self.sessions[session["id"]] = session
        self._active_id = session["id"]
        self._prune()
        request = {
            "type": "start",
            "identifier": identifier,
            "account_id": account_id,
            "proxy": self._proxy_for(account_id if relogin else None),
            "chrome_path": chrome_path,
            "timeout_ms": self.timeout_ms,
        }
        try:
            proc = await asyncio.create_subprocess_exec(
                *cmd, stdin=asyncio.subprocess.PIPE,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.DEVNULL,
                limit=4 * 1024 * 1024)
        except OSError as exc:
            self._finish(session, "error", detail="登录 worker 启动失败",
                         error={"code": "worker_missing",
                                "message": type(exc).__name__})
            raise HeadlessLoginError(
                501, "headless 登录 worker 启动失败: %s"
                % type(exc).__name__)
        session["proc"] = proc
        try:
            proc.stdin.write((json.dumps(request) + "\n").encode())
            await proc.stdin.drain()
        except (BrokenPipeError, ConnectionResetError, OSError):
            self._finish(session, "error", detail="登录 worker 立即退出",
                         error={"code": "worker_exited",
                                "message": "worker 启动后立即退出"})
            raise HeadlessLoginError(502, "headless 登录 worker 立即退出")
        # The identifier now lives only inside the worker process.
        session["task"] = asyncio.ensure_future(self._read(session))
        self._on_event("headless_login.started", session, {
            "session": session["id"],
            "account": account_id if relogin else None,
            "relogin": bool(relogin)})
        return self.public(session)

    async def submit_otp(self, session_id, code):
        self._prune()
        session = self.sessions.get(session_id)
        if session is None:
            raise HeadlessLoginError(404, "headless 登录会话不存在或已过期")
        if session["state"] != "need_otp":
            raise HeadlessLoginError(
                409, "当前不在等待验证码（状态: %s）" % session["state"])
        if not isinstance(code, str) or not OTP_RE.fullmatch(code.strip()):
            raise HeadlessLoginError(422, "验证码格式无效")
        proc = session.get("proc")
        if proc is None or proc.returncode is not None:
            raise HeadlessLoginError(409, "登录 worker 已退出")
        try:
            proc.stdin.write((json.dumps(
                {"type": "otp", "code": code.strip()}) + "\n").encode())
            await proc.stdin.drain()
        except (BrokenPipeError, ConnectionResetError, OSError):
            raise HeadlessLoginError(409, "登录 worker 已退出")
        session["state"] = "verifying"
        session["stage"] = "submit-code"
        session["detail"] = "验证码已提交，正在确认"
        return self.public(session)

    async def cancel(self, session_id):
        self._prune()
        session = self.sessions.get(session_id)
        if session is None:
            raise HeadlessLoginError(404, "headless 登录会话不存在或已过期")
        if session["state"] not in TERMINAL:
            await self._terminate(session)
            self._finish(session, "cancelled", detail="已取消")
            self._on_event("headless_login.cancelled", session,
                           {"session": session["id"]})
        return self.public(session)

    # -- worker output ----------------------------------------------------
    async def _read(self, session):
        proc = session["proc"]
        try:
            while True:
                try:
                    line = await asyncio.wait_for(
                        proc.stdout.readline(),
                        timeout=max(1.0, session["expires_at"]
                                    - self._now()))
                except asyncio.TimeoutError:
                    await self._terminate(session)
                    if session["state"] not in TERMINAL:
                        self._finish(
                            session, "error", detail="登录超时",
                            error={"code": "timeout",
                                   "message": "headless 登录超时"})
                        self._on_event("headless_login.failed", session,
                                       {"session": session["id"],
                                        "code": "timeout"})
                    return
                if not line:
                    break
                try:
                    event = json.loads(line.decode("utf-8", "replace"))
                except ValueError:
                    continue
                if not isinstance(event, dict):
                    continue
                if self._handle(session, event):
                    return
            if session["state"] not in TERMINAL:
                self._finish(
                    session, "error", detail="登录 worker 已退出",
                    error={"code": "worker_exited",
                           "message": "worker 退出且未完成登录（rc=%s）"
                                      % proc.returncode})
                self._on_event("headless_login.failed", session,
                               {"session": session["id"],
                                "code": "worker_exited"})
        except asyncio.CancelledError:
            raise
        finally:
            if self._active_id == session["id"] \
                    and session["state"] in TERMINAL:
                self._active_id = None

    def _handle(self, session, event):
        """Apply one worker event; True when the session is terminal."""
        kind = event.get("type")
        if kind == "stage":
            stage = str(event.get("stage") or "")
            session["stage"] = stage or session.get("stage")
            if stage in STAGE_DETAIL:
                session["detail"] = STAGE_DETAIL[stage]
            if isinstance(event.get("attempt"), int):
                session["attempt"] = event["attempt"]
            return False
        if kind == "need_otp":
            attempt = event.get("attempt")
            session["attempt"] = attempt if isinstance(attempt, int) \
                else session.get("attempt", 0) + 1
            session["state"] = "need_otp"
            session["stage"] = "waiting-code"
            session["detail"] = (
                "验证码不正确，请重新输入" if session["attempt"] > 1
                else "请输入验证码")
            return False
        if kind == "done":
            credential = event.get("credential")
            try:
                row = self._on_done(session, credential)
            except Exception as exc:  # AccountError or store failure
                detail = getattr(exc, "detail", None) \
                    or "登录成功但保存账号失败"
                self._finish(session, "error", detail=detail,
                             error={"code": "store_failed",
                                    "message": detail})
                self._on_event("headless_login.failed", session,
                               {"session": session["id"],
                                "code": "store_failed"})
                return True
            session["account"] = row
            session["account_id"] = row["id"]
            self._finish(session, "done", detail="登录完成")
            self._on_event("headless_login.completed", session, {
                "session": session["id"], "account": row["id"],
                "relogin": bool(session.get("relogin")),
                "fingerprint": row.get("fingerprint") or ""})
            return True
        if kind == "error":
            code = str(event.get("code") or "login_failed")[:80]
            message = str(event.get("message") or "登录失败")[:300]
            if event.get("stage"):
                session["stage"] = str(event["stage"])[:60]
            self._finish(session, "error", detail=message,
                         error={"code": code, "message": message})
            self._on_event("headless_login.failed", session,
                           {"session": session["id"], "code": code})
            return True
        return False

    # -- helpers ------------------------------------------------------------
    def _finish(self, session, state, detail, error=None):
        session["state"] = state
        session["detail"] = detail
        session["error"] = error
        session["finished_at"] = self._now()
        if self._active_id == session["id"]:
            self._active_id = None

    async def _terminate(self, session):
        proc = session.get("proc")
        if proc is not None and proc.returncode is None:
            with suppress(Exception):
                proc.stdin.close()
            with suppress(Exception):
                proc.kill()
            with suppress(Exception):
                await asyncio.wait_for(proc.wait(), timeout=5)
        task = session.get("task")
        if task is not None and task is not asyncio.current_task() \
                and not task.done():
            task.cancel()
            with suppress(asyncio.CancelledError):
                await task

    async def _cancel_active(self, detail):
        if not self._active_id:
            return
        session = self.sessions.get(self._active_id)
        if session is None or session["state"] in TERMINAL:
            self._active_id = None
            return
        await self._terminate(session)
        self._finish(session, "cancelled", detail=detail)
        self._on_event("headless_login.cancelled", session,
                       {"session": session["id"], "replaced": True})

    def _prune(self):
        now = self._now()
        for session_id, session in list(self.sessions.items()):
            if session["state"] in TERMINAL:
                finished = session.get("finished_at") \
                    or session["created_at"]
                if now - finished > FINISHED_KEEP_S:
                    del self.sessions[session_id]
        while len(self.sessions) > MAX_SESSIONS:
            oldest = min(self.sessions.values(),
                         key=lambda s: s["created_at"])
            if oldest["state"] not in TERMINAL:
                break
            del self.sessions[oldest["id"]]
