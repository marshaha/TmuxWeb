"""Optional publisher service and offline review CLI. Never loaded by the console."""

import argparse
import base64
from contextlib import contextmanager
import os
from pathlib import Path
import re
import secrets
import sqlite3
import time
from urllib.parse import urlsplit

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from fastapi import FastAPI, HTTPException, Query, Request
from fastapi.responses import Response

from .extension_manifest import LIMIT, canonical, digest, label, parse, validate, verify_index

MAX_INDEX = 1 << 20


def public_key(key):
    return base64.b64encode(key.public_key().public_bytes_raw()).decode()


def generate(path):
    key = Ed25519PrivateKey.generate()
    with open(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "wb") as file:
        file.write(key.private_bytes_raw())
    return public_key(key)


@contextmanager
def transaction(path, write=False):
    db = sqlite3.connect(path, timeout=5)
    db.row_factory = sqlite3.Row
    try:
        with db:
            if write:
                db.execute("BEGIN IMMEDIATE")
            yield db
    finally:
        db.close()


class Market:
    def __init__(self, path):
        self.path = path
        with transaction(path) as db:
            db.executescript("""
                PRAGMA journal_mode=WAL;
                CREATE TABLE IF NOT EXISTS submissions(
                    ticket TEXT PRIMARY KEY, publisher TEXT, id TEXT, version TEXT, sha TEXT,
                    content BLOB, state TEXT, reason TEXT, created INTEGER);
                CREATE UNIQUE INDEX IF NOT EXISTS immutable ON submissions(id,version)
                    WHERE state != 'rejected';
                CREATE TABLE IF NOT EXISTS publication(sequence INTEGER PRIMARY KEY, content BLOB);
            """)

    def submit(self, publisher, payload):
        if set(payload) != {"manifest", "source", "changes"}:
            raise ValueError("需要 manifest、source 和 changes")
        item = validate(payload["manifest"])
        if item["id"].split(".")[0] != publisher or publisher in ("tmuxweb", "example", "system"):
            raise ValueError("发布者与清单命名空间不匹配")
        label(payload["changes"], 1000)
        label(payload["source"], 512)
        source = urlsplit(payload["source"])
        if source.scheme != "https" or not source.hostname or source.username or source.password:
            raise ValueError("请提供公开的 HTTPS 源码地址")
        with transaction(self.path, True) as db:
            count = db.execute(
                "SELECT count(*) FROM submissions WHERE publisher=? AND state='pending'", (publisher,)
            ).fetchone()[0]
            if count >= 50:
                raise ValueError("待审数量已达上限")
            ticket = secrets.token_hex(16)
            try:
                db.execute(
                    "INSERT INTO submissions VALUES(?,?,?,?,?,?,?,?,?)",
                    (
                        ticket,
                        publisher,
                        item["id"],
                        item["version"],
                        digest(item),
                        canonical(payload),
                        "pending",
                        "",
                        int(time.time()),
                    ),
                )
            except sqlite3.IntegrityError as exc:
                raise ValueError("版本已提交，请查询原投稿或提升版本号") from exc
        return dict(id=ticket, state="pending", sha256=digest(item))

    def submissions(self, publisher=None, ticket=None):
        with transaction(self.path) as db:
            query = "SELECT * FROM submissions"
            args = []
            if ticket:
                query += " WHERE ticket=?"
                args.append(ticket)
                if publisher:
                    query += " AND publisher=?"
                    args.append(publisher)
            else:
                query += " WHERE state='pending' ORDER BY created LIMIT 100"
            return [
                dict(
                    id=row["ticket"],
                    state=row["state"],
                    reason=row["reason"],
                    sha256=row["sha"],
                    **parse(row["content"], LIMIT + 8192),
                )
                for row in db.execute(query, args)
            ]

    def index(self):
        with transaction(self.path) as db:
            row = db.execute("SELECT content FROM publication ORDER BY sequence DESC LIMIT 1").fetchone()
            return row[0] if row else None

    def review(self, ticket, decision, key=None, reason=""):
        if decision in ("reject", "revoke"):
            label(reason, 500)
        with transaction(self.path, True) as db:
            row = db.execute("SELECT * FROM submissions WHERE ticket=?", (ticket,)).fetchone()
            expected = "approved" if decision == "revoke" else "pending"
            if not row or row["state"] != expected or decision not in ("approve", "reject", "revoke"):
                raise ValueError("投稿不存在或审核状态已改变")
            state = {"approve": "approved", "reject": "rejected", "revoke": "revoked"}[decision]
            db.execute("UPDATE submissions SET state=?, reason=? WHERE ticket=?", (state, reason, ticket))
            if decision == "reject":
                return
            prior = db.execute("SELECT content FROM publication ORDER BY sequence DESC LIMIT 1").fetchone()
            index = (
                verify_index(prior[0], public_key(key))
                if prior
                else dict(sequence=0, packages=[], revoked=[])
            )
            item = validate(parse(row["content"], LIMIT + 8192)["manifest"])
            if digest(item) != row["sha"] or item["id"] != row["id"] or item["version"] != row["version"]:
                raise ValueError("投稿内容已变化")
            if decision == "revoke":
                index["revoked"].append(row["sha"])
                index["packages"] = [p for p in index["packages"] if digest(p) != row["sha"]]
            else:
                if any(p["id"] == item["id"] and p["kind"] != item["kind"] for p in index["packages"]):
                    raise ValueError("同一扩展不能改变类型")
                index["packages"].append(item)
            index["sequence"] += 1
            index["signature"] = base64.b64encode(key.sign(canonical(index))).decode()
            raw = canonical(index)
            verify_index(raw, public_key(key))
            db.execute("INSERT INTO publication VALUES(?,?)", (index["sequence"], raw))
            db.execute("DELETE FROM publication WHERE sequence<?", (index["sequence"] - 1,))


def create_market(path, authors):
    market = Market(path)
    app = FastAPI(docs_url=None, redoc_url=None)
    if (
        not isinstance(authors, dict)
        or len(set(authors.values())) != len(authors)
        or not all(
            re.fullmatch("[a-z][a-z0-9-]{0,39}", p) and re.fullmatch("[A-Za-z0-9_-]{32,128}", t)
            for p, t in authors.items()
        )
    ):
        raise ValueError("发布者或令牌格式无效")

    def author(request):
        auth = request.headers.get("authorization", "").encode()
        for name, token in authors.items():
            if secrets.compare_digest(auth, ("Bearer " + token).encode()):
                return name
        raise HTTPException(401, "需要发布者令牌")

    @app.post("/v1/submissions", status_code=201)
    async def submit(request: Request):
        from asyncio import to_thread

        name = author(request)
        raw = bytearray()
        async for chunk in request.stream():
            if len(raw) + len(chunk) > LIMIT + 8192:
                raise HTTPException(413, "投稿过大")
            raw.extend(chunk)
        try:
            return await to_thread(market.submit, name, parse(raw, LIMIT + 8192))
        except ValueError as error:
            raise HTTPException(422, str(error)) from error

    @app.get("/v1/submissions/{ticket}")
    def status(request: Request, ticket: str):
        rows = market.submissions(author(request), ticket)
        if not rows:
            raise HTTPException(404, "找不到投稿")
        return rows[0]

    @app.get("/v1/index")
    def index(request: Request):
        raw = market.index()
        if not raw:
            raise HTTPException(404, "目录尚未发布")
        etag = '"market-%d"' % parse(raw, MAX_INDEX)["sequence"]
        if request.headers.get("if-none-match") == etag:
            return Response(status_code=304, headers={"ETag": etag})
        return Response(raw, media_type="application/json", headers={"ETag": etag})

    @app.get("/v1/packages")
    def packages(
        q: str = Query("", max_length=100),
        kind: str = "",
        api: int = 1,
        offset: int = Query(0, ge=0),
        limit: int = Query(30, ge=1, le=100),
    ):
        items = []
        for item in parse(market.index() or b"{}", MAX_INDEX).get("packages", []):
            text = " ".join(item[k] for k in ("id", "name", "description")).casefold()
            if (
                item["manifestVersion"] == api
                and (not kind or item["kind"] == kind)
                and all(word in text for word in q.casefold().split())
            ):
                items.append(dict(manifest=item, sha256=digest(item), state="approved"))
        return dict(total=len(items), items=items[offset : offset + limit])

    @app.get("/v1/packages/{ident}/versions/{version}")
    def package(ident: str, version: str):
        for item in parse(market.index() or b"{}", MAX_INDEX).get("packages", []):
            if item["id"] == ident and item["version"] == version:
                return dict(manifest=item, sha256=digest(item), state="approved")
        raise HTTPException(404, "版本不存在或已撤回")

    return app


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", default="market.db")
    commands = parser.add_subparsers(dest="cmd", required=True)
    commands.add_parser("keygen").add_argument("key")
    commands.add_parser("list").add_argument("ticket", nargs="?")
    commands.add_parser("export").add_argument("output")
    serve = commands.add_parser("serve")
    serve.add_argument("authors")
    serve.add_argument("--port", type=int, default=8791)
    for op in ("approve", "reject", "revoke"):
        sub = commands.add_parser(op)
        sub.add_argument("ticket")
        if op != "reject":
            sub.add_argument("--key", required=True)
        if op != "approve":
            sub.add_argument("--reason", required=True)
    args = parser.parse_args()
    if args.cmd == "keygen":
        print(generate(args.key))
        return
    if args.cmd == "serve":
        import uvicorn

        uvicorn.run(
            create_market(args.db, parse(Path(args.authors).read_bytes())), host="127.0.0.1", port=args.port
        )
        return
    market = Market(args.db)
    if args.cmd == "list":
        print(canonical(market.submissions(ticket=args.ticket)).decode())
    elif args.cmd == "export":
        data = market.index()
        if not data:
            parser.error("目录尚未发布")
        Path(args.output).write_bytes(data)
    else:
        key = (
            Ed25519PrivateKey.from_private_bytes(Path(args.key).read_bytes())
            if hasattr(args, "key")
            else None
        )
        market.review(args.ticket, args.cmd, key, getattr(args, "reason", ""))


if __name__ == "__main__":
    main()
