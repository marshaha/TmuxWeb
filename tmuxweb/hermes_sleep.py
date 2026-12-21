"""Read-only Hermes checks shared by the controller and the standalone SSH owner."""

from contextlib import closing
from functools import lru_cache
import json
import os
import stat
from pathlib import Path
import re
import sqlite3
import subprocess
import time

import terminal_selection
from tmuxweb import hibernation as h, sleep_owner, snapshot_identity

ERRORS = (OSError, sqlite3.Error, ValueError, TypeError, KeyError, IndexError, subprocess.SubprocessError)


@lru_cache(maxsize=2)
def examples(root):
    """Only accept real idle examples, never busy, password or stashed-draft placeholders."""
    result = set()
    for path in (root / "locales").glob("*.yaml"):
        if not re.fullmatch(r"[A-Za-z_-]+\.yaml", path.name):
            continue
        with path.open(errors="replace") as stream:
            for line in stream:
                match = re.fullmatch(r'\s+p\d{2}:\s*("[^\n]*")\s*', line)
                if match:
                    try:
                        result.add(json.loads(match[1]))
                    except ValueError:
                        continue
    return result


def draft(styled, x, y, *, profile=None):
    lines = styled.splitlines()
    if y < 1 or y + 2 >= len(lines):
        return None
    top, edit, bottom, status = [h.STYLE.sub("", v).strip() for v in lines[y - 1 : y + 3]]
    prefix = ""
    if profile and edit.startswith(profile.name + " ❯"):
        if not re.fullmatch(r"tmuxweb-[a-f0-9]{24}-[a-z0-9_]{8,16}", profile.name):
            return None
        prefix = profile.name + " "
        edit = edit[len(prefix):]
    if not (
        top.startswith("────")
        and re.fullmatch("─{6,}", bottom)
        and edit.startswith("❯")
        and status.startswith("☤")
        and not any(h.STYLE.sub("", line).strip() for line in lines[y + 3 :])
    ):
        return None
    if x != len(prefix) + 2:
        return True
    if not re.search(r"❯ \x1b\[3m", lines[y]):
        return True if edit != "❯" else None
    hint = edit[1:].strip()
    known = examples(Path.home() / ".hermes/hermes-agent")
    if hint in known:
        return False
    # Hermes clips its italic example at the right edge of narrow Bot panes.
    # Never accept a free-standing partial match or user-typed text.
    if (prefix and len(hint) >= 16 and len(h.STYLE.sub("", lines[y])) == len(bottom)
            and sum(example.startswith(hint) for example in known) == 1):
        return False
    return None


def only_child(pid, tty, *, ready=False):
    """The supervised foreground CLI must be alone, including its other process groups."""
    raw = subprocess.check_output(
        ["ps", "-axww", "-o", "pid=,ppid=,pgid=,tpgid=,tty=,stat=,args="], text=True, errors="replace", timeout=3
    )
    pid = str(pid)
    found = False
    for line in raw.splitlines():
        fields = line.split(None, 6)
        if len(fields) != 7:
            continue
        child, parent, pgid, fg, device, state, argv = fields
        if state.startswith("Z"):
            continue  # Already exited. A zombie cannot be executing a tool.
        if child == pid:
            same_tty = device in (tty, tty.removeprefix("/dev/"), tty.removeprefix("/dev/tty"))
            found = (
                same_tty
                and pgid == pid
                and fg == pid
                and (
                    "from hermes_cli.main import main" in argv
                    or any(Path(p).name == "hermes" for p in argv.split()[:2])
                )
            )
        elif not ready and (parent == pid or pgid == pid):
            return False
    return found


def background_processes(profile, family, *, proc=Path("/proc")):
    """Check gateway-launched commands outside the pane's process group.
    Only exact ownership fields count. Never return command text or process IDs.
    """
    checkpoint = profile / "processes.json"
    limit = 2 * 1024 * 1024
    try:
        fd = os.open(checkpoint, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except FileNotFoundError:
        return False  # Never created or empty registry.
    except OSError:
        return None
    try:
        with os.fdopen(fd, "rb") as f:
            info = os.fstat(fd)
            if not stat.S_ISREG(info.st_mode) or info.st_size > limit:
                return None
            raw = f.read(limit + 1)
            current = checkpoint.stat()
            if (len(raw) != info.st_size or not os.path.samestat(info, current)
                    or current.st_mtime_ns != info.st_mtime_ns):
                return None
        entries = json.loads(raw)
        if not isinstance(entries, list):
            return None
        unknown = False
        for row in entries:
            if not isinstance(row, dict):
                return None
            owners = [row.get(k) for k in ("parent_session_id", "owner_task_id", "task_id", "session_key")]
            if not any(owner in family for owner in owners if isinstance(owner, str) and owner):
                if not any(isinstance(owner, str) and owner for owner in owners):
                    unknown = True
                continue
            pid, ticks = row.get("pid"), row.get("host_start_time")
            if (row.get("pid_scope") != "host" or type(pid) is not int or pid <= 0
                    or type(ticks) is not int or ticks <= 0 or not proc.is_dir()):
                unknown = True
                continue
            try:
                fields = (proc / str(pid) / "stat").read_bytes().rsplit(b")", 1)[1].split()
            except FileNotFoundError:
                continue
            if int(fields[19]) == ticks and fields[0] not in (b"Z", b"X"):
                return True
        return None if unknown else False
    except (OSError, ValueError, IndexError, RecursionError):
        return None


def database(sid, cwd, now, ready=False, *, profile=None):
    """All reads share one SQLite snapshot including WAL. Missing evidence blocks release."""
    if profile is not None and (profile / "state.db").is_symlink():
        return {}
    source = (closing(sqlite3.connect((profile / "state.db").as_uri() + "?mode=ro", uri=True, timeout=0.5))
              if profile is not None else snapshot_identity.hermes_db())
    with source as db:
        db.execute("BEGIN")
        row = db.execute(
            "SELECT last_activity_at FROM sessions WHERE id=? AND cwd=? AND archived=0", (sid, cwd)
        ).fetchone()
        if row is None:
            return {}
        latest = db.execute(
            "SELECT role,finish_reason,tool_calls,timestamp FROM messages "
            "WHERE session_id=? AND active=1 ORDER BY id DESC LIMIT 1",
            (sid,),
        ).fetchone()
        if not latest:
            return {}
        if ready:
            return {"session": sid}
        completed = None
        if (
            latest[0] == "assistant"
            and latest[1] in ("stop", "end_turn")
            and latest[2] in (None, "", "null", "[]")
        ):
            completed = max(float(latest[3]), float(row[0] or 0))
        tables = {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        # A compressed session may have an active lease on a parent, or
        # delegation records addressed to that parent.
        lineage = """WITH RECURSIVE family(id) AS (SELECT ? UNION SELECT s.parent_session_id
                   FROM sessions s JOIN family f ON f.id=s.id WHERE s.parent_session_id IS NOT NULL) """

        def has(query, *params):
            return db.execute(lineage + query + " LIMIT 1", (sid, *params)).fetchone() is not None

        family = {r[0] for r in db.execute(lineage + "SELECT id FROM family", (sid,))}
        commands = background_processes(profile or Path.home() / ".hermes", family)
        if commands is not False:
            reason = "hermes_background" if commands else "hermes_background_unknown"
            return dict(session=sid, completed=completed, children=commands, reason=reason)

        busy = has("SELECT 1 FROM session_turn_leases WHERE conversation_id IN family AND expires_at>=?", now)
        busy = busy or has(
            "SELECT 1 FROM compression_locks WHERE session_id IN family AND expires_at>=?", now
        )
        busy = busy or has("""SELECT 1 FROM async_delegations WHERE (parent_session_id IN family
             OR origin_session_id IN family OR origin_ui_session_id IN family OR origin_session IN family)
             AND (COALESCE(state,'') NOT IN ('completed','failed','cancelled')
                  OR COALESCE(delivery_state,'') NOT IN ('delivered','discarded'))""")
        if "worker_executions" in tables:
            busy = busy or has("""SELECT 1 FROM worker_executions WHERE session_id IN family
                              AND COALESCE(status,'') NOT IN ('completed','failed','cancelled')""")
        busy = busy or has("""SELECT 1 FROM sessions WHERE parent_session_id IN family AND source='subagent'
                            AND ended_at IS NULL""")
        if "resumable_subagents" in tables:
            busy = busy or has(
                """SELECT 1 FROM resumable_subagents, family WHERE instr(record_json,family.id)>0
                                AND COALESCE(state,'') NOT IN ('completed','failed','cancelled','stopped')"""
            )
        if not busy and "worker_executions" not in tables:
            # Older Hermes installations lack this ledger. Absence is not proof of idleness.
            return dict(session=sid, completed=completed, children=None, reason="hermes_workers_unknown")
        return dict(session=sid, completed=completed, children=busy)


def waiting(pane):
    db = Path.home() / ".config/tmuxweb-agent/interactions.sqlite3"
    if not db.exists():
        return False
    with closing(sqlite3.connect(db.as_uri() + "?mode=ro", uri=True, timeout=0.2)) as con:
        return (
            con.execute(
                "SELECT 1 FROM waits WHERE pane=? AND pid=? AND provider='hermes' AND title!='' LIMIT 1",
                (pane["id"], pane["pane_pid"]),
            ).fetchone()
            is not None
        )


def inspect(pane, owner, tmux, *, ready=False):
    try:
        if (
            owner.get("provider") != "hermes"
            or not owner.get("started")
            or (not pane.get("bot_chat") and not owner.get("standard_home"))
        ):
            return {"reason": "session_unverified"}
        fields = (
            tmux(
                "display-message",
                "-p",
                "-t",
                pane["id"],
                "#{pane_pid}\t#{pane_tty}\t#{cursor_x}\t#{cursor_y}\t#{cursor_flag}\t#{pane_current_path}",
            )
            .rstrip("\n")
            .split("\t")
        )
        pid, tty, x, y, visible, cwd = fields
        if pid != str(pane["pane_pid"]) or not re.fullmatch(r"/dev/(?:pts/\d+|tty[\w-]+)", tty):
            return {"reason": "session_unverified"}
        profile = None
        if pane.get("bot_chat"):
            # SSH owners have no Bot store. Never substitute the host database.
            from tmuxweb import bot_home
            profile = bot_home.sleep_profile(dict(pane, path=cwd), "hermes")
            if not owner.get("profile_id") or sleep_owner.profile_identity(profile) != owner["profile_id"]:
                return {"reason": "profile_mismatch"}
        styled = tmux("capture-pane", "-p", "-e", "-t", pane["id"])
        editor = draft(styled, int(x), int(y), profile=profile) if visible == "1" else None
        if editor is not False:
            return {"draft": editor, "reason": "draft" if editor else "draft_unknown"}
        if not only_child(owner["child"], tty, ready=ready):
            return {"children": True, "reason": "children"}
        if waiting(pane) or terminal_selection.possible(h.STYLE.sub("", styled)):
            return {"waiting": True, "reason": "waiting"}
        path = (profile or Path.home() / ".hermes") / "terminal-sessions" / ("tty-" + tty.strip("/").replace("/", "-"))
        now = time.time()
        crumb = snapshot_identity.json_file(path) if path.is_file() else {}
        sid = crumb.get("session_id", "")
        if not (
            sleep_owner.SESSION.fullmatch(sid)
            and crumb.get("cwd") == cwd
            and owner["started"] <= float(crumb["ts"]) <= now + 1
        ):
            # Text can help diagnose an old or missing breadcrumb. It must
            # never be the sole authority for terminating an interactive CLI.
            if not ready and not profile:
                screen = tmux("capture-pane", "-J", "-p", "-t", pane["id"], "-S", "-2500")
                if snapshot_identity.Native().screen_id("hermes", cwd, screen):
                    return {"reason": "hermes_text_only"}
            return {"reason": "session_unverified"}
        data = database(sid, cwd, now, ready, profile=profile)
        if not data.get("session"):
            return {"reason": "session_unverified"}
        return dict(data, draft=False, waiting=False)
    except (ImportError, *ERRORS):
        return {"reason": "probe_failed"}


def verified_ready(pane, owner, tmux, sid):
    return (
        owner.get("session") == sid
        and owner.get("phase") == "restoring"
        and inspect(pane, owner, tmux, ready=True).get("session") == sid
    )
