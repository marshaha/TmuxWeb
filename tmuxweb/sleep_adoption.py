"""Explicit local takeover of an idle, unowned interactive CLI. No terminal input."""
import hashlib
import hmac
import json
import os
from pathlib import Path
import re
import time

import hermes_forms
import providers
import terminal_selection
from tmuxweb import agent_catalog, bot_home, hermes_sleep, hibernation, kimi_presence, pane_restart, sleep_owner, snapshot_identity


def process_chain(root, worker, provider, profile, proc=Path("/proc")):
    """Only a foreground CLI, its launcher and at most one shell with no other jobs.
    Check every thread's children. A reaped-but-not-collected zombie cannot run work.
    """
    current = str(root)
    chain = []
    for _ in range(3):
        path = proc / current
        stat = (path / "stat").read_text().rsplit(")", 1)[1].split()
        if stat[0] not in ("S", "R") or (current == str(worker) and stat[2] != stat[5]):
            return None
        chain.append((current, stat[19]))
        children = set()
        for task in (path / "task").iterdir():
            for child in (task / "children").read_text().split():
                if (proc / child / "stat").read_text().rsplit(")", 1)[1].split()[0] != "Z":
                    children.add(child)
        if current == str(worker):
            key = bot_home.PROFILES[provider][0].encode() + b"="
            entries = (path / "environ").read_bytes().split(b"\0")
            default = Path.home() / bot_home.PROFILES[provider][1]
            active = next((Path(os.fsdecode(v[len(key):])) for v in entries if v.startswith(key)), default)
            if children or not active.is_absolute() or not active.samefile(profile):
                return None
            return chain
        args = (path / "cmdline").read_bytes().rstrip(b"\0").split(b"\0")
        name = Path(os.fsdecode(args[0])).name.lstrip("-")
        launcher = len(chain) == 1 and name in ("zsh", "bash", "sh")
        foreground_job = (launcher and len(args) == 1 and children == {str(worker)}
                          and stat[5] == str(worker) and os.readlink(path / "fd/0")
                          == os.readlink(proc / str(worker) / "fd/0"))
        if not foreground_job and stat[2] != stat[5]:
            return None
        shell = foreground_job or (launcher and args[1:2] == [b"-c"])
        if len(children) != 1 or not (shell or (provider == "kimi" and name in ("kimi", "kimi-code"))):
            return None
        current = children.pop()
    return None


def older_hermes(tmux, pane, profile, proc=Path("/proc")):
    """Only explicit takeover can use this evidence. Never authorize a gateway
    request, answer a prompt, or automatically evict a process using screen text.
    """
    if pane.get("bot_chat") or profile != Path.home() / ".hermes":
        return "hermes_identity", {}
    cli = hermes_forms.foreground_cli(pane["pane_pid"], Path.home(), children=True, proc=proc)
    if not cli:
        return "not_native_cli", {}
    tty, pid, ticks, args = cli
    marker = profile / "terminal-sessions" / ("tty-" + tty.strip("/").replace("/", "-"))
    if os.path.lexists(marker):
        return "hermes_conflict", {}  # Never override a conflicting native registration.
    process = proc / pid
    cwd = pane["path"]
    database = profile / "state.db"
    if (os.readlink(process / "cwd") != cwd or database.is_symlink()
            or not any(os.readlink(fd) == str(database) for fd in (process / "fd").iterdir())):
        return "hermes_identity", {}
    with snapshot_identity.hermes_db() as db:
        # The gateway reaps orphaned TUI rows on startup but leaves them resumable.
        # A normal /exit, archived chat or ambiguous directory must stay excluded.
        columns = {r[1] for r in db.execute("PRAGMA table_info(sessions)")}
        active = ("(ended_at IS NULL OR end_reason='startup_orphan_reap')"
                  if "end_reason" in columns else "ended_at IS NULL")
        rows = db.execute("SELECT id,last_activity_at FROM sessions WHERE cwd=? AND archived=0 "
                          "AND " + active + " AND source IN ('local','cli') LIMIT 2", (cwd,)).fetchall()
    if len(rows) != 1:
        return "hermes_ambiguous", {}
    sid, activity = rows[0]
    start = time.time() - time.clock_gettime(time.CLOCK_BOOTTIME) + int(ticks) / os.sysconf("SC_CLK_TCK")
    if not activity or not start <= float(activity) <= time.time()+1:
        return "hermes_identity", {}
    flags = []
    if args[:1] == [b"--yolo"]:
        flags = ["--yolo"]
        args = args[1:]
    continuing = (args[:1] in ([b"-c"], [b"--continue"]) and
                  (len(args) == 1 or (len(args) == 2 and not args[1].startswith(b"-"))))
    if args and not continuing and args not in ([b"--resume", sid.encode()], [b"-r", sid.encode()]):
        return "launch_unknown", {}
    screen = tmux._run("capture-pane", "-p", "-J", "-S", "-2500", "-t", pane["id"], timeout=3)
    if snapshot_identity.Native().screen_id("hermes", cwd, screen) != sid:
        return "hermes_identity", {}
    if os.path.lexists(marker):
        return "pane_changed", {}
    return "", dict(hermes_owner=f"{pid}:{ticks}", session_id=sid, hermes_transcript_id=sid,
                    argv=["hermes", *flags])


def older_kimi(tmux, pane, profile, screen):
    """A pre-registration Kimi must have an exact welcome UUID, a matching
    transcript, one live worker and a real write during this process lifetime.
    """
    if not pane.get("pane_pid"):
        return "kimi_connecting", None
    if "Welcome to Kimi Code!" not in screen:
        screen = tmux._run("capture-pane", "-p", "-J", "-S", "-2500", "-t", pane["id"], timeout=3)
    sid, _ = pane_restart.kimi_welcome(screen, pane["path"], allow_short_path=True)
    if not sid:
        return ("kimi_no_session" if re.search(r"(?m)^ *│ +Session: +│ *$", screen) else "kimi_connecting"), None
    candidates = list((profile / "sessions").glob("wd_*/" + sid + "/state.json"))
    if len(candidates) != 1:
        return "session_unverified", None
    state = candidates[0]
    wire = state.parent / "agents/main/wire.jsonl"
    if (state.resolve() != state or wire.resolve() != wire or (state.parent / "presence").exists()):
        return "kimi_connecting", None
    meta = snapshot_identity.json_file(state)
    if meta.get("archived") or meta.get("id") != sid or meta.get("cwd") != pane["path"]:
        return "session_unverified", None
    workers = kimi_presence.processes(pane["pane_pid"])
    if len(workers) != 1 or wire.stat().st_mtime < min(workers.values()) - 3:
        return "kimi_connecting", None
    completed = hibernation.last_clean_completion("kimi", wire)
    if not completed:
        return "kimi_incomplete", None
    if completed < min(workers.values()) - 3:
        return "session_unverified", None
    if not snapshot_identity.matches_turns(snapshot_identity.transcript_turns("kimi", wire, sid),
                                          snapshot_identity.norm(screen)):
        return "session_unverified", None
    return "", (sid, wire, next(iter(workers)))


def probe(tmux, pane, provider, *, now, queued, delegated, waiting, foreground, last_visit):
    """Return public reasons separately from the private, short-lived launch plan."""
    ref, root, cwd = pane["id"], str(pane.get("pane_pid", "")), pane.get("path")
    if pane.get("sleep_owner"):
        return ["already_managed"], None
    if provider not in ("hermes", "kimi") or not Path("/proc/self/stat").exists():
        return ["unsupported_transport"], None
    if not hibernation.enabled():
        return ["disabled"], None
    if pane.get("command") in ("sudo", "docker", "podman"):
        return ["privileged"], None
    if not root.isdigit() or not cwd or not Path(cwd).is_dir():
        return ["pane_changed"], None
    try:
        profile = bot_home.sleep_profile(pane, provider)
    except (ValueError, OSError):
        return ["profile_mismatch"], None
    sample = tmux._run("display-message", "-p", "-t", ref,
                       "#{pane_pid} #{session_attached} #{window_activity} #{cursor_x} #{cursor_y} #{cursor_flag}",
                       timeout=2).split()
    if (len(sample) != 6 or not all(x.isdigit() for x in sample) or sample[0] != root
            or int(sample[2]) != pane.get("activity")):
        return ["pane_changed"], None
    info = tmux.restart_info(ref, pane=dict(pane, provider=provider))
    if info.get("provider") != provider or str(info.get("pane_pid")) != root or info.get("restart_error"):
        return ["launch_unknown"], None
    styled = tmux._run("capture-pane", "-p", "-e", "-t", ref, timeout=3)
    screen = hibernation.STYLE.sub("", styled)
    args = info.get("argv") or []
    if provider == "hermes":
        if not info.get("hermes_owner"):
            reason, info = older_hermes(tmux, pane, profile)
            if reason:
                return [reason], None
            args = info["argv"]
        sid = info.get("session_id")
        if not info.get("hermes_owner") or not sid or sid != info.get("hermes_transcript_id"):
            return ["hermes_conflict"], None
        worker = info["hermes_owner"].split(":")[0]
        data = hermes_sleep.database(sid, cwd, now, profile=profile)
        if not data and not pane.get("bot_chat"):
            # tmux may report the parent shell's cwd, while --resume started
            # Hermes in the original directory. Require the CLI and DB to agree.
            actual = os.readlink(Path("/proc") / worker / "cwd")
            if actual != cwd and Path(actual).is_dir():
                history = tmux._run("capture-pane", "-p", "-J", "-S", "-2500", "-t", ref, timeout=3)
                if snapshot_identity.Native().screen_id("hermes", actual, history) == sid:
                    data = hermes_sleep.database(sid, actual, now, profile=profile)
                    cwd = actual
        if not data:
            return ["hermes_directory"], None
        if data.get("reason"):
            return [data["reason"]], None
        draft = (hermes_sleep.draft(styled, int(sample[3]), int(sample[4]),
                                    profile=profile if pane.get("bot_chat") else None)
                 if sample[5] == "1" else None)
        completed, children = data["completed"], data["children"]
        waiting = waiting or hermes_sleep.waiting(pane)
    else:
        try:
            registration = kimi_presence.locate(profile.parent, cwd, root)
        except kimi_presence.NotReady:
            if info.get("session_id"):
                return ["kimi_connecting"], None
            # An unrelated sibling may be the only client using presence.
            # Never replace evidence from a worker that has its own marker.
            workers = kimi_presence.processes(root)
            if len(workers) != 1 or next((profile / "sessions").glob(
                    "wd_*/session_*/presence/" + next(iter(workers)) + "-*.json"), None):
                return ["kimi_connecting"], None
            registration = None
        except ValueError:
            return ["session_unverified"], None
        if registration:
            sid, marker, worker = registration
            wire = marker.parents[1] / "agents/main/wire.jsonl"
        else:
            reason, legacy = older_kimi(tmux, pane, profile, screen)
            if reason:
                return [reason], None
            sid, wire, worker = legacy
        if info.get("session_id") and info["session_id"] != sid:
            return ["session_unverified"], None
        completed = hibernation.last_clean_completion(provider, wire)
        if not completed:
            return ["kimi_incomplete"], None
        children = hibernation.kimi_children(wire, sid)
        draft = hibernation.visible_draft(provider, screen)
        if args and Path(args[0]).name == "kimi-code":
            args = ["kimi", *args[1:]]
    if (not args or Path(args[0]).name != provider or not hibernation.supports_launch(args)
            or not sleep_owner.SESSION.fullmatch(sid)):
        return ["launch_unknown"], None
    chain = process_chain(root, worker, provider, profile)
    if not chain:
        return ["process_unverified"], None
    if provider == "hermes" and ":".join(chain[-1]) != info["hermes_owner"]:
        return ["pane_changed"], None
    notices = tmux.needs_input_many([dict(pane_id=ref, pane_pid=root, provider=provider, cwd=cwd)])
    notice = notices.get(ref, {})
    waiting = bool(waiting or notice.get("waiting") or notice.get("notices") or terminal_selection.possible(screen))
    verdict = hibernation.assess(provider, now=now, completed=completed, last_activity=pane["activity"],
        last_visit=last_visit, waiting=waiting, queued=queued, delegated=delegated, session=sid,
        attached=int(sample[1]) > 0, foreground=foreground, children=children, draft=draft)
    if not verdict["eligible"]:
        return verdict["reasons"], None
    flags = sleep_owner.without_resume(provider, args)[1:]
    command = [provider, *flags, *providers.get(provider).resume_argv(sid)]
    supervisor = tmux.sleep_supervisor(command)
    if not supervisor:
        return ["launch_unknown"], None
    env = {bot_home.PROFILES[provider][0]: str(profile)}
    respawn = pane_restart.guarded_respawn(ref, root, command, agent_catalog.probe_local(),
        environment=env, cwd=cwd, supervisor=supervisor, activity=pane["activity"])
    return [], dict(ref=ref, pid=root, chain=chain, bot=pane.get("bot_chat"), provider=provider,
                    identity=sleep_owner.profile_identity(profile), sid=sid, completed=completed, respawn=respawn)


def revision(key, plan, issued):
    raw = json.dumps([issued, plan], sort_keys=True).encode()
    return f"{issued}." + hmac.new(key, raw, hashlib.sha256).hexdigest()


def matches(key, plan, token, now):
    if not re.fullmatch(r"[0-9]{10}\.[0-9a-f]{64}", token):
        return False
    issued = int(token[:10])
    return 0 <= now - issued <= 300 and hmac.compare_digest(token, revision(key, plan, issued))


def execute(tmux, plan, *, timeout=20):
    """One guarded attempt only. Never restart again after an ambiguous result."""
    if tmux._run(*plan["respawn"], timeout=5).strip():
        raise pane_restart.RestartResumeError("窗格状态已变化，请重新预检")
    deadline = time.monotonic() + timeout
    ref, provider, sid = plan["ref"], plan["provider"], plan["sid"]
    while time.monotonic() < deadline:
        time.sleep(.4)
        try:
            current = tmux.validate_pane(ref)
            if (str(current["pane_pid"]) == plan["pid"] or current.get("sleep_owner") != provider
                    or current.get("bot_chat") != plan["bot"]):
                continue
            owner = sleep_owner.exchange(current, "status")
            if (owner.get("phase") != "awake" or owner.get("provider") != provider
                    or owner.get("profile_id") != plan["identity"]):
                continue
            if provider == "hermes":
                facts = hermes_sleep.inspect(current, owner, lambda *a: tmux._run(*a, timeout=3), ready=True)
                if facts.get("session") == sid:
                    return current
            else:
                profile = bot_home.sleep_profile(current, provider)
                live = kimi_presence.locate(profile.parent, current["path"], owner["child"])
                if live and live[0] == sid and hibernation.visible_draft(
                        provider, tmux._run("capture-pane", "-pJ", "-t", ref, timeout=2)) is False:
                    return current
        except (*hermes_sleep.ERRORS, RuntimeError):
            continue
    raise pane_restart.ResumeUnverified("已发起重启，未确认原会话恢复。请检查终端，勿重复操作")
