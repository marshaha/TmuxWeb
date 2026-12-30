"""Project and notice rollups for both Home clients. No per-pane I/O."""
import hashlib
import re

_TASK = re.compile(r"^ {0,3}[-*+] \[([ xX])\][ \t]+\S")
_FENCE = re.compile(r"^ {0,3}(`{3,}|~{3,})")


def checklist(body):
    """Only count published Markdown task items, never infer completion from idle panes."""
    done = total = 0
    next_item = ""
    fence = ""
    for line in body.splitlines():
        mark = _FENCE.match(line)
        if mark:
            if not fence:
                fence = mark[1]
            elif mark[1].startswith(fence) and not line[mark.end():].strip():
                fence = ""
        elif not fence:
            item = _TASK.match(line)
            if item:
                total += 1
                done += item[1] != " "
                if item[1] == " " and not next_item:
                    next_item = line[item.end()-1:].strip()[:160]
    return {"done": done, "total": total, "next": next_item} if total else None


def build(cards, snapshot, states, known, favorites, *, truncate=True, dismissed=()):
    """Only publications create groups. Membership and status are annotations."""
    aliases = {s["handle"].lower(): pane for pane, s in states.items() if s.get("handle")}
    titles = {item["pane_id"]: item["title"] for item in favorites if item.get("title")}
    groups = {}
    members = {}
    for card in cards:
        pane = card["pane_id"]
        pane = aliases.get(pane.lower(), pane)
        card["pane_id"] = pane
        body = card["body"]
        if "[" in body:
            progress = checklist(body)
            if progress:
                card["progress"] = progress
        if truncate and len(body) > 1200:
            card.update(body=body[:1200], truncated=True)
        if not pane:
            key = "post:" + card["id"]
            if card["kind"] == "alert":
                key = "alert:" + hashlib.sha256(card["title"].encode()).hexdigest()[:24]
            groups.setdefault(key, dict(id=key, ids=[]))["ids"].append(card["id"])
            continue
        state, meta = states.get(pane, {}), known.get(pane, {})
        status = "needs" if state.get("needs_input") else state.get("status") or "unknown"
        title = (titles.get(pane) or meta.get("custom_name") or state.get("title")
                 or meta.get("title") or state.get("session") or pane)
        card["ref"] = state.get("handle") or pane
        for name in snapshot["memberships"].get(pane) or [None]:
            if (card["id"], name) in dismissed:
                continue
            key = "project:"+name if name else "session:"+pane
            group = groups.setdefault(key, dict(id=key, name=name or title, members=[], ids=[],
                                                busy=0, needs=0, alerts=0))
            if (key, pane) not in members:
                member = dict(id=pane, status=status, host=state.get("host_name") or meta.get("host_name") or "",
                              ref=card["ref"], title=title, ids=[])
                members[key, pane] = member
                group["members"].append(member)
                group["busy"] += status == "busy"
                group["needs"] += status == "needs"
            members[key, pane]["ids"].append(card["id"])
            group["ids"].append(card["id"])
            group["alerts"] += card["kind"] == "alert"
    # Cards arrive newest first, so dict insertion order is the latest update per group.
    return list(groups.values())


def calls(jobs, routes, states, pane="", limit=40):
    """Bounded relay metadata only. Never include prompt, reply, keys or side-chat IDs."""
    import time
    from tmuxweb.relay_jobs import stale
    cutoff = time.time() - 86400
    with jobs.lock:
        rows = jobs.db.execute("""
            SELECT c.id, c.parent, c.child, c.created, c.received_at, c.deadline, c.progress,
                   CASE WHEN j.call IS NOT NULL THEN 'task'
                        WHEN c.source='message' THEN 'send_agent' ELSE 'ask_agent' END AS tool,
                   coalesce(j.status,c.status) AS status, j.owner, j.heartbeat_at, j.updated, j.delivery
            FROM calls c LEFT JOIN relay_jobs j ON j.call=c.id
            WHERE c.created>=? AND (j.call IS NOT NULL OR c.source IN ('mcp','message'))
              AND (?='' OR c.parent=? OR c.child=?)
            ORDER BY c.created DESC LIMIT ?""", (cutoff,pane,pane,pane,limit)).fetchall()
    with routes.lock:
        bots = dict(routes.db.execute("SELECT name,display_name FROM ext_bots"))
        sends = routes.db.execute("""
            SELECT t.rowid,t.bot,t.child,t.created,t.state FROM ext_tasks t
            JOIN ext_routes r ON r.bot=t.bot AND r.grant_id=t.grant_id
            WHERE t.created>=? AND (?='' OR t.child=?)
            ORDER BY t.created DESC LIMIT ?""", (cutoff,pane,pane,limit)).fetchall()

    def label(ref):
        if ref.startswith("ext:"):
            return bots.get(ref[4:]) or ref
        return states.get(ref, {}).get("handle") or ref or "MCP"

    def item(ident, parent, child, created, tool, status):
        return dict(id=ident, sender=label(parent), target=label(child), created=created,
                    sender_id=parent, target_id=child,
                    tool=tool, status=status, pane=child if child in states else "")
    result = []
    for row in rows:
        status = row["status"]
        if row["tool"] == "task":
            if row["delivery"] == "revoked":
                status = "revoked"
            elif stale(row):
                status = "stale"
        elif status == "running" and row["deadline"] and row["deadline"] < time.time():
            status = "stale"
        elif row["tool"] == "send_agent" and status == "ok":
            status = "received" if row["received_at"] else ("pasted" if row["progress"] == "pasted" else "submitted")
        parent = "ext:" + row["owner"] if row["owner"] else row["parent"]
        result.append(item(row["id"], parent, row["child"], row["created"], row["tool"], status))
    for row in sends:
        ident = "send:" + str(row["rowid"])
        result.append(item(ident, "ext:"+row["bot"], row["child"], row["created"],
                           "send_agent", row["state"]))
    return sorted(result, key=lambda r: -r["created"])[:limit]
