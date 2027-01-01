"""Restart one agent pane in place and resume its session (重启并恢复).

Context lives in the session file, not in the TUI process: after the harness
binary is upgraded, the pane is respawned with the installed CLI and the
provider's resume flag, so the conversation continues under the new binary.

The flow is deliberately conservative: it refuses when the session cannot be
named, when the agent may still be mid-turn, and when the new process cannot
be shown to have resumed the same session. A failed verification is reported,
never papered over: a respawn into a fresh session would silently lose the
conversation this exists to preserve.
"""

from __future__ import annotations

import os
import shlex
import providers
import re
import time

from tmuxweb import agent_status, harness_maintenance

SUPPORTED_PROVIDERS = ("claude", "codex", "kimi", "hermes")
SESSION_ID_RE = re.compile(r"^[0-9A-Za-z][0-9A-Za-z_-]{7,63}$")

VERIFY_TIMEOUT_SECONDS = float(os.environ.get("TMUXWEB_RESTART_VERIFY_SECONDS", "30"))
VERIFY_POLL_SECONDS = 2.0


class RestartResumeError(RuntimeError):
    """A 409-class refusal: unsafe to respawn, or the resume did not verify."""


class ResumeUnverified(RestartResumeError):
    """The pane was restarted but the resumed conversation could not be verified."""


def _valid_session_id(session_id) -> bool:
    return isinstance(session_id, str) and SESSION_ID_RE.match(session_id) is not None


def guarded_respawn(pane_id, pid, argv, catalog, *, environment=None, cwd="#{pane_current_path}", supervisor=(), activity=None):
    """Let tmux compare the pane and PID in the same queue as the respawn."""
    if not re.fullmatch(r"%[0-9]+", pane_id) or not re.fullmatch(r"[1-9][0-9]*", str(pid)):
        raise RestartResumeError("无法确认原窗格进程")
    provider = argv[0]
    binary = next((item["path"] for item in catalog if item["name"] == provider), None)
    if not binary or not os.path.isabs(binary):
        raise RestartResumeError("找不到升级后的可执行文件")
    # One tmux command string. Only the trusted catalog supplies the executable.
    launch = '"$@"; code=$?; printf "\\nCLI exited (%s)\\n" "$code"; exec "${SHELL:-/bin/sh}"'
    env_args = [arg for key, value in (environment or {}).items() for arg in ("-e", f"{key}={value}")]
    command = shlex.join(["respawn-pane", "-k", "-t", pane_id, "-c", cwd, *env_args,
                          "/bin/sh", "-c", launch, "tmuxweb-resume", *supervisor, binary, *argv[1:]])
    guard = f"#{{==:#{{pane_pid}},{pid}}}"
    if activity is not None:
        guard = ("#{==:#{pane_pid}/#{session_attached}/#{window_activity}/#{@tmuxweb_sleep},"
                 + f"{pid}/0/{int(activity)}/}}")
    return ("if-shell", "-F", "-t", pane_id, guard,
            command, "display-message -p changed")


def verify_resumed(get_info, get_session_id, session_id, old_pid,
                   timeout=VERIFY_TIMEOUT_SECONDS, poll=VERIFY_POLL_SECONDS,
                   sleep=time.sleep):
    """Poll until the new process is provably the resumed one.

    ``get_info`` returns {"pane_pid", "session_id"} for the live process tree;
    ``get_session_id`` returns the transcript's session id, or None when the
    transcript is not readable yet (a session with no messages has nothing to
    read). Verified means the pane's root process changed, the live CLI
    reports the requested session, and the freshly read transcript agrees. Returns (verified, detail).
    """
    deadline = time.monotonic() + max(0.0, float(timeout))
    last_detail = "no verification attempt completed"
    while True:
        try:
            info = get_info() or {}
        except Exception:  # noqa: BLE001 - a failed probe is "not yet", not fatal
            info = {}
        new_pid = str(info.get("pane_pid") or "")
        hint = str(info.get("session_id") or "")
        pid_ok = bool(old_pid) and bool(new_pid) and new_pid != str(old_pid)
        hint_ok = bool(hint) and hint == session_id
        if pid_ok and hint_ok:
            try:
                transcript_id = get_session_id()
            except Exception:  # noqa: BLE001
                transcript_id = None
            transcript_id = str(transcript_id) if transcript_id else None
            if transcript_id is None:
                last_detail = "transcript not yet readable"
            elif transcript_id == session_id:
                return True, "verified by pid + live session id + transcript"
            elif transcript_id:
                return False, ("the transcript now shows session %s, not %s"
                           % (transcript_id, session_id))
        if not pid_ok:
            last_detail = ("could not read the new pane process"
                           if not new_pid else "the pane process has not been replaced yet")
        elif not hint_ok:
            last_detail = ("the new process has not reported its session ID yet"
                           if not hint else
                           "the new process resumed session %s, not %s" % (hint, session_id))
        if time.monotonic() >= deadline:
            return False, last_detail
        sleep(max(0.0, float(poll)))


def kimi_welcome(screen, cwd, *, allow_short_path=False):
    """Read the most recent native Kimi welcome box, including an empty/new session."""
    lines = screen.splitlines()
    for index in range(len(lines) - 1, -1, -1):
        if not re.fullmatch(r" ?│ +▐█▛█▛█▌ +Welcome to Kimi Code! *│ *", lines[index]):
            continue
        rows = []
        for line in lines[index + 1:index + 12]:
            match = re.fullmatch(r"\s*│(.*)│\s*", line)
            if not match:
                break
            rows.append(match[1].strip())
        for n, row in enumerate(rows[:-3]):
            if row.startswith("Directory:"):
                session = re.fullmatch(r"Session:\s*(session_[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12})", rows[n+1])
                directory = row.removeprefix("Directory:").strip()
                # Only the sleep reader rechecks the complete cwd against the exact UUID's state.json.
                short = (allow_short_path and directory.startswith("/") and directory.endswith("…")
                         and (cwd or "").startswith(directory[:-1]))
                if ((directory == cwd or short) and session
                        and rows[n+2].startswith("Model:") and rows[n+3].startswith("Version:")):
                    return session[1], "\n".join(lines[max(index + 1 + len(rows), len(lines) - 120):])
                break
        return "", ""
    return None, ""


def kimi_replies_on_screen(messages, screen):
    """Two distinct recent assistant replies in order, after the native welcome box."""
    screen = "".join(screen.split())
    seen = set()
    offset = 0
    for message in messages:
        if message.get("role") != "assistant" or not isinstance(message.get("text"), str):
            continue
        tail = "".join(message["text"].split())[-128:]
        if len(tail) < 48 or tail in seen:
            continue
        index = screen.find(tail, offset)
        if index >= 0:
            seen.add(tail)
            offset = index + len(tail)
            if len(seen) == 2:
                return True
    return False


def default_idle_check(transport, pane_id, pane, provider, data):
    """'idle' | 'busy' | 'unknown'. Local panes read their own session file
    (the transcript's own file when it is known, so the verdict is about the
    session being resumed, not a sibling in the same directory); remote panes
    ask the host (status_many); Hermes has no turn-boundary record, so it
    requires an explicit end-of-turn record from the same session."""
    if provider == "hermes":
        finished = getattr(transport, "hermes_finished", harness_maintenance.hermes_finished)
        return "idle" if finished((data or {}).get("session_id", "")) else "unknown"
    if (pane or {}).get("host_id") in (None, "localhost"):
        path = (data or {}).get("path") or ""
        try:
            if path:
                return agent_status.classify_lines(provider, agent_status.tail_lines(path))
            return "unknown"
        except Exception:  # noqa: BLE001 - a failed probe is "unknown", not idle
            return "unknown"
    try:
        state = transport.restart_status(pane_id)
    except Exception:  # noqa: BLE001
        return "unknown"
    return state or "unknown"


def restart_and_resume(transport, pane_id, pane, provider, *, idle_check=None, expected_pid="",
                       full_access=None, verify_timeout=VERIFY_TIMEOUT_SECONDS,
                       verify_poll=VERIFY_POLL_SECONDS, sleep=time.sleep):
    """The full flow. Raises RestartResumeError on any refusal or failed
    verification; transport errors (TmuxError/RuntimeError/OSError) pass
    through for the endpoint to report as 503."""
    provider = (provider or "").lower()
    if provider not in SUPPORTED_PROVIDERS:
        raise ValueError("restart-and-resume is not supported for provider %r" % provider)
    pane = dict(pane, provider=provider)
    check = idle_check or default_idle_check
    info = transport.restart_info(pane_id, pane=pane)
    old_pid = str((info or {}).get("pane_pid") or "")
    hint = str((info or {}).get("session_id") or "")
    argv = list((info or {}).get("argv") or [])
    if expected_pid and old_pid != expected_pid:
        raise RestartResumeError("窗格进程已变化")
    if not old_pid:
        raise RestartResumeError(
            "could not read the pane process; refusing to respawn blind")
    if info.get("restart_error"):
        raise RestartResumeError(info["restart_error"])
    if not argv and provider == "hermes" and pane.get("command") in ("sudo", "docker", "podman"):
        raise RestartResumeError("宿主机无法核对容器或提权进程中的 Hermes 会话，已跳过")
    if not argv:
        raise RestartResumeError(
            "could not read the agent command for this pane; refusing to respawn blind")
    if any(arg in ("app-server", "mcp-server", "--acp", "acp", "gateway", "--print", "--headless") for arg in argv):
        raise RestartResumeError("该进程由适配器或服务托管，无法按交互 CLI 方式重启")
    data = None
    transcript_id = ""
    try:
        if info.get("hermes_owner"):
            data = {"session_id":info["hermes_transcript_id"]}
        else:
            data = transport.transcript(pane_id, 16 if provider == "kimi" and not hint else 1,
                                        refresh=True, pane=pane)
        transcript_id = str((data or {}).get("session_id") or "")
    except Exception:  # noqa: BLE001 - the argv hint below may still name the session
        data = None
    if info.get("provider") != provider or (hint and transcript_id and hint != transcript_id):
        raise RestartResumeError("进程和聊天记录的身份不一致")
    if info.get("hermes_owner") and not transcript_id:
        raise RestartResumeError("Hermes 终端记录与数据库中的原会话无法相互核对")
    native_kimi = False
    if not hint and transcript_id:
        siblings = transport.list_panes()
        if any(str(other.get("pane_id") or other.get("id")) != pane_id
               and other.get("path") == pane.get("path")
               and (other.get("provider") == provider or other.get("command") == pane.get("command"))
               for other in siblings):
            raise RestartResumeError("多个窗格共用目录，无法确认对话归属")
        # Directory-based transcript discovery can find an old conversation even
        # when there is only one live pane. Corroborate its last reply on screen.
        messages = (data or {}).get("messages") or []
        last = messages[-1] if messages else {}
        text = last.get("text") or last.get("content") or ""
        tail = "".join(text.split())[-80:] if isinstance(text, str) else ""
        original_reply = last.get("role") == "assistant" and len(tail) >= 32
        if provider == "kimi":
            screen = transport.capture(pane_id, 5000, pane=pane)
            native_id, history = kimi_welcome(screen, pane.get("path"))
            if native_id is not None:
                native_kimi = True
                same_reply = original_reply and tail in "".join(history.split())
                if native_id != transcript_id or not (same_reply or kimi_replies_on_screen(messages, history)):
                    raise RestartResumeError("Kimi 欢迎框与近期对话记录无法相互核对，已保留当前进程")
            else:
                recent = "\n".join(screen.splitlines()[-120:])
                if not original_reply or tail not in "".join(recent.split()):
                    raise RestartResumeError("未找到可核对的 Kimi 会话 ID，已保留当前进程")
        elif not original_reply or tail not in "".join(transport.capture(pane_id, 120, pane=pane).split()):
            raise RestartResumeError("当前窗格无法核对原对话，已保留运行中的 CLI")
    session_id = hint or transcript_id
    if not session_id:
        raise RestartResumeError(
            "no session could be named for this pane, so there is nothing safe to resume into")
    if not (_valid_session_id(session_id) or (provider == "hermes" and re.fullmatch(r"local-[0-9a-f]{64}", session_id))):
        raise RestartResumeError(
            "the session id %r does not look resumable" % session_id)
    state = check(transport, pane_id, pane, provider, data)
    if state != "idle":
        raise RestartResumeError(
            "the agent is %s; restart-and-resume only runs while it is idle" % state)
    if full_access is None:
        full_access = bool(provider == "hermes" and info.get("hermes_owner")
                           and info.get("argv") == ["hermes", "--yolo"])
    # The lightweight SSH sleep/snapshot bundle imports this module for
    # identity checks only. Launch policy stays on the controller.
    from tmuxweb import agent_catalog
    command = agent_catalog.command_for(provider, full_access=full_access)
    command.extend(providers.get(provider).resume_argv(session_id))
    pane = dict(pane, pane_pid=old_pid)
    if info.get("hermes_owner") and transport.restart_info(pane_id, pane=pane) != info:
        raise RestartResumeError("Hermes 前台进程或会话已变化，已保留进程")
    transport.restart_resume(pane_id, command, pane=pane)
    new_hermes_transcript = None
    resumed_pid = ""

    def _info():
        nonlocal new_hermes_transcript, resumed_pid
        current = transport.restart_info(pane_id, pane=pane)
        resumed_pid = str(current.get("pane_pid") or "")
        if not current.get("argv") or current.get("provider") != provider:
            return {}
        if info.get("hermes_owner"):
            new_hermes_transcript = current.get("hermes_transcript_id")
            if not current.get("hermes_owner") or current.get("restart_error") or current["hermes_owner"] == info["hermes_owner"]:
                return {}
        # Native Kimi replaces its argv with "kimi-code" after startup. tmux
        # resets the pane grid on respawn. Its newly drawn welcome box reports
        # the ID Kimi actually opened, independently of our launch arguments.
        if provider == "kimi" and str(current.get("pane_pid") or "") != old_pid and (native_kimi or not current.get("session_id")):
            if current.get("session_id") and current["session_id"] != session_id:
                return current
            native_id, _ = kimi_welcome(transport.capture(pane_id, 5000, pane=pane), pane.get("path"))
            return dict(current, session_id=native_id)
        return current

    def _session():
        if info.get("hermes_owner"):
            return new_hermes_transcript
        try:
            current = transport.transcript(pane_id, 1, refresh=True)
        except Exception:  # noqa: BLE001 - unreadable is "not yet", handled by verify
            return None
        return (current or {}).get("session_id") or None

    ok, detail = verify_resumed(_info, _session, session_id, old_pid,
                                timeout=verify_timeout, poll=verify_poll, sleep=sleep)
    if not ok:
        raise ResumeUnverified(
            "restarted, but the resume did not verify: %s" % detail)
    return {"status": "resumed", "pane": pane_id, "provider": provider,
            "session_id": session_id, "command": command, "verified": True,
            "full_access": full_access, "previous_pid": old_pid, "pane_pid": resumed_pid,
            "detail": detail}
