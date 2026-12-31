"""Read-only owner view. A task finishing and a bot taking its notice are independent events."""
import json
import time
from typing import Literal

from fastapi import HTTPException
from pydantic import BaseModel, Field

from tmuxweb import bot_mailbox, relay_jobs


class Query(BaseModel):
    search: str = Field("", max_length=200)
    state: Literal["", "queued", "running", "stale", "succeeded", "failed", "cancelled",
                   "pending", "claimed", "replied", "message", "archived"] = ""
    item: str = Field("", max_length=100)
    before: float = Field(0, ge=0, allow_inf_nan=False)
    tie: str = Field("", max_length=100)


def _mail(row):
    state = bot_mailbox.status_of(row)
    if state == "pending" and not row["needs_reply"] and row["delivered"]:
        state = "delivered"
    return dict(status=state, id=row["id"], archived=row["archived"], created=row["created"], delivered=row["delivered"],
                claimed=row["claimed"], answered=row["answered"], notified=row["notified"],
                claim_until=row["claim_until"] if row["needs_reply"] and not row["answered"] else 0,
                handoff=row["handoff"])


def _notice(row):
    # Only internally generated status notices. A progress message may share the
    # same request_id, and may itself have been claimed before the job finished.
    if row["caller"] or row["sender"] or row["needs_reply"]:
        return None
    if row["notice_grant"]:
        return row["request_id"], row["chat_id"]
    if not row["text"].startswith("{"):
        return None
    try:
        event = json.loads(row["text"])
    except (ValueError, RecursionError):
        return None
    if isinstance(event, dict) and event.get("event") == "task_status":
        rid, chat = event.get("request_id"), event.get("chat_id", "")
        if (isinstance(rid, str) and rid and isinstance(chat, str)
                and (not row["request_id"] or row["request_id"] == rid)
                and row["chat_id"] == chat):
            return rid, chat


def _records(mailbox, store, name, query):
    # Bound history to the existing mailbox retention period. Read only short
    # previews until a single row is opened. Never hold the two DB locks together.
    detail = query.item
    with mailbox.lock:
        bot = mailbox.db.execute("SELECT created FROM ext_bots WHERE name=?", (name,)).fetchone()
        if not bot:
            raise HTTPException(404, "没有这个外部机器人")
        since = max(bot[0], time.time() - bot_mailbox.KEEP)
        args = dict(bot=name, since=since, born=bot[0], q=query.search.strip().lower(), item=detail)
        mail = mailbox.db.execute("""SELECT id,caller,sender,request_id,chat_id,needs_reply,created,notice_grant,
            delivered,answered,claimed,claim_until,handoff,notified,archived,
            CASE WHEN :item='mail:'||id THEN text ELSE substr(text,1,512) END AS text,
            CASE WHEN :item='mail:'||id THEN reply ELSE '' END AS reply,
            CASE WHEN :q='' THEN 1 ELSE instr(lower(text),:q) OR instr(lower(reply),:q) END AS hit
            FROM ext_requests WHERE bot=:bot AND created>=:since
            AND (:item='' OR :item='mail:'||id OR (caller='' AND sender='' AND needs_reply=0))""", args).fetchall()
        sends = mailbox.db.execute("""SELECT t.request_id,t.chat_id,t.created,t.state AS status,
            coalesce(r.handle,t.child) AS target,
            CASE WHEN :item='' THEN substr(t.message,1,140) ELSE t.message END AS text,
            CASE WHEN :item='' THEN '' ELSE t.result END AS reply,
            CASE WHEN :q='' THEN 1 ELSE instr(lower(t.message),:q) OR instr(lower(t.result),:q) END AS hit
            FROM ext_tasks t LEFT JOIN ext_routes r ON t.grant_id=r.grant_id AND t.bot=r.bot
            WHERE t.bot=:bot AND t.created>=:since AND (:item='' OR :item='send:'||t.request_id)""", args).fetchall()
    with store.lock:
        jobs = store.db.execute("""SELECT j.request_id, json_extract(j.binding,'$.chat_id') AS chat_id,
            j.created,j.status,j.target,j.updated,j.heartbeat_at,j.last_active_at,j.delivery,j.started,j.dispatched,
            CASE WHEN :item='' THEN substr(c.question,1,140) ELSE c.question END AS text,
            CASE WHEN :q='' THEN 1 ELSE instr(lower(c.question),:q) OR instr(lower(j.result),:q) END AS hit
            FROM relay_jobs j JOIN calls c ON c.id=j.call
            WHERE j.owner!='' AND j.owner=:bot AND j.created>=:born
            AND (j.created>=:since OR j.status IN ('queued','running'))
            AND (:item='' OR :item='job:'||j.request_id)""", args).fetchall()

    notices = {}
    for row in mail:
        key = _notice(row)
        if key:
            notices[key] = row
            continue
        yield dict(key="mail:"+row["id"], kind="mail", request_id=row["request_id"] or row["id"],
                   chat_id=row["chat_id"], target=row["sender"] or row["caller"] or "MCP",
                   text=row["text"] if detail else row["text"][:140], reply=row["reply"],
                   hit=row["hit"], needs_reply=bool(row["needs_reply"]), **_mail(row))

    for kind, rows in (("job", jobs), ("send", sends)):
        for row in rows:
            item = dict(row, kind=kind, key=kind+":"+row["request_id"])
            if kind == "job":
                item["stale"] = relay_jobs.stale(row)
                if detail or (row["status"] not in relay_jobs.FINAL and row["delivery"] != "revoked"):
                    fresh = store.lookup(row["request_id"], name)
                    if not fresh:
                        continue
                    current = relay_jobs.public(fresh)
                    if not detail:
                        # A job may finish between these reads. Keep even a racing
                        # 500 kB error off the preview path.
                        current = {k: v for k, v in current.items() if k in (
                            "status", "delivery", "heartbeat_at", "updated", "queue_position",
                            "blocking_reason", "stale")}
                    item.update(current)
                    item["started"], item["dispatched"] = fresh["started"], fresh["dispatched"]
                if item["delivery"] == "revoked":
                    item["status"] = "revoked"
                if item["status"] in relay_jobs.FINAL:
                    # The protocol also writes heartbeat_at on finish.
                    item["heartbeat_at"] = None
            notice = notices.pop((row["request_id"], row["chat_id"] or ""), None)
            if notice and notice["created"] >= row["created"]:
                item["notice"] = _mail(notice)
            yield item

    # A task may have aged out before its notice. Keep standalone notices visible.
    for (rid, chat), row in notices.items():
        yield dict(key="mail:"+row["id"], kind="mail", request_id=rid, chat_id=chat,
                   target="Relay", text=row["text"], hit=row["hit"], **_mail(row))


def activity(mailbox, store, name, query):
    items = []
    for item in _records(mailbox, store, name, query):
        hit = item.pop("hit")
        if query.item:
            if item["key"] == query.item:
                return {"item": item}
            continue
        if query.before and (item["created"], item["key"]) >= (query.before, query.tie):
            continue
        if not hit and query.search.strip().lower() not in " ".join(
                item[k] or "" for k in ("request_id", "target", "chat_id")).lower():
            continue
        states = {item["status"], item.get("notice", {}).get("status", "")}
        if item["status"] == "archived" and query.state != "archived":
            continue
        if item["status"] == "ready":
            states.add("replied")
        if item.get("stale"):
            states.add("stale")
        if item["kind"] != "job":
            states.add("message")
        if query.state and query.state not in states:
            continue
        items.append(item)
    if query.item:
        raise HTTPException(404, "记录已过期或不存在")
    items.sort(key=lambda i: (i["created"], i["key"]), reverse=True)
    return {"items": items[:20], "more": len(items) > 20}
