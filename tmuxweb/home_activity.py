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


def build(cards, snapshot, states, known, favorites):
    """Each group references shared cards by ID, including multi-project memberships."""
    aliases = {}
    for pane_id, state in states.items():
        if state.get("handle"):
            aliases[state["handle"].lower()] = pane_id
    titles = {item["pane_id"]: item["title"] for item in favorites if item.get("title")}
    projects = {}
    for pane, names in snapshot["memberships"].items():
        state, meta = states.get(pane, {}), known.get(pane, {})
        status = "needs" if state.get("needs_input") else state.get("status") or "unknown"
        row = dict(id=pane, status=status, host=state.get("host_name") or meta.get("host_name") or "",
                   ref=state.get("handle") or pane,
                   title=titles.get(pane) or meta.get("custom_name") or state.get("title")
                   or meta.get("title") or state.get("session") or pane)
        for name in names:
            group = projects.setdefault(name, dict(id="project:"+name, name=name, members=[], ids=[],
                                                   busy=0, needs=0, alerts=0))
            group["members"].append(row)
            group["busy"] += status == "busy"
            group["needs"] += status == "needs"

    other = {}
    for card in cards:
        pane = card["pane_id"]
        pane = aliases.get(pane.lower(), pane)
        card["pane_id"] = pane
        if pane and pane in states:
            card["ref"] = states[pane].get("handle") or pane
        body = card["body"]
        if "[" in body:
            progress = checklist(body)
            if progress:
                card["progress"] = progress
        if len(body) > 1200:
            card.update(body=body[:1200], truncated=True)
        names = snapshot["memberships"].get(pane, ())
        if names:
            for name in names:
                projects[name]["ids"].append(card["id"])
                projects[name]["alerts"] += card["kind"] == "alert"
        else:
            key = "post:" + card["id"]
            if card["kind"] == "alert":
                source = pane + "\0" + card["title"]
                key = "alert:" + hashlib.sha256(source.encode()).hexdigest()[:24]
            other.setdefault(key, dict(id=key, ids=[]))["ids"].append(card["id"])

    order = {"needs": 0, "busy": 1, "idle": 2}
    for group in projects.values():
        group["members"].sort(key=lambda m: (order.get(m["status"], 3), m["title"]))
    groups = sorted(projects.values(), key=lambda g: (
        -g["needs"], -g["busy"], not g["ids"], g["name"].casefold()))
    return groups + list(other.values())
