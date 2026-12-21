"""Read native conversation identities on the host. No prompts or argv enter a snapshot."""

from collections import defaultdict
from contextlib import closing
from itertools import islice
import json
from pathlib import Path
import re
import sqlite3
import subprocess
import time

import transcript_reader as tr
from tmuxweb import hibernation, pane_restart, kimi_presence

HOME = Path.home()
SID = re.compile(r"[a-zA-Z0-9][a-zA-Z0-9_-]{5,159}")
SHELLS = {"sh", "bash", "fish", "zsh", "dash", "ksh", "nu", "tcsh"}
MANUAL = {"screen", "argument", "exit"}


def json_file(path):
    with path.open("rb") as stream:
        data = json.loads(stream.read(1024 * 1024))
    return data if isinstance(data, dict) else {}


def hermes_db():
    return closing(sqlite3.connect((HOME / ".hermes/state.db").as_uri() + "?mode=ro", uri=True, timeout=0.5))


def norm(text):
    return re.sub(r"[\W_]+", "", text)


def recent_turns(messages):
    """Keep only small anchors from the last two turns, never the whole transcript."""
    turns = []
    last_messages = []
    for msg in messages:
        role = msg.get("role")
        if role not in ("user", "assistant") or not isinstance(msg.get("text"), str):
            continue
        token = norm(msg["text"][-1024:])[-48:]
        if not token:
            continue
        last_messages.append((role, token))
        if role == "user":
            turns.append([token, ""])
        elif turns:
            turns[-1][1] = token
    # When the prompt has scrolled out, only the two immediately adjacent
    # assistant messages can corroborate each other. Never skip past a user.
    if len(last_messages) >= 2 and all(r == "assistant" and len(t) >= 32 for r, t in last_messages[-2:]):
        return turns[-2:], tuple(t for _, t in last_messages[-2:])
    return turns[-2:], ()


def matches_turns(anchors, screen):
    if not anchors:
        return False
    turns, replies = anchors
    if replies and replies[0] != replies[1] and not any(q and q in screen for q, _ in turns):
        pos = screen.rfind(replies[1])
        return pos >= 0 and replies[0] in screen[:pos]
    # Each of the last two turns must be visible in order. A single-turn
    # transcript must show both the question and the answer. Very short or
    # repeated replies alone cannot identify a chat.
    end = len(screen)
    matched = set()
    for question, answer in reversed(turns):
        visible = False
        for token in (answer, question):
            if len(token) < 8 or token in matched:
                continue
            pos = screen.rfind(token, 0, end)
            if pos >= 0:
                matched.add(token)
                visible = True
                end = pos
        if not visible:
            return False
    return len(matched) >= 2 and sum(map(len, matched)) >= 32


def transcript_turns(agent, path, sid):
    if agent == "hermes":
        with hermes_db() as db:
            rows = db.execute(
                "SELECT role, substr(content,-1024) FROM messages WHERE session_id=? AND active=1 "
                "AND role IN ('user','assistant') AND content<>'' ORDER BY id DESC LIMIT 48",
                (sid,),
            ).fetchall()
        return recent_turns(dict(role=role, text=text) for role, text in reversed(rows))
    # Bound actual bytes read, including a rollout containing a huge single line.
    with path.open("rb") as stream:
        start = max(0, path.stat().st_size - 3 * 1024 * 1024)
        stream.seek(start)
        body = stream.read(3 * 1024 * 1024)
    lines = body.split(b"\n")[int(bool(start)) :][-4000:]
    lines = [line.decode(errors="replace") for line in lines if 0 < len(line) <= 1024 * 1024]
    parse = {"kimi": tr.parse_kimi, "claude": tr.parse_claude, "codex": tr.parse_codex}[agent]
    data = parse(lines if agent == "codex" else reversed(lines), 48)
    return recent_turns(data["messages"])


EXIT_COMMAND = re.compile(
    r"(?:(?i:to (?:continue|resume) (?:this|the) session,? run|resume(?: this session)?(?: with)?|"
    r"continue(?: this session)?(?: with)?|继续会话|恢复会话)\s*[:：]?\s*)?"
    r"(codex resume|claude (?:--resume|-r)|kimi (?:--session|-S)|hermes (?:--resume|-r))"
    r"\s+([a-zA-Z0-9][a-zA-Z0-9_-]{5,159})"
)


def exit_hint(screen):
    # Only the short footer immediately before the prompt. Do not parse or
    # execute a shell command, including any further flags or redirections.
    tail = [line.strip(" \t│┃") for line in screen.splitlines() if line.strip()][-5:]
    hints = set()
    for line in tail:
        match = EXIT_COMMAND.fullmatch(line)
        if match:
            hints.add((match[1].split()[0], match[2]))
    return hints.pop() if len(hints) == 1 else None


class Native:
    def __init__(self):
        self.files = {}
        self.by_cwd = defaultdict(list)
        self.lookup = {}
        self.table = {}
        self.started = {}
        self.screen_budget = 32
        self.turns = {}

    def processes(self):
        raw = subprocess.check_output(
            ["ps", "-axww", "-o", "pid=,ppid=,etime=,args="], text=True, errors="replace", timeout=6
        )
        for line in raw.splitlines():
            fields = line.split(None, 3)
            if len(fields) != 4:
                continue
            pid, parent, elapsed, command = fields
            self.table[pid] = (parent, command)
            days, _, clock = elapsed.rpartition("-")
            if re.fullmatch(r"\d+(?::\d+){1,2}", clock) and (not days or days.isdigit()):
                age = int(days or 0) * 86400 + sum(
                    v * int(t) for v, t in zip((1, 60, 3600), reversed(clock.split(":")))
                )
                self.started[pid] = time.time() - age

    def index(self, agent):
        if agent in self.files:
            return self.files[agent]
        result = defaultdict(list)
        if agent == "kimi":
            for state in (HOME / ".kimi-code/sessions").glob("wd_*/session_*/state.json"):
                result[state.parent.name].append(state.parent / "agents/main/wire.jsonl")
        elif agent == "claude":
            for path in (HOME / ".claude/projects").glob("*/*.jsonl"):
                result[path.stem].append(path)
        elif agent == "codex":
            for path in (HOME / ".codex/sessions").glob("*/*/*/*.jsonl"):
                result[path.stem[-36:]].append(path)
        self.files[agent] = result
        return result

    def path(self, agent, sid, cwd):
        if not SID.fullmatch(sid):
            return None
        if agent == "hermes":
            with hermes_db() as db:
                if (
                    db.execute("SELECT 1 FROM sessions WHERE id=? AND cwd=?", (sid, cwd)).fetchone()
                    and db.execute("SELECT 1 FROM messages WHERE session_id=? LIMIT 1", (sid,)).fetchone()
                ):
                    return HOME / ".hermes/state.db"
            return None
        choices = self.index(agent).get(sid, [])
        if len(choices) != 1:
            return None
        path = choices[0]
        if not path.is_file() or path.stat().st_size == 0 or path.resolve() != path:
            return None
        if agent == "kimi":
            meta = json_file(path.parents[2] / "state.json")
            if not meta.get("archived") and meta.get("id") == sid and meta.get("cwd") == cwd:
                return path
        elif agent in ("claude", "codex"):
            with path.open("rb") as stream:
                for _ in range(32):
                    line = stream.readline(262144)
                    if not line or not line.endswith(b"\n"):
                        break
                    meta = json.loads(line)
                    if agent == "codex":
                        body = meta.get("payload") or {}
                        if (
                            meta.get("type") == "session_meta"
                            and body.get("cwd") == cwd
                            and (body.get("id") or body.get("session_id")) == sid
                        ):
                            return path
                        break
                    if meta.get("sessionId"):
                        return path if meta.get("sessionId") == sid and meta.get("cwd") == cwd else None
        return None

    def screen_id(self, agent, cwd, screen):
        # Never select a sibling merely by recency. Ambiguity or exceeding the
        # per-scan budget leaves the pane unbound.
        if not screen:
            return ""
        if len(self.index(agent)) > 512:
            return ""
        if agent == "hermes" and (agent, cwd) not in self.by_cwd:
            with hermes_db() as db:
                self.by_cwd[agent, cwd] = [
                    r[0] for r in db.execute("SELECT id FROM sessions WHERE cwd=? LIMIT 33", (cwd,))
                ]
        if agent not in self.lookup:
            self.lookup[agent] = True
            for sid, paths in self.index(agent).items():
                if len(paths) != 1:
                    continue
                path = paths[0]
                try:
                    if agent == "kimi":
                        meta = json_file(path.parents[2] / "state.json")
                    else:
                        with path.open("rb") as stream:
                            if agent == "codex":
                                meta = json.loads(stream.readline(262144)).get("payload") or {}
                            else:
                                meta = next(
                                    (
                                        m
                                        for m in (
                                            json.loads(line)
                                            for line in islice(iter(lambda: stream.readline(262144), b""), 32)
                                        )
                                        if m.get("cwd")
                                    ),
                                    {},
                                )
                    if meta.get("cwd") and not meta.get("archived"):
                        self.by_cwd[agent, meta["cwd"]].append(sid)
                except (ValueError, OSError, TypeError, AttributeError):
                    continue
        candidates = self.by_cwd[agent, cwd]
        if sum((agent, sid) not in self.turns for sid in candidates) > self.screen_budget:
            return ""
        screen = norm(screen)
        matches = []
        for sid in candidates:
            key = agent, sid
            if key not in self.turns:
                self.screen_budget -= 1
                path = self.path(agent, sid, cwd)
                self.turns[key] = transcript_turns(agent, path, sid) if path else []
            if matches_turns(self.turns[key], screen):
                matches.append(sid)
        if len(matches) > 1:
            return None
        return matches[0] if matches else ""

    def exited(self, row, capture, allow_screen):
        if allow_screen:
            hint = exit_hint(capture())
            if hint:
                agent, sid = hint
                if self.path(agent, sid, row["cwd"]):
                    return agent, sid, "exit"
        if row["dead"]:
            return "unsupported", "", "excluded"
        return "shell", "", "shell"

    def identify(self, row, capture, allow_screen):
        pid, cwd = row["pid"], row["cwd"]
        if row["bot"]:
            return "unsupported", "", "excluded"
        if row["dead"]:
            return self.exited(row, capture, allow_screen)
        owner, sep, saved = row["sleep"].partition("/")
        if sep and saved and owner in tr.PROVIDERS:
            return owner, saved, "checkpoint"
        found = tr.agent_argv_from_table(pid, self.table)
        group = {pid}
        for _ in range(5):
            group.update([k for k, (parent, _) in self.table.items() if parent in group])
        hermes = [k for k in group if "from hermes_cli.main import main" in self.table.get(k, ("", ""))[1]]
        if hermes and not found:
            found = ("hermes", ["hermes"])
        if not found:
            command = row["command"].lstrip("-")
            if command in SHELLS and len(group) == 1:
                return self.exited(row, capture, allow_screen)
            if command == "ssh":
                return "ssh", "", "shell"
            return "unsupported", "", "excluded"
        agent, argv = found
        if any(
            x in argv
            for x in (
                "--acp",
                "acp",
                "gateway",
                "--print",
                "--headless",
                "mcp-server",
                "app-server",
                "exec",
                "--profile",
            )
        ):
            return agent, "", "excluded"
        if agent == "hermes":
            tty = "tty-" + row["tty"].strip("/").replace("/", "-")
            try:
                crumb = json_file(HOME / ".hermes/terminal-sessions" / tty)
                start = self.started.get(hermes[0] if len(hermes) == 1 else pid)
                if (
                    start
                    and start - 3 <= float(crumb["ts"]) <= time.time() + 2
                    and crumb.get("cwd") == cwd
                    and self.path(agent, crumb["session_id"], cwd)
                ):
                    return agent, crumb["session_id"], "terminal"
            except (OSError, ValueError, KeyError, TypeError):
                pass
        if agent == "claude":
            child = hibernation.agent_process(pid, agent, self.table)
            registry = hibernation.claude_registry(HOME, child)
            if registry:
                return agent, registry["session"], "registry"
        if agent == "codex":
            # Linux Codex commonly holds its active rollout open in the native
            # process below the node shim. Ignore helpers and other directories.
            matches = set()
            for child in group:
                command = self.table.get(child, ("", ""))[1].split()
                if not command or Path(command[0]).name != "codex":
                    continue
                for fd in Path("/proc", child, "fd").glob("*"):
                    try:
                        target = fd.readlink()
                        if (
                            target.suffix == ".jsonl"
                            and target.name.startswith("rollout-")
                            and target.is_relative_to(HOME / ".codex/sessions")
                            and self.path(agent, target.stem[-36:], cwd) == target
                        ):
                            matches.add(target.stem[-36:])
                    except OSError:
                        continue
            if len(matches) == 1:
                return agent, matches.pop(), "rollout"
        if agent == "kimi":
            live = kimi_presence.locate(HOME, cwd, pid)
            if live:
                return agent, live[0], "registry"
        hint = tr.explicit_resume_id(agent, argv)
        if allow_screen or agent == "kimi" or not hint:
            screen = capture()
            if agent == "kimi":
                native, _ = pane_restart.kimi_welcome(screen, cwd, allow_short_path=True)
                if native is not None:
                    if hint and hint != native:
                        return agent, "", "conflict"
                    return agent, native, "welcome" if native else "unknown"
            candidate = self.screen_id(agent, cwd, screen)
            if candidate is None:
                return agent, "", "ambiguous"
            if candidate:
                if hint and hint != candidate:
                    return agent, "", "conflict"
                return agent, candidate, "screen"
        return agent, hint, "argument" if hint else "unknown"
