"""WorkBuddy headless 登录：官方客户端的 state 轮询授权（零浏览器）。

和 Muse 的 headless 登录同形（服务端发起、用户只做一次确认、凭据
自动落盘），但 WorkBuddy 国际版没有个人邮箱 OTP，只有三方授权
（Google/GitHub/X/Apple，Keycloak）——自动化浏览器填 Google 密码会被
拦、passkey 走不了。官方桌面端/CLI 的正式机制是：

  POST /v2/plugin/auth/state?platform=workbuddy-ai   → {state, authUrl}
  用户在自己浏览器打开 authUrl 完成授权（Google 等照常）
  GET  /v2/plugin/auth/token?state=<state>           → pending 11217 /
       {accessToken, refreshToken, expiresIn, domain}（一次性消费）
  POST /v2/plugin/auth/token/refresh                 → 轮换 AT/RT

拿到的 Bearer token 直接调 /console/* REST（网关对 Bearer 走 401
判定而不是 302 到 Keycloak，2026-12-29 实测）；登录完成时先探活
/console/account，探不过就不落盘、不动已有 cookie 登录，并把原因
报给用户。token 存数据目录 token.json（0600、原子写），值绝不进
日志/响应（status 只报过期时间）。refresh token 家族会被多端共享
轮换吊销，所以这里必须是唯一权威副本：只在本插件里刷新，单飞。

cookie 导入仍保留为兜底；有可用 token 时优先 token（可自动刷新），
token 失效/刷新失败时回退 cookie。

并发模型（对照开源 workbuddy2api 的 refresh 做法补齐）：
refresh token 轮换是家族式的——两个进程拿同一旧 RT 并发刷新，后到的
会把整个家族吊销。所以刷新必须三重单飞：进程内锁 + token.json 旁
.lock 文件的跨进程 flock（持锁期间做网络刷新，等待者醒来后回读
磁盘采纳新 token，不再用旧 RT 二次刷新）+ 回读采纳（TokenStore
按 mtime/size 察觉外部写入，缓存不盲信）。auth 路径出站身份对齐
官方桌面端三段式 UA（国际版平台段 `WorkBuddy AI`）与稳定派生的
X-Machine-ID/X-Session-ID；console 网页 REST（wb_http）仍是浏览器
UA，两条面不混。
"""
import contextlib
import hashlib
import json
import os
import secrets
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

try:
    import fcntl
except ImportError:                      # 非 POSIX：退化为进程内锁
    fcntl = None

HOST = "https://www.workbuddy.ai"
# 官方桌面端出站身份（workbuddy2api 对照：client 5.5.4 / CLI 2.137.1，
# 国际版三段式 `WorkBuddy/<v> WorkBuddy AI/<v> CLI/<cli>`；上游会从
# UA 解析客户端版本，浏览器 UA 打 auth 路径是异类指纹）。版本可用
# 环境变量覆盖，官方升版后不用改代码。
CLIENT_VERSION = os.environ.get("TMUXWEB_WORKBUDDY_CLIENT_VERSION", "5.5.4")
CLI_VERSION = os.environ.get("TMUXWEB_WORKBUDDY_CLI_VERSION", "2.137.1")
UA = (f"WorkBuddy/{CLIENT_VERSION} WorkBuddy AI/{CLIENT_VERSION} "
      f"CLI/{CLI_VERSION}")
PENDING_CODE = 11217
LOGIN_TTL_S = 600
POLL_INTERVAL_S = 2.5
REFRESH_MARGIN_S = 600


def _stable_id(user_id, purpose):
    """按 uid 稳定派生 36 hex 设备/会话标识（跨重启恒定、账号间互异）。"""
    return hashlib.sha256(
        f"wb2a:{purpose}:{user_id}".encode()).hexdigest()[:36]


def _client_headers(user_id=""):
    headers = {
        "user-agent": UA,
        "accept": "application/json, text/plain, */*",
        "accept-language": "en-US",
        "origin": HOST,
        "referer": HOST + "/",
        "x-requested-with": "XMLHttpRequest",
        "x-codebuddy-request": "1",
        "x-domain": "www.workbuddy.ai",
        "x-custom-channel-id": "unknown",
    }
    if user_id:
        headers["x-machine-id"] = _stable_id(user_id, "machine")
        headers["x-session-id"] = _stable_id(user_id, "session")
    return headers


class AuthError(RuntimeError):
    def __init__(self, code, message):
        super().__init__(message)
        self.code = code
        self.message = message


def _default_transport(method, url, headers, body, timeout=30):
    req = urllib.request.Request(url, data=body, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return resp.status, resp.read().decode(errors="ignore")
    except urllib.error.HTTPError as exc:
        return exc.code, exc.read().decode(errors="ignore")
    except urllib.error.URLError as exc:
        raise AuthError("network", f"连不上 WorkBuddy：{exc}") from exc


class TokenStore:
    """data_dir/token.json：AT/RT + 过期时间，0600 原子写。

    回读采纳：缓存带文件 stamp（mtime_ns+size），每次 get 先 stat，
    外部进程轮换写入后立刻采纳新 token，不拿旧 RT 去刷新。
    文件锁：locked() 是可重入的跨进程 flock（token.json.lock），
    refresh 全程持锁，等待者醒来回读采纳，不二次刷新。
    """

    def __init__(self, path):
        self.path = Path(path)
        self._lock = threading.Lock()
        self._token = None            # None = 还没读盘
        self._stamp = None
        self._flock_thread_lock = threading.Lock()
        self._flock_mutex = threading.Lock()
        self._flock_owner = None
        self._flock_depth = 0
        self._flock_fd = None

    def _stat_stamp(self):
        try:
            st = self.path.stat()
            return (st.st_mtime_ns, st.st_size)
        except OSError:
            return None

    def _load_locked(self, force=False):
        stamp = self._stat_stamp()
        if not force and self._token is not None and stamp == self._stamp:
            return self._token
        self._stamp = stamp
        try:
            data = json.loads(self.path.read_text())
            self._token = data if isinstance(data, dict) and data.get("access_token") else {}
        except (OSError, ValueError):
            self._token = {}
        return self._token

    def reload(self):
        """强制回读磁盘（持文件锁醒来后采纳外部轮换结果）。"""
        with self._lock:
            token = self._load_locked(force=True)
            return dict(token) if token else None

    @contextlib.contextmanager
    def locked(self):
        ident = threading.get_ident()
        with self._flock_mutex:
            reentrant = self._flock_owner == ident
            if reentrant:
                self._flock_depth += 1
        if not reentrant:
            self._flock_thread_lock.acquire()
            try:
                fd = None
                if fcntl is not None:
                    self.path.parent.mkdir(parents=True, exist_ok=True)
                    fd = os.open(self.path.with_name(self.path.name + ".lock"),
                                 os.O_WRONLY | os.O_CREAT, 0o600)
                    fcntl.flock(fd, fcntl.LOCK_EX)
                with self._flock_mutex:
                    self._flock_owner = ident
                    self._flock_depth = 1
                    self._flock_fd = fd
            except BaseException:
                self._flock_thread_lock.release()
                raise
        try:
            yield
        finally:
            with self._flock_mutex:
                self._flock_depth -= 1
                last = self._flock_depth == 0
                fd = self._flock_fd if last else None
                if last:
                    self._flock_owner = None
                    self._flock_fd = None
            if last:
                if fd is not None:
                    try:
                        fcntl.flock(fd, fcntl.LOCK_UN)
                    finally:
                        os.close(fd)
                self._flock_thread_lock.release()

    def save(self, token):
        with self.locked(), self._lock:
            self._token = dict(token)
            self.path.parent.mkdir(parents=True, exist_ok=True)
            try:
                os.chmod(self.path.parent, 0o700)
            except OSError:
                pass
            payload = json.dumps(self._token, ensure_ascii=False).encode()
            tmp = self.path.with_name(
                self.path.name + f".tmp{os.getpid()}.{threading.get_ident()}")
            fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
            try:
                with os.fdopen(fd, "wb") as out:
                    out.write(payload)
                    out.flush()
                    os.fsync(out.fileno())
                os.replace(tmp, self.path)
                os.chmod(self.path, 0o600)
                self._stamp = self._stat_stamp()
            except BaseException:
                try:
                    tmp.unlink()
                except OSError:
                    pass
                raise

    def get(self):
        with self._lock:
            token = self._load_locked()
            return dict(token) if token else None

    def clear(self):
        with self.locked(), self._lock:
            self._token = {}
            self._stamp = None
            try:
                self.path.unlink()
            except OSError:
                pass

    def status(self):
        token = self.get()
        if not token:
            return {"has_token": False, "token_expires_at": None}
        return {"has_token": True,
                "token_expires_at": int(token.get("expires_at") or 0) or None}


def _parse_token_payload(data, now=None):
    now = time.time() if now is None else now
    access = str(data.get("accessToken") or data.get("access_token") or "")
    if not access:
        return None
    try:
        expires_in = float(data.get("expiresIn") or data.get("expires_in") or 0)
    except (TypeError, ValueError):
        expires_in = 0
    return {
        "access_token": access,
        "refresh_token": str(data.get("refreshToken")
                             or data.get("refresh_token") or ""),
        "expires_at": now + expires_in if expires_in > 0 else 0,
        "domain": str(data.get("domain") or ""),
        "user_id": str(data.get("userId") or data.get("user_id") or ""),
        "obtained_at": now,
    }


class AuthClient:
    """state 申请 / token 轮询 / 刷新 / Bearer 探活。transport 可注入做测试。"""

    def __init__(self, store, transport=None, now=time.time):
        self.store = store
        self._transport = transport or _default_transport
        self._now = now
        self._refresh_lock = threading.Lock()

    def _call(self, method, path, headers=None, payload=None, user_id=""):
        h = _client_headers(user_id)
        h.update(headers or {})
        body = None
        if payload is not None:
            h["content-type"] = "application/json"
            body = json.dumps(payload).encode()
        status, text = self._transport(method, HOST + path, h, body)
        try:
            parsed = json.loads(text)
        except ValueError:
            parsed = {}
        return status, parsed if isinstance(parsed, dict) else {}, text

    def create_state(self):
        status, body, _ = self._call(
            "POST", "/v2/plugin/auth/state?platform=workbuddy-ai", payload={})
        data = body.get("data") or {}
        state, auth_url = data.get("state"), data.get("authUrl")
        if status >= 400 or body.get("code") != 0 or not state or not auth_url:
            raise AuthError("state_failed",
                            f"申请登录 state 失败（HTTP {status}，code={body.get('code')}）")
        # authUrl 只认 workbuddy 域，防服务端/中间人把用户导去别处授权。
        host = (urllib.parse.urlsplit(auth_url).hostname or "").lower()
        if not (host == "workbuddy.ai" or host.endswith(".workbuddy.ai")):
            raise AuthError("state_failed", f"authUrl 域名不在白名单：{host or '缺失'}")
        return str(state), str(auth_url)

    def poll_token(self, state):
        """None = 还在等用户授权；dict = 拿到 token；异常 = 明确失败。"""
        query = urllib.parse.urlencode({"state": state})
        status, body, _ = self._call("GET", f"/v2/plugin/auth/token?{query}")
        if body.get("code") == PENDING_CODE:
            return None
        data = body.get("data") or {}
        token = _parse_token_payload(data, self._now()) if isinstance(data, dict) else None
        if token:
            return token
        raise AuthError("token_failed",
                        f"取 token 失败（HTTP {status}，code={body.get('code')}，"
                        f"{str(body.get('msg') or '')[:120]}）")

    def probe(self, access_token):
        """Bearer 能不能调 console REST。True/False，不抛网络以外的错。"""
        status, body, _ = self._call(
            "GET", "/console/account",
            headers={"authorization": "Bearer " + access_token})
        return status == 200 and body.get("code") in (0, None)

    def refresh(self, token):
        headers = {"authorization": "Bearer " + token["access_token"],
                   "x-auth-refresh-source": "plugin"}
        if token.get("refresh_token"):
            headers["x-refresh-token"] = token["refresh_token"]
        if token.get("user_id"):
            headers["x-user-id"] = token["user_id"]
        status, body, _ = self._call(
            "POST", "/v2/plugin/auth/token/refresh", headers=headers, payload={},
            user_id=token.get("user_id") or "")
        data = body.get("data") or {}
        fresh = _parse_token_payload(data, self._now()) if isinstance(data, dict) else None
        if not fresh:
            raise AuthError("refresh_failed",
                            f"刷新 token 失败（HTTP {status}，code={body.get('code')}）")
        # 服务端没回新 RT 时保留旧的，别把刷新链弄断；没回 expiresIn
        # 时保留旧过期时间（workbuddy2api preserveExpiry），避免每次
        # 调用都触发刷新风暴；domain 同理保留。
        if not fresh["refresh_token"]:
            fresh["refresh_token"] = token.get("refresh_token") or ""
        if not fresh["user_id"]:
            fresh["user_id"] = token.get("user_id") or ""
        if not fresh["expires_at"]:
            fresh["expires_at"] = float(token.get("expires_at") or 0)
        if not fresh["domain"]:
            fresh["domain"] = token.get("domain") or ""
        return fresh

    def bearer_headers(self):
        """可用 Bearer 头；无 token / 过期且刷新失败 → None（回退 cookie）。

        刷新三重单飞：进程内锁 + 跨进程文件锁（持锁做网络刷新）+
        醒来回读采纳。等待者拿到锁后先 reload 磁盘——别的进程已
        轮换好的新 token 直接采纳，绝不用旧 RT 二次刷新吊销家族。
        """
        token = self.store.get()
        if not token:
            return None
        expires_at = float(token.get("expires_at") or 0)
        if expires_at and expires_at - self._now() > REFRESH_MARGIN_S:
            return {"authorization": "Bearer " + token["access_token"]}
        if not token.get("refresh_token"):
            # 没过期时间信息就先用着，401 由上层报未登录；已过期且无 RT 放弃。
            if not expires_at or expires_at > self._now():
                return {"authorization": "Bearer " + token["access_token"]}
            return None
        with self._refresh_lock, self.store.locked():
            token = self.store.reload() or token
            expires_at = float(token.get("expires_at") or 0)
            if expires_at and expires_at - self._now() > REFRESH_MARGIN_S:
                return {"authorization": "Bearer " + token["access_token"]}
            if not token.get("refresh_token"):
                if not expires_at or expires_at > self._now():
                    return {"authorization": "Bearer " + token["access_token"]}
                return None
            try:
                fresh = self.refresh(token)
            except AuthError:
                # 刷新失败也回读一次：外部（旧版/手动）可能已写入
                # 新 token，采纳它而不是直接判死回退 cookie。
                adopted = self.store.reload()
                if (adopted and adopted["access_token"] != token["access_token"]
                        and float(adopted.get("expires_at") or 0) > self._now()):
                    return {"authorization": "Bearer " + adopted["access_token"]}
                if expires_at > self._now():
                    return {"authorization": "Bearer " + token["access_token"]}
                return None
            self.store.save(fresh)
            return {"authorization": "Bearer " + fresh["access_token"]}


class LoginManager:
    """一次 headless 登录会话：申请 state → 后台轮询 → 探活 → 落盘。

    state 值本身是凭据（谁拿到谁能取 token），只存在内存里、绝不进
    响应/日志；对外只给 session id + authUrl。一次只跑一个，新的顶掉旧的。
    """

    def __init__(self, client, on_done=None, poll_interval=POLL_INTERVAL_S,
                 ttl=LOGIN_TTL_S, now=time.time):
        self.client = client
        self._on_done = on_done
        self._poll_interval = poll_interval
        self._ttl = ttl
        self._now = now
        self._lock = threading.Lock()
        self._session = None

    def start(self):
        state, auth_url = self.client.create_state()
        now = self._now()
        session = {
            "id": secrets.token_hex(8),
            "state": "waiting",          # waiting/done/error/cancelled
            "detail": "请在浏览器打开授权链接完成登录，完成后这里自动生效",
            "auth_url": auth_url,
            "error": None,
            "created_at": now,
            "expires_at": now + self._ttl,
            "_state_value": state,
            "_cancel": threading.Event(),
        }
        with self._lock:
            old = self._session
            if old and old["state"] == "waiting":
                old["_cancel"].set()
                old["state"] = "cancelled"
                old["detail"] = "被新的登录取代"
            self._session = session
        threading.Thread(target=self._poll, args=(session,), daemon=True).start()
        return self._public(session)

    def status(self, session_id=None):
        with self._lock:
            session = self._session
            if session is None or (session_id and session["id"] != session_id):
                return None
            return self._public(session)

    def cancel(self, session_id=None):
        with self._lock:
            session = self._session
            if session is None or (session_id and session["id"] != session_id):
                return None
            if session["state"] == "waiting":
                session["_cancel"].set()
                session["state"] = "cancelled"
                session["detail"] = "已取消"
            return self._public(session)

    @staticmethod
    def _public(session):
        return {"id": session["id"], "state": session["state"],
                "detail": session["detail"], "auth_url": session["auth_url"],
                "error": session["error"],
                "created_at": int(session["created_at"]),
                "expires_at": int(session["expires_at"])}

    def _finish(self, session, state, detail, error=None):
        with self._lock:
            if session["state"] != "waiting":
                return
            session["state"] = state
            session["detail"] = detail
            session["error"] = error

    def _poll(self, session):
        while not session["_cancel"].is_set():
            if self._now() > session["expires_at"]:
                self._finish(session, "error", "登录超时，请重新发起",
                             {"code": "timeout", "message": "授权等待超时"})
                return
            try:
                token = self.client.poll_token(session["_state_value"])
            except AuthError as exc:
                if exc.code == "network":
                    session["_cancel"].wait(self._poll_interval)
                    continue
                self._finish(session, "error", exc.message,
                             {"code": exc.code, "message": exc.message})
                return
            if token is None:
                session["_cancel"].wait(self._poll_interval)
                continue
            # 拿到 token 先探活：Bearer 调不通 console 就不落盘，
            # 已有 cookie 登录不受影响，原因明说。
            try:
                ok = self.client.probe(token["access_token"])
            except AuthError:
                ok = False
            if not ok:
                self._finish(
                    session, "error",
                    "已拿到官方 token，但它调不通 WorkBuddy console 接口，"
                    "未保存；请改用导入 cookie 登录",
                    {"code": "bearer_rejected",
                     "message": "Bearer token 未通过 /console/account 探活"})
                return
            self.client.store.save(token)
            self._finish(session, "done", "登录完成，凭据已自动保存并会到期刷新")
            if self._on_done is not None:
                try:
                    self._on_done()
                except Exception:  # noqa: BLE001 —— 回调失败不翻登录结果
                    pass
            return
