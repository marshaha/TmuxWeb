"""Headless Muse accounts: encrypted credential store (plugin side).

Credentials (cookie jars / tokens exported from a logged-in browser)
are stored Fernet-encrypted in ``accounts.json`` (0600) under the
plugin data dir, with the key in ``accounts.key`` (0600) beside it --
the same pattern remote_hosts uses.  Metadata rows are plaintext but
carry no secret material; every public shape goes through
:func:`public_account`, which never echoes credential fields.

Ingress whitelist: any endpoint a credential bundle names
(``ingress_url`` / ``vm_url`` / ``gateway_url`` / ``host`` ...) must
point at ``hatch.metaaivm.com``.  A bundle that tries to steer the
Noise worker at another host is rejected at import, so a pasted
export cannot become an SSRF / credential-exfiltration vector.
Cookie domains are limited to the Muse / Meta AI VM families.
"""

import hashlib
import hmac
import json
import os
import re
import threading
import time
from pathlib import Path
from urllib.parse import urlsplit
from uuid import uuid4

from cryptography.fernet import Fernet, InvalidToken

INGRESS_HOST = "hatch.metaaivm.com"
ACCOUNT_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,63}")
MUSE_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,63}")
MAX_CREDENTIAL_BYTES = 1024 * 1024
MAX_COOKIES = 512
# Cookie domains a Muse session export may legitimately carry.
COOKIE_DOMAIN_SUFFIXES = ("metaaivm.com", "muse.ai", "meta.ai",
                          "facebook.com", "instagram.com")
# Bundle keys that name a network endpoint the worker would dial.
ENDPOINT_KEYS = ("ingress_url", "vm_url", "gateway_url", "ingress",
                 "host", "hostname", "endpoint", "url", "origin",
                 "base_url", "ws_url", "wss_url")
# Keys whose values must never appear in any response / audit detail.
SECRET_KEYS = ("cookie", "cookies", "token", "access_token",
               "refresh_token", "notary_token", "authorization",
               "password", "secret", "credential", "credentials",
               "storage", "local_storage", "session_storage",
               "headers", "jar", "session")


class AccountError(ValueError):
    """Validation failure with an HTTP status the route can surface."""

    def __init__(self, status, detail):
        super().__init__(detail)
        self.status = status
        self.detail = detail


def _host_of(value):
    if not isinstance(value, str) or not value.strip():
        return None
    text = value.strip()
    if "://" in text:
        return (urlsplit(text).hostname or "").lower() or None
    return text.split("/")[0].split(":")[0].lower() or None


def validate_credential(credential):
    """Return a normalized credential dict or raise AccountError.

    Accepted shapes (all opaque beyond these checks -- the Noise core
    interprets the bundle):
      {"cookies": [{name, value, domain, ...}], ...}
      {"cookie": "a=b; c=d", ...}
      {"headers": {"cookie": "..."} / {"authorization": "..."}, ...}
      {"access_token": "...", ...} / {"token": "...", ...}
    Any endpoint field must resolve to the ingress whitelist host.
    """
    if not isinstance(credential, dict) or not credential:
        raise AccountError(422, "credential 必须是非空对象")
    encoded = json.dumps(credential, ensure_ascii=False).encode()
    if len(encoded) > MAX_CREDENTIAL_BYTES:
        raise AccountError(413, "credential 过大（上限 1MiB）")
    for key in ENDPOINT_KEYS:
        if key in credential and credential[key] not in (None, ""):
            host = _host_of(credential[key])
            # origin may be the web app origin the export came from;
            # only dial-target keys are pinned to the ingress host.
            if key in ("origin", "url", "base_url"):
                if host is None or not (
                        host == INGRESS_HOST
                        or host.endswith(".metaaivm.com")
                        or host in ("muse.ai", "www.muse.ai")):
                    raise AccountError(
                        422, "credential.%s 域名不在白名单: %s" % (key, host))
            elif host != INGRESS_HOST:
                raise AccountError(
                    422, "ingress 白名单仅 %s，拒绝 %s=%s"
                    % (INGRESS_HOST, key, host))
    cookies = credential.get("cookies")
    if cookies is not None:
        if not isinstance(cookies, list) or len(cookies) > MAX_COOKIES:
            raise AccountError(422, "cookies 必须是至多 %d 条的数组"
                               % MAX_COOKIES)
        for cookie in cookies:
            if not isinstance(cookie, dict) \
                    or not isinstance(cookie.get("name"), str) \
                    or not isinstance(cookie.get("value"), str):
                raise AccountError(422, "每条 cookie 需要 name/value 字符串")
            domain = str(cookie.get("domain") or "").lstrip(".").lower()
            if domain and not any(
                    domain == suffix or domain.endswith("." + suffix)
                    for suffix in COOKIE_DOMAIN_SUFFIXES):
                raise AccountError(422, "cookie 域名不在白名单: %s" % domain)
    headers = credential.get("headers")
    if headers is not None and not isinstance(headers, dict):
        raise AccountError(422, "headers 必须是对象")
    has_material = bool(
        cookies
        or (isinstance(credential.get("cookie"), str)
            and credential["cookie"].strip())
        or (isinstance(headers, dict) and any(
            isinstance(headers.get(k), str) and headers[k].strip()
            for k in ("cookie", "Cookie", "authorization",
                      "Authorization")))
        or any(isinstance(credential.get(k), str)
               and credential[k].strip()
               for k in ("access_token", "token", "notary_token",
                          "session_token")))
    if not has_material:
        raise AccountError(
            422, "credential 里没有可用的 cookie/token（需要 cookies、"
                 "cookie、headers.cookie/authorization 或 access_token）")
    return credential


PROXY_SCHEMES = ("http", "https", "socks5", "socks5h")


def validate_proxy(value):
    """Per-account egress proxy, or None for the server default.

    Stored as plaintext metadata and echoed in the public row, so
    userinfo credentials are rejected outright -- a proxy that needs
    auth belongs in the server-level config, not an account row.
    """
    if value is None:
        return None
    if not isinstance(value, str):
        raise AccountError(422, "代理必须是字符串")
    text = value.strip()
    if not text:
        return None
    if len(text) > 300:
        raise AccountError(422, "代理地址过长")
    parts = urlsplit(text)
    if parts.scheme not in PROXY_SCHEMES or not parts.hostname:
        raise AccountError(
            422, "代理格式应为 http(s)://host:port 或 socks5://host:port")
    if parts.username or parts.password:
        raise AccountError(422, "代理不接受内嵌账号密码")
    try:
        port = parts.port
    except ValueError:
        raise AccountError(422, "代理端口无效")
    if port is not None and not 1 <= port <= 65535:
        raise AccountError(422, "代理端口无效")
    if parts.path not in ("", "/") or parts.query or parts.fragment:
        raise AccountError(422, "代理地址不应带路径/查询")
    return text


def credential_fingerprint(credential):
    canonical = json.dumps(credential, ensure_ascii=False,
                           sort_keys=True).encode()
    return hashlib.sha256(canonical).hexdigest()[:16]


EMAIL_RE = re.compile(r"[^@\s]+@[^@\s]+\.[^@\s]+")


def extract_email(value):
    """Full email if value is one (owner's own account, shown in
    account info per owner request); phone/other identifiers -> None."""
    if isinstance(value, str):
        text = value.strip()
        if EMAIL_RE.fullmatch(text) and len(text) <= 254:
            return text
    return None


def public_account(row):
    """Redacted account shape: metadata only, never credential bytes.
    Email is account metadata the owner asked to see in full."""
    return {
        "id": row["id"],
        "name": row.get("name") or row["id"],
        "email": extract_email(row.get("email"))
                 or extract_email(row.get("name")),
        "muse_id": row.get("muse_id"),
        "enabled": bool(row.get("enabled", True)),
        "headless_enabled": bool(row.get("headless_enabled", False)),
        "source": row.get("source") or "import",
        "created_at": row.get("created_at") or 0,
        "updated_at": row.get("updated_at") or 0,
        "fingerprint": row.get("fingerprint") or "",
        "cookie_count": row.get("cookie_count") or 0,
        "cookie_domains": list(row.get("cookie_domains") or []),
        "has_token": bool(row.get("has_token")),
        "ingress_host": INGRESS_HOST,
        "proxy": row.get("proxy"),
        "last_probe": row.get("last_probe"),
    }


def _summarize(credential):
    cookies = credential.get("cookies") or []
    domains = sorted({str(c.get("domain") or "").lstrip(".").lower()
                      for c in cookies if isinstance(c, dict)
                      and c.get("domain")})
    headers = credential.get("headers") or {}
    email = None
    for key in ("email", "user_email", "account_email", "identifier"):
        email = extract_email(credential.get(key))
        if email:
            break
    return {
        "email": email,
        "fingerprint": credential_fingerprint(credential),
        "cookie_count": len(cookies) if isinstance(cookies, list) else 0,
        "cookie_domains": domains,
        "has_token": bool(any(
            isinstance(credential.get(k), str) and credential[k].strip()
            for k in ("access_token", "token", "notary_token",
                      "session_token"))
            or (isinstance(headers, dict) and any(
                isinstance(headers.get(k), str) and headers[k].strip()
                for k in ("authorization", "Authorization")))),
    }


DEFAULT_SETTINGS = {
    # Headless Noise backend master switch. Default OFF: prompts keep
    # taking the hook path until the owner turns this on per account
    # (account.headless_enabled) AND globally here.
    "headless_enabled": False,
    # Server-side browser login (headful Chrome + noVNC on robo).
    # Default OFF; enabling is an explicit owner decision because it
    # runs a real browser holding a logged-in profile on the server.
    "browser_login_enabled": False,
}


class AccountStore:
    """Encrypted account rows + headless settings, one JSON file."""

    def __init__(self, data_dir):
        self.data_dir = Path(data_dir)
        self.store_file = self.data_dir / "accounts.json"
        self.key_file = self.data_dir / "accounts.key"
        self.lock = threading.RLock()
        self.accounts = {}      # id -> row (credential = ciphertext str)
        self.settings = dict(DEFAULT_SETTINGS)
        self._fernet = None
        self._load()

    # -- crypto ---------------------------------------------------------
    def _cipher(self):
        if self._fernet is None:
            self.data_dir.mkdir(parents=True, exist_ok=True)
            try:
                key = self.key_file.read_bytes().strip()
            except FileNotFoundError:
                key = Fernet.generate_key()
                fd = os.open(self.key_file,
                             os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
                try:
                    os.write(fd, key + b"\n")
                finally:
                    os.close(fd)
            self._fernet = Fernet(key)
        return self._fernet

    def _encrypt(self, credential):
        return self._cipher().encrypt(
            json.dumps(credential, ensure_ascii=False).encode()).decode()

    def decrypt(self, row):
        try:
            raw = self._cipher().decrypt(row["credential"].encode())
        except (InvalidToken, KeyError, AttributeError) as exc:
            raise AccountError(500, "账号凭据解密失败（密钥不匹配？）") from exc
        return json.loads(raw.decode())

    # -- persistence ------------------------------------------------------
    def _load(self):
        try:
            raw = json.loads(self.store_file.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return
        if not isinstance(raw, dict):
            return
        for account_id, row in (raw.get("accounts") or {}).items():
            if ACCOUNT_ID.fullmatch(str(account_id)) \
                    and isinstance(row, dict) \
                    and isinstance(row.get("credential"), str):
                row = dict(row)
                row["id"] = account_id
                self.accounts[account_id] = row
        settings = raw.get("settings")
        if isinstance(settings, dict):
            for key in DEFAULT_SETTINGS:
                if isinstance(settings.get(key), bool):
                    self.settings[key] = settings[key]

    def _save(self):
        self.data_dir.mkdir(parents=True, exist_ok=True)
        payload = json.dumps(
            {"version": 1, "accounts": self.accounts,
             "settings": self.settings}, ensure_ascii=False)
        temporary = self.store_file.with_suffix(".json.tmp")
        fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_TRUNC,
                     0o600)
        try:
            os.write(fd, payload.encode())
            os.fsync(fd)
        finally:
            os.close(fd)
        os.chmod(temporary, 0o600)
        os.replace(temporary, self.store_file)
        os.chmod(self.store_file, 0o600)

    # -- CRUD -------------------------------------------------------------
    def list(self):
        with self.lock:
            return [public_account(self.accounts[k])
                    for k in sorted(self.accounts)]

    def get(self, account_id):
        with self.lock:
            row = self.accounts.get(account_id)
            return public_account(row) if row else None

    def row(self, account_id):
        with self.lock:
            return self.accounts.get(account_id)

    def create(self, credential, name="", muse_id=None, account_id=None,
               source="import", enabled=True, headless_enabled=False,
               proxy=None, email=None):
        credential = validate_credential(credential)
        if muse_id is not None and not MUSE_ID.fullmatch(muse_id):
            raise AccountError(422, "无效的 muse_id")
        with self.lock:
            if account_id:
                if not ACCOUNT_ID.fullmatch(account_id):
                    raise AccountError(422, "无效的账号 id")
                if account_id in self.accounts:
                    raise AccountError(409, "账号 id 已存在: %s" % account_id)
            else:
                account_id = "acct-" + uuid4().hex[:12]
            now = time.time()
            row = {
                "id": account_id,
                "name": (str(name or "").strip()[:120] or account_id),
                "muse_id": muse_id,
                "enabled": bool(enabled),
                "headless_enabled": bool(headless_enabled),
                "source": str(source or "import")[:40],
                "proxy": validate_proxy(proxy),
                "created_at": now, "updated_at": now,
                "last_probe": None,
                "credential": self._encrypt(credential),
                **_summarize(credential),
            }
            if extract_email(email):
                row["email"] = extract_email(email)
            self.accounts[account_id] = row
            self._save()
            return public_account(row)

    def patch(self, account_id, fields):
        """Partial update; ``credential`` replaces the bundle wholesale."""
        with self.lock:
            row = self.accounts.get(account_id)
            if row is None:
                return None
            if "credential" in fields and fields["credential"] is not None:
                credential = validate_credential(fields["credential"])
                row["credential"] = self._encrypt(credential)
                summary = _summarize(credential)
                if not summary.get("email"):
                    summary.pop("email", None)
                row.update(summary)
                row["last_probe"] = None
            if extract_email(fields.get("email")):
                row["email"] = extract_email(fields["email"])
            if isinstance(fields.get("name"), str) \
                    and fields["name"].strip():
                row["name"] = fields["name"].strip()[:120]
            if "muse_id" in fields:
                muse_id = fields["muse_id"]
                if muse_id is not None and not MUSE_ID.fullmatch(
                        str(muse_id)):
                    raise AccountError(422, "无效的 muse_id")
                row["muse_id"] = muse_id
            for key in ("enabled", "headless_enabled"):
                if isinstance(fields.get(key), bool):
                    row[key] = fields[key]
            if isinstance(fields.get("source"), str) \
                    and fields["source"].strip():
                row["source"] = fields["source"].strip()[:40]
            if "proxy" in fields:
                # Explicit null/empty clears back to the server
                # default proxy; a value is validated like create.
                row["proxy"] = validate_proxy(fields["proxy"])
            row["updated_at"] = time.time()
            self._save()
            return public_account(row)

    def delete(self, account_id):
        with self.lock:
            if account_id not in self.accounts:
                return False
            del self.accounts[account_id]
            self._save()
            return True

    def record_probe(self, account_id, result):
        with self.lock:
            row = self.accounts.get(account_id)
            if row is None:
                return None
            row["last_probe"] = result
            row["updated_at"] = time.time()
            self._save()
            return public_account(row)

    def for_muse(self, muse_id):
        """The enabled headless account bound to a Muse, if any."""
        with self.lock:
            for row in self.accounts.values():
                if row.get("muse_id") == muse_id and row.get("enabled") \
                        and row.get("headless_enabled"):
                    return row
            return None

    # -- settings ---------------------------------------------------------
    def get_settings(self):
        with self.lock:
            return dict(self.settings)

    def patch_settings(self, fields):
        with self.lock:
            for key in DEFAULT_SETTINGS:
                if isinstance(fields.get(key), bool):
                    self.settings[key] = fields[key]
            self._save()
            return dict(self.settings)


def token_matches(provided, expected):
    return bool(provided and expected) and hmac.compare_digest(
        str(provided), str(expected))
