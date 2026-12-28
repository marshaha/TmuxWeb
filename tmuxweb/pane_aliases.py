"""Cross-directory search labels. Never resolve transport or permissions using a label."""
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


def annotate(hosts):
    groups = {}
    for host in hosts:
        fed = host.get("kind") == "fed"
        for pane in host.get("panes") or ():
            pane.pop("search_aliases", None)
            if not pane.get("number"):
                continue
            key = pane.get("pane_fingerprint") if fed else fingerprint(pane)
            prefix = host.get("prefix") if fed else ""
            if not key or fed and not prefix:
                continue
            groups.setdefault(key, [[], []])[int(fed)].append((pane, f'{prefix}#{pane["number"]}'))
    for direct, child in groups.values():
        if len(direct) == len(child) == 1:
            a, b = direct[0], child[0]
            a[0]["search_aliases"] = [b[1]]
            b[0]["search_aliases"] = [a[1]]
