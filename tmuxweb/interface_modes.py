"""Authoritative interface-mode state: per-harness defaults, revision,
switch lock bookkeeping and mode_changed events.

The mode itself lives with the session owner (sleep_owner exchange /
hermes gateway pane option); this module is the server-side ledger every
face (web / iOS / terminal) reads so multi-device switches serialize:
one switch at a time per pane (409 for the loser), a monotonic revision
clients must echo back, and an event log other faces pick up through
their existing hosts/transcript polling (no new poll loop).
"""
from __future__ import annotations

import json
import threading
import time
from collections import deque

# Built-in harness catalog for the default-interface setting. Codex
# belongs here too: its structured mode is the shared app-server Chat.
# Plugins add rows at load time via register_harness() (manifest
# [harness] table, see plugin_api) so a new harness appears in every
# face's settings without a client update; unregister on unload.
BUILTIN_CATALOG = (
    {"id": "claude", "label": "Claude Code",
     "native_label": "原生 TUI", "structured_label": "ACP 结构化 Chat"},
    {"id": "codex", "label": "Codex",
     "native_label": "原生 TUI", "structured_label": "结构化 Chat"},
    {"id": "kimi", "label": "Kimi",
     "native_label": "原生 TUI", "structured_label": "ACP 结构化 Chat"},
    {"id": "agy", "label": "Antigravity (agy)",
     "native_label": "原生 TUI", "structured_label": "ACP 结构化 Chat"},
    {"id": "hermes", "label": "Hermes",
     "native_label": "终端发送", "structured_label": "网关发送"},
)
HARNESSES = tuple(row["id"] for row in BUILTIN_CATALOG)
MODES = ("native", "structured")
# Built-in defaults when the user never set a preference: native TUI is
# the universal base, structured is opt-in enhancement.
BUILTIN_DEFAULTS = {name: "native" for name in HARNESSES}

_registered: dict[str, dict] = {}
_registered_lock = threading.Lock()


def register_harness(harness_id: str, label: str = "",
                     native_label: str = "原生 TUI",
                     structured_label: str = "结构化 Chat") -> bool:
    """Add a plugin harness to the default-interface catalog.

    Built-in ids cannot be shadowed. Returns True when registered.
    """
    hid = str(harness_id or "").strip().lower()
    if not hid or hid in HARNESSES:
        return False
    if not all(ch.isalnum() or ch in "-_" for ch in hid):
        return False
    with _registered_lock:
        _registered[hid] = {
            "id": hid,
            "label": str(label or hid),
            "native_label": str(native_label or "原生 TUI"),
            "structured_label": str(structured_label or "结构化 Chat"),
        }
    return True


def unregister_harness(harness_id: str) -> None:
    with _registered_lock:
        _registered.pop(str(harness_id or "").strip().lower(), None)


def catalog() -> list[dict]:
    """Built-ins first (stable order), then plugin harnesses by id."""
    with _registered_lock:
        extra = [_registered[k] for k in sorted(_registered)]
    return [dict(row) for row in BUILTIN_CATALOG] + extra


def harnesses() -> tuple[str, ...]:
    return tuple(row["id"] for row in catalog())


def parse_defaults(raw) -> dict:
    """prefs value (JSON string) -> {harness: mode} with builtin fill."""
    out = {name: "native" for name in harnesses()}
    if isinstance(raw, str) and raw.strip():
        try:
            data = json.loads(raw)
        except ValueError:
            return out
        if isinstance(data, dict):
            for name in harnesses():
                if data.get(name) in MODES:
                    out[name] = data[name]
    return out


def validate_defaults(raw: str) -> str:
    """Return canonical JSON string or raise ValueError."""
    try:
        data = json.loads(raw)
    except (ValueError, TypeError):
        raise ValueError("interface_defaults must be a JSON object") from None
    if not isinstance(data, dict):
        raise ValueError("interface_defaults must be a JSON object")
    clean = {}
    for name, mode in data.items():
        if name not in harnesses():
            raise ValueError(f"unknown harness {name}")
        if mode not in MODES:
            raise ValueError(f"interface_defaults.{name} must be native|structured")
        clean[name] = mode
    return json.dumps(clean, sort_keys=True, separators=(",", ":"))


def resolve_new_session_mode(agent: str, explicit: str, structured_flag: bool,
                             prefs_raw) -> str:
    """explicit interface_mode wins, then legacy structured_chat flag,
    then the per-harness default preference."""
    if explicit in MODES:
        return explicit
    if structured_flag:
        return "structured"
    return parse_defaults(prefs_raw).get(agent, "native")


class ModeLedger:
    """Per-pane revision + switching flag + bounded mode_changed log."""

    def __init__(self, keep: int = 200):
        self._lock = threading.Lock()
        self._panes: dict[str, dict] = {}
        self._events: deque = deque(maxlen=keep)
        self._seq = 0

    def state(self, pane: str, mode: str | None = None) -> dict:
        with self._lock:
            entry = self._panes.setdefault(
                pane, {"mode": mode, "revision": 0, "switching": False})
            if mode and not entry["switching"]:
                entry["mode"] = mode
            return dict(entry)

    def begin_switch(self, pane: str, revision: int | None) -> dict | None:
        """Claim the switch lock. None = another face is switching or the
        caller's revision is stale (caller turns that into 409)."""
        with self._lock:
            entry = self._panes.setdefault(
                pane, {"mode": None, "revision": 0, "switching": False})
            if entry["switching"]:
                return None
            if revision is not None and revision != entry["revision"]:
                return None
            entry["switching"] = True
            return dict(entry)

    def finish_switch(self, pane: str, mode: str, ok: bool,
                      provider: str = "") -> dict:
        """Record outcome; revision bumps on success AND on rollback so
        every face refreshes instead of trusting a stale mode."""
        with self._lock:
            entry = self._panes.setdefault(
                pane, {"mode": mode, "revision": 0, "switching": False})
            entry["switching"] = False
            entry["mode"] = mode
            entry["revision"] += 1
            self._seq += 1
            event = {"seq": self._seq, "type": "mode_changed", "pane": pane,
                     "provider": provider, "mode": mode, "ok": ok,
                     "revision": entry["revision"], "at": time.time()}
            self._events.append(event)
            return event

    def events(self, since: int = 0) -> list[dict]:
        with self._lock:
            return [e for e in self._events if e["seq"] > since]

# Process-wide ledger shared by routes and pane metadata.
LEDGER = ModeLedger()
