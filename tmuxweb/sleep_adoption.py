"""Explicit local takeover of an idle, unowned interactive CLI. No terminal input."""
import hashlib
import hmac
import json
import os
from pathlib import Path
import re
import time

import providers
import terminal_selection
from tmuxweb import agent_catalog, bot_home, hermes_sleep, hibernation, kimi_presence, pane_restart, sleep_owner


def process_chain(root, worker, provider, profile, proc=Path("/proc")):
    """Only a foreground CLI, its launcher and an optional non-interactive shell.
    Check every thread's children. A reaped-but-not-collected zombie cannot run work.
    """
    current = str(root)
    chain = []
    for _ in range(3):
        path = proc / current
        stat = (path / "stat").read_text().rsplit(")", 1)[1].split()
        if stat[0] not in ("S", "R") or stat[2] != stat[5]:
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
        shell = len(chain) == 1 and name in ("zsh", "bash", "sh") and args[1:2] == [b"-c"]
        if len(children) != 1 or not (shell or (provider == "kimi" and name in ("kimi", "kimi-code"))):
            return None
        current = children.pop()
    return None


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
        sid = info.get("session_id")
        if not info.get("hermes_owner") or not sid or sid != info.get("hermes_transcript_id"):
            return ["hermes_identity"], None
        worker = info["hermes_owner"].split(":")[0]
        data = hermes_sleep.database(sid, cwd, now, profile=profile)
        if not data:
            return ["session_unverified"], None
        if data.get("reason"):
            return [data["reason"]], None
        draft = hermes_sleep.draft(styled, int(sample[3]), int(sample[4])) if sample[5] == "1" else None
        completed, children = data["completed"], data["children"]
        waiting = waiting or hermes_sleep.waiting(pane)
    else:
        try:
            registration = kimi_presence.locate(profile.parent, cwd, root)
        except kimi_presence.NotReady:
            registration = None
        if not registration:
            blank = re.search(r"(?m)^ *│ +Session: +│ *$", screen)
            return ["kimi_no_session" if blank and not info.get("session_id") else "kimi_connecting"], None
        sid, marker, worker = registration
        if info.get("session_id") and info["session_id"] != sid:
            return ["session_unverified"], None
        wire = marker.parents[1] / "agents/main/wire.jsonl"
        completed = hibernation.last_clean_completion(provider, wire)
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
