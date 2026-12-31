"""Cross-directory search and read-only collaboration history. Never resolve transport or permissions using a label."""
import hashlib
import json
import re


def fingerprint(pane):
    raw = str(pane.get("pane_id") or pane.get("id") or "").split("~")[-1]
    pid = str(pane.get("pane_pid") or "")
    session = pane.get("session")
    if not re.fullmatch(r"%\d+", raw) or not pid.isdigit() or not session:
        return ""
    fields = [raw, pid, session, str(pane.get("window")), str(pane.get("index"))]
    return hashlib.sha256(json.dumps(fields).encode()).hexdigest()[:32]


def _pairs(hosts):
    groups = {}
    for host in hosts:
        fed = host.get("kind") == "fed"
        for pane in host.get("panes") or ():
            if not pane.get("number"):
                continue
            key = pane.get("pane_fingerprint") if fed else fingerprint(pane)
            prefix = host.get("prefix") if fed else ""
            if not key or fed and not prefix:
                continue
            groups.setdefault(key, [[], []])[int(fed)].append((pane, f'{prefix}#{pane["number"]}', host))
    for direct, child in groups.values():
        if len(direct) == len(child) == 1:
            yield direct[0], child[0]


def annotate(hosts):
    for host in hosts:
        for pane in host.get("panes") or ():
            pane.pop("search_aliases", None)
    for a, b in _pairs(hosts):
        a[0]["search_aliases"] = [b[1]]
        b[0]["search_aliases"] = [a[1]]


def history_ids(hosts, pane_id):
    """Match only one direct + one federated route in the current snapshot.

    Search labels are display data. Never follow labels supplied by a peer or
    match a bare tmux pane number across machines.
    """
    for direct, child in _pairs(hosts):
        ids = {direct[0].get("id"), child[0].get("id")}
        if pane_id not in ids or not all(ids):
            continue
        if any(h.get("stale") or h.get("status") != "online" for h in (direct[2], child[2])):
            break
        if direct[0]["id"].split("~")[-1] == child[0]["id"].split("~")[-1]:
            return ids
    return {pane_id}
