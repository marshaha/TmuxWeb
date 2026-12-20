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
from tmuxweb import hibernation, pane_restart

HOME = Path.home()
SID = re.compile(r"[a-zA-Z0-9][a-zA-Z0-9_-]{5,159}")
SHELLS = {"sh", "bash", "fish", "zsh", "dash", "ksh", "nu", "tcsh"}
MANUAL = {"screen", "argument"}


def json_file(path):
    with path.open("rb") as stream:
        data = json.loads(stream.read(1024 * 1024))
    return data if isinstance(data, dict) else {}


def hermes_db():
    return closing(sqlite3.connect((HOME / ".hermes/state.db").as_uri() + "?mode=ro", uri=True, timeout=0.5))


def norm(text):
    return re.sub(r"[^a-zA-Z0-9\u4e00-\u9fff]", "", text)


def corroborates(agent, path, screen):
    # Bounded tail even for multi-GB rollouts. Never accept a short or repeated answer.
    lines = []
    size = 0
    for line in islice(tr.reverse_lines(path, max_line=1024 * 1024), 4000):
        size += len(line)
        if size > 3 * 1024 * 1024:
            break
        lines.append(line)
    parse = {"kimi": tr.parse_kimi, "claude": tr.parse_claude, "codex": tr.parse_codex}[agent]
    data = parse(reversed(lines) if agent == "codex" else lines, 20)
    tails = [norm(m["text"])[-48:] for m in reversed(data["messages"]) if m["role"] == "assistant"]
    if not tails or len(tails[0]) < 48:
        return False
    last = screen.rfind(tails[0])
    return last >= 0 and any(len(t) == 48 and t != tails[0] and t in screen[:last] for t in tails[1:])


class Native:
    def __init__(self):
        self.files = {}
        self.by_cwd = defaultdict(list)
        self.lookup = {}
        self.table = {}
        self.started = {}
        self.screen_budget = 32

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
        if not screen or not self.screen_budget:
            return ""
        if len(self.index(agent)) > 512:
            return ""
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
        if len(candidates) > min(12, self.screen_budget):
            return ""
        screen = norm(screen)
        matches = []
        for sid in candidates:
            self.screen_budget -= 1
            path = self.path(agent, sid, cwd)
            if path and corroborates(agent, path, screen):
                matches.append(sid)
        return matches[0] if len(matches) == 1 else ""

    def identify(self, row, capture, allow_screen):
        pid, cwd = row["pid"], row["cwd"]
        if row["bot"] or row["dead"]:
            return "unsupported", "", "excluded"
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
                return "shell", "", "shell"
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
            crumb = json_file(HOME / ".hermes/terminal-sessions" / tty)
            start = self.started.get(hermes[0] if len(hermes) == 1 else pid)
            if start and start - 3 <= float(crumb["ts"]) <= time.time() + 2 and crumb.get("cwd") == cwd:
                return agent, crumb["session_id"], "terminal"
            return agent, "", "unknown"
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
        hint = tr.explicit_resume_id(agent, argv)
        if hint and agent != "kimi":
            return agent, hint, "argument"
        if agent == "kimi" or allow_screen:
            screen = capture()
            if agent == "kimi":
                native, _ = pane_restart.kimi_welcome(screen, cwd, allow_short_path=True)
                if native is not None:
                    if hint and hint != native:
                        return agent, "", "conflict"
                    return agent, native, "welcome" if native else "unknown"
            candidate = self.screen_id(agent, cwd, screen)
            if candidate:
                return agent, candidate, "screen"
        return agent, hint, "argument" if hint else "unknown"
