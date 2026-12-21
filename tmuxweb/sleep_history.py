"""Bounded controller-side sleep observations. Never store CLI data or native session IDs."""
import json
import logging
import os
import subprocess
from pathlib import Path
import tempfile
import threading
import time

LIMIT = 256
PHASES = {"parking", "asleep", "restoring", "awake"}
REMOTE_REASONS = {"hermes_background", "hermes_background_unknown",
                  "hermes_workers_unknown", "hermes_text_only", "probe_failed", "idle_window", "attached", "waiting", "session_unverified", "kimi_no_session",
                  "transcript_unavailable", "completion_or_activity_unverified", "children",
                  "children_unknown", "draft", "draft_unknown", "owner_refused"}


def rss_kib(child):
    """RSS of the CLI process group before parking, not a measurement of freed RAM."""
    try:
        rows = subprocess.check_output(["ps", "-A", "-o", "pgid=,rss="], text=True, timeout=1)
        return sum(int(rss) for group, rss in map(str.split, rows.splitlines()) if group == str(child)) or None
    except (OSError, subprocess.SubprocessError, ValueError):
        return None


class SleepHistory:
    def __init__(self, path=None):
        self.path = Path(path) if path else None
        self.events = []
        self.latest = {}
        self.lock = threading.Lock()
        self.writer = threading.Lock()
        self.dirty = self.storage_error = False
        self.last_scan = self.last_error = 0
        if self.path:
            try:
                with self.path.open("rb") as stream:
                    events = json.loads(stream.read(1024 * 1024))
                if isinstance(events, list):
                    for item in events[:LIMIT]:
                        if (isinstance(item, dict) and isinstance(item.get("id"), str)
                                and isinstance(item.get("reasons"), list) and isinstance(item.get("at"), (float, int))):
                            self.events.append(item)
                            self.latest.setdefault(item["id"], item)
            except FileNotFoundError:
                pass
            except (ValueError, OSError):
                self.storage_error = True
                logging.getLogger(__name__).warning("Unable to load sleep history")

    def record(self, pane, state, reasons=(), *, rss=None):
        ref = pane["id"]
        item = dict(id=ref, pid=str(pane.get("pane_pid", "")), provider=pane.get("sleep_owner", ""),
                    state=state, reasons=list(reasons), at=time.time())
        if rss:
            item["rss_kib"] = rss
        with self.lock:
            prior = self.latest.get(ref, {})
            self.latest[ref] = item
            if all(prior.get(k) == item[k] for k in ("pid", "provider", "state", "reasons")):
                return
            self.events.insert(0, item)
            del self.events[LIMIT:]
            if len(self.latest) > LIMIT * 2:
                self.latest = {row["id"]: row for row in reversed(self.events)}
            self.dirty = True

    def snapshot(self):
        with self.lock:
            return dict(events=[item.copy() for item in self.events], latest=self.latest.copy(), storage_error=self.storage_error,
                        last_scan=self.last_scan, last_error=self.last_error)

    def save(self):
        if not self.path:
            return
        with self.writer:
            with self.lock:
                if not self.dirty:
                    return
                rows = self.events[:]
                self.dirty = False
            tmp = None
            try:
                with tempfile.NamedTemporaryFile(dir=self.path.parent, mode="w", delete=False) as stream:
                    tmp = Path(stream.name)
                    json.dump(rows, stream, separators=(",", ":"))
                os.replace(tmp, self.path)
                self.storage_error = False
            except OSError:
                self.storage_error = self.dirty = True
                logging.getLogger(__name__).warning("Unable to save sleep history")
                if tmp:
                    try:
                        tmp.unlink(missing_ok=True)
                    except OSError:
                        pass


def describe(pane, previous, *, now, enabled, active, idle_seconds):
    """Cheap inventory only. Never open a Chat, read a transcript or wake a process here."""
    owner = pane.get("sleep_owner")
    provider = owner or pane.get("provider")
    age = max(0, int(now - pane["activity"])) if pane.get("activity") else None
    row = dict(id=pane["id"], provider=provider, managed=bool(owner), idle=age, checked=0, reasons=[])
    same = previous and previous.get("pid") == str(pane.get("pane_pid")) and previous.get("provider") == owner
    if same:
        row["checked"] = previous["at"]
    if not owner:
        state = "unmanaged" if provider in ("codex", "claude", "kimi", "hermes") else "unsupported"
    elif same and previous["at"] >= pane.get("observed_at", float("inf")) and previous["state"] in PHASES | {"wake_failed"}:
        # A wake/park can finish between two inventory snapshots.
        state = previous["state"]
    elif pane.get("sleep_session"):
        state = previous["state"] if same and previous["state"] in ("parking", "asleep", "restoring", "wake_failed", "error") else "checkpoint"
        if state == "error":
            row["reasons"] = previous["reasons"]
    elif not enabled:
        state = "disabled"
    elif active is None:
        state = "warming"
    elif active:
        state = "foreground"
    elif age is None:
        state = "activity_unknown"
    elif age < idle_seconds:
        state = "idle_window"
    elif same and previous["at"] >= pane["activity"] and previous["state"] in ("blocked", "error"):
        state = previous["state"]
        row["reasons"] = previous["reasons"]
    else:
        state = "pending"
    row["state"] = state
    return row
