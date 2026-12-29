"""Authenticated, data-only extension registry, independent of the Python plugin loader."""

from __future__ import annotations

import asyncio
import logging
import re
import secrets
import sqlite3
import threading
import time
from urllib.parse import urlsplit

from fastapi import HTTPException, Request
from fastapi.responses import JSONResponse, Response

from .extension_manifest import (
    BUILTIN_THEMES,
    COMMANDS,
    ID,
    LIMIT,
    bundled,
    canonical,
    digest,
    palette,
    parse,
    validate,
    verify_index,
)

PREFIX = "/api/extensions/v1"


def fail(status, message):
    raise HTTPException(status, message)


def version(item):
    return tuple(map(int, item["version"].split(".")))


def permissions(item):
    return [COMMANDS[a["command"]] for a in item.get("actions", [])] or ["仅更改界面配色"]


class Registry:
    def __init__(self, path, public_key=""):
        self._active = None
        self.key = public_key
        self.lock = threading.RLock()
        self.db = sqlite3.connect(path, check_same_thread=False, timeout=3)
        self.db.row_factory = sqlite3.Row
        self.db.executescript("""
            PRAGMA journal_mode=WAL;
            CREATE TABLE IF NOT EXISTS state(id INTEGER PRIMARY KEY, revision INTEGER, sequence INTEGER);
            INSERT OR IGNORE INTO state VALUES(1,0,0);
            CREATE TABLE IF NOT EXISTS packages(
              id TEXT, version TEXT, source TEXT, sha TEXT, manifest BLOB,
              PRIMARY KEY(id,version));
            CREATE TABLE IF NOT EXISTS applied(sha TEXT PRIMARY KEY);
            CREATE TABLE IF NOT EXISTS installed(id TEXT PRIMARY KEY, version TEXT, enabled INTEGER);
            CREATE TABLE IF NOT EXISTS withdrawn(sha TEXT PRIMARY KEY);
            CREATE TABLE IF NOT EXISTS private_data(
              plugin TEXT, key TEXT, revision INTEGER, value BLOB, PRIMARY KEY(plugin,key));
            CREATE TABLE IF NOT EXISTS plans(
              id TEXT PRIMARY KEY, actor TEXT, revision INTEGER, expires INTEGER, source TEXT, manifest BLOB);
            CREATE TABLE IF NOT EXISTS audit(
              actor TEXT, request TEXT, fingerprint TEXT, operation TEXT, time INTEGER, result BLOB,
              PRIMARY KEY(actor,request));
        """)
        with self.db:
            self.db.execute(
                "INSERT OR IGNORE INTO applied SELECT sha FROM packages JOIN installed USING (id,version)"
            )
            for item in bundled():
                self._register(item, "builtin")

    def close(self):
        with self.lock:
            self.db.close()

    def _register(self, item, source):
        self._check(item, source)
        self.db.execute(
            "INSERT OR IGNORE INTO packages VALUES(?,?,?,?,?)",
            (item["id"], item["version"], source, digest(item), canonical(item)),
        )

    def _check(self, item, source):
        ident = item["id"]
        if source == "local" and ident.split(".")[0] in ("tmuxweb", "system"):
            fail(403, "保留的发布者名称")
        sha = digest(item)
        if self.db.execute("SELECT 1 FROM withdrawn WHERE sha=?", (sha,)).fetchone():
            fail(409, "该版本已撤回")
        if self.db.execute(
            """SELECT 1 FROM packages WHERE id=? AND
                (source!=? OR (version=? AND sha!=?))""",
            (ident, source, item["version"], sha),
        ).fetchone():
            fail(409, "发布来源或已登记版本的内容不一致")
        current = self.db.execute("SELECT manifest FROM packages WHERE id=? LIMIT 1", (ident,)).fetchone()
        if current and parse(current[0])["kind"] != item["kind"]:
            fail(409, "同一扩展不能改变类型")

    def _revision(self):
        return self.db.execute("SELECT revision FROM state").fetchone()[0]

    def _rows(self, all_versions=False, ident=None):
        sql = """SELECT p.*, i.enabled, i.version as current,
            EXISTS(SELECT 1 FROM applied a WHERE a.sha=p.sha) as used FROM packages p
            LEFT JOIN installed i ON p.id=i.id
            WHERE NOT EXISTS (SELECT 1 FROM withdrawn w WHERE w.sha=p.sha)"""
        if not all_versions:
            sql += " AND p.version=i.version AND i.enabled=1"
        if ident:
            sql += " AND p.id=?"
        for row in self.db.execute(sql, (ident,) if ident else ()):
            try:
                item = validate(parse(row["manifest"]))
                if item["id"] != row["id"] or item["version"] != row["version"] or digest(item) != row["sha"]:
                    continue
            except ValueError:
                continue
            if item["kind"] == "theme":
                colors = palette(item["theme"])
            else:
                colors = None
            yield dict(
                manifest=item,
                source=row["source"],
                sha256=row["sha"],
                used=bool(row["used"]),
                enabled=bool(row["enabled"]),
                current=row["current"],
                permissions=permissions(item),
                colors=colors,
            )

    def catalog(self, manage=False):
        with self.lock:
            revision = self._revision()
            if not manage:
                if self._active and self._active["revision"] == revision:
                    return self._active
                rows = list(self._rows())
                self._active = dict(
                    revision=revision,
                    themes=[
                        dict(
                            name=r["manifest"]["id"],
                            version=r["manifest"]["version"],
                            sha256=r["sha256"],
                            label=r["manifest"]["name"],
                            hint=r["manifest"]["description"],
                            base=r["manifest"]["theme"]["base"],
                            colors=r["colors"],
                        )
                        for r in rows
                        if r["colors"]
                    ],
                    actions=[
                        dict(a, owner=r["manifest"]["id"], title=COMMANDS[a["command"]])
                        for r in rows
                        for a in r["manifest"].get("actions", [])
                    ],
                )
                return self._active
            grouped = {}
            for row in self._rows(True):
                grouped.setdefault(row["manifest"]["id"], []).append(row)
            packages = []
            for variants in grouped.values():
                variants.sort(key=lambda r: version(r["manifest"]), reverse=True)
                newest = variants[0]
                active = next((r for r in variants if r["current"] == r["manifest"]["version"]), None)
                if not active and newest["source"] == "local":
                    continue
                older = [
                    r
                    for r in variants
                    if active and r["used"] and version(r["manifest"]) < version(active["manifest"])
                ]
                packages.append(
                    dict(
                        **(active or newest),
                        latest=newest["manifest"]["version"],
                        update=bool(active and newest != active),
                        previous=older[0]["manifest"]["version"] if older else None,
                    )
                )
            return dict(
                revision=revision,
                packages=packages,
                signedIndex=bool(self.key),
                sequence=self.db.execute("SELECT sequence FROM state").fetchone()[0],
            )

    def plan(self, actor, data):
        with self.lock, self.db:
            self.db.execute("BEGIN IMMEDIATE")
            if set(data) == {"manifest"}:
                item = validate(data["manifest"])
                source = "local"
            else:
                if set(data) != {"id", "version"} or not all(isinstance(v, str) for v in data.values()):
                    fail(422, "请指定扩展 ID 和版本")
                row = self.db.execute(
                    "SELECT * FROM packages WHERE id=? AND version=?", (data["id"], data["version"])
                ).fetchone()
                if not row:
                    fail(404, "找不到该版本")
                item, source = validate(parse(row["manifest"])), row["source"]
                if (
                    digest(item) != row["sha"]
                    or item["id"] != data["id"]
                    or item["version"] != data["version"]
                ):
                    fail(409, "清单摘要不一致")
            self._check(item, source)
            previous = next(
                (r for r in self._rows(True, item["id"]) if r["manifest"]["version"] == r["current"]), None
            )
            if previous and version(item) <= version(previous["manifest"]):
                fail(409, "当前已安装相同或更新版本，请使用回滚")
            expires = int(time.time()) + 300
            plan_id = secrets.token_hex(16)
            self.db.execute("DELETE FROM plans WHERE expires<=?", (time.time(),))
            if self.db.execute("SELECT COUNT(*) FROM plans").fetchone()[0] >= 512:
                fail(429, "待确认计划过多，请稍后再试")
            self.db.execute(
                "INSERT INTO plans VALUES(?,?,?,?,?,?)",
                (plan_id, actor, self._revision(), expires, source, canonical(item)),
            )
            return dict(
                planId=plan_id,
                revision=self._revision(),
                expires=expires,
                manifest=item,
                sha256=digest(item),
                source=source,
                permissions=permissions(item),
                added=sorted(set(permissions(item)) - set(previous["permissions"] if previous else [])),
                colors=palette(item["theme"]) if item["kind"] == "theme" else None,
            )

    def change(self, actor, request_id, revision, op, ident, data, *, synced=False):
        if not re.fullmatch(r"[A-Za-z0-9_-]{8,80}", request_id):
            fail(422, "需要 Idempotency-Key")
        fingerprint = digest(["sync" if synced else op, ident, revision, {} if synced else data])
        with self.lock, self.db:
            self.db.execute("BEGIN IMMEDIATE")
            prior = self.db.execute(
                "SELECT * FROM audit WHERE actor=? AND request=?", (actor, request_id)
            ).fetchone()
            if prior:
                if prior["fingerprint"] != fingerprint:
                    fail(409, "请求编号已用于其他操作")
                return parse(prior["result"])
            if revision != str(self._revision()):
                fail(412, "扩展列表已变化，请刷新后重试")
            if op == "index":
                if not self.key:
                    fail(403, "尚未配置目录公钥")
                index = verify_index(canonical(data), self.key)
                seq = index["sequence"]
                if seq <= self.db.execute("SELECT sequence FROM state").fetchone()[0]:
                    fail(409, "目录版本已过期")
                for package in index["packages"]:
                    self._register(package, "market")
                for sha in index["revoked"]:
                    self.db.execute("INSERT OR IGNORE INTO withdrawn VALUES(?)", (sha,))
                self.db.execute("""DELETE FROM installed WHERE EXISTS (
                    SELECT 1 FROM packages p JOIN withdrawn w ON w.sha=p.sha
                    WHERE installed.id=p.id AND installed.version=p.version)""")
                self.db.execute("UPDATE state SET sequence=?", (seq,))
                item, state, source = dict(id="catalog", version=str(seq)), "updated", "market"
            elif op == "apply":
                if set(data) != {"planId"} or not isinstance(data["planId"], str):
                    fail(422, "请先生成安装计划")
                plan = self.db.execute(
                    "SELECT * FROM plans WHERE id=? AND actor=?", (data["planId"], actor)
                ).fetchone()
                if not plan or plan["expires"] <= time.time() or str(plan["revision"]) != revision:
                    fail(412, "安装计划已失效")
                item, source = parse(plan["manifest"]), plan["source"]
                validate(item)
                self._register(item, source)
                self.db.execute("INSERT OR IGNORE INTO applied VALUES(?)", (digest(item),))
                self.db.execute(
                    "INSERT OR REPLACE INTO installed VALUES(?,?,0)", (item["id"], item["version"])
                )
                self.db.execute("DELETE FROM plans WHERE id=?", (data["planId"],))
                state = "disabled"
            else:
                if (
                    op not in ("enable", "disable", "rollback", "uninstall")
                    or data
                    or not re.fullmatch(ID, ident)
                ):
                    fail(422, "未知扩展操作")
                rows = [r for r in self._rows(True, ident) if r["used"]]
                installed = next((r for r in rows if r["manifest"]["version"] == r["current"]), None)
                if not installed:
                    fail(404, "尚未安装")
                item, source = installed["manifest"], installed["source"]
                if op == "uninstall":
                    self.db.execute("DELETE FROM installed WHERE id=?", (ident,))
                    state = "uninstalled"
                else:
                    if op == "rollback":
                        item = max(
                            (r["manifest"] for r in rows if version(r["manifest"]) < version(item)),
                            key=version,
                            default=None,
                        )
                        if not item:
                            fail(409, "无可用历史版本")
                    self.db.execute(
                        "UPDATE installed SET enabled=?,version=? WHERE id=?",
                        (op == "enable", item["version"], ident),
                    )
                    state = "enabled" if op == "enable" else "disabled"
            if self.db.execute("SELECT COUNT(*) FROM installed WHERE enabled=1").fetchone()[0] > 64:
                fail(409, "同时启用的扩展不能超过 64 个")
            self.db.execute("UPDATE state SET revision=revision+1")
            result = dict(
                id=item["id"],
                version=item["version"],
                state=state,
                revision=self._revision(),
                requestId=request_id,
                source=source,
                sha256=digest(data if op == "index" else item),
                permissions=[] if op == "index" else permissions(item),
            )
            self.db.execute(
                "INSERT INTO audit VALUES(?,?,?,?,?,?)",
                (actor, request_id, fingerprint, op, int(time.time()), canonical(result)),
            )
            return result

    def storage(self, plugin, key, *, revision=None, value=None):
        """Internal Python plugins only. Tombstones prevent stale creates after deletion."""
        if not isinstance(key, str) or not re.fullmatch(r"[a-zA-Z0-9_.-]{1,64}", key):
            fail(422, "存储键无效")
        with self.lock, self.db:
            if revision is not None:
                self.db.execute("BEGIN IMMEDIATE")
            row = self.db.execute(
                "SELECT revision,value FROM private_data WHERE plugin=? AND key=?", (plugin, key)
            ).fetchone()
            current = row["revision"] if row else 0
            if revision is None:
                return dict(revision=current, value=parse(row["value"]) if row and row["value"] else None)
            if type(revision) is not int or revision != current:
                fail(412, "数据已变化")
            raw = canonical(value) if value is not None else None
            if raw:
                parse(raw)
            if (
                not row
                and self.db.execute("SELECT COUNT(*) FROM private_data WHERE plugin=?", (plugin,)).fetchone()[
                    0
                ]
                >= 128
            ):
                fail(409, "存储键数量已达上限")
            self.db.execute(
                "INSERT OR REPLACE INTO private_data VALUES(?,?,?,?)", (plugin, key, current + 1, raw)
            )
            return dict(revision=current + 1, value=value)

    def events(self, after):
        with self.lock:
            rows = self.db.execute(
                "SELECT operation,result FROM audit WHERE rowid>? ORDER BY rowid LIMIT 100", (after,)
            )
            entries = []
            for row in rows:
                data = parse(row["result"])
                entries.append(
                    dict(
                        operation=row["operation"],
                        revision=data["revision"],
                        id=data["id"],
                        version=data["version"],
                        state=data["state"],
                    )
                )
            return dict(
                items=entries, cursor=entries[-1]["revision"] if entries else after, revision=self._revision()
            )

    def history(self):
        with self.lock:
            return [
                dict(parse(row["result"]), operation=row["operation"], at=row["time"], actor=row["actor"])
                for row in self.db.execute("SELECT * FROM audit ORDER BY rowid DESC LIMIT 100")
            ]


async def fetch_index(url):
    """Only fetch a fixed administrator-configured HTTPS endpoint, with no ambient credentials."""
    import httpx

    try:
        address = urlsplit(url)
        if (
            address.scheme != "https"
            or not address.hostname
            or address.username
            or address.password
            or address.query
            or address.fragment
        ):
            fail(503, "目录地址须为不带凭证的 HTTPS 地址")
        async with httpx.AsyncClient(timeout=5, trust_env=False, follow_redirects=False) as client:
            async with client.stream("GET", url, headers={"Accept-Encoding": "identity"}) as response:
                if (
                    response.status_code != 200
                    or response.headers.get("content-encoding", "identity") != "identity"
                ):
                    fail(502, "目录获取失败，保留本地版本")
                raw = bytearray()
                async for block in response.aiter_raw():
                    if len(raw) + len(block) > 2**20:
                        fail(413, "签名目录超过 1 MiB")
                    raw.extend(block)
                return parse(raw, 2**20)
    except (httpx.HTTPError, httpx.InvalidURL) as exc:
        raise HTTPException(502, "无法连接目录，保留本地版本") from exc


def install(app, require_auth, home, *, path, is_owner, public_key="", market_url="", trust_proxy=False):
    try:
        registry = Registry(path, public_key)
    except (sqlite3.Error, HTTPException, ValueError):
        # A damaged optional registry must not prevent owner login or terminal recovery.
        logging.getLogger(__name__).exception("Extension registry unavailable")
        registry = None
    app.state.extensions = registry
    refreshing = asyncio.Lock()
    if registry is not None:
        app.router.add_event_handler("shutdown", registry.close)

    def authorize(request):
        require_auth(request)
        if not is_owner(request):
            fail(403, "仅管理员可用")
        if registry is None:
            fail(503, "扩展库不可用，请检查服务端日志")
        if request.method == "POST":
            origin = request.headers.get("origin")
            scheme = (
                "https"
                if trust_proxy and request.headers.get("x-forwarded-proto") == "https"
                else request.url.scheme
            )
            if (origin and origin != f"{scheme}://{request.url.netloc}") or request.headers.get(
                "sec-fetch-site"
            ) not in (None, "same-origin", "none"):
                fail(403, "请求来源不匹配")
            if request.headers.get("content-type", "").split(";")[0].strip() != "application/json":
                fail(415, "需要 JSON")
        return "owner"

    @app.get(PREFIX + "/catalog")
    def catalog(request: Request):
        authorize(request)
        result = registry.catalog()
        tag = '"ext-%d"' % result["revision"]
        headers = {"ETag": tag, "Cache-Control": "private, no-cache"}
        if request.headers.get("if-none-match") == tag:
            return Response(status_code=304, headers=headers)
        return JSONResponse(result, headers=headers)

    @app.get(PREFIX + "/installed")
    def installed(request: Request):
        authorize(request)
        result = registry.catalog(True)
        result["online"] = bool(public_key and market_url)
        return JSONResponse(result, headers={"Cache-Control": "no-store"})

    @app.get(PREFIX + "/events")
    def events(request: Request, after: int = 0):
        authorize(request)
        if not 0 <= after < 2**63:
            fail(422, "游标无效")
        return registry.events(after)

    @app.get(PREFIX + "/audit")
    def audit(request: Request):
        authorize(request)
        return JSONResponse({"items": registry.history()}, headers={"Cache-Control": "no-store"})

    async def execute(request, op, ident=""):
        actor = authorize(request)
        limit = 2**20 if op == "index" else LIMIT + 128
        raw = bytearray()
        async for block in request.stream():
            if len(raw) + len(block) > limit:
                fail(413, "超出导入大小限制")
            raw.extend(block)
        try:
            data = parse(bytes(raw), limit)
            synced = op == "sync"
            if synced:
                if data or not public_key or not market_url:
                    fail(422, "未配置目录或提供了多余参数")
                if refreshing.locked():
                    fail(429, "正在获取目录")
                async with refreshing:
                    try:
                        data = await asyncio.wait_for(fetch_index(market_url), 8)
                    except asyncio.TimeoutError:
                        fail(504, "目录连接超时，保留本地版本")
                op = "index"
            if op == "plan":
                return await asyncio.to_thread(registry.plan, actor, data)
            result = await asyncio.to_thread(
                registry.change,
                actor,
                request.headers.get("idempotency-key", ""),
                request.headers.get("if-match", "").strip('"'),
                op,
                ident,
                data,
                synced=synced,
            )
            await asyncio.to_thread(reset_theme)
            return result
        except ValueError as exc:
            fail(422, str(exc))
        except sqlite3.Error:
            fail(503, "扩展状态保存失败，请稍后重试")

    @app.post(PREFIX + "/{op}")
    async def operation(request: Request, op: str):
        if op not in ("plan", "apply", "index", "sync"):
            fail(404, "未知操作")
        return await execute(request, op)

    @app.post(PREFIX + "/{ident}/{op}")
    async def switch(request: Request, ident: str, op: str):
        if op not in ("enable", "disable", "rollback", "uninstall"):
            fail(404, "未知操作")
        return await execute(request, op, ident)

    def reset_theme():
        theme = home.get_prefs().get("theme")
        if theme and not allowed_theme(theme):
            home.set_pref("theme", "orca")

    def allowed_theme(name):
        return name in BUILTIN_THEMES or (
            registry is not None and any(row["name"] == name for row in registry.catalog()["themes"])
        )

    return allowed_theme
