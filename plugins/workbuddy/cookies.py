"""WorkBuddy 登录 cookie 的本地 store（纯 headless 保鲜的核心）。

登录态不再靠浏览器 profile：用户从自己浏览器用 Cookie-Editor 导出
workbuddy.ai 的 cookie 粘进来，落到插件数据目录 ``cookies.json``
（0600、原子写）。之后每次站内 REST 响应的 ``Set-Cookie`` 都合并回
store 并落盘——服务端轮换/续期 session cookie 时登录态跟着续，这就是
原来浏览器「保鲜」做的事，现在零浏览器完成。

安全边界：
* 只收 workbuddy.ai / workbuddy.cn 域（含子域）的 cookie，其它一律丢弃；
* cookie 值绝不进日志、绝不进任何 API 响应（status 只报个数/过期时间）；
* name/value 里带分号或控制字符的直接丢弃，防 Cookie 头注入。
"""
import json
import os
import threading
import time
from email.utils import parsedate_to_datetime
from pathlib import Path

ALLOWED_DOMAINS = ("workbuddy.ai", "workbuddy.cn")
SESSION_COOKIE = "session"
# Cookie-Editor 对 session cookie 给 session:true、无过期时间；原样存的话
# 「服务器上保持登录」无从谈起。给它一个 30 天期限（与旧浏览器导入一致）。
SESSION_TTL = 30 * 86400


class NotLoggedIn(RuntimeError):
    """没有可用的 session cookie（未导入或已过期）。"""

    code = "not_logged_in"

    def __init__(self, message="WorkBuddy 未登录（或登录已过期），请在插件页面导入 cookie"):
        super().__init__(message)
        self.message = message


def _domain_ok(domain, allowed=ALLOWED_DOMAINS):
    domain = str(domain or "").strip().lower().lstrip(".")
    return domain if any(domain == d or domain.endswith("." + d) for d in allowed) else ""


def _clean_part(value):
    value = str(value or "")
    if not value or any(c in value for c in ";\r\n\x00"):
        return ""
    return value


def _expiry_of(raw, now):
    """Cookie-Editor 的 expires/expirationDate（秒）→ float；无/坏 → 30 天。"""
    try:
        expires = float(raw)
    except (TypeError, ValueError):
        return now + SESSION_TTL
    return expires if expires > 0 else now + SESSION_TTL


class CookieStore:
    """data_dir/cookies.json：一份 cookie 列表，读写加锁、原子落盘。"""

    def __init__(self, path, allowed_domains=ALLOWED_DOMAINS):
        self.path = Path(path)
        self.allowed = tuple(allowed_domains)
        self._lock = threading.Lock()
        self._cookies = None          # None = 还没从盘上读

    # ---------------------------------------------------------- 盘上形态
    def _load_locked(self):
        if self._cookies is not None:
            return self._cookies
        rows = []
        try:
            data = json.loads(self.path.read_text())
            if isinstance(data, dict):
                data = data.get("cookies") or []
            if isinstance(data, list):
                rows = [row for row in data if isinstance(row, dict)]
        except (OSError, ValueError):
            rows = []
        now = time.time()
        self._cookies = [row for row in (self._normalize(row, now) for row in rows)
                         if row and row["expires"] > now]
        return self._cookies

    def _normalize(self, raw, now):
        name = _clean_part(raw.get("name"))
        value = _clean_part(raw.get("value"))
        domain = _domain_ok(raw.get("domain"), self.allowed)
        if not name or not value or not domain:
            return None
        return {"name": name, "value": value, "domain": domain,
                "path": str(raw.get("path") or "/"),
                "expires": _expiry_of(raw.get("expires", raw.get("expirationDate")), now),
                "http_only": bool(raw.get("httpOnly", raw.get("http_only"))),
                "secure": bool(raw.get("secure", True))}

    def _save_locked(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        try:
            os.chmod(self.path.parent, 0o700)
        except OSError:
            pass
        payload = json.dumps({"cookies": self._cookies}, ensure_ascii=False).encode()
        tmp = self.path.with_name(self.path.name + f".tmp{os.getpid()}.{threading.get_ident()}")
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        try:
            with os.fdopen(fd, "wb") as out:
                out.write(payload)
                out.flush()
                os.fsync(out.fileno())
            os.replace(tmp, self.path)
            os.chmod(self.path, 0o600)
        except BaseException:
            try:
                tmp.unlink()
            except OSError:
                pass
            raise

    def _prune_locked(self, now=None):
        now = time.time() if now is None else now
        before = len(self._cookies)
        self._cookies = [c for c in self._cookies if c["expires"] > now]
        return len(self._cookies) != before

    def _upsert_locked(self, row):
        key = (row["name"], row["domain"], row["path"])
        for i, old in enumerate(self._cookies):
            if (old["name"], old["domain"], old["path"]) == key:
                self._cookies[i] = row
                return old
        self._cookies.append(row)
        return None

    # ---------------------------------------------------------- 对外
    def import_cookies(self, cookies):
        """导入 Cookie-Editor JSON 列表；返回实际收下的个数（0 = 全被过滤）。"""
        now = time.time()
        with self._lock:
            self._load_locked()
            self._prune_locked(now)
            accepted = 0
            for raw in cookies or []:
                if not isinstance(raw, dict):
                    continue
                row = self._normalize(raw, now)
                if row is None or row["expires"] <= now:
                    continue
                self._upsert_locked(row)
                accepted += 1
            if accepted:
                self._save_locked()
            return accepted

    def merge_set_cookie(self, raw_headers, host="www.workbuddy.ai"):
        """把响应 Set-Cookie 合并回 store 并落盘（保鲜）。返回变更条数。

        过期/Max-Age<=0 的是服务端在删 cookie，照删；没带过期时间的
        session cookie 沿用旧期限（没有旧的给 30 天），别让一次轮换
        把期限清掉。
        """
        now = time.time()
        changed = 0
        with self._lock:
            self._load_locked()
            pruned = self._prune_locked(now)
            for raw in raw_headers or []:
                parsed = self._parse_set_cookie(raw, host, now)
                if parsed is None:
                    continue
                name, row = parsed
                if row is None:                       # 服务端删除
                    before = len(self._cookies)
                    self._cookies = [c for c in self._cookies if c["name"] != name]
                    changed += before - len(self._cookies)
                    continue
                old = self._upsert_locked(row)
                if old is None or old["value"] != row["value"] or old["expires"] != row["expires"]:
                    changed += 1
            if changed or pruned:
                self._save_locked()
            return changed

    def _parse_set_cookie(self, raw, host, now):
        parts = [p.strip() for p in str(raw or "").split(";")]
        if not parts or "=" not in parts[0]:
            return None
        name, value = parts[0].split("=", 1)
        name, value = _clean_part(name.strip()), _clean_part(value.strip().strip('"'))
        if not name:
            return None
        attrs = {}
        for part in parts[1:]:
            if "=" in part:
                k, v = part.split("=", 1)
                attrs[k.strip().lower()] = v.strip()
            elif part:
                attrs[part.lower()] = True
        domain = _domain_ok(attrs.get("domain") or host, self.allowed)
        if not domain:
            return None
        expires = None
        if "max-age" in attrs:
            try:
                expires = now + int(attrs["max-age"])
            except (TypeError, ValueError):
                expires = None
        if expires is None and attrs.get("expires"):
            try:
                expires = parsedate_to_datetime(attrs["expires"]).timestamp()
            except (TypeError, ValueError, OverflowError):
                expires = None
        if not value or (expires is not None and expires <= now):
            return name, None
        if expires is None:
            # session cookie：沿用同名旧 cookie 的期限，没有就给 30 天
            old = next((c for c in self._cookies if c["name"] == name), None)
            expires = old["expires"] if old else now + SESSION_TTL
        return name, {"name": name, "value": value, "domain": domain,
                      "path": str(attrs.get("path") or "/"), "expires": float(expires),
                      "http_only": "httponly" in attrs, "secure": "secure" in attrs}

    def header(self):
        """Cookie 请求头；没有未过期的 session cookie 就 NotLoggedIn。"""
        now = time.time()
        with self._lock:
            self._load_locked()
            if self._prune_locked(now):
                self._save_locked()
            if not any(c["name"] == SESSION_COOKIE for c in self._cookies):
                raise NotLoggedIn()
            return "; ".join(f"{c['name']}={c['value']}" for c in self._cookies)

    def status(self):
        """只报形状不报值：个数、session 是否在、最近过期时间。"""
        now = time.time()
        with self._lock:
            self._load_locked()
            if self._prune_locked(now):
                self._save_locked()
            session = next((c for c in self._cookies if c["name"] == SESSION_COOKIE), None)
            return {"cookie_count": len(self._cookies),
                    "has_session": session is not None,
                    "session_expires_at": int(session["expires"]) if session else None}
