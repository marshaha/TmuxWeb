"""单向联邦：把另一台 TmuxWeb 当"一台主机"接进来（第一阶段只读）。

两半在同一模块里：

* **被集成端**（例如名为 child 的子节点）用 :class:`FedGrants` 签发**联邦令牌**：
  只需要 ``view`` 就能看屏幕/对话，``input``/``files``/``admin`` 另外给。可见范围
  （哪些 pane）也记在令牌上，由被集成端裁剪 —— 客户端自律不可靠。
* **集成端**（robo）用 :class:`FederationStore` 记住节点，用 :class:`FedClient`
  调对方的 ``/api/fed/*``，再包一层 :class:`FedTransport`，让它长得跟
  ``RemoteHostTransport`` 一样：pane 列表、capture、transcript 都能直接用。

节点 id 故意用 16 位十六进制，和 SSH 主机同一个形状，于是 ``<id>~%12`` 这套
pane 引用、编号、URL 编码全都不用改；显示时再加 ``child#12`` 的前缀。
"""
from __future__ import annotations

import asyncio
import hashlib
import hmac
import concurrent.futures
import json
import logging
import os
import re
import secrets
import sqlite3
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

from remote_hosts import UploadOffsetMismatch, split_pane_ref

LOGGER = logging.getLogger(__name__)

TOKEN_PREFIX = "fed_"

# Cloudflare 的"浏览器完整性检查"会直接封掉 python 默认的 User-Agent（Error 1010），
# 所以每个联邦请求都带一个说清自己是谁的 UA —— 实测它能过，python-urllib 不能。
USER_AGENT = "TmuxWeb-Federation/1.0 (+https://github.com/marshaha/TmuxWeb)"
from tmuxweb.chat_handoff import PREFIX as HANDOFF_PREFIX

PREFIX_RE = re.compile(r"^[a-z][a-z0-9]{1,15}$")
SCOPES = ("view", "input", "files", "admin")
DEFAULT_SCOPES = ("view",)
MAX_TTL = 60 * 60 * 24 * 30

# 打包下载的硬上限（子节点执行，父节点只转发）
ZIP_MAX_BYTES = 128 * 1024 * 1024
ZIP_MAX_FILES = 1000


class FederationError(Exception):
    """Anything the caller should surface as a 4xx/503 rather than a traceback."""


class FederationConflict(FederationError):
    """Owner rejected a stale interaction."""


class FederationAccessError(FederationError):
    """The child rejected its credential or the requested scope."""


def node_id() -> str:
    return secrets.token_hex(8)


def hash_secret(secret: str) -> str:
    return hashlib.sha256(secret.encode("utf-8")).hexdigest()


def _connect(path: str) -> sqlite3.Connection:
    connection = sqlite3.connect(path, check_same_thread=False)
    connection.row_factory = sqlite3.Row
    return connection


# ---------------------------------------------------------------- 被集成端（发令牌）


class FedGrants:
    """Issued tokens for other TmuxWeb servers. Store the hash, never the token."""

    def __init__(self, path: str):
        self.lock = threading.Lock()
        self.connection = _connect(path)
        with self.lock:
            self.connection.execute(
                "CREATE TABLE IF NOT EXISTS fed_tokens("
                " id TEXT PRIMARY KEY, label TEXT, secret_hash TEXT, scopes TEXT,"
                " panes TEXT, created_at REAL, expires_at REAL, revoked_at REAL)"
            )
            self.connection.commit()

    def issue(self, label: str, scopes: list[str], panes, ttl: int) -> dict:
        granted = [scope for scope in scopes if scope in SCOPES]
        if not granted:
            raise FederationError("scopes must contain at least one of " + ", ".join(SCOPES))
        if "view" not in granted:
            raise FederationError("view is required: without it the node has nothing to read")
        ttl = int(ttl or 0)
        # ttl=0 就是永久：不发到期时间，只能靠吊销收回（用户要的"可以永久"）
        expires_at = None if ttl <= 0 else time.time() + max(300, min(ttl, MAX_TTL))
        token_id = secrets.token_hex(8)
        secret = secrets.token_urlsafe(24)
        token = f"{TOKEN_PREFIX}{token_id}.{secret}"
        now = time.time()
        with self.lock:
            self.connection.execute(
                "INSERT INTO fed_tokens(id,label,secret_hash,scopes,panes,created_at,expires_at,revoked_at)"
                " VALUES (?,?,?,?,?,?,?,NULL)",
                (token_id, (label or "")[:64], hash_secret(secret), json.dumps(granted),
                 json.dumps(panes if panes is not None else "all"), now, expires_at),
            )
            self.connection.commit()
        return {"id": token_id, "token": token, "scopes": granted, "panes": panes,
                "label": label, "expires_at": expires_at}

    def verify(self, token: str) -> dict:
        """token → grants; raises FederationError when unknown, revoked or expired."""
        text = (token or "").strip()
        if not text.startswith(TOKEN_PREFIX) or "." not in text:
            raise FederationError("not a federation token")
        token_id, _, secret = text[len(TOKEN_PREFIX):].partition(".")
        with self.lock:
            row = self.connection.execute("SELECT * FROM fed_tokens WHERE id=?", (token_id,)).fetchone()
        if row is None or not hmac.compare_digest(row["secret_hash"], hash_secret(secret)):
            raise FederationError("unknown federation token")
        if row["revoked_at"] is not None:
            raise FederationError("federation token revoked")
        if row["expires_at"] is not None and row["expires_at"] <= time.time():
            raise FederationError("federation token expired")
        return {"id": row["id"], "label": row["label"] or "",
                "scopes": json.loads(row["scopes"] or "[]"),
                "panes": json.loads(row["panes"] or '"all"'),
                "expires_at": row["expires_at"]}

    def listing(self) -> list[dict]:
        with self.lock:
            rows = self.connection.execute(
                "SELECT id,label,scopes,panes,created_at,expires_at,revoked_at FROM fed_tokens"
                " ORDER BY created_at DESC").fetchall()
        return [{"id": row["id"], "label": row["label"] or "",
                 "scopes": json.loads(row["scopes"] or "[]"),
                 "panes": json.loads(row["panes"] or '"all"'),
                 "created_at": row["created_at"], "expires_at": row["expires_at"],
                 "revoked": row["revoked_at"] is not None} for row in rows]

    def update(self, token_id: str, scopes=None, panes=None, ttl=None, label=None) -> dict:
        """改一把已经签出去的 key：权限 / 范围 / 到期（ttl=0 永久，None 表示保持不变）。"""
        with self.lock:
            row = self.connection.execute("SELECT * FROM fed_tokens WHERE id=?", (token_id,)).fetchone()
            if row is None:
                raise KeyError(token_id)
            granted = json.loads(row["scopes"] or "[]") if scopes is None else \
                [scope for scope in scopes if scope in SCOPES]
            if "view" not in granted:
                raise FederationError("view is required: without it the node has nothing to read")
            new_panes = json.loads(row["panes"] or '"all"') if panes is None else panes
            if ttl is None:
                expires = row["expires_at"]
            else:
                ttl = int(ttl)
                expires = None if ttl <= 0 else time.time() + max(300, min(ttl, MAX_TTL))
            new_label = (row["label"] or "") if label is None else (label or "")[:64]
            self.connection.execute(
                "UPDATE fed_tokens SET scopes=?,panes=?,expires_at=?,label=? WHERE id=?",
                (json.dumps(granted), json.dumps(new_panes), expires, new_label, token_id))
            self.connection.commit()
        return {"id": token_id, "label": new_label, "scopes": granted, "panes": new_panes,
                "expires_at": expires}

    def purge(self, token_id: str) -> bool:
        """删掉这条记录（吊销只标记，这条才是从列表里清掉）。"""
        with self.lock:
            cursor = self.connection.execute("DELETE FROM fed_tokens WHERE id=?", (token_id,))
            self.connection.commit()
        return cursor.rowcount > 0

    def revoke(self, token_id: str) -> bool:
        with self.lock:
            cursor = self.connection.execute(
                "UPDATE fed_tokens SET revoked_at=? WHERE id=? AND revoked_at IS NULL",
                (time.time(), token_id))
            self.connection.commit()
        return cursor.rowcount > 0


def parse_auth_key(text: str) -> tuple[str, str]:
    """`fed_x.y@https://host` → (token, url)。

    界面上只需要粘一串 auth key：子节点生成时把"它被你怎么访问到的地址"接在 `@` 后面，
    父节点就不用再问地址。只写令牌（不带 @）也照收，地址另外填。
    """
    raw = (text or "").strip()
    if "@" in raw:
        token, _, url = raw.rpartition("@")
        url = url.strip().rstrip("/")
        if url.startswith(("http://", "https://")):
            return token.strip(), url
    return raw, ""


class FedPolicy:
    """子节点自己管的开关：允许外部做哪些操作（和具体某把 key 的作用域无关）。

    令牌里的 scopes 是"这把钥匙想干什么"，这里是"这台机器允不允许这类事"。两边都通过才执行，
    所以管理员关掉「发按键」之后，已经签出去的钥匙也立刻失效。
    """

    FLAGS = {"input": "允许外部发消息/按键", "files": "允许外部读写文件",
             "admin": "允许外部管理会话（建/杀窗格、开终端）"}

    def __init__(self, path: str):
        self.lock = threading.Lock()
        self.connection = _connect(path)
        with self.lock:
            self.connection.execute(
                "CREATE TABLE IF NOT EXISTS fed_policy(name TEXT PRIMARY KEY, value INTEGER)")
            self.connection.commit()

    def read(self) -> dict:
        with self.lock:
            rows = self.connection.execute("SELECT name,value FROM fed_policy").fetchall()
        stored = {row["name"]: bool(row["value"]) for row in rows}
        # 默认：只开 view。写操作要管理员显式打开
        return {name: stored.get(name, False) for name in self.FLAGS}

    def allows(self, scope: str) -> bool:
        return scope == "view" or bool(self.read().get(scope, False))

    def write(self, flags: dict) -> dict:
        with self.lock:
            for name in self.FLAGS:
                if name not in flags:
                    continue
                self.connection.execute(
                    "INSERT INTO fed_policy(name,value) VALUES (?,?)"
                    " ON CONFLICT(name) DO UPDATE SET value=excluded.value",
                    (name, 1 if flags[name] else 0))
            self.connection.commit()
        return self.read()


ADDRESS_ORDER = ("tailnet", "lan", "public")


def address_kind(url: str) -> str:
    """把一条地址归类：tailnet(100.64/10) / lan / public。"""
    host = urllib.parse.urlparse(url or "").hostname or ""
    if not host:
        return "public"
    if host.startswith("100."):
        return "tailnet"
    if host.startswith(("10.", "192.168.", "127.", "localhost")):
        return "lan"
    if any(host.startswith(f"172.{n}.") for n in range(16, 32)):
        return "lan"
    return "public"


def order_addresses(entries: list[dict]) -> list[dict]:
    """去重 + 按 tailnet → lan → public 排序（同种类保持原顺序）。"""
    seen, unique = set(), []
    for entry in entries:
        url = (entry.get("url") or "").rstrip("/")
        if not url or url in seen:
            continue
        seen.add(url)
        unique.append({"url": url, "kind": entry.get("kind") or address_kind(url)})
    ranked = {kind: index for index, kind in enumerate(ADDRESS_ORDER)}
    return sorted(unique, key=lambda entry: ranked.get(entry["kind"], len(ADDRESS_ORDER)))


def pane_allowed(grants: dict, pane_id: str) -> bool:
    """Is this pane inside the range the token owner shared?"""
    allowed = grants.get("panes", "all")
    if allowed == "all" or allowed is None:
        return True
    if isinstance(allowed, dict) and allowed.get("favorite"):
        return bool((allowed.get("pane_ids") or {}).get(pane_id))
    return pane_id in (allowed or [])


# ---------------------------------------------------------------- 集成端（拉别人的 pane）


class FederationStore:
    """Nodes this console pulls from. Nothing here is exposed to the network."""

    def __init__(self, path: str):
        self.lock = threading.Lock()
        self.connection = _connect(path)
        with self.lock:
            self.connection.execute(
                "CREATE TABLE IF NOT EXISTS fed_nodes("
                " id TEXT PRIMARY KEY, label TEXT, prefix TEXT UNIQUE, base_url TEXT,"
                " fallback_url TEXT, token TEXT, enabled INTEGER, created_at REAL,"
                " prefer TEXT DEFAULT 'direct', addresses TEXT)"
            )
            self.connection.execute(
                "CREATE TABLE IF NOT EXISTS host_relay_grants("
                "id TEXT PRIMARY KEY, digest TEXT UNIQUE NOT NULL, caller_node TEXT NOT NULL, "
                "caller_number INTEGER NOT NULL, target_node TEXT NOT NULL, target_number INTEGER NOT NULL, "
                "expires_at REAL NOT NULL)")
            # Serialize migrations across processes sharing the database.
            self.connection.execute("BEGIN IMMEDIATE")
            grant_columns = {row[1] for row in self.connection.execute("PRAGMA table_info(host_relay_grants)")}
            if "local_target" not in grant_columns:
                self.connection.execute("ALTER TABLE host_relay_grants ADD COLUMN local_target TEXT")
            self.connection.execute("CREATE TABLE IF NOT EXISTS relay_devices("
                                    "node TEXT PRIMARY KEY, public_key TEXT NOT NULL UNIQUE)")
            self.connection.execute("CREATE TABLE IF NOT EXISTS relay_nonces("
                                    "grant_id TEXT NOT NULL, nonce TEXT NOT NULL, expires_at INTEGER NOT NULL,"
                                    "PRIMARY KEY(grant_id,nonce))")
            self.connection.execute("CREATE INDEX IF NOT EXISTS relay_nonce_expiry ON relay_nonces(expires_at)")
            columns = {row[1] for row in self.connection.execute("PRAGMA table_info(fed_nodes)")}
            if "allow_bot_create" not in columns:
                self.connection.execute("ALTER TABLE fed_nodes ADD COLUMN allow_bot_create INTEGER NOT NULL DEFAULT 0")
                self.connection.execute("UPDATE fed_nodes SET allow_bot_create=1 WHERE enabled=1")
            if "addresses" not in columns:              # 有序地址表：[{"url","kind"}]
                self.connection.execute("ALTER TABLE fed_nodes ADD COLUMN addresses TEXT")
            if "prefer" not in columns:                 # 老库补列：直连优先，和之前的行为一致
                self.connection.execute("ALTER TABLE fed_nodes ADD COLUMN prefer TEXT DEFAULT 'direct'")
            self.connection.commit()

    @staticmethod
    def _entries(row) -> list[dict]:
        """有序地址表；老记录（只有 base/fallback）在这里现算一份。"""
        try:
            stored = json.loads(row["addresses"] or "[]")
        except (TypeError, ValueError):
            stored = []
        if not stored:                       # 老记录：把 base / fallback 当成两格
            stored = [{"url": row["base_url"] or ""}, {"url": row["fallback_url"] or ""}]
        # 存下来的顺序就是真顺序（用户点了"这类优先"之后不能被自动排序改回去）
        seen, entries = set(), []
        for entry in stored:
            url = (entry.get("url") or "").rstrip("/")
            if not url or url in seen:
                continue
            seen.add(url)
            entries.append({"url": url, "kind": entry.get("kind") or address_kind(url)})
        return entries

    def _decorate(self, row) -> dict:
        node = dict(row)
        node["enabled"] = bool(node["enabled"])
        node["allow_bot_create"] = bool(node["allow_bot_create"])
        entries = self._entries(row)
        node["addresses"] = entries
        node["routes"] = [entry["kind"] for entry in entries]
        # 兼容老读者：base/fallback 就是排序后的前两条
        node["base_url"] = entries[0]["url"] if entries else ""
        node["fallback_url"] = entries[1]["url"] if len(entries) > 1 else ""
        return node

    def listing(self) -> list[dict]:
        with self.lock:
            rows = self.connection.execute(
                "SELECT * FROM fed_nodes ORDER BY created_at").fetchall()
        nodes = []
        for row in rows:
            node = self._decorate(row)
            node.pop("token", None)              # 令牌只存哈希，列表里连哈希也不给
            nodes.append(node)
        return nodes

    def get_node(self, host_id: str, include_token: bool = False) -> dict:
        with self.lock:
            row = self.connection.execute("SELECT * FROM fed_nodes WHERE id=?", (host_id,)).fetchone()
        if row is None:
            raise KeyError(host_id)
        node = self._decorate(row)
        if not include_token:
            node.pop("token", None)
        return node

    def has_nodes(self):
        with self.lock:
            return self.connection.execute("SELECT 1 FROM fed_nodes LIMIT 1").fetchone() is not None

    def bind_relay_device(self, node, public_key):
        with self.lock, self.connection:
            try:
                changed = self.connection.execute(
                    "INSERT INTO relay_devices(node,public_key) SELECT id,? FROM fed_nodes WHERE id=? "
                    "ON CONFLICT(node) DO UPDATE SET public_key=excluded.public_key "
                    "WHERE public_key<>excluded.public_key", (public_key, node)).rowcount
            except sqlite3.IntegrityError as exc:
                raise FederationError("device key already belongs to another node") from exc
            if changed:
                # Includes bearer-only grants issued before this node was first enrolled.
                self.connection.execute("DELETE FROM host_relay_grants WHERE caller_node=?", (node,))
            elif not self.connection.execute("SELECT 1 FROM fed_nodes WHERE id=?", (node,)).fetchone():
                raise KeyError(node)

    def unbind_relay_device(self, node):
        with self.lock, self.connection:
            removed = self.connection.execute("DELETE FROM relay_devices WHERE node=?", (node,)).rowcount
            self.connection.execute("DELETE FROM host_relay_grants WHERE caller_node=?", (node,))
            return bool(removed)

    def issue_relay(self, caller, target, ttl, local_target=None):
        token = "twrelay_" + secrets.token_hex(32)
        grant_id, expires = node_id(), time.time() + ttl
        with self.lock, self.connection:
            inserted = self.connection.execute(
                "INSERT INTO host_relay_grants(id,digest,caller_node,caller_number,target_node,target_number,"
                "expires_at,local_target) SELECT ?,?,?,?,?,?,?,? FROM relay_devices WHERE node=?",
                (grant_id, hash_secret(token), *caller, *target, expires, local_target, caller[0])).rowcount
            if not inserted:
                raise FederationError("bind the caller's device public key before issuing a route")
        return {"id": grant_id, "token": token, "expires_at": expires}

    def verify_relay(self, token):
        if not re.fullmatch(r"twrelay_[0-9a-f]{64}", token):
            return None
        with self.lock:
            row = self.connection.execute("SELECT id FROM host_relay_grants WHERE digest=?",
                                          (hash_secret(token),)).fetchone()
            return self.active_relay_locked(row["id"]) if row else None

    def active_relay_locked(self, grant_id):
        row = self.connection.execute(
            "SELECT g.id,g.caller_node,g.caller_number,g.target_node,g.target_number,g.expires_at,"
            "c.prefix AS caller_prefix,COALESCE(t.prefix,'') AS target_prefix,g.local_target,d.public_key "
            "FROM host_relay_grants g JOIN relay_devices d ON d.node=g.caller_node "
            "JOIN fed_nodes c ON c.id=g.caller_node AND c.enabled=1 "
            "LEFT JOIN fed_nodes t ON t.id=g.target_node AND t.enabled=1 "
            "WHERE (t.id IS NOT NULL OR (g.target_node='localhost' AND g.local_target IS NOT NULL)) "
            "AND g.id=? AND g.expires_at>?", (grant_id,time.time())).fetchone()
        return dict(row) if row else None

    def claim_relay_nonce(self, grant, nonce, expires_at):
        with self.lock, self.connection:
            now = time.time()
            self.connection.execute("DELETE FROM relay_nonces WHERE expires_at<?", (now,))
            used = self.connection.execute(
                "INSERT OR IGNORE INTO relay_nonces SELECT g.id,?,? FROM host_relay_grants g "
                "JOIN relay_devices d ON d.node=g.caller_node "
                "JOIN fed_nodes c ON c.id=g.caller_node AND c.enabled=1 "
                "LEFT JOIN fed_nodes t ON t.id=g.target_node AND t.enabled=1 "
                "WHERE (t.id IS NOT NULL OR (g.target_node='localhost' AND g.local_target IS NOT NULL)) "
                "AND g.id=? AND g.expires_at>? AND d.public_key=? AND ?>=?",
                (nonce, expires_at, grant["id"], now, grant["public_key"], expires_at, now))
            return used.rowcount == 1

    def revoke_relay(self, grant_id):
        with self.lock, self.connection:
            return self.connection.execute("DELETE FROM host_relay_grants WHERE id=?", (grant_id,)).rowcount == 1

    def by_prefix(self, prefix: str) -> dict | None:
        with self.lock:
            row = self.connection.execute(
                "SELECT * FROM fed_nodes WHERE prefix=?", ((prefix or "").lower(),)).fetchone()
        if row is None:
            return None
        return self._decorate(row)

    def add(self, label: str, prefix: str, base_url: str, fallback_url: str, token: str,
            prefer: str = "direct", allow_bot_create: bool = False) -> dict:
        # 界面上只填"名字 + auth key"，前缀就从名字里取（oracle → oracle）
        prefix = re.sub(r"[^a-z0-9]+", "", (prefix or label or "").strip().lower())[:16]
        if not PREFIX_RE.fullmatch(prefix):
            raise FederationError("名字要能当编号前缀用：2-16 位小写字母/数字，以字母开头（比如 oracle）")
        base = (base_url or "").strip().rstrip("/")
        fallback = (fallback_url or "").strip().rstrip("/")
        if not base and not fallback:
            raise FederationError("base_url or fallback_url is required")
        salt = secrets.token_hex(8)
        prefer = "public" if prefer == "public" else "direct"
        entries = order_addresses([{"url": base}, {"url": fallback}])
        if prefer == "public":
            entries = sorted(entries, key=lambda entry: 0 if entry["kind"] == "public" else 1)
        base = entries[0]["url"] if entries else ""
        fallback = entries[1]["url"] if len(entries) > 1 else ""
        record = {"id": salt, "label": (label or prefix)[:64], "prefix": prefix,
                  "base_url": base, "fallback_url": fallback,
                  "token": (token or "").strip(), "enabled": 1, "created_at": time.time(),
                  "prefer": prefer, "allow_bot_create": allow_bot_create, "addresses": json.dumps(entries, ensure_ascii=False)}
        try:
            with self.lock:
                self.connection.execute(
                    "INSERT INTO fed_nodes(id,label,prefix,base_url,fallback_url,token,enabled,"
                    "created_at,prefer,addresses,allow_bot_create)"
                    " VALUES (:id,:label,:prefix,:base_url,:fallback_url,:token,:enabled,"
                    ":created_at,:prefer,:addresses,:allow_bot_create)", record)
                self.connection.commit()
        except sqlite3.IntegrityError as exc:
            raise FederationError(f"prefix already used: {prefix}") from exc
        record.pop("token")
        fresh = self.connection.execute("SELECT * FROM fed_nodes WHERE id=?", (salt,)).fetchone()
        node = self._decorate(fresh)
        node.pop("token", None)
        return node

    def set_bot_creation(self, host_id, allowed):
        with self.lock, self.connection:
            return self.connection.execute(
                "UPDATE fed_nodes SET allow_bot_create=? WHERE id=?", (allowed, host_id)).rowcount == 1

    def set_prefer(self, host_id: str, prefer: str) -> dict:
        """旧接口：direct = tailnet/局域网优先，public = 域名优先。"""
        if prefer == "public":
            return self.set_route(host_id, "public")
        with self.lock:
            row = self.connection.execute("SELECT * FROM fed_nodes WHERE id=?", (host_id,)).fetchone()
        if row is None:
            raise KeyError(host_id)
        for kind in ("tailnet", "lan"):
            if any(entry["kind"] == kind for entry in self._entries(row)):
                return self.set_route(host_id, kind)
        return self.set_route(host_id, "public")

    def set_addresses(self, host_id: str, entries) -> dict:
        """整份地址表替换掉。`entries` 可以是 [{"url","kind"}] 也可以是几个网址字符串。"""
        cleaned = []
        for entry in entries if isinstance(entries, (list, tuple)) else [entries]:
            if isinstance(entry, dict):
                cleaned.append({"url": entry.get("url") or "", "kind": entry.get("kind") or ""})
            else:
                cleaned.append({"url": str(entry or "")})
        ordered, seen = [], set()
        for entry in cleaned:
            url = (entry["url"] or "").strip().rstrip("/")
            if not url or url in seen:
                continue
            seen.add(url)
            ordered.append({"url": url, "kind": entry.get("kind") or address_kind(url)})
        if not ordered:
            raise FederationError("至少给一个地址")
        with self.lock:
            row = self.connection.execute("SELECT * FROM fed_nodes WHERE id=?", (host_id,)).fetchone()
            if row is None:
                raise KeyError(host_id)
            self.connection.execute(
                "UPDATE fed_nodes SET base_url=?, fallback_url=?, addresses=? WHERE id=?",
                (ordered[0]["url"], ordered[1]["url"] if len(ordered) > 1 else "",
                 json.dumps(ordered, ensure_ascii=False), host_id))
            self.connection.commit()
            row = self.connection.execute("SELECT * FROM fed_nodes WHERE id=?", (host_id,)).fetchone()
        node = self._decorate(row)
        node.pop("token", None)
        return node

    def set_route(self, host_id: str, kind: str) -> dict:
        """把某一类地址提到最前面（tailnet / lan / public）。"""
        if kind not in ADDRESS_ORDER:
            raise FederationError("kind must be one of " + ", ".join(ADDRESS_ORDER))
        with self.lock:
            row = self.connection.execute("SELECT * FROM fed_nodes WHERE id=?", (host_id,)).fetchone()
            if row is None:
                raise KeyError(host_id)
            entries = self._entries(row)
            if not any(entry["kind"] == kind for entry in entries):
                raise FederationError(f"这个节点没有 {kind} 地址")
            entries.sort(key=lambda entry: 0 if entry["kind"] == kind else 1)
            prefer = "public" if kind == "public" else "direct"
            self.connection.execute(
                "UPDATE fed_nodes SET base_url=?, fallback_url=?, addresses=?, prefer=? WHERE id=?",
                (entries[0]["url"], entries[1]["url"] if len(entries) > 1 else "",
                 json.dumps(entries, ensure_ascii=False), prefer, host_id))
            self.connection.commit()
            row = self.connection.execute("SELECT * FROM fed_nodes WHERE id=?", (host_id,)).fetchone()
        node = self._decorate(row)
        node.pop("token", None)
        return node

    def remove(self, host_id: str) -> bool:
        with self.lock:
            cursor = self.connection.execute("DELETE FROM fed_nodes WHERE id=?", (host_id,))
            self.connection.execute("DELETE FROM relay_devices WHERE node=?", (host_id,))
            self.connection.execute("DELETE FROM host_relay_grants WHERE caller_node=? OR target_node=?",
                                    (host_id, host_id))
            self.connection.commit()
        return cursor.rowcount > 0


class FedClient:
    """HTTP client for one node: primary URL first, fall back to the public one."""

    def __init__(self, base_url: str, fallback_url: str, token: str, timeout: float = 8.0):
        self.base_url = (base_url or "").rstrip("/")
        self.fallback_url = (fallback_url or "").rstrip("/")
        self.token = token or ""
        self.timeout = timeout
        self._read_url = ""

    def _urls(self) -> list[str]:
        return [url for url in (self.base_url, self.fallback_url) if url]

    def _get(self, path: str, timeout: float | None = None) -> dict:
        errors = []
        for base in self._urls():
            request = urllib.request.Request(base + path, method="GET")
            request.add_header("Authorization", f"Bearer {self.token}")
            request.add_header("Accept", "application/json")
            request.add_header("User-Agent", USER_AGENT)
            try:
                with urllib.request.urlopen(request, timeout=timeout or self.timeout) as response:
                    payload = json.loads(response.read().decode("utf-8", "replace") or "{}")
                    self._read_url = base
                    return payload
            except urllib.error.HTTPError as exc:
                detail = exc.read().decode("utf-8", "replace")[:200]
                if (exc.code in (409, 503) and path.startswith("/api/fed/panes/")
                        and path.partition("?")[0].endswith("/transcript")):
                    # An empty pane is authoritative even on older nodes (503).
                    # Preserve the Chat cache invalidation signal across hops.
                    try:
                        if json.loads(detail) == {"detail": "this session has no messages yet"}:
                            raise RuntimeError("this session has no messages yet") from exc
                    except ValueError:
                        pass
                if "1010" in detail:
                    detail += "（Cloudflare 把这类请求当成机器人封了：换成 tailnet/局域网地址直连，或让对面放行）"
                errors.append(f"{base}: HTTP {exc.code} {detail}")
                if exc.code in (401, 403):
                    raise FederationAccessError(errors[-1]) from exc
            except (urllib.error.URLError, TimeoutError, OSError, json.JSONDecodeError) as exc:
                errors.append(f"{base}: {exc}")
        raise FederationError("; ".join(errors) or "node has no address")

    def _call(self, method: str, path: str, data: bytes | None = None,
              headers: dict | None = None, timeout: float | None = None, raw: bool = False, once: bool = False):
        errors = []
        for base in (self._urls()[:1] if once else self._urls()):
            request = urllib.request.Request(base + path, method=method, data=data)
            request.add_header("Authorization", f"Bearer {self.token}")
            request.add_header("User-Agent", USER_AGENT)
            for name, value in (headers or {}).items():
                request.add_header(name, value)
            try:
                with urllib.request.urlopen(request, timeout=timeout or self.timeout) as response:
                    payload = response.read()
                    if raw:
                        return payload
                    return json.loads(payload.decode("utf-8", "replace") or "{}")
            except urllib.error.HTTPError as exc:
                detail = exc.read().decode("utf-8", "replace")[:200]
                if "1010" in detail:
                    detail += "（Cloudflare 把这类请求当成机器人封了：换成 tailnet/局域网地址直连，或让对面放行）"
                errors.append(f"{base}: HTTP {exc.code} {detail}")
                if exc.code == 409 and path.startswith("/api/fed/files/upload?"):
                    if exc.headers and exc.headers.get("X-Upload-Offset", "").isdigit():
                        raise UploadOffsetMismatch(exc.headers["X-Upload-Offset"]) from exc
                    raise FederationError("子节点未返回上传偏移") from exc
                if once and exc.code == 409:
                    raise FederationConflict("子节点的选项已变化，请重新选择") from exc
                if exc.code in (401, 403):
                    raise FederationAccessError(errors[-1]) from exc
            except (urllib.error.URLError, TimeoutError, OSError, json.JSONDecodeError) as exc:
                errors.append(f"{base}: {exc}")
        raise FederationError("; ".join(errors) or "node has no address")

    def input(self, pane_id: str, text: str, submit: bool = True,
              source: str = "web", client_id: str | None = None) -> dict:
        body = json.dumps({"text": text, "submit": bool(submit),
                           "source": source, "client_id": client_id}).encode()
        path = f"/api/fed/panes/{urllib.parse.quote(pane_id, safe='')}/input"
        if text.startswith((HANDOFF_PREFIX, "[TMUXWEB_RELAY · host relay · ")):
            return self._post_once(path, body, self.timeout)
        return self._call("POST", path, body, {"Content-Type": "application/json"})

    def key(self, pane_id: str, key: str) -> dict:
        body = json.dumps({"key": key}).encode()
        # Decide the route before writing. A lost response must not press the same key twice.
        return self._post_once(f"/api/fed/panes/{urllib.parse.quote(pane_id, safe='')}/key",
                               body, self.timeout)

    def files(self, path: str = "", hidden: bool = False, limit: int = 2000) -> dict:
        query = urllib.parse.urlencode({"path": path, "hidden": int(bool(hidden)), "limit": int(limit)})
        return self._call("GET", f"/api/fed/files?{query}", timeout=20)

    def stat(self, path: str) -> dict:
        return self._call("GET", "/api/fed/files/stat?" + urllib.parse.urlencode({"path": path}),
                          timeout=20)

    def download(self, path: str) -> bytes:
        return self._call("GET", "/api/fed/files/download?" + urllib.parse.urlencode({"path": path}),
                          timeout=60, raw=True)

    def upload(self, directory: str, name: str, data: bytes, offset: int = 0, total: int = 0) -> dict:
        query = urllib.parse.urlencode({"dir": directory, "name": name,
                                        "offset": int(offset), "total": int(total)})
        return self._call("PUT", f"/api/fed/files/upload?{query}", data,
                          {"Content-Type": "application/octet-stream"}, timeout=120)

    def rename(self, path: str, new_name: str) -> dict:
        body = json.dumps({"path": path, "new_name": new_name}).encode()
        return self._call("POST", "/api/fed/files/rename", body,
                          {"Content-Type": "application/json"}, timeout=30)

    def delete(self, path: str, recursive: bool = False) -> dict:
        body = json.dumps({"path": path, "recursive": bool(recursive)}).encode()
        return self._call("POST", "/api/fed/files/delete", body,
                          {"Content-Type": "application/json"}, timeout=60)

    def zip(self, paths: list[str], base: str = "") -> bytes:
        body = json.dumps({"paths": list(paths), "base": base}).encode()
        return self._call("POST", "/api/fed/files/zip", body,
                          {"Content-Type": "application/json"}, timeout=180, raw=True)

    def create_session(self, name: str, path: str = "", command: list[str] | None = None,
                       create_dir: bool = True, keep_open: bool = True) -> dict:
        body = json.dumps({"name": name, "path": path, "command": command or [],
                           "create_dir": bool(create_dir), "keep_open": bool(keep_open)}).encode()
        return self._call("POST", "/api/fed/sessions", body,
                          {"Content-Type": "application/json"}, timeout=60)

    def close_pane(self, pane_id: str) -> dict:
        return self._call("POST", f"/api/fed/panes/{urllib.parse.quote(pane_id, safe='')}/close",
                          b"", {"Content-Type": "application/json"}, timeout=30)

    def close_session(self, name: str) -> dict:
        body = json.dumps({"name": name}).encode()
        return self._call("POST", "/api/fed/sessions/close", body,
                          {"Content-Type": "application/json"}, timeout=30)

    def terminal_url(self, pane_id: str, cols: int, rows: int) -> str:
        """给终端用的 WS 地址（令牌放 query：WS 客户端不方便带自定义头）。"""
        query = urllib.parse.urlencode({"token": self.token, "cols": int(cols), "rows": int(rows)})
        base = (self.base_url or self.fallback_url).replace("https://", "wss://").replace(
            "http://", "ws://")
        return f"{base}/api/fed/ws/terminal/{urllib.parse.quote(pane_id, safe='')}?{query}"

    def ping(self) -> dict:
        return self._get("/api/fed/ping", timeout=3)

    def panes(self, timeout: float = 25.0) -> list[dict]:
        # 对端列 pane 时可能还在等它自己的 SSH 主机，给宽一点；调用方另有缓存
        return self._get("/api/fed/panes", timeout=timeout).get("panes") or []

    def cursor_menu(self, pane_id: str, observed: str = "") -> dict | None:
        quoted = urllib.parse.quote(pane_id, safe="")
        query = "?" + urllib.parse.urlencode({"observed": observed}) if observed else ""
        data = self._get(f"/api/fed/panes/{quoted}/cursor-menu"+query)
        return data.get("menu") if isinstance(data, dict) and data.get("pane") == pane_id else None

    def position_menu(self, pane_id: str, payload: dict):
        path = "/api/fed/panes/" + urllib.parse.quote(pane_id, safe="") + "/position"
        return self._post_once(path, json.dumps(payload).encode(), 12)

    def snapshots(self, payload):
        return self._post_once("/api/fed/snapshots", json.dumps(payload).encode(), 90)

    def harness_versions(self, refresh=False):
        return self._get("/api/fed/harnesses?refresh=" + str(int(refresh)), timeout=45)

    def harness_restart_batch(self, payload):
        # Explicit access changes use a distinct route. Older children
        # would otherwise ignore unknown JSON fields and still restart.
        path = "/api/fed/harnesses/restart-batch"
        if payload.get("full_access") is not None:
            path += "/access"
        return self._post_once(path, json.dumps(payload).encode(), 20)

    def harness_upgrade(self, payload):
        return self._post_once("/api/fed/harnesses", json.dumps(payload).encode(), 20)

    def restart_resume(self, pane, *, full_access=None):
        path = "/api/fed/panes/" + urllib.parse.quote(pane, safe="") + "/restart-resume"
        if full_access is not None:
            return self._post_once(path + "/access", json.dumps({"full_access": full_access}).encode(), 100)
        return self._post_once(path, b"{}", 100)

    def _post_once(self, path, body, timeout):
        return self._write_once("POST", path, body, timeout)

    def _write_once(self, method, path, body, timeout):
        client = self
        if self.fallback_url:
            # Resolve failover on a harmless read. A lost response to a write must never replay keys.
            self.ping()
            if not self._read_url:
                raise FederationError("could not determine the reachable child address")
            client = FedClient(self._read_url, "", self.token, self.timeout)
        return client._call(method, path, body, {"Content-Type": "application/json"},
                            timeout=timeout, once=True)

    def capture(self, pane_id: str, history: int = 80, *, prefer_agent: bool = False, color: bool = False) -> str:
        quoted = urllib.parse.quote(pane_id, safe="")
        suffix = "&prefer_agent=1" if prefer_agent else ""
        if color:
            suffix += "&color=1"
        return self._get(f"/api/fed/panes/{quoted}/capture?history={int(history)}{suffix}").get("content") or ""

    def rename_session(self, session: str, name: str) -> dict:
        body = json.dumps({"session": session, "name": name}).encode()
        return self._call("POST", "/api/fed/sessions/rename", body,
                          {"Content-Type": "application/json"}, timeout=30)

    def bot_catalog(self, refresh=False):
        return self._get("/api/fed/bots" + ("?refresh=1" if refresh else ""))

    def bot_workspace(self, ident, payload):
        path = "/api/fed/bot-workspaces/" + urllib.parse.quote(ident, safe="")
        return self._post_once(path, json.dumps(payload).encode(), 60)

    def remove_bot(self, ident):
        return self._write_once("DELETE", "/api/fed/bots/" + urllib.parse.quote(ident, safe=""), None, 30)

    def room_access(self, ident, config):
        # Never forward credentials through a redirect or insecure fallback.
        if not self.base_url.startswith("https://"):
            raise FederationAccessError("room access requires an HTTPS child endpoint")
        request = urllib.request.Request(self.base_url + "/api/fed/room-access",
            data=json.dumps({"id":ident,"config":config}).encode(),
            headers={"Content-Type":"application/json", "Authorization":"Bearer "+self.token,
                     "User-Agent":USER_AGENT})
        class NoRedirect(urllib.request.HTTPRedirectHandler):
            def redirect_request(self, *args):
                return None
        with urllib.request.build_opener(NoRedirect()).open(request, timeout=20) as response:
            if json.load(response).get("installed") is not True:
                raise FederationError("room access unavailable")

    def bot_document(self, ident, kind, payload=None):
        path = f"/api/fed/bots/{urllib.parse.quote(ident, safe='')}/{urllib.parse.quote(kind, safe='')}"
        if payload is None:
            return self._get(path)
        return self._post_once(path, json.dumps(payload).encode(), 30)

    def harness_session(self, payload, anchor=""):
        path = "/api/fed/harness-sessions"
        if anchor:
            path += "?" + urllib.parse.urlencode({"anchor": anchor})
        return self._post_once(path, json.dumps(payload).encode(), 60)

    def bot_chat(self, payload, anchor=""):
        url = "/api/fed/bot-chats"
        if anchor:
            url += "?" + urllib.parse.urlencode({"anchor":anchor})
        return self._post_once(url, json.dumps(payload).encode(), 60)

    def new_window(self, pane_id, payload):
        quoted = urllib.parse.quote(pane_id, safe="")
        return self._post_once(f"/api/fed/panes/{quoted}/windows", json.dumps(payload).encode(), 60)

    def set_pane_name(self, pane_id, name):
        quoted = urllib.parse.quote(pane_id, safe="")
        return self._post_once(f"/api/fed/panes/{quoted}/name", json.dumps({"name": name}).encode(), 30)

    def rename_window(self, pane_id: str, name: str) -> dict:
        body = json.dumps({"name": name}).encode()
        quoted = urllib.parse.quote(pane_id, safe="")
        return self._call("POST", f"/api/fed/panes/{quoted}/rename", body,
                          {"Content-Type": "application/json"}, timeout=30)

    def shared_screen(self, pane_id: str) -> dict:
        quoted = urllib.parse.quote(pane_id, safe="")
        return self._get(f"/api/fed/panes/{quoted}/terminal-screen")

    def shared_input(self, pane_id: str, text: str, submit: bool) -> dict:
        quoted = urllib.parse.quote(pane_id, safe="")
        body = json.dumps({"text": text, "submit": submit}).encode()
        return self._call("POST", f"/api/fed/panes/{quoted}/terminal-input", body, {"Content-Type": "application/json"})

    def shared_key(self, pane_id: str, key: str) -> dict:
        quoted = urllib.parse.quote(pane_id, safe="")
        return self._call("POST", f"/api/fed/panes/{quoted}/terminal-key", json.dumps({"key": key}).encode(),
                          {"Content-Type": "application/json"})

    def skills(self, pane_id: str) -> dict:
        return self._get(f"/api/fed/panes/{urllib.parse.quote(pane_id, safe='')}/skills")

    def models(self, pane_id: str) -> dict:
        quoted = urllib.parse.quote(pane_id, safe="")
        return self._get(f"/api/fed/panes/{quoted}/models")

    def transcript(self, pane_id: str, limit: int = 200, *, prefer_agent: bool = False) -> dict:
        quoted = urllib.parse.quote(pane_id, safe="")
        suffix = "&prefer_agent=1" if prefer_agent else ""
        # A cold read of a large rollout can exceed the short screen timeout.
        return self._get(f"/api/fed/panes/{quoted}/transcript?limit={int(limit)}{suffix}",
                         timeout=max(self.timeout, 25.0))


class FedTransport:
    """Looks like a host transport, so panes/capture/transcript need no special cases."""

    read_only = False

    _panes_shared: dict[str, tuple[float, list[dict]]] = {}

    def __init__(self, node: dict, client: FedClient | None = None):
        self.node = node
        self.prefix = str(node.get("prefix") or "")
        self.host_id = str(node.get("id") or "")
        self.client = client or FedClient(node.get("base_url") or "", node.get("fallback_url") or "",
                                          node.get("token") or "")
        self.capture_timeout = 8
        self._panes_cache: tuple[float, list[dict]] | None = None

    # -- panes -------------------------------------------------------------
    def ping(self, timeout: float | None = None) -> None:
        if self.client.ping().get("tmuxweb") is not True:
            raise FederationError("远端未返回 TmuxWeb 握手")

    def list_panes(self) -> list[dict]:
        now = time.time()
        if self._panes_cache and now - self._panes_cache[0] < 5:
            return [dict(pane) for pane in self._panes_cache[1]]
        # 每个请求都会新建一个 FedTransport，所以缓存要按节点放在类上，
        # 否则每次 validate_pane 都要去问一次对端的窗格列表
        shared = FedTransport._panes_shared.get(self.host_id)
        if shared and now - shared[0] < 5:
            self._panes_cache = shared
            return [dict(pane) for pane in shared[1]]
        found = []
        for pane in self.client.panes():
            entry = dict(pane)
            if pane.get("window_index") is not None:
                entry["window"] = pane["window_index"]
            # Older children publish pane metadata without a capabilities object.
            caps = entry["capabilities"] = {"share": True, **(entry.get("capabilities") or {})}
            # Translation runs on the parent over an already visible transcript.
            # Older children only advertise remote actions, even for known harnesses.
            if entry.get("provider") and caps.get("transcript", True) is True:
                caps.setdefault("translate", True)
            entry["host_id"] = self.host_id
            entry["prefix"] = self.prefix
            # 上游的编号显示成 `child#12`；id 仍然是本地的 `<node>~%12`
            raw_pane = str(entry.get("id") or entry.get("pane_id") or "")
            try:
                split_pane_ref(raw_pane)
            except ValueError:
                continue
            if raw_pane.count("~") > 1:
                continue
            if "~" not in raw_pane and entry.get("host") not in (None, "", "localhost"):
                # Legacy child stripped the owning SSH host: a bare id could target another pane.
                continue
            entry["pane_id"] = raw_pane
            entry["id"] = f"{self.host_id}~{raw_pane}"
            found.append(entry)
        self._panes_cache = (now, found)
        FedTransport._panes_shared[self.host_id] = self._panes_cache
        return [dict(pane) for pane in found]

    def validate_pane(self, pane_id: str) -> dict:
        for pane in self.list_panes():
            if pane.get("pane_id") == pane_id:
                return pane
        raise RuntimeError(f"remote pane not found: {pane_id}")

    # -- screen ------------------------------------------------------------
    def capture(self, pane_id: str, history: int = 500, pane: dict | None = None,
                visible_only: bool = False, *, prefer_agent: bool = False) -> str:
        if prefer_agent:
            return self.client.capture(pane_id, history=history, prefer_agent=True)
        return self.client.capture(pane_id, history=history)

    def capture_ansi(self, pane_id: str, history: int = 500, pane: dict | None = None,
                     visible_only: bool = False) -> str:
        return self.client.capture(pane_id, history=history, color=True)

    def capture_screen(self, pane_id, history, *, visible_only=True):
        # Older children ignore cursor=1 and still return their visible capture.
        quoted = urllib.parse.quote(pane_id, safe="")
        data = self.client._get(f"/api/fed/panes/{quoted}/capture?history={int(history)}&color=1&cursor=1")
        return data.get("content") or "", data.get("cursor")

    def answer_shell(self, pane_id, observed, answer, pane):
        path = "/api/fed/panes/" + urllib.parse.quote(pane_id, safe="") + "/shell-answer"
        body = json.dumps({"observed": observed, "answer": answer}).encode()
        return self.client._post_once(path, body, 15).get("status") == "sent"

    def _capture_all(self, pane_ids, history: int) -> dict:
        """并发抓屏：子节点是 HTTP 一跳一跳抓的，串行 26 个 pane 要 8 秒，扫一轮状态就废了。"""
        wanted = list(pane_ids)
        if not wanted:
            return {}
        workers = max(1, min(8, len(wanted)))
        with concurrent.futures.ThreadPoolExecutor(max_workers=workers) as pool:
            futures = {pool.submit(self.capture, pane_id, history): pane_id for pane_id in wanted}
            texts = {}
            for future in concurrent.futures.as_completed(futures):
                pane_id = futures[future]
                try:
                    texts[pane_id] = future.result()
                except Exception:                        # 单个 pane 失败不该毁掉整轮
                    LOGGER.debug("federated capture failed for %s", pane_id, exc_info=True)
                    texts[pane_id] = ""
        return texts

    def capture_and_status_many(self, pane_ids, history: int = 40, status_ids=None,
                                panes=None) -> tuple[dict, dict, dict]:
        """sweep 期望 (texts, states, decisions)；联邦侧没有状态扫描，返回空的状态表和空的决策表。"""
        return (self._capture_all(pane_ids, history), {}, {})

    def capture_many(self, pane_ids, history: int = 40, panes=None) -> dict:
        return self._capture_all(pane_ids, history)

    def transcript(self, pane_id: str, limit: int = 200, refresh: bool = False,
                   pane: dict | None = None, *, prefer_agent: bool = False) -> dict:
        options = {"prefer_agent": True} if prefer_agent else {}
        payload = self.client.transcript(pane_id, limit=limit, **options)
        payload.setdefault("pane", pane_id)
        return payload

    def probe_agents(self) -> list[dict]:
        return []

    # -- 写操作：等价于在对端敲键盘（需要 input 作用域，对端自己校验）-------
    def send(self, pane_id: str, text: str, submit: bool = True, pane: dict | None = None,
             source: str = "web", client_id: str | None = None) -> bool:
        payload = self.client.input(self.raw_pane(pane_id), text, submit,
                                    source=source, client_id=client_id)
        return payload.get("submitted", True)

    def send_key(self, pane_id: str, key: str, pane: dict | None = None) -> dict:
        return self.client.key(self.raw_pane(pane_id), key)

    def send_keys(self, pane_id: str, keys, pane: dict | None = None) -> dict:
        for key in keys:
            self.send_key(pane_id, key)
        return {"status": "sent", "keys": list(keys)}

    # 管理会话（admin）：建会话、杀窗格。对端自己还会再查一次政策开关。
    def create_session(self, name: str, path: str = "", command: list[str] | None = None,
                       create_dir: bool = True, keep_open: bool = True, *,
                       in_session: str = "", trust_agent: str = "") -> dict:
        # Signature parity with local/SSH: options the child cannot honour
        # fail readably here instead of TypeError-ing only on fed hosts.
        # (Callers route in_session/trust_agent fed creates elsewhere.)
        if in_session or trust_agent:
            raise FederationError("子节点不支持 in_session/trust_agent 新建选项")
        return self.client.create_session(name, path, command, create_dir, keep_open)

    def rename_session(self, session: str, name: str) -> dict:
        return self.client.rename_session(session, name)

    def new_window(self, pane_id, payload):
        result = self.client.new_window(self.raw_pane(pane_id), payload)
        self._panes_cache = None
        self._panes_shared.pop(self.host_id, None)
        return result

    def set_pane_name(self, pane_id, name):
        result = self.client.set_pane_name(self.raw_pane(pane_id), name)
        self._panes_cache = None
        self._panes_shared.pop(self.host_id, None)
        return result

    def rename_window(self, pane_id: str, name: str) -> dict:
        return self.client.rename_window(self.raw_pane(pane_id), name)

    def kill_pane(self, pane_id: str) -> dict:
        return self.client.close_pane(self.raw_pane(pane_id))

    def kill_session(self, name: str) -> dict:
        return self.client.close_session(name)

    # -- 文件：子节点的文件是主机级的，和 SSH 主机一样 ---------------------
    def list_files(self, directory: str, show_hidden: bool = False, limit: int = 2000) -> dict:
        return self.client.files(directory, show_hidden, limit)

    def file_size(self, path: str) -> int | None:
        try:
            return int(self.client.stat(path).get("size") or 0)
        except FederationError:
            return None

    def download_file(self, path: str, max_bytes: int) -> bytes:
        payload = self.client.download(path)
        if len(payload) > max_bytes:
            raise FederationError(f"文件超过上限（{len(payload)} > {max_bytes} 字节）")
        return payload

    def upload_chunk(self, part: str, data: bytes, offset: int, total: int = 0) -> int:
        directory, name = os.path.split(part)
        # total=0 selects whole-file replacement on the child, even at a nonzero offset.
        end = offset + len(data)
        answer = self.client.upload(directory or "/tmp", name, data, offset=offset, total=total or end)
        written = answer.get("offset", answer.get("size"))
        if written != end:
            raise FederationError("子节点未确认完整分块")
        return written

    def finish_upload(self, part: str, path: str) -> None:
        self.client.rename(part, os.path.basename(path))

    def upload_file(self, path: str, data: bytes) -> None:
        directory, name = os.path.split(path)
        self.client.upload(directory or "/tmp", name, data)

    def rename_path(self, path: str, new_name: str) -> str:
        return str(self.client.rename(path, new_name).get("path") or "")

    def delete_file(self, path: str) -> None:
        """Remove one file on the child (chat attachments), like local/SSH."""
        self.client.delete(path)

    def delete_path(self, path: str, recursive: bool = False) -> str:
        return str(self.client.delete(path, recursive).get("path") or "")

    def wake_sleeping(self, pane: dict) -> dict:
        # No fed wake endpoint: say so readably (callers log wake_failed)
        # instead of AttributeError-ing only on federated panes.
        raise FederationError("子节点不支持远程唤醒休眠会话")

    def zip_files(self, paths, base: str, max_bytes: int, max_files: int) -> bytes:
        if len(paths) > max_files:
            raise FederationError(f"一次最多打包 {max_files} 个文件")
        payload = self.client.zip(list(paths), base)
        if len(payload) > max_bytes:
            raise FederationError(f"打包结果超过上限（{len(payload)} > {max_bytes} 字节）")
        return payload

    def find_suffix(self, base: str, relative: str, max_depth: int = 4, limit: int = 5) -> list[str]:
        return []

    def stream_file(self, path: str, max_bytes: int, chunk: int = 262144,
                    idle_timeout: float = 90.0):
        """按块把对端的文件转发出去：慢链路也不会被"总时长"误判成失败。"""
        query = urllib.parse.urlencode({"path": path})
        errors = []
        client = self.client
        for base in client._urls():
            request = urllib.request.Request(base + f"/api/fed/files/download?{query}")
            request.add_header("Authorization", f"Bearer {client.token}")
            request.add_header("User-Agent", USER_AGENT)
            try:
                response = urllib.request.urlopen(request, timeout=max(idle_timeout, 60))
            except urllib.error.HTTPError as exc:
                errors.append(f"{base}: HTTP {exc.code}")
                if exc.code in (401, 403, 404):
                    break
                continue
            except (urllib.error.URLError, TimeoutError, OSError) as exc:
                errors.append(f"{base}: {exc}")
                continue
            sent = 0
            with response:
                while True:
                    piece = response.read(chunk)
                    if not piece:
                        return
                    sent += len(piece)
                    if sent > max_bytes:
                        raise FederationError(f"文件超过上限（> {max_bytes} 字节）")
                    yield piece
            return
        raise FederationError("; ".join(errors) or "node has no address")

    # -- 内部 -------------------------------------------------------------
    def raw_pane(self, pane_id: str) -> str:
        """`<node>~%12` → `%12`：对端只认自己的编号。"""
        return pane_id.removeprefix(self.host_id + "~")


class FedTerminalSession:
    """父节点侧：把子节点的终端（WS）包成和本地 PTY 一样的 read/write/resize/close。

    PTY 走 Cloudflare 时延迟会翻倍，所以终端只在真的需要敲命令时才用；日常聊天仍然走 capture。
    """

    def __init__(self, node: dict, pane_id: str, cols: int = 100, rows: int = 30):
        self.client = client_for(node)
        self.pane_id = pane_id
        self.cols = cols
        self.rows = rows
        self.connection = None
        self.queue: asyncio.Queue | None = None
        self.reader = None

    async def connect(self) -> None:
        import websockets                      # requirements 里已经有（uvicorn 的 WS 实现）
        self.queue = asyncio.Queue()
        self.connection = await websockets.connect(
            self.client.terminal_url(self.pane_id, self.cols, self.rows),
            max_size=None, open_timeout=15, ping_interval=20)
        self.reader = asyncio.create_task(self._pump())

    async def _pump(self) -> None:
        try:
            async for message in self.connection:
                payload = message if isinstance(message, (bytes, bytearray)) else str(message).encode()
                await self.queue.put(bytes(payload))
        except Exception:                      # 对端断开就是流结束
            pass
        finally:
            await self.queue.put(b"")

    async def read(self) -> bytes:
        return await self.queue.get()

    async def write(self, data: bytes) -> None:
        if self.connection:
            await self.connection.send(json.dumps(
                {"type": "input", "data": data.decode("utf-8", "replace")}))

    async def resize(self, cols: int, rows: int) -> None:
        self.cols, self.rows = cols, rows
        if self.connection:
            await self.connection.send(json.dumps({"type": "resize", "cols": cols, "rows": rows}))

    async def close(self) -> None:
        if self.reader:
            self.reader.cancel()
        if self.connection:
            try:
                await self.connection.close()
            except Exception:
                pass


def client_for(node: dict) -> FedClient:
    """线路顺序就是节点上存的那两条（用户选谁优先就谁优先），文件也一样。"""
    return FedClient(node.get("base_url") or "", node.get("fallback_url") or "",
                     node.get("token") or "")
