"""Read-only assessment of a live harness before releasing its terminal."""
from __future__ import annotations

import json
import math
import os
from pathlib import Path
import re
import shlex
import threading
import time

import providers
import transcript_reader
from tmuxweb import pane_restart


def idle_window(value):
    return int(value) * 3600 if str(value) in ("2", "6", "12", "24") else 86400


IDLE_SECONDS = idle_window(os.environ.get("TMUX_WEB_HIBERNATE_HOURS"))
RETENTION = 86400
# Bound work even for a multi-GB conversation. If the final record is larger,
# we cannot certify it from this sample.
TAIL_LIMIT = 65536


def enabled():
    return os.environ.get("TMUX_WEB_AUTO_HIBERNATE", "1").strip().lower() not in ("0", "off", "false", "no")


SESSION_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{7,95}")
# A woken CLI is started as "<original command> <resume arguments>". Only launches
# built from these options keep their meaning when that is done: no prompt text
# that would be sent again, no option that conflicts with a resume.
LAUNCH_OPTIONS = {
    "claude": ({"--dangerously-skip-permissions", "--allow-dangerously-skip-permissions", "--verbose", "--ide",
                "--chrome", "--no-chrome", "--strict-mcp-config"},
               {"--model", "--permission-mode", "--effort", "--settings", "--append-system-prompt", "--agent"}),
    "codex": ({"--yolo", "--dangerously-bypass-approvals-and-sandbox", "--full-auto", "--search", "--oss",
               "--no-alt-screen", "--no-daemon"},
              {"-m", "--model", "-s", "--sandbox", "-a", "--ask-for-approval", "-c", "--config", "-p", "--profile",
               "-C", "--cd"}),
}
RESUME_OPTIONS = {"claude": ("--resume", "-r"), "codex": ("resume",), "kimi": ("--session", "-S")}


def supports_launch(command, harnesses=("kimi", "claude", "codex", "hermes")):
    name = Path(command[0]).name if command else ""
    if not enabled() or name not in harnesses:
        return False
    args = list(command[1:])
    if name == "hermes":
        if args[:1] == ["--yolo"]:
            args = args[1:]
        return not args or (len(args) == 2 and args[0] in ("--resume", "-r")
                            and SESSION_ID.fullmatch(args[1]) is not None)
    if name == "kimi":
        if args[:1] == ["--auto"]:
            args = args[1:]
        return not args or (len(args) == 2 and args[0] == "--session" and SESSION_ID.fullmatch(args[1]) is not None)
    plain, valued = LAUNCH_OPTIONS[name]
    resumes = 0
    while args:
        token = args.pop(0)
        option, equals, _ = token.partition("=")
        if token in plain or (equals and option in valued and option.startswith("--")):
            continue
        if token in valued or token in RESUME_OPTIONS[name]:
            if not args or args[0].startswith("-") or (token in RESUME_OPTIONS[name] and not SESSION_ID.fullmatch(args[0])):
                return False
            resumes += token in RESUME_OPTIONS[name]
            args.pop(0)
            continue
        return False
    return resumes <= 1


CLAUDE_BOOKKEEPING = frozenset(("last-prompt", "ai-title", "custom-title", "mode", "permission-mode", "session-owner",
                              "atis-latch", "api-request-route", "file-history-snapshot", "data-flow-records",
                              "tools-used", "derived-from", "cost-state"))


def completed_record(provider, record):
    """Only provider event envelopes count. Display text may quote any of these."""
    if not isinstance(record, dict):
        return False
    def clean(event):
        return (not any(event.get(key) for key in ("error", "cancelled", "aborted", "interrupted"))
                and all(event.get(key) in (None, "ok", "success", "completed", "stop", "end_turn")
                        for key in ("status", "outcome", "reason", "finish_reason")))

    kind = record.get("type")
    if provider == "kimi" and kind == "agent.turn.ended" and record.get("outcome") == "done":
        # Old wire format has no agentId; only the main wire is inspected.
        return (record.get("agentId", "main") == "main" and bool(record.get("turnId"))
                and clean(dict(record, outcome="completed")))
    if not clean(record):
        return False
    if provider == "codex":
        payload = record.get("payload")
        return kind == "event_msg" and isinstance(payload, dict) and payload.get("type") == "task_complete" and clean(payload)
    if provider == "claude":
        return (kind == "system" and record.get("subtype") == "turn_duration"
                and not record.get("isSidechain") and not record.get("isApiErrorMessage"))
    if provider == "kimi":
        if kind == "full_compaction.complete":
            return record.get("agentId") == "main"
        return kind in ("prompt.completed", "turn.ended")
    return False


def kimi_maintenance(entry):
    """Only known background events that cannot introduce a prompt or a tool turn."""
    kind = entry.get("type")
    if kind in ("mcp.tools_discovered", "mcp.server_failed", "mcp.server_failure_resolved",
                "changeNotifier.snapshot"):
        return True
    if kind in ("environment.set_binding", "config.update"):
        fields = {"type", "agentId", "time"}
        allowed = {"environmentId"} if kind == "environment.set_binding" else {"modelAlias", "thinkingEffort"}
        return (entry.get("agentId") == "main" and type(entry.get("time")) is int
                and bool(set(entry) - fields) and set(entry) <= fields | allowed)
    if kind == "file_history.checkpoint":
        return entry.get("phase") == "end" and entry.get("agentId") == "main"
    if kind == "context.append_message":
        msg = entry.get("message")
        return (isinstance(msg, dict) and msg.get("role") == "user" and not msg.get("toolCalls")
                and msg.get("origin") == {"kind": "injection", "variant": "skills_change"})
    return False


def kimi_completion(stream, stat):
    """Scan backwards in blocks; large tool inventories can follow an idle turn.
    Bound worst-case work, and reject an incomplete row or concurrent change.
    """
    size = stat.st_size
    offset, fragments = size, []
    while offset > 0 and size - offset < 4 * 1024 * 1024:
        amount = min(offset, TAIL_LIMIT)
        offset -= amount
        stream.seek(offset)
        chunk = stream.read(amount)
        if len(chunk) != amount or (offset + amount == size and not chunk.endswith(b"\n")):
            return None
        if offset and b"\n" not in chunk:
            fragments.append(chunk)
            continue
        lines = chunk.split(b"\n")
        if fragments:
            lines[-1] += b"".join(reversed(fragments))
            fragments.clear()
        if offset:
            fragments.append(lines.pop(0))
        for raw in reversed(lines):
            if not raw.strip():
                continue
            entry = json.loads(raw)
            if not isinstance(entry, dict):
                return None
            if kimi_maintenance(entry):
                continue
            if not completed_record("kimi", entry) or os.fstat(stream.fileno()).st_mtime_ns != stat.st_mtime_ns:
                return None
            # A skill refresh can touch the wire for months without a new prompt.
            # Use the native timestamp for a completed main turn or compaction.
            stamp = entry.get("time")
            if (entry.get("type") in ("prompt.completed", "full_compaction.complete", "agent.turn.ended")
                    and entry.get("agentId", "main" if entry["type"] == "agent.turn.ended" else None) == "main"
                    and type(stamp) is int and 10**12 <= stamp <= stat.st_mtime * 1000 + 1000):
                return stamp / 1000
            return stat.st_mtime
    return None


def last_clean_completion(provider, path):
    """File mtime is a conservative lower bound on time since the last activity."""
    try:
        with Path(path).open("rb") as stream:
            stat = os.fstat(stream.fileno())
            if provider == "kimi":
                return kimi_completion(stream, stat)
            stream.seek(max(0, stat.st_size - TAIL_LIMIT))
            if stat.st_size > TAIL_LIMIT:
                stream.readline(TAIL_LIMIT)
            data = stream.read(TAIL_LIMIT)
            if not data.endswith(b"\n") or os.fstat(stream.fileno()).st_mtime_ns != stat.st_mtime_ns:
                return None
        for raw in reversed(data.splitlines()):
            if not raw.strip():
                continue
            entry = json.loads(raw)
            # Only this known housekeeping event may follow a completed turn.
            if (provider == "codex" and isinstance(entry, dict) and entry.get("type") == "event_msg"
                    and isinstance(entry.get("payload"), dict)
                    and entry["payload"].get("type") == "thread_settings_applied"):
                continue
            # Claude Code closes a turn with bookkeeping rows: the title, the mode, the account in use.
            # None of them carries conversation. An unknown row type still withholds the verdict.
            if provider == "claude" and isinstance(entry, dict) and entry.get("type") in CLAUDE_BOOKKEEPING:
                continue
            return stat.st_mtime if completed_record(provider, entry) else None
    except (ValueError, OSError, TypeError):
        pass
    return None


def kimi_identity(info, pane, screen):
    """A newer, blank or contradictory welcome must veto an old --session argument."""
    if info.get("live_session"):
        return info["live_session"]
    named = info.get("session_id")
    native, _ = pane_restart.kimi_welcome(screen, pane.get("path"), allow_short_path=True)
    if native is None:
        return named or None
    if named and native != named:
        return ""
    return native


def live_session(provider, info, transcript, pane, screen):
    session = transcript.get("session_id")
    if not isinstance(session, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{7,95}", session):
        return None
    if (not pane.get("pane_pid") or str(info.get("pane_pid")) != str(pane["pane_pid"])
            or info.get("provider") != provider or info.get("restart_error")
            or transcript.get("provider") != provider or not info.get("argv")):
        return None
    if any(arg in ("app-server", "mcp-server", "--acp", "acp", "gateway", "--headless", "--print")
           for arg in info["argv"]):
        return None
    native = info.get("session_id")
    if provider in ("claude", "codex"):
        # A resume argument only says how the process started. "/clear", "/new" and
        # "/resume" move it to another conversation, so these two need live proof.
        native = info.get("live_session")
    if provider == "kimi":
        native = kimi_identity(info, pane, screen)
    if info.get("hermes_owner") and info.get("hermes_transcript_id") != session:
        return None
    return session if native == session else None


def assess(provider, *, now, completed, last_activity, last_visit, waiting, queued, delegated,
           session, attached, foreground, children, draft, idle_seconds=IDLE_SECONDS):
    """Unknown facts prevent eligibility. An input draft or child is a veto even after done."""
    spec = providers.get(provider)
    reasons = []
    if not spec or not spec.resume_template:
        reasons.append("unsupported_harness")
    if not session:
        reasons.append("session_unverified")
    times = (completed, last_activity)
    if not all(isinstance(t, (int, float)) and math.isfinite(t) and 0 < t <= now for t in times):
        reasons.append("completion_or_activity_unverified")
    elif now - max(*times, last_visit or 0) < idle_seconds:
        reasons.append("idle_window")
    for reason, fact in (("waiting", waiting), ("queued", queued), ("delegated", delegated),
                         ("attached", attached), ("foreground", foreground), ("children", children),
                         ("draft", draft)):
        if fact is not False:
            reasons.append(reason if fact is True else reason + "_unknown")
    unknown = [item for item in reasons if item.endswith("_unknown") or item.endswith("_unverified")]
    status = "blocked" if len(unknown) != len(reasons) else "unknown" if unknown else "eligible"
    candidate = status != "blocked" and bool(session and spec and completed and "completion_or_activity_unverified" not in reasons)
    return {"provider": provider, "status": status, "candidate": candidate,
            "eligible": not reasons, "reasons": reasons,
            "idle_seconds": idle_seconds}


def agent_process(pane_pid, provider, process_table):
    """The harness process itself, below the pane's shell, wrapper and supervisor."""
    children = {}
    for child, (parent, _) in process_table.items():
        children.setdefault(str(parent), []).append(str(child))
    pending, seen = [str(pane_pid)], set()
    while pending:
        process = pending.pop(0)
        if process in seen:
            continue
        seen.add(process)
        entry = process_table.get(process)
        try:
            if entry and transcript_reader.agent_name_in_argv(shlex.split(entry[1])) == provider:
                return process
        except ValueError:
            pass
        pending.extend(sorted(children.get(process, ()), key=int))
    return ""


def claude_registry(home, pid, proc_root=Path("/proc")):
    """Claude Code's own record of one running process: its conversation and whether it is idle.

    The file is named after the process and repeats its start time, so a record
    left behind by an earlier process with the same number is not accepted."""
    if not re.fullmatch(r"[1-9][0-9]{0,10}", str(pid)):
        return None
    try:
        with (Path(home) / ".claude" / "sessions" / f"{pid}.json").open("rb") as stream:
            record = json.loads(stream.read(TAIL_LIMIT + 1))
        started = (Path(proc_root) / str(pid) / "stat").read_text().rpartition(") ")[2].split()[19]
    except (OSError, ValueError, IndexError):
        return None
    if (not isinstance(record, dict) or str(record.get("pid")) != str(pid) or str(record.get("procStart")) != started
            or record.get("kind") != "interactive" or not isinstance(record.get("sessionId"), str)
            or not SESSION_ID.fullmatch(record["sessionId"]) or not isinstance(record.get("status"), str)):
        return None
    return {"session": record["sessionId"], "status": record["status"]}


def reply_on_screen(messages, screen):
    """The end of the conversation's last reply is what the terminal shows."""
    last = messages[-1] if messages else {}
    text = last.get("text") if isinstance(last, dict) else None
    if last.get("role") != "assistant" or not isinstance(text, str):
        return False
    tail = "".join(text.split())[-80:]
    return len(tail) >= 32 and tail in "".join(screen.split())


STYLE = re.compile(r"\x1b\[[0-9;:]*m")
RULE = re.compile(r"─{8,}")


def kimi_resume_id(owner):
    # Kimi can rewrite its process title after launch. The supervisor keeps the
    # original argv, then reports the latest checkpoint after a wake.
    if owner.get("session"):
        return owner["session"]
    try:
        child = int(owner["child"])
        parent = Path(f"/proc/{child}/stat").read_text().rsplit(")", 1)[1].split()[1]
        argv = Path(f"/proc/{int(parent)}/cmdline").read_bytes().decode().split("\0")
        return transcript_reader.explicit_resume_id("kimi", argv)
    except (KeyError, IndexError, ValueError, TypeError, OSError):
        return None


def kimi_startup_cache(pane, owner, registration, capture):
    """An exact cache dock during native resume can be displayed again on wake.
    Never infer this from transcript words or a menu that appeared after typing.
    """
    from providers import kimi_screen
    import terminal_selection
    started, activity = owner.get("started"), pane.get("activity")
    if (not registration or not started or not activity or owner.get("provider") != "kimi"
            or owner.get("phase") not in ("awake", "restoring")
            or not -1 <= activity - started <= 30
            or not registration[0] or kimi_resume_id(owner) != registration[0]):
        return False
    frame = capture()
    menu = terminal_selection.inspect(frame, pane["id"], str(pane["pane_pid"]), "kimi", owner=True)
    if (not menu or not menu.guardable or menu.blocking_reason != "kimi_cache_expiry"
            or menu.selected != 0 or kimi_screen.native_queue(frame)):
        return False
    # The same dock can appear immediately after sending a message. The
    # pending text above the dock may not have been written to the wire yet.
    rows = STYLE.sub("", frame).splitlines()[1:-1]
    title = next((i for i in reversed(range(len(rows)))
                  if rows[i].strip().startswith(kimi_screen.CACHE_TITLE_PREFIX)), None)
    if title is None:
        return False
    return not any(row.lstrip().startswith(("❯", "›")) for row in rows[max(0, title-9):title])


def visible_draft(provider, screen, styled=""):
    """Read a complete framed editor; an absent/multiline ambiguous editor stays unknown."""
    rows = screen.rstrip().splitlines()
    if provider == "claude":
        # ─── / ❯ text / ─── / status lines. A dialog replaces this box, so it is absent then.
        rules = [i for i, row in enumerate(rows) if RULE.fullmatch(row.strip())]
        if len(rules) < 2 or len(rows) - rules[-1] > 4 or not rules[-2] < rules[-1] - 1:
            return None
        editor = rows[rules[-2]+1:rules[-1]]
        if not editor[0].startswith("❯"):
            return None
        return bool("".join(editor)[1:].replace("\xa0", " ").strip())
    if provider == "codex":
        # "› text" above a blank row and the status lines. An empty composer shows a dim hint instead.
        shown = styled.rstrip().splitlines()
        for index in range(len(shown) - 1, max(-1, len(shown) - 6), -1):
            plain = STYLE.sub("", shown[index])
            if plain != "›" and not plain.startswith("› "):
                continue
            below = [STYLE.sub("", row) for row in shown[index+1:]]
            if not below or below[0].strip() or any(row.strip() and not row.startswith("  ") for row in below):
                return None
            return re.fullmatch(r"(?:\x1b\[[0-9;:]*m)*›(?:\x1b\[[0-9;:]*m)* ?(?:\x1b\[2m[^\x1b]*(?:\x1b\[0m)?)?",
                                shown[index].rstrip()) is None
        return None
    if provider == "kimi":
        for end in range(len(rows) - 1, max(-1, len(rows) - 8), -1):
            if not re.fullmatch(r"╰─+╯", rows[end].strip()):
                continue
            start = end
            while start and re.fullmatch(r"│.*│", rows[start - 1].strip()):
                start -= 1
            if start == end or not start or not re.fullmatch(r"╭─+╮", rows[start - 1].strip()):
                continue
            editor = [line.strip()[1:-1].strip() for line in rows[start:end]]
            if re.match(r"^[>›❯](?:\s|$)", editor[0]):
                return bool(editor[0][1:].strip() or any(editor[1:]))
    return None


def codex_tool_commands(home):
    """Programs Codex itself keeps running for its configured tool servers."""
    try:
        import tomllib
        with (Path(home) / ".codex" / "config.toml").open("rb") as stream:
            servers = tomllib.load(stream).get("mcp_servers")
    except (OSError, ValueError, ImportError):
        return None
    commands = set()
    for server in (servers or {}).values() if isinstance(servers, dict) else ():
        if isinstance(server, dict) and isinstance(server.get("command"), str):
            commands.add(server["command"])
    return commands


def codex_children(pid, process_table, home, styled):
    """False only when nothing but Codex's own helpers runs under it and the
    screen reports no background terminal. Unknown when that cannot be told."""
    if "background terminal" in "\n".join(STYLE.sub("", row) for row in styled.rstrip().splitlines()[-12:]):
        return True
    tools = codex_tool_commands(home)
    if tools is None:
        return None
    children = {}
    for child, (parent, argv) in process_table.items():
        children.setdefault(str(parent), []).append(argv)
    pending = list(children.get(str(pid), ()))
    seen = 0
    while pending:
        seen += 1
        try:
            argv = shlex.split(pending.pop())
        except ValueError:
            return None
        if not argv or seen > 64:
            return None
        program = argv[0]
        # The app server is a service shared between Codex windows; it and the
        # code host leave the terminal's process group and are not this pane's work.
        if "/.codex/packages/" in program and Path(program).name in ("codex", "codex-code-mode-host"):
            continue
        if program in tools or Path(program).name in tools:
            continue
        return True
    return False


def kimi_tasks_pending(wire):
    """A clean prompt may still leave detached shell work behind."""
    pending = set()
    with wire.open("rb") as stream:
        before = os.fstat(stream.fileno())
        if before.st_size > 64 * 1024 * 1024:
            return None
        while True:
            line = stream.readline(4 * 1024 * 1024)
            if not line:
                break
            if not line.endswith(b"\n") or stream.tell() > before.st_size:
                return None
            if b'"task.' not in line:
                continue
            entry = json.loads(line)
            if not isinstance(entry, dict):
                return None
            kind = entry.get("type")
            if kind not in ("task.started", "task.terminated"):
                continue
            info = entry.get("info")
            task = info.get("taskId") if isinstance(info, dict) else None
            if not isinstance(task, str) or not task:
                return None
            if kind == "task.started":
                pending.add(task)
            elif info.get("status") in ("completed", "failed", "killed", "cancelled", "stopped", "timed_out"):
                pending.discard(task)
            else:
                return None
        if before.st_mtime_ns != os.fstat(stream.fileno()).st_mtime_ns:
            return None
    return bool(pending)


def child_evidence(provider, data, session, pid, process_table, *, live=None):
    """A nested harness process vetoes release. A bare ps listing cannot clear in-process agents.

    ``live`` is what the harness itself reports about running work: Claude Code's
    status, or the result of :func:`codex_children`."""
    children = {}
    for child, (parent, argv) in process_table.items():
        children.setdefault(str(parent), []).append((str(child), argv))
    pending = [(str(pid), False, None)]
    seen = set()
    while pending:
        process, in_agent, parent_agent = pending.pop()
        if process in seen:
            continue
        seen.add(process)
        entry = process_table.get(process)
        try:
            argv = shlex.split(entry[1]) if entry else []
            name = transcript_reader.agent_name_in_argv(argv) if argv else None
        except ValueError:
            argv, name = [], None
        if provider == "codex" and in_agent and argv and "/.codex/packages/" in argv[0]:
            continue  # Codex's own app server and code host, not a second agent
        # Kimi Code's TUI forks a native session worker. Only that exact
        # registered direct child is part of the main harness.
        if name and in_agent and not (provider == name == parent_agent == "kimi" and process == live):
            return True
        pending.extend((child, in_agent or bool(name), name) for child, _ in children.get(process, ()))
    if provider == "claude":
        # "idle" excludes a running turn and background shells ("busy", "shell").
        return None if not isinstance(live, str) else live != "idle"
    if provider == "codex":
        return live if type(live) is bool else None
    if provider == "kimi" and session and data.get("path") and str(pid) in process_table:
        return kimi_children(data["path"], session)
    return None


def kimi_children(path, session):
    wire = Path(path)
    if wire.parts[-3:] != ("agents", "main", "wire.jsonl") or wire.parents[2].name != session:
        return None
    state = wire.parents[2] / "state.json"
    try:
        with state.open("rb") as stream:
            meta = json.loads(stream.read(TAIL_LIMIT + 1))
        if meta.get("id") == session and isinstance(meta.get("agents"), dict) and "main" in meta["agents"]:
            # Historical secondary agents can remain registered. Without a
            # confirmed terminal outcome treat their presence conservatively.
            if len(meta["agents"]) > 1:
                return True
            return kimi_tasks_pending(wire)
    except (ValueError, TypeError, OSError):
        pass
    return None


class Attention:
    """Conservative lease for local, shared and federated readers across clients.

    With ``path`` the record survives a service restart. Nobody can read a Chat
    while the service is down, so the record stays complete across the gap and
    a restart does not start another day of "unknown"."""

    def __init__(self, *, clock=None, capacity=4096, path=None):
        self.path = Path(path) if path else None
        self.clock = clock or (time.time if self.path else time.monotonic)
        self.start = self.clock()
        self.capacity = capacity
        self.seen = {}
        self.lock = threading.Lock()
        self.saved_at = 0.0
        if self.path:
            try:
                with self.path.open("rb") as stream:
                    stored = json.loads(stream.read(4 * 1024 * 1024))
                start, seen = stored["start"], stored["seen"]
                now = self.clock()
                if (type(start) in (int, float) and 0 < start <= now and isinstance(seen, dict)
                        and len(seen) <= capacity
                        and all(isinstance(k, str) and type(v) in (int, float) for k, v in seen.items())):
                    self.start = start
                    self.seen = {key: min(at, now) for key, at in seen.items() if now - at < RETENTION}
            except (OSError, ValueError, KeyError, TypeError):
                pass

    def save(self, *, force=False):
        """Write at most once a minute; a visit lost in that minute only delays a sleep."""
        if not self.path:
            return
        with self.lock:
            now = self.clock()
            if not force and now - self.saved_at < 60:
                return
            self.saved_at = now
            body = json.dumps({"start": self.start, "seen": self.seen}).encode()
        try:
            temporary = self.path.with_name(self.path.name + ".tmp")
            descriptor = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
            with os.fdopen(descriptor, "wb") as stream:
                stream.write(body)
            os.replace(temporary, self.path)
        except OSError:
            pass

    def visit(self, pane):
        now = self.clock()
        with self.lock:
            if len(self.seen) >= self.capacity and pane not in self.seen:
                self.seen = {key: at for key, at in self.seen.items() if now - at < RETENTION}
                if len(self.seen) >= self.capacity:
                    self.seen.clear()
                    self.start = now
            self.seen[pane] = now

    def active(self, pane):
        now = self.clock()
        with self.lock:
            if pane in self.seen and now - self.seen[pane] < IDLE_SECONDS:
                return True
            return None if now - self.start < IDLE_SECONDS else False
