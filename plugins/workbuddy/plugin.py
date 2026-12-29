"""WorkBuddy（在线版 workbuddy.ai）插件：纯 headless，进程内运行。

零浏览器、零常驻子进程。任务/对话/模型/附件全部走站内 REST + ACP
（wb_http）；登录态是 headless 授权 token 或用户导入的 cookie，靠
Set-Cookie 合并落盘保鲜。没登录时插件照常加载，status 显示未登录。

多账户：accounts.json 注册表（id/名称/默认账户），每账户独立
token/cookie/模型/Conv/登录会话（默认账户沿用数据目录根部旧文件，
新增账户在 accounts/<id>/），任务注册表全局一份、每行带 account_id
反查归属。主机列表每账户一行 chat host（登录了即使零任务也显示，
同 Muse 账号行），账户名可重命名。

并发形状：同步 HTTP 一律 asyncio.to_thread 丢线程池，不再一把锁串行
全部命令；Conv.prompt 本来就在后台线程；tasks.json 读写加锁+原子写。
"""
import asyncio
import json
import mimetypes
import os
import re
import shutil
import threading
import time
from collections import deque
from concurrent.futures import ThreadPoolExecutor
from contextlib import suppress
from pathlib import Path
from urllib.parse import urlsplit
from uuid import uuid4

from fastapi import HTTPException, Request
from fastapi.responses import JSONResponse, StreamingResponse

from plugin_api import Plugin
from plugins.workbuddy import auth as wb_auth
from plugins.workbuddy import cookies as cookie_store
from plugins.workbuddy import wb_http

DEFAULT_BASE_URL = "https://www.workbuddy.ai/app?locale=zh-CN"
ALLOWED_HOSTS = {"www.workbuddy.ai", "workbuddy.ai", "www.workbuddy.cn", "workbuddy.cn"}
TASK_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,127}")
SAFE_NAME = re.compile(r"[^\w.\- ]+", re.UNICODE)
UNSUPPORTED = "不支持的 WorkBuddy 命令"

# Unified Chat capabilities (15 keys, same shape as dsh/muse rows).
CAPABILITIES = {"terminal": False, "transcript": True, "translate": True,
                "share": False, "handoff_source": False, "handoff_target": False,
                "model_label": True, "model_switch": True, "attachments": True,
                "files": False, "queue": False, "interrupt": True,
                "prompt_card": False, "rename": True, "archive": True}


class ServiceError(RuntimeError):
    def __init__(self, code, message):
        super().__init__(message)
        self.code = code
        self.message = message


def _atomic_write(path, payload):
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + f".tmp{os.getpid()}.{threading.get_ident()}")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    try:
        with os.fdopen(fd, "wb") as out:
            out.write(payload)
            out.flush()
            os.fsync(out.fileno())
        os.replace(tmp, path)
    except BaseException:
        with suppress(OSError):
            tmp.unlink()
        raise


class AccountService:
    """单个 WorkBuddy 账户：独立 cookie/token/模型/Conv/登录会话。
    同步方法，调用方一律 to_thread；内部各自加锁。凭据回调绑本账户
    的 cookie store，A 账户响应下发的 Set-Cookie 绝不合并进 B。"""

    def __init__(self, ctx, manager, account_id, name, data_dir):
        self.ctx = ctx
        self.manager = manager
        self.account_id = account_id
        self.name = name
        self.data_dir = Path(data_dir)
        self.data_dir.mkdir(parents=True, exist_ok=True)
        with suppress(OSError):
            os.chmod(self.data_dir, 0o700)
        extra = ctx.config.get("cookie_domains") or []
        allowed = cookie_store.ALLOWED_DOMAINS + tuple(
            str(d).strip().lower().lstrip(".") for d in extra if str(d).strip())
        self.cookies = cookie_store.CookieStore(self.data_dir / "cookies.json",
                                                allowed_domains=allowed)
        self.auth_client = wb_auth.AuthClient(
            wb_auth.TokenStore(self.data_dir / "token.json"))
        self.login_manager = wb_auth.LoginManager(
            self.auth_client, on_done=self.reset)
        self.convs = {}
        self._conv_locks = {}
        self._convs_lock = threading.Lock()
        self._models = None
        self._models_at = 0.0
        self._models_lock = threading.Lock()
        self.model_name = self._load_model()

    # ---------------------------------------------------------- 基础件
    def _callbacks(self):
        return {"on_set_cookie": self.cookies.merge_set_cookie,
                "on_response": self._log}

    def _log(self, method, path, status):
        self.manager._log(self.account_id, method, path, status)

    def credential_info(self):
        """廉价本地凭据形状（不联网）：主机列表显隐/status 聚合用。"""
        return {**self.cookies.status(), **self.auth_client.store.status()}

    def has_credential(self):
        info = self.credential_info()
        return bool(info.get("has_session") or info.get("has_token"))

    @staticmethod
    def _fail(exc):
        if exc.status in (401, 403):
            return ServiceError("not_logged_in", exc.message)
        return ServiceError("http_error", exc.message)

    def auth_headers(self):
        """登录凭据：headless 登录的 Bearer token 优先（到期自动刷新），
        失效回退导入的 cookie；都没有才报未登录。"""
        bearer = self.auth_client.bearer_headers()
        if bearer:
            return bearer
        try:
            return self.cookies.header()
        except cookie_store.NotLoggedIn as exc:
            raise ServiceError(
                "not_logged_in",
                "WorkBuddy 未登录（或登录已过期），请在设置里点"
                "「Headless 登录」授权，或导入 cookie") from exc

    # 旧名保留：内部变量仍叫 cookie，值可能是 Bearer 头 dict。
    cookie_header = auth_headers

    def start_headless_login(self):
        try:
            return self.login_manager.start()
        except wb_auth.AuthError as exc:
            raise ServiceError(exc.code, exc.message) from exc

    def headless_login_status(self, session_id=None):
        session = self.login_manager.status(session_id or None)
        if session is None:
            raise ServiceError("unknown_login", "没有进行中的 headless 登录")
        return session

    def cancel_headless_login(self, session_id=None):
        session = self.login_manager.cancel(session_id or None)
        if session is None:
            raise ServiceError("unknown_login", "没有进行中的 headless 登录")
        return session

    def reset(self):
        """清 Conv/模型缓存（旧「重启」路由的新语义）；cookie/任务/模型名不动。"""
        with self._convs_lock:
            convs, self.convs = self.convs, {}
        for conv in convs.values():
            conv.closed = True
            for conn in list(getattr(conv, "_idle", [])):
                with suppress(Exception):
                    conn.close()
        with self._models_lock:
            self._models = None
            self._models_at = 0.0

    # ---------------------------------------------------------- 默认模型
    def _load_model(self):
        try:
            saved = (self.data_dir / "model.txt").read_text().strip()
        except OSError:
            saved = ""
        configured = str(self.ctx.config.get("model") or "")
        return saved or (configured.split(" · ")[0].strip() if configured
                         else "Deepseek-V4.1-Flash")

    def _save_model(self, name):
        with suppress(OSError):
            _atomic_write(self.data_dir / "model.txt", name.encode())

    def list_models(self, cookie):
        """模型表缓存 300s（双检锁，慢请求不堵其它命令）。"""
        if self._models and time.time() - self._models_at < 300:
            return self._models
        with self._models_lock:
            if self._models and time.time() - self._models_at < 300:
                return self._models
            try:
                rows = wb_http.list_models(cookie, **self._callbacks())
            except wb_http.HttpError as exc:
                raise self._fail(exc) from exc
            rows = [r for r in rows if r["id"] != "quick-answer"]
            self._models, self._models_at = rows, time.time()
            return rows

    def model_id(self, cookie, name=None):
        want = (name or self.model_name or "").split(" · ")[0].strip()
        for row in self.list_models(cookie):
            if row["name"] == want:
                return row["id"]
        if want:
            raise ServiceError("model_switch_failed", f"模型列表里没有 {want}")
        return "deepseek-v4.1-flash"

    def models(self):
        rows = self.list_models(self.cookie_header())
        names = [{"name": r["name"], "credits": r["credits"], "badge": r["badge"]}
                 for r in rows]
        return {"current": self.model_name, "models": names}

    def set_model(self, want):
        want = str(want or "").split(" · ")[0].strip()
        if not want:
            return {"current": self.model_name}
        rows = self.list_models(self.cookie_header())
        if not any(r["name"] == want for r in rows):
            raise ServiceError("model_switch_failed", f"模型列表里没有 {want}")
        before, self.model_name = self.model_name, want
        self._save_model(want)
        return {"current": want, "previous": before, "model": want}

    # ---------------------------------------------------------- Conv 缓存
    def _conv_lock(self, cid):
        with self._convs_lock:
            return self._conv_locks.setdefault(cid, threading.Lock())

    def cached_conv(self, cid):
        with self._convs_lock:
            conv = self.convs.get(cid)
        return conv if conv is not None and conv.alive() else None

    def is_running(self, cid):
        conv = self.cached_conv(cid)
        return bool(conv and conv.state()[1])

    def conv_for(self, task, cookie=None):
        cid = str(task["id"])
        conv = self.cached_conv(cid)
        if conv is not None:
            return conv
        with self._conv_lock(cid):            # 同一任务只建一条 ACP 连接
            conv = self.cached_conv(cid)
            if conv is not None:
                return conv
            cookie = cookie or self.cookie_header()
            try:
                link, token = wb_http.session_for(cookie, cid, **self._callbacks())
                conv = wb_http.Conv(cid, link, token)
                conv.load()                   # 直接 session/load，省 initialize
                conv.wait_loaded(20)
            except wb_http.HttpError as exc:
                raise self._fail(exc) from exc
            with self._convs_lock:
                self.convs[cid] = conv
            threading.Thread(target=self._warm, args=(conv, cookie), daemon=True).start()
            return conv

    def _warm(self, conv, cookie):
        with suppress(Exception):
            conv.warmup(self.model_id(cookie))

    def conv_state(self, conv, task):
        messages, running = conv.state()
        for row in messages:
            row.pop("id", None)
        raw = "\n\n".join(m["text"] for m in messages)[-60000:]
        return {**task, "account_id": self.account_id,
                "account_name": self.name,
                "messages": messages, "raw_text": raw,
                "running": running, "logged_in": True,
                "send_error": getattr(conv, "send_error", "")}

    # ---------------------------------------------------------- 附件
    def upload_blocks(self, cookie, files):
        """本地附件并发上传到 WorkBuddy COS，返回 resource_link 块。"""
        if not files:
            return []
        items = []
        for path in files:
            file = Path(path)
            if not file.is_file():
                raise ServiceError("attach_failed", f"附件不存在：{path}")
            data = file.read_bytes()
            if len(data) > 100 * 1024 * 1024:
                raise ServiceError("attach_failed", f"附件 {file.name} 超过 100MB")
            mime = mimetypes.guess_type(file.name)[0] or "application/octet-stream"
            items.append((file.name, data, mime))

        def one(item):
            name, data, mime = item
            return wb_http.upload_file(cookie, name, data, mime, **self._callbacks())

        try:
            if len(items) == 1:
                return [one(items[0])]
            with ThreadPoolExecutor(max_workers=min(4, len(items))) as pool:
                return list(pool.map(one, items))
        except wb_http.HttpError as exc:
            raise self._fail(exc) from exc

    def blocks_for(self, cookie, args):
        blocks = list(args.get("blocks") or [])
        files = args.get("files") or []
        if files:
            blocks = blocks + self.upload_blocks(cookie, files)
        return blocks

    # ---------------------------------------------------------- 命令面
    def status(self):
        base_url = self.ctx.config.get("base_url") or DEFAULT_BASE_URL
        parts = urlsplit(base_url)
        if parts.scheme != "https" or parts.hostname not in ALLOWED_HOSTS:
            raise ServiceError("bad_config",
                               f"base_url 只允许 WorkBuddy 域名（{sorted(ALLOWED_HOSTS)}），"
                               f"当前是 {base_url!r}")
        info = {**self.cookies.status(), **self.auth_client.store.status()}
        logged_in, note = False, ""
        if info["has_session"] or info["has_token"]:
            try:
                self.list_models(self.auth_headers())
                logged_in = True
            except ServiceError as exc:
                note = exc.message
                # 网络抖动不等于掉登录：凭据还在就先报已登录+备注，
                # 只有明确 not_logged_in 才翻成未登录。
                logged_in = exc.code != "not_logged_in"
        else:
            note = ("未登录：设置里点「Headless 登录」在浏览器授权一次即可，"
                    "或导入 cookie（Cookie-Editor 导出 workbuddy.ai）")
        return {"logged_in": logged_in, "url": base_url, "model": self.model_name,
                "note": note, "base_url": base_url, "headless": True,
                "account_id": self.account_id, "account_name": self.name,
                "auth_mode": "token" if info["has_token"] else
                             "cookie" if info["has_session"] else None,
                **info}

    def probe(self):
        """真实探活（设置页「检测连接状态」）：清模型缓存后真拉一次
        模型列表，凭据失效/网络错误如实报，不回显凭据。"""
        info = self.credential_info()
        if not (info.get("has_session") or info.get("has_token")):
            return {"ok": False, "state": "未登录",
                    "detail": "还没有登录凭据，请先 Headless 登录或导入 cookie"}
        with self._models_lock:
            self._models = None
            self._models_at = 0.0
        try:
            rows = self.list_models(self.auth_headers())
        except ServiceError as exc:
            return {"ok": False,
                    "state": "登录失效" if exc.code == "not_logged_in"
                             else "连接失败",
                    "detail": exc.message}
        return {"ok": True, "state": "已连接",
                "detail": f"模型 {len(rows)} 个 · 当前 {self.model_name}"}

    def create(self, args, register):
        files = args.get("files") or []
        prompt = args.get("prompt") or ""
        try:
            cookie = self.cookie_header()
            model_id = self.model_id(cookie)
            blocks = self.blocks_for(cookie, args)
            title_src = prompt or (Path(files[0]).name if files else "")
            cid, link, token = wb_http.create_conversation(
                cookie, title_src, model_id, **self._callbacks())
            conv = wb_http.Conv(cid, link, token)
        except wb_http.HttpError as exc:
            raise self._fail(exc) from exc
        with self._convs_lock:
            self.convs[cid] = conv
        threading.Thread(target=self._warm, args=(conv, cookie), daemon=True).start()
        conv.prompt(prompt, model_id, blocks=blocks, wait=False)
        title = (title_src or "附件任务").strip().splitlines()[0][:60]
        task = register(cid, title, self.account_id)
        return {**self.conv_state(conv, task), "model": self.model_name}

    def task(self, task):
        conv = self.cached_conv(task["id"]) or self.conv_for(task)
        return self.conv_state(conv, task)

    def send(self, args, task):
        try:
            cookie = self.cookie_header()
            blocks = self.blocks_for(cookie, args)
            conv = self.conv_for(task, cookie)
            conv.prompt(args.get("prompt", ""), self.model_id(cookie),
                        blocks=blocks, wait=False)
        except wb_http.HttpError as exc:
            raise self._fail(exc) from exc
        self.manager.touch_task(task["id"])
        return {**self.conv_state(conv, task), "model": self.model_name}

    def stop(self, task):
        conv = self.cached_conv(task["id"]) or self.conv_for(task)
        try:
            return {"stopped": bool(conv.cancel())}
        except wb_http.HttpError as exc:
            raise self._fail(exc) from exc

    def import_cookies(self, cookies):
        accepted = self.cookies.import_cookies(cookies)
        if not accepted:
            raise ServiceError("no_cookies",
                               "没有可用的 workbuddy cookie（检查导出的是 workbuddy.ai 域名）")
        self.reset()                          # 新登录态：旧连接/模型缓存作废
        status = self.status()
        return {"imported": accepted, "logged_in": status["logged_in"],
                "url": status["url"], "note": status["note"]}


ACCOUNT_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,63}")


class Service:
    """多账户管理器：accounts.json 注册表 + 全局任务注册表 + netlog。
    路由面旧方法保留（缺省默认账户），任务面按注册表 account_id 路由
    到所属账户，凭据/模型/Conv 永不跨账户。"""

    def __init__(self, ctx):
        self.ctx = ctx
        configured = ctx.config.get("data_dir")
        self.data_dir = Path(configured) if configured else ctx.data_dir
        self.data_dir.mkdir(parents=True, exist_ok=True)
        with suppress(OSError):
            os.chmod(self.data_dir, 0o700)
        self._accounts_lock = threading.Lock()
        self._registry_lock = threading.Lock()
        self._registry = self._load_registry()
        self._netlog = deque(maxlen=300)
        self._netlog_lock = threading.Lock()
        self._account_rows, self._default_id = self._load_accounts()
        self._services = {}
        for row in self._account_rows:
            self._services[row["id"]] = self._make_service(row)

    # ---------------------------------------------------------- 账户注册表
    def _account_dir(self, account_id):
        # 默认账户沿用根部旧文件（token/cookies/tasks/model 原地不动，
        # 利于回滚）；新增账户独立子目录。
        if account_id == "default":
            return self.data_dir
        return self.data_dir / "accounts" / account_id

    def _make_service(self, row):
        return AccountService(self.ctx, self, row["id"], row["name"],
                              self._account_dir(row["id"]))

    def _load_accounts(self):
        try:
            data = json.loads((self.data_dir / "accounts.json").read_text())
            rows = [r for r in data.get("accounts") or []
                    if isinstance(r, dict) and ACCOUNT_ID.fullmatch(str(r.get("id") or ""))]
            default = str(data.get("default_account_id") or "")
        except (OSError, ValueError, AttributeError):
            rows, default = [], ""
        if not rows:
            rows = [{"id": "default", "name": "WorkBuddy",
                     "created_at": int(time.time()), "explicit": False,
                     "enabled": True}]
            default = "default"
        for row in rows:
            # 旧注册表没有 enabled：缺省启用，只有显式 false 才停用。
            row["enabled"] = row.get("enabled") is not False
            row.setdefault("name", "WorkBuddy")
            row.setdefault("created_at", 0)
            row.setdefault("explicit", row["id"] != "default")
        if default not in {r["id"] for r in rows}:
            default = rows[0]["id"]
        return rows, default

    def _save_accounts_locked(self):
        _atomic_write(self.data_dir / "accounts.json", json.dumps(
            {"default_account_id": self._default_id,
             "accounts": self._account_rows}, ensure_ascii=False).encode())

    def account_rows(self):
        with self._accounts_lock:
            return [dict(r) for r in self._account_rows]

    @property
    def default_account_id(self):
        return self._default_id

    def account(self, account_id=None):
        """AccountService；None/空 = 默认账户，未知 id 报错不静默串号。"""
        aid = str(account_id or self._default_id)
        svc = self._services.get(aid)
        if svc is None:
            raise ServiceError("unknown_account", f"未知 WorkBuddy 账户 {aid}")
        return svc

    def account_name(self, account_id):
        svc = self._services.get(str(account_id or "default"))
        return svc.name if svc else "WorkBuddy"

    def add_account(self, name=None):
        with self._accounts_lock:
            name = str(name or "").strip()[:60]
            if not name:
                name = f"WorkBuddy {len(self._account_rows) + 1}"
            row = {"id": uuid4().hex[:12], "name": name,
                   "created_at": int(time.time()), "explicit": True,
                   "enabled": True}
            self._account_rows.append(row)
            self._services[row["id"]] = self._make_service(row)
            self._save_accounts_locked()
            return self._account_summary(row)

    def patch_account(self, account_id, name=None, enabled=None):
        """PATCH 账号：name 改名、enabled 启停（同 Muse 账号页
        Toggle）。停用后主机列表不再发行、新建任务明确报错，
        凭据与已有任务记录保留。"""
        if name is None and enabled is None:
            raise ServiceError("bad_request", "没有要修改的字段（name / enabled）")
        if enabled is not None and not isinstance(enabled, bool):
            raise ServiceError("bad_request", "enabled 应为布尔值")
        if name is not None:
            name = str(name or "").strip()[:60]
            if not name:
                raise ServiceError("bad_name", "账户名不能为空")
        with self._accounts_lock:
            row = next((r for r in self._account_rows
                        if r["id"] == str(account_id)), None)
            if row is None:
                raise ServiceError("unknown_account",
                                   f"未知 WorkBuddy 账户 {account_id}")
            if name is not None:
                row["name"] = name
                row["explicit"] = True
                self._services[row["id"]].name = name
            if enabled is not None:
                row["enabled"] = enabled
            self._save_accounts_locked()
            return self._account_summary(row)

    def rename_account(self, account_id, name):
        return self.patch_account(account_id, name=name)

    def account_enabled(self, account_id):
        with self._accounts_lock:
            row = next((r for r in self._account_rows
                        if r["id"] == str(account_id)), None)
        return row is None or row.get("enabled") is not False

    def probe_account(self, account_id):
        svc = self.account(account_id)     # 未知账户 404，不静默
        result = svc.probe()
        probe = {**result, "at": int(time.time())}
        with self._accounts_lock:
            row = next((r for r in self._account_rows
                        if r["id"] == svc.account_id), None)
            if row is not None:
                row["last_probe"] = probe
                self._save_accounts_locked()
                summary = self._account_summary(row)
            else:
                summary = None
        return {**result, "account_id": svc.account_id,
                "account_name": svc.name, "probe": probe,
                "account": summary}

    def delete_account(self, account_id):
        aid = str(account_id)
        with self._accounts_lock:
            row = next((r for r in self._account_rows if r["id"] == aid), None)
            if row is None:
                raise ServiceError("unknown_account",
                                   f"未知 WorkBuddy 账户 {account_id}")
            svc = self._services.pop(aid)
            self._account_rows = [r for r in self._account_rows
                                  if r["id"] != aid]
            if self._default_id == aid:
                self._default_id = (self._account_rows[0]["id"]
                                    if self._account_rows else "default")
            if not self._account_rows:
                fresh = {"id": "default", "name": "WorkBuddy",
                         "created_at": int(time.time()), "explicit": False,
                         "enabled": True}
                self._account_rows = [fresh]
                self._default_id = "default"
                self._services["default"] = self._make_service(fresh)
            self._save_accounts_locked()
        with suppress(Exception):
            svc.cancel_headless_login()
        svc.reset()
        with self._registry_lock:
            self._registry = [t for t in self._registry
                              if str(t.get("account_id") or "default") != aid]
            self._save_registry_locked()
        # 凭据文件删除：默认账户只删根部凭据（accounts/tasks 注册表保留），
        # 新增账户整目录删。
        if aid == "default":
            for name in ("token.json", "token.json.lock", "cookies.json",
                         "model.txt"):
                with suppress(OSError):
                    (self.data_dir / name).unlink()
        else:
            shutil.rmtree(self._account_dir(aid), ignore_errors=True)
        return {"deleted": aid, **self.accounts()}

    def _account_summary(self, row):
        svc = self._services[row["id"]]
        info = svc.credential_info()
        tasks = [t for t in self.registry()
                 if str(t.get("account_id") or "default") == row["id"]]
        return {"id": row["id"], "name": row["name"],
                "created_at": row.get("created_at") or 0,
                "is_default": row["id"] == self._default_id,
                "explicit": bool(row.get("explicit")),
                "logged_in": bool(info.get("has_session")
                                  or info.get("has_token")),
                "auth_mode": "token" if info.get("has_token") else
                             "cookie" if info.get("has_session") else None,
                "enabled": row.get("enabled") is not False,
                "last_probe": row.get("last_probe"),
                "model": svc.model_name, "task_count": len(tasks),
                **info}

    def accounts(self):
        return {"accounts": [self._account_summary(r)
                             for r in self.account_rows()],
                "default_account_id": self._default_id}

    def visible_accounts(self):
        """主机列表可见账户：已启用，且显式添加/改过名、已登录、
        或有任务。从未用过的默认账户不占一行（同 Muse 未配置
        不发行）；停用的账号整行消失（同 Muse 账号 Toggle）。"""
        out = []
        for row in self.account_rows():
            summary = self._account_summary(row)
            if not summary["enabled"]:
                continue
            if summary["explicit"] or summary["logged_in"] \
                    or summary["task_count"]:
                out.append(summary)
        return out

    # ---------------------------------------------------------- 任务注册表
    def _load_registry(self):
        try:
            rows = json.loads((self.data_dir / "tasks.json").read_text())
            return rows if isinstance(rows, list) else []
        except (OSError, ValueError):
            return []

    def _save_registry_locked(self):
        _atomic_write(self.data_dir / "tasks.json",
                      json.dumps(self._registry, ensure_ascii=False).encode())

    def registry(self):
        with self._registry_lock:
            return [dict(row) for row in self._registry]

    def register(self, cid, title, account_id="default"):
        now = int(time.time())
        url = f"https://www.workbuddy.ai/app/conversation/{cid}"
        with self._registry_lock:
            for task in self._registry:
                if str(task.get("id")) == cid:
                    task.update({"url": url, "updated_at": now,
                                 "account_id": account_id})
                    if title:
                        task["title"] = title
                    self._save_registry_locked()
                    return dict(task)
            task = {"id": cid, "url": url, "title": title or cid,
                    "account_id": account_id,
                    "created_at": now, "updated_at": now}
            self._registry.append(task)
            self._save_registry_locked()
            return dict(task)

    def find_task(self, task_id):
        with self._registry_lock:
            for task in self._registry:
                if str(task.get("id")) == task_id:
                    return dict(task)
        raise ServiceError("unknown_task",
                           f"未知任务 {task_id}（只认经 TmuxWeb 创建/打开过的任务）")

    def rename_task(self, task_id, title):
        with self._registry_lock:
            for row in self._registry:
                if str(row.get("id")) == task_id:
                    row["title"] = title
                    row["updated_at"] = int(time.time())
            self._save_registry_locked()
        return {"id": task_id, "title": title}

    def archive_task(self, task_id):
        task = None
        with self._registry_lock:
            for row in self._registry:
                if str(row.get("id")) == task_id:
                    task = dict(row)
            self._registry = [r for r in self._registry
                              if str(r.get("id")) != task_id]
            self._save_registry_locked()
        if task is not None:
            svc = self._services.get(
                str(task.get("account_id") or "default"))
            if svc is not None:
                with svc._convs_lock:
                    svc.convs.pop(task_id, None)
        return {"id": task_id, "archived": True}

    def touch_task(self, task_id):
        with self._registry_lock:
            for row in self._registry:
                if str(row.get("id")) == task_id:
                    row["updated_at"] = int(time.time())
            self._save_registry_locked()

    # ---------------------------------------------------------- 路由面
    def _log(self, account_id, method, path, status):
        with self._netlog_lock:
            self._netlog.append({"method": method, "host": "www.workbuddy.ai",
                                 "account_id": account_id,
                                 "path": urlsplit(path).path, "status": status,
                                 "at": int(time.time())})

    def netlog(self):
        with self._netlog_lock:
            return {"entries": list(self._netlog)[-200:]}

    def status(self, account_id=None):
        svc = self.account(account_id)
        return {**svc.status(), **self.accounts()}

    def reset(self, account_id=None):
        if account_id:
            self.account(account_id).reset()
        else:
            for svc in list(self._services.values()):
                svc.reset()

    def start_headless_login(self, account_id=None):
        svc = self.account(account_id)
        return {**svc.start_headless_login(), "account_id": svc.account_id}

    def headless_login_status(self, session_id=None, account_id=None):
        return self.account(account_id).headless_login_status(session_id)

    def cancel_headless_login(self, session_id=None, account_id=None):
        return self.account(account_id).cancel_headless_login(session_id)

    def import_cookies(self, cookies, account_id=None):
        svc = self.account(account_id)
        return {**svc.import_cookies(cookies), "account_id": svc.account_id,
                "account_name": svc.name}

    def cookie_header(self, account_id=None):
        return self.account(account_id).cookie_header()

    def tasks(self, account_id=None):
        rows = sorted(self.registry(), key=lambda t: -t.get("updated_at", 0))
        if account_id:
            self.account(account_id)          # 未知账户报错不静默空表
            rows = [t for t in rows
                    if str(t.get("account_id") or "default") == str(account_id)]
        for row in rows:
            row.setdefault("account_id", "default")
            row["account_name"] = self.account_name(row["account_id"])
        return {"tasks": rows}

    def create(self, args):
        svc = self.account(args.get("account_id"))
        if not self.account_enabled(svc.account_id):
            raise ServiceError(
                "account_disabled",
                f"WorkBuddy 账号「{svc.name}」已停用，"
                "请先在设置里启用再新建任务")
        return svc.create(args, self.register)

    def _task_service(self, task_id):
        task = self.find_task(task_id)
        return self.account(task.get("account_id") or "default"), task

    def task(self, task_id):
        svc, task = self._task_service(task_id)
        return svc.task(task)

    def send(self, args):
        svc, task = self._task_service(args["task_id"])
        return svc.send(args, task)

    def stop(self, task_id):
        svc, task = self._task_service(task_id)
        return svc.stop(task)

    def models(self, account_id=None):
        return self.account(account_id).models()

    def set_model(self, want, account_id=None):
        return self.account(account_id).set_model(want)

    def models_for_task(self, task_id):
        svc, _task = self._task_service(task_id)
        return svc.models()

    def set_model_for_task(self, task_id, want):
        svc, _task = self._task_service(task_id)
        return svc.set_model(want)

    def is_running(self, task_id):
        try:
            svc, _task = self._task_service(task_id)
        except ServiceError:
            return False
        return svc.is_running(task_id)


class Courier:
    """What the relay needs from a pane, for a chat that has no terminal: deliver one message."""

    def __init__(self, plugin):
        self.plugin = plugin

    def send(self, task_id, text, submit=True, pane=None):
        if not submit:
            raise ValueError("WorkBuddy 对话没有输入框草稿，只能直接发送")
        try:
            self.plugin.from_thread(self.plugin.wb_call(
                "send", {"task_id": task_id, "prompt": text, "files": []}), 320)
        except HTTPException as exc:
            raise RuntimeError(str(exc.detail)) from exc
        return True


class WorkBuddy(Plugin):
    def setup(self, ctx):
        self.ctx = ctx
        self.service = Service(ctx)
        self.loop = None
        self.courier = Courier(self)
        self.enabled = lambda: ctx.manager.is_enabled(ctx.name)

        def owner(request):
            ctx.require_auth(request)
            if not self.enabled():
                raise HTTPException(404, "插件已关闭")

        def write_guard(request):
            owner(request)
            origin = request.headers.get("origin")
            # 控制台 Chat 发 X-Tmuxweb-Workbuddy: chat，插件页发 page；
            # 旧控制台的 X-Tmuxweb-Dsh: chat 一并认（同源校验不变）。
            marked = (request.headers.get("x-tmuxweb-workbuddy") in ("page", "chat")
                      or request.headers.get("x-tmuxweb-dsh") == "chat")
            if (request.headers.get("sec-fetch-site") == "cross-site"
                    or (origin and urlsplit(origin).netloc != request.headers.get("host"))
                    or not marked):
                raise HTTPException(403, "请从 WorkBuddy 设置或控制台 Chat 提交")

        async def run(fn, *args):
            """同步 service 方法丢线程池；ServiceError 翻成 HTTP 状态。"""
            try:
                return await asyncio.to_thread(fn, *args)
            except ServiceError as exc:
                status = {"not_logged_in": 409, "bad_config": 500,
                          "unknown_task": 404, "unknown_login": 404,
                          "unknown_account": 404, "bad_name": 422,
                          "bad_request": 422, "account_disabled": 409,
                          "no_cookies": 422,
                          "model_switch_failed": 422,
                          "attach_failed": 422}.get(exc.code, 502)
                raise HTTPException(status, exc.message) from exc

        self._run = run
        service = self.service

        async def preupload(entry, account_id=None):
            """收件即上传：附件落本地后后台传到 COS，发送只等 ACP prompt。
            凭据按任务所属账户取，回调绑该账户 cookie store 防串号。"""
            try:
                svc = service.account(account_id)
                cookie = svc.cookie_header()
                data = await asyncio.to_thread(entry["path"].read_bytes)
                mime = mimetypes.guess_type(entry["name"])[0] or "application/octet-stream"
                entry["block"] = await asyncio.to_thread(
                    lambda: wb_http.upload_file(cookie, entry["name"], data, mime,
                                                **svc._callbacks()))
            except Exception as exc:          # noqa: BLE001 —— 失败留给 send 同步重传
                entry["error"] = str(getattr(exc, "message", exc))[:200]

        @ctx.app.get("/api/workbuddy/status")
        async def status(request: Request):
            owner(request)
            return await run(service.status,
                             request.query_params.get("account_id") or None)

        @ctx.app.get("/api/workbuddy/accounts")
        async def accounts(request: Request):
            owner(request)
            return await run(service.accounts)

        @ctx.app.post("/api/workbuddy/accounts", status_code=201)
        async def add_account(request: Request):
            write_guard(request)
            body = await request.json() if await request.body() else {}
            return await run(service.add_account, (body or {}).get("name"))

        @ctx.app.patch("/api/workbuddy/accounts/{account_id}")
        async def patch_account(request: Request, account_id: str):
            write_guard(request)
            body = await request.json() or {}
            return await run(
                service.patch_account, account_id,
                body.get("name") if "name" in body else None,
                body.get("enabled") if "enabled" in body else None)

        @ctx.app.post("/api/workbuddy/accounts/{account_id}/probe")
        async def probe_account(request: Request, account_id: str):
            write_guard(request)
            return await run(service.probe_account, account_id)

        @ctx.app.delete("/api/workbuddy/accounts/{account_id}")
        async def delete_account(request: Request, account_id: str):
            write_guard(request)
            return await run(service.delete_account, account_id)

        @ctx.app.get("/api/workbuddy/accounts/{account_id}/status")
        async def account_status(request: Request, account_id: str):
            owner(request)
            return await run(service.status, account_id)

        @ctx.app.post("/api/workbuddy/accounts/{account_id}/login/headless/start")
        async def account_login_start(request: Request, account_id: str):
            write_guard(request)
            return await run(service.start_headless_login, account_id)

        @ctx.app.get("/api/workbuddy/accounts/{account_id}/login/headless/status")
        async def account_login_status(request: Request, account_id: str):
            owner(request)
            return await run(service.headless_login_status,
                             request.query_params.get("id") or "", account_id)

        @ctx.app.post("/api/workbuddy/accounts/{account_id}/login/headless/cancel")
        async def account_login_cancel(request: Request, account_id: str):
            write_guard(request)
            body = await request.json() if await request.body() else {}
            return await run(service.cancel_headless_login,
                             (body or {}).get("id") or "", account_id)

        @ctx.app.post("/api/workbuddy/accounts/{account_id}/login/cookies")
        async def account_import_cookies(request: Request, account_id: str):
            write_guard(request)
            body = await request.json()
            cookies = body.get("cookies") if isinstance(body, dict) else body
            if not isinstance(cookies, list) or not cookies or len(cookies) > 200:
                raise HTTPException(422, "cookies 应为非空数组（Cookie-Editor 导出的 JSON）")
            return await run(service.import_cookies, cookies, account_id)

        @ctx.app.post("/api/workbuddy/login/headless/start")
        async def headless_login_start(request: Request):
            write_guard(request)
            body = await request.json() if await request.body() else {}
            return await run(service.start_headless_login,
                             (body or {}).get("account_id") or None)

        @ctx.app.get("/api/workbuddy/login/headless/status")
        async def headless_login_status(request: Request):
            owner(request)
            return await run(service.headless_login_status,
                             request.query_params.get("id") or "",
                             request.query_params.get("account_id") or None)

        @ctx.app.post("/api/workbuddy/login/headless/cancel")
        async def headless_login_cancel(request: Request):
            write_guard(request)
            body = await request.json() if await request.body() else {}
            return await run(service.cancel_headless_login,
                             (body or {}).get("id") or "",
                             (body or {}).get("account_id") or None)

        @ctx.app.post("/api/workbuddy/login/cookies")
        async def import_cookies(request: Request):
            write_guard(request)
            body = await request.json()
            cookies = body.get("cookies") if isinstance(body, dict) else body
            if not isinstance(cookies, list) or not cookies or len(cookies) > 200:
                raise HTTPException(422, "cookies 应为非空数组（Cookie-Editor 导出的 JSON）")
            return await run(service.import_cookies, cookies,
                             body.get("account_id") if isinstance(body, dict)
                             else None)

        @ctx.app.get("/api/workbuddy/tasks")
        async def tasks(request: Request):
            owner(request)
            return await run(service.tasks,
                             request.query_params.get("account_id") or None)

        async def save_uploads(form):
            """multipart 文件暂存到插件数据目录；调用方负责清理。"""
            files = [f for f in form.getlist("files") if getattr(f, "filename", "")]
            max_files = int(ctx.config.get("max_files") or 10)
            max_bytes = int(ctx.config.get("max_upload_mb") or 100) * 1024 * 1024
            if len(files) > max_files:
                raise HTTPException(422, f"一次最多 {max_files} 个文件")
            if not files:
                return [], None
            batch = service.data_dir / "uploads" / uuid4().hex
            batch.mkdir(parents=True, exist_ok=True)
            paths = []
            try:
                for upload in files:
                    name = SAFE_NAME.sub("_", Path(upload.filename).name).strip() or "file"
                    target = batch / name
                    size = 0
                    with open(target, "wb") as out:
                        while True:
                            chunk = await upload.read(1024 * 1024)
                            if not chunk:
                                break
                            size += len(chunk)
                            if size > max_bytes:
                                raise HTTPException(413, f"文件 {name} 超过上限")
                            out.write(chunk)
                    paths.append(str(target))
            except BaseException:
                shutil.rmtree(batch, ignore_errors=True)
                raise
            return paths, batch

        async def send_form(request, cmd, extra):
            write_guard(request)
            form = await request.form()
            prompt = str(form.get("prompt") or "").strip()
            account_id = str(form.get("account_id") or "") or None
            paths, batch = await save_uploads(form)
            if not prompt and not paths:
                if batch is not None:
                    shutil.rmtree(batch, ignore_errors=True)
                raise HTTPException(422, "消息和附件不能都为空")
            if cmd == "send" and extra.get("task_id"):
                # 插件页也走异步：立即确认，后台把上传+prompt 做完
                asyncio.create_task(deliver(extra["task_id"], prompt, [], paths, batch))
                return {"accepted": True, "id": extra["task_id"]}
            try:
                return await run(service.create, {"prompt": prompt, "files": paths,
                                                  "account_id": account_id})
            finally:
                if batch is not None:
                    shutil.rmtree(batch, ignore_errors=True)

        @ctx.app.post("/api/workbuddy/tasks", status_code=201)
        async def create_task(request: Request):
            return await send_form(request, "create", {})

        @ctx.app.get("/api/workbuddy/tasks/{task_id}")
        async def task_detail(request: Request, task_id: str):
            owner(request)
            if not TASK_ID.fullmatch(task_id):
                raise HTTPException(422, "无效的任务 id")
            return await run(service.task, task_id)

        uploads = {}
        receipts = {}
        send_errors = {}
        sending = set()
        wakers = {}

        def wake(task_id):
            for ev in list(wakers.get(task_id, ())):
                ev.set()

        async def deliver(task_id, text, entries, paths=None, batch=None):
            """点发送后的重活：等预上传块 → service.send。异步，不阻塞按钮。"""
            send_errors.pop(task_id, None)
            sending.add(task_id)
            wake(task_id)
            try:
                blocks, files = [], list(paths or [])
                for entry in entries or []:
                    future = entry.get("future")
                    if future is not None and not future.done():
                        with suppress(Exception):
                            await asyncio.wait_for(asyncio.shield(future), timeout=300)
                    if entry.get("block"):
                        blocks.append(entry["block"])
                    else:                     # 预上传失败：退回同步现传
                        files.append(str(entry["path"]))
                await run(service.send, {"task_id": task_id, "prompt": text,
                                         "files": files, "blocks": blocks})
            except HTTPException as exc:
                send_errors[task_id] = str(exc.detail)
            except Exception as exc:          # noqa: BLE001
                send_errors[task_id] = f"{type(exc).__name__}: {exc}"[:200]
            finally:
                sending.discard(task_id)
                wake(task_id)
                if batch is not None:
                    shutil.rmtree(batch, ignore_errors=True)
                for entry in entries or []:   # receipts 暂存用完即删
                    shutil.rmtree(entry["path"].parent, ignore_errors=True)

        @ctx.app.post("/api/workbuddy/tasks/{task_id}/messages")
        async def task_message(request: Request, task_id: str):
            if not TASK_ID.fullmatch(task_id):
                raise HTTPException(422, "无效的任务 id")
            ctype = (request.headers.get("content-type") or "").lower()
            if ctype.startswith("application/json"):
                write_guard(request)
                body = await request.json()
                text = str(body.get("text") or "").strip()
                entries = []
                for receipt in (body.get("receipts") or [])[:32]:
                    entry = receipts.pop((task_id, str(receipt)), None)
                    if entry is not None and entry["path"].is_file():
                        entries.append(entry)
                if not text and not entries:
                    raise HTTPException(422, "消息和附件不能都为空")
                asyncio.create_task(deliver(task_id, text, entries))
                return {"accepted": True, "id": body.get("id") or ""}
            return await send_form(request, "send", {"task_id": task_id})

        @ctx.app.put("/api/workbuddy/tasks/{task_id}/uploads/{token}")
        async def task_upload(request: Request, task_id: str, token: str,
                              name: str, total: int, offset: int):
            """控制台 Chat 的分块附件上传（和 dsh uploads 同样的 409/offset 语义）。"""
            write_guard(request)
            if not TASK_ID.fullmatch(task_id) or not re.fullmatch(r"[A-Za-z0-9_-]{8,64}", token):
                raise HTTPException(422, "无效的任务 id 或附件 token")
            if not (name and len(name.encode()) <= 255 and name not in (".", "..")
                    and all(c not in "/\\" and ord(c) >= 32 and ord(c) != 127 for c in name)):
                raise HTTPException(422, "无效的附件名")
            if not 0 <= offset <= total <= 256 * 1024 * 1024:
                raise HTTPException(413, "附件大小超出范围")
            key = (task_id, token)
            entry = uploads.get(key)
            if entry is None:
                if offset:
                    return JSONResponse({"offset": 0}, status_code=409,
                                        headers={"X-Upload-Offset": "0"})
                if len(uploads) >= 64:
                    raise HTTPException(429, "未完成的上传过多，请稍后重试")
                entry = uploads[key] = {"name": name, "total": total, "buf": bytearray()}
            if (entry["name"], entry["total"]) != (name, total):
                raise HTTPException(422, "附件信息不一致")
            if offset != len(entry["buf"]):
                return JSONResponse({"offset": len(entry["buf"])}, status_code=409,
                                    headers={"X-Upload-Offset": str(len(entry["buf"]))})
            data = bytearray()
            async for part in request.stream():
                data.extend(part)
            if len(entry["buf"]) + len(data) > total:
                raise HTTPException(413, "上传块过大")
            if not data and len(entry["buf"]) < total:
                raise HTTPException(422, "缺少文件数据")
            entry["buf"].extend(data)
            if len(entry["buf"]) < total:
                return {"offset": len(entry["buf"])}
            target = service.data_dir / "uploads" / uuid4().hex / entry["name"]
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(bytes(entry["buf"]))
            uploads.pop(key, None)
            item = {"path": target, "name": entry["name"], "block": None, "error": ""}
            item["future"] = asyncio.create_task(preupload(
                item, service.find_task(task_id).get("account_id")))
            receipts[(task_id, token)] = item
            return {"receipt": token}

        @ctx.app.get("/api/workbuddy/tasks/{task_id}/events")
        async def task_events(request: Request, task_id: str):
            """SSE：和 dsh /events 同构——snapshot{seq,role,time,text,files} + state。"""
            owner(request)
            if not TASK_ID.fullmatch(task_id):
                raise HTTPException(404, "WorkBuddy 任务不存在")
            return StreamingResponse(stream_task(task_id), media_type="text/event-stream",
                                     headers={"Cache-Control": "no-store",
                                              "X-Accel-Buffering": "no"})

        async def stream_task(task_id):
            yield "retry: 5000\n\n"
            last_sig = None
            tick = asyncio.Event()
            wakers.setdefault(task_id, set()).add(tick)
            try:
                while True:
                    if not self.enabled():
                        yield 'data: {"type":"offline"}\n\n'
                        return
                    try:
                        data = await run(service.task, task_id)
                    except Exception:         # noqa: BLE001 —— 任务没了/未登录都算离线
                        yield 'data: {"type":"offline"}\n\n'
                        return
                    msgs = []
                    for i, m in enumerate(data.get("messages") or []):
                        role = m.get("role") if m.get("role") in ("user", "assistant") else "assistant"
                        msgs.append({"seq": i + 1, "role": role, "time": None,
                                     "text": m.get("text") or "", "files": []})
                    error = send_errors.get(task_id) or (data.get("send_error") or "")
                    if error:
                        msgs.append({"seq": len(msgs) + 1, "role": "activity", "time": None,
                                     "text": f"发送失败：{error}", "files": [], "failed": True})
                    sig = json.dumps(msgs, ensure_ascii=False)
                    if sig != last_sig:
                        last_sig = sig
                        yield "data: " + json.dumps(
                            {"type": "snapshot", "messages": msgs}, ensure_ascii=False) + "\n\n"
                    pending = task_id in sending
                    running = bool(data.get("running")) or pending
                    label = "思考中" if data.get("running") else ("发送中…" if pending else "")
                    state = {"type": "state", "running": running, "since": None, "label": label}
                    yield "data: " + json.dumps(state, ensure_ascii=False) + "\n\n"
                    if running:
                        await asyncio.sleep(0.2)
                    else:
                        tick.clear()
                        try:
                            await asyncio.wait_for(tick.wait(), timeout=2.0)
                        except asyncio.TimeoutError:
                            pass
            finally:
                with suppress(Exception):
                    wakers.get(task_id, set()).discard(tick)

        def model_label(item):
            name = item.get("name") or ""
            suffix = " · ".join(x for x in (item.get("badge"), item.get("credits")) if x)
            return f"{name} · {suffix}" if suffix else name

        def model_payload(found):
            items = found.get("models") or []
            names = [model_label(item) if isinstance(item, dict) else str(item)
                     for item in items]
            current = found.get("current") or ""
            match = next((n for n in names if n.split(" · ")[0] == current), current)
            return {"provider": "workbuddy", "catalog_source": "provider",
                    "current": match, "current_provider": "WorkBuddy",
                    "groups": [{"provider": "WorkBuddy", "models": names}],
                    "presets": []}

        @ctx.app.get("/api/workbuddy/tasks/{task_id}/models")
        async def task_models(request: Request, task_id: str):
            owner(request)
            if not TASK_ID.fullmatch(task_id):
                raise HTTPException(404, "WorkBuddy 任务不存在")
            return model_payload(await run(service.models_for_task, task_id))

        @ctx.app.post("/api/workbuddy/tasks/{task_id}/model")
        async def task_model(request: Request, task_id: str):
            write_guard(request)
            if not TASK_ID.fullmatch(task_id):
                raise HTTPException(404, "WorkBuddy 任务不存在")
            body = await request.json()
            found = await run(service.set_model_for_task, task_id,
                              str(body.get("model") or ""))
            return {**model_payload(await run(service.models_for_task, task_id)),
                    "current": found.get("current") or ""}

        @ctx.app.get("/api/workbuddy/tasks/{task_id}/commands")
        async def task_commands(request: Request, task_id: str):
            owner(request)
            return {"provider": "workbuddy", "commands": [], "skills": []}

        @ctx.app.patch("/api/workbuddy/tasks/{task_id}")
        async def task_rename(request: Request, task_id: str):
            write_guard(request)
            if not TASK_ID.fullmatch(task_id):
                raise HTTPException(422, "无效的任务 id")
            body = await request.json()
            title = str(body.get("title") or "").strip()[:120]
            if not title:
                raise HTTPException(422, "标题不能为空")
            return await run(service.rename_task, task_id, title)

        @ctx.app.delete("/api/workbuddy/tasks/{task_id}")
        async def task_archive(request: Request, task_id: str):
            write_guard(request)
            if not TASK_ID.fullmatch(task_id):
                raise HTTPException(422, "无效的任务 id")
            if request.query_params.get("stop") == "1":
                with suppress(Exception):
                    await run(service.stop, task_id)
            return await run(service.archive_task, task_id)

        @ctx.app.post("/api/workbuddy/tasks/{task_id}/stop")
        async def task_stop(request: Request, task_id: str):
            write_guard(request)
            if not TASK_ID.fullmatch(task_id):
                raise HTTPException(422, "无效的任务 id")
            return await run(service.stop, task_id)

        @ctx.app.get("/api/workbuddy/netlog")
        async def netlog(request: Request):
            owner(request)
            return service.netlog()

        async def mcp_create(args):
            prompt = str(args.get("prompt") or "").strip()
            if not prompt:
                return {"error": "prompt 不能为空"}
            return await run(service.create, {"prompt": prompt, "files": [],
                                              "account_id": args.get("account_id")})

        async def mcp_tasks(args):
            return await run(service.tasks, args.get("account_id"))

        async def mcp_task(args):
            task_id = str(args.get("task_id") or "")
            if not TASK_ID.fullmatch(task_id):
                return {"error": "无效的任务 id"}
            return await run(service.task, task_id)

        ctx.add_mcp_tool("workbuddy_create_task", "在在线版 WorkBuddy 创建一个新任务并发送首条消息",
                         {"type": "object", "properties": {
                             "prompt": {"type": "string"},
                             "account_id": {"type": "string"}},
                          "required": ["prompt"]}, mcp_create)
        ctx.add_mcp_tool("workbuddy_list_tasks", "列出通过 TmuxWeb 创建/打开过的 WorkBuddy 任务",
                         {"type": "object", "properties": {
                             "account_id": {"type": "string"}}}, mcp_tasks)
        ctx.add_mcp_tool("workbuddy_task", "读取一个 WorkBuddy 任务的当前对话与运行状态",
                         {"type": "object", "properties": {"task_id": {"type": "string"}},
                          "required": ["task_id"]}, mcp_task)

    # ---------------------------------------------------------- 主机列表行
    def task_registry(self):
        return self.service.registry()

    async def with_chat_sessions(self, snapshot):
        """给 /api/hosts 每账户追加一行 kind=chat 主机（id
        workbuddy-account:<id>，同 Muse 账号行），任务当 chat_sessions。
        登录了即使零任务也显示——旧实现只在有任务时发行，刚登录的
        账户在主机列表里根本不存在。凭据判定走廉价本地形状，不联网。"""
        if not self.enabled():
            return snapshot
        accounts = await asyncio.to_thread(self.service.visible_accounts)
        if not accounts:
            return snapshot
        tasks = self.task_registry()
        ids = ["workbuddy:" + str(t.get("id")) for t in tasks if t.get("id")]
        numbers = await asyncio.to_thread(
            self.ctx.services.home_store.ensure_numbers, ids) if ids else {}
        hosts = []
        for account in accounts:
            aid, name = account["id"], account["name"]
            sessions = []
            for t in tasks:
                if str(t.get("account_id") or "default") != aid:
                    continue
                tid = str(t.get("id") or "")
                if not tid:
                    continue
                ref = "workbuddy:" + tid
                sessions.append(dict(
                    id=ref, session="workbuddy", title=t.get("title") or tid,
                    command="workbuddy", provider="workbuddy", target=name,
                    path="", account_id=aid, account_name=name,
                    active=self.service.is_running(tid), managed=True,
                    workspace="任务",
                    workspace_id="workbuddy-account:" + aid,
                    capabilities=dict(CAPABILITIES),
                    **({"number": numbers[ref]} if numbers.get(ref) else {})))
            sessions.sort(key=lambda r: -next(
                (t.get("updated_at") or 0 for t in tasks
                 if "workbuddy:" + str(t.get("id")) == r["id"]), 0))
            hosts.append(dict(
                id="workbuddy-account:" + aid, name=name, kind="chat",
                icon="workbuddy", provider="workbuddy", account_id=aid,
                status="online" if account["logged_in"] else "offline",
                chat_label="WorkBuddy", panes=[], chat_sessions=sessions))
        existing = [h for h in (snapshot.get("chat_hosts") or [])
                    if h.get("id") != "workbuddy"
                    and not str(h.get("id", "")).startswith("workbuddy-account:")]
        return dict(snapshot, chat_hosts=existing + hosts)

    # ---------------------------------------------------------- 中继（#编号）
    async def wb_call(self, cmd, args=None, timeout=120):
        """service 命令分发（relay/MCP 与 HTTP 路由共用同一实现）。"""
        args = args or {}
        dispatch = {"status": lambda: self.service.status(args.get("account_id")),
                    "accounts": lambda: self.service.accounts(),
                    "tasks": lambda: self.service.tasks(args.get("account_id")),
                    "create": lambda: self.service.create(args),
                    "task": lambda: self.service.task(args["task_id"]),
                    "send": lambda: self.service.send(args),
                    "stop": lambda: self.service.stop(args["task_id"]),
                    "models": lambda: self.service.models(args.get("account_id")),
                    "model": lambda: self.service.set_model(
                        args.get("model"), args.get("account_id")),
                    "import_cookies": lambda: self.service.import_cookies(
                        args.get("cookies"), args.get("account_id")),
                    "netlog": lambda: self.service.netlog()}
        if cmd not in dispatch:
            raise HTTPException(501, UNSUPPORTED)
        return await self._run(dispatch[cmd])

    def from_thread(self, coroutine, timeout):
        """Called from a relay thread: run the coroutine on the app loop and wait."""
        try:
            asyncio.get_running_loop()
        except RuntimeError:
            if self.loop is not None:
                return asyncio.run_coroutine_threadsafe(coroutine, self.loop).result(timeout)
        coroutine.close()
        raise HTTPException(503, "WorkBuddy 还没有就绪，请稍后重试")

    async def peers(self):
        """The tasks as relay peers, so #N addressing and list_agents see them."""
        if not self.enabled():
            return []
        tasks = self.task_registry()
        ids = ["workbuddy:" + str(t.get("id")) for t in tasks if t.get("id")]
        if not ids:
            return []
        numbers = await asyncio.to_thread(self.ctx.services.home_store.ensure_numbers, ids)
        rows = []
        for t in tasks:
            ref = "workbuddy:" + str(t.get("id"))
            number = numbers.get(ref)
            if not number:
                continue
            account_name = self.service.account_name(
                t.get("account_id") or "default")
            rows.append(dict(id=ref, number=number, handle="#%d" % number,
                             host_name=account_name, target=account_name,
                             account_id=str(t.get("account_id") or "default"),
                             provider="workbuddy",
                             status="working" if self.service.is_running(str(t.get("id")))
                             else "idle",
                             path="", title=t.get("title") or str(t.get("id"))))
        return rows

    def relay_target(self, ref):
        """(transport, task_id, pane, host) for a relay addressed to ``workbuddy:<task>``."""
        task_id = ref.split(":", 1)[1]
        row = next((t for t in self.task_registry() if str(t.get("id")) == task_id), None)
        if row is None:
            raise HTTPException(404, "没有这个 WorkBuddy 任务（可能已归档）")
        pane = dict(id=ref, provider="workbuddy", command="workbuddy",
                    title=row.get("title") or task_id, active=False,
                    account_id=str(row.get("account_id") or "default"))
        return self.courier, task_id, pane, self.service.account_name(
            row.get("account_id") or "default")

    async def ask(self, task_id, text, timeout):
        """Send one message and return the assistant's reply once the turn ends."""
        state = await self.wb_call("send", {"task_id": task_id, "prompt": text, "files": []})
        started = len(state.get("messages") or [])
        deadline = time.monotonic() + max(5, timeout)
        while True:
            state = await self.wb_call("task", {"task_id": task_id})
            messages = state.get("messages") or []
            if len(messages) > started and not state.get("running"):
                last = messages[-1]
                if last.get("role") == "assistant":
                    return last.get("text") or ""
            if time.monotonic() >= deadline:
                raise TimeoutError("WorkBuddy 对话没有在限定时间内答完")
            await asyncio.sleep(2.0)
