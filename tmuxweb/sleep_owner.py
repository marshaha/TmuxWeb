"""Own one native CLI so idle release and exact-session wake preserve its environment."""
import json
import os
from pathlib import Path
import re
import select
import signal
import socket
import shutil
import stat
import subprocess
import sys
import termios
import tty
import time

SESSION = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{7,95}")
LIMIT = 2048


RESUME_OPTIONS = {"claude": ("--resume", "-r"), "codex": ("resume",), "kimi": ("--session", "-S"), "hermes": ("--resume", "-r")}


def without_resume(provider, command):
    """The launch command without the conversation it was first told to open.

    Only an option followed by a well-formed ID is dropped, wherever it stands;
    a folder or program path cannot be mistaken for one."""
    options = RESUME_OPTIONS.get(provider, ())
    kept, index = [], 0
    while index < len(command):
        if (index and command[index] in options and index + 1 < len(command)
                and SESSION.fullmatch(command[index + 1])):
            index += 2
            continue
        kept.append(command[index])
        index += 1
    return kept


def tmux_program():
    configured = os.environ.get("TMUX_BIN") or shutil.which("tmux")
    if configured:
        return configured
    return next((path for path in ("/opt/homebrew/bin/tmux", "/usr/local/bin/tmux", "/usr/bin/tmux")
                 if os.access(path, os.X_OK)), "tmux")


def profile_identity(path):
    try:
        info = path.stat()
        return [info.st_dev, info.st_ino]
    except OSError:
        return None


def endpoint(pid):
    if not re.fullmatch(r"[1-9][0-9]{0,10}", str(pid)):
        raise ValueError("invalid pane process")
    directory = Path("/tmp") / f"tmuxweb-sleep-{os.getuid()}"
    return directory / (str(pid) + ".sock")


def exchange(pane, action, *, session="", child=0, activity=None):
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as sock:
        sock.settimeout(2)
        sock.connect(str(endpoint(pane["pane_pid"])))
        msg = dict(pane=pane["id"], action=action, session=session, child=child, activity=activity)
        sock.sendall(json.dumps(msg).encode() + b"\n")
        with sock.makefile("rb") as stream:
            return json.loads(stream.readline(LIMIT))


def confirm_asleep(pane, session):
    """Briefly sample an accepted park locally, including inside the SSH probe."""
    for delay in (.05, .1, .2):
        time.sleep(delay)
        try:
            status = exchange(pane, "status")
        except (ValueError, OSError):
            return False
        if status.get("session") != session:
            return False
        if status.get("phase") != "parking":
            return status.get("phase") == "asleep"
    return False


def supervise(command, resume, pane, root_pid, provider, *, update, can_park):
    path = endpoint(root_pid)
    path.parent.mkdir(mode=0o700, exist_ok=True)
    info = path.parent.lstat()
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
        raise ValueError("unsafe socket directory")
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as listener:
        if path.exists():
            with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as probe:
                try:
                    probe.connect(str(path))
                except ConnectionRefusedError:
                    path.unlink()
                else:
                    raise RuntimeError("pane already supervised")
        listener.bind(str(path))
        try:
            listener.listen(4)
            return run_owner(command, resume, pane, provider, listener, update, can_park)
        finally:
            path.unlink(missing_ok=True)


def run_owner(command, resume, pane, provider, listener, update, can_park):
    # tmux delivers these to the entire foreground group. The CLI owns their
    # normal terminal semantics. A caught handler resets to default on exec.
    for sig in (signal.SIGINT, signal.SIGQUIT):
        signal.signal(sig, lambda *_: None)
    interactive = os.isatty(0)
    def foreground_group():
        # This supervisor is single-threaded. Hand the native CLI its own
        # foreground group before exec, including any helper processes it launches.
        os.setpgrp()
        if interactive:
            signal.signal(signal.SIGTTOU, signal.SIG_IGN)
            os.tcsetpgrp(0, os.getpgrp())
            signal.signal(signal.SIGTTOU, signal.SIG_DFL)
    previous_ttou = signal.signal(signal.SIGTTOU, signal.SIG_IGN)
    started = time.time()
    standard_home = (not os.environ.get("HERMES_HOME") or
                     Path(os.environ["HERMES_HOME"]).resolve() == (Path.home()/".hermes").resolve())
    profile = None
    if provider in ("kimi", "hermes"):
        key, folder = ("KIMI_CODE_HOME", ".kimi-code") if provider == "kimi" else ("HERMES_HOME", ".hermes")
        profile = Path(os.environ.get(key) or Path.home() / folder)
    identity = profile_identity(profile) if profile else None
    # SSH copies are stand-alone scripts. Only a local installation has the
    # hook/stream launchers and the authenticated Chat IPC service.
    modes = variant = None
    interface_hold = 0.0
    if (provider in ("claude","kimi") and sys.platform.startswith("linux") and "__file__" in globals()
            and Path(__file__).resolve().name == "sleep_owner.py"
            and (Path(__file__).resolve().parent/(provider+"_modes.py")).is_file()):
        root = str(Path(__file__).resolve().parents[1])
        if root not in sys.path:
            sys.path.insert(0, root)
        if provider == "kimi":
            from tmuxweb import kimi_modes as modes
        else:
            from tmuxweb import claude_modes as modes
        variant = modes.split_launch(command)
        if variant:
            root_pid = Path(listener.getsockname()).stem
            mode, base = variant
            if provider == "claude":
                command = modes.agent_catalog.claude_native_command(command)
    child = subprocess.Popen(command, preexec_fn=foreground_group)
    phase, session, wake_requested = "awake", "", False
    saved_tty = None
    retry_at = hold_until = 0.0

    def restore():
        nonlocal saved_tty
        if saved_tty is not None:
            termios.tcsetattr(0, termios.TCSANOW, saved_tty)
            saved_tty = None

    def wake():
        nonlocal child, phase, wake_requested, retry_at, started
        if time.monotonic() < retry_at:
            return
        restore()
        if interactive:
            # The pre-sleep welcome box must not certify the next process.
            os.write(1, b"\x1b[2J\x1b[H")
        try:
            suffix = [part.replace("{session_id}", session) for part in resume]
            # A native /resume may have switched away from the original launch ID.
            # Replace its existing resume argument instead of sending two IDs.
            current = modes.launch(mode, base) if variant else command
            launch = [*without_resume(provider, current), *suffix]
            started = time.time()
            child = subprocess.Popen(launch, preexec_fn=foreground_group)
        except OSError as exc:
            print(f"自动唤醒失败：{exc}", flush=True)
            wake_requested = False
            retry_at = time.monotonic() + 10
            return
        phase, wake_requested = "restoring", False

    def status():
        return dict(phase=phase, session=session, child=child.pid, provider=provider,
                    standard_home=standard_home, started=started, profile_id=identity,
                    **({provider+"_mode": mode} if variant else {}))

    def native_can_park(sid):
        if variant and (provider == "claude" or mode == "structured"):
            if modes.identity(pane, root_pid, child.pid, mode, switching=True) != sid:
                return False
            if mode == "structured":
                guard = modes.chat_ipc.query(root_pid, pane, {"reserve_switch":sid}, provider)
                return (guard.get("status") == "idle" and guard.get("session") == sid
                        and 0 < (guard.get("completed") or 0) <= time.time()-modes.hibernation.IDLE_SECONDS)
            return True
        if provider not in ("hermes", "kimi"):
            return True
        # Recheck native facts inside the owner just before publishing a checkpoint.
        # A callback from an old controller cannot evict a new conversation.
        if __package__ in (None, "") and str(Path(__file__).resolve().parents[1]) not in sys.path:
            sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
        def tmux(*args):
            return subprocess.check_output([tmux_program(), *args], text=True, timeout=2).rstrip("\n")
        bot = tmux("display-message", "-p", "-t", pane, "#{@tmuxweb_bot_chat}")
        if bot and (not identity or profile_identity(profile) != identity):
            return False
        if provider == "kimi":
            from tmuxweb import kimi_presence, hibernation
            try:
                if bot:
                    from tmuxweb import bot_home
                    expected = bot_home.sleep_profile(dict(bot_chat=bot, path=os.getcwd()), provider)
                    if profile_identity(expected) != identity:
                        return False
                elif profile.resolve() != (Path.home() / ".kimi-code").resolve():
                    return False
                live = kimi_presence.locate(profile.parent, os.getcwd(), child.pid)
                if not live:
                    return True  # older CLI without native registrations
                wire = live[1].parents[1] / "agents/main/wire.jsonl"
                return (live[0] == sid and hibernation.last_clean_completion("kimi", wire) is not None
                        and hibernation.kimi_tasks_pending(wire) is False)
            except (ImportError, ValueError, OSError, subprocess.SubprocessError):
                return False
        from tmuxweb import hermes_sleep
        current = dict(id=pane, bot_chat=bot, pane_pid=tmux("display-message","-p","-t",pane,"#{pane_pid}"))
        facts = hermes_sleep.inspect(current,status(),tmux)
        return (facts.get("session")==sid and facts.get("children") is False
                and 0 < (facts.get("completed") or 0) <= time.time()-7200)

    # A completed child wakes select without polling every idle CLI.
    reader, writer = socket.socketpair()
    with reader, writer:
        writer.setblocking(False)
        previous_fd = signal.set_wakeup_fd(writer.fileno())
        handler = signal.signal(signal.SIGCHLD, lambda *_: None)
        try:
            while True:
                code = child.poll()
                if code is not None and phase == "awake":
                    return code
                if code is not None and phase == "restoring":
                    if variant and provider == "kimi" and mode == "structured":
                        # Old ACP versions can reject resume. Preserve the checkpoint
                        # and recover it in the native CLI instead of creating a chat.
                        mode, wake_requested = "native", True
                    else:
                        retry_at = time.monotonic() + 10
                    phase = "parking"
                    print("原 CLI 已退出，保留恢复记录，可稍后重试。", flush=True)
                group_draining = False
                if code is not None and phase == "parking":
                    # A descendant that delays shutdown still owns the group.
                    try:
                        os.killpg(child.pid, 0)
                    except ProcessLookupError:
                        pass
                    else:
                        group_draining = True
                if code is not None and phase == "parking" and not group_draining:
                    if interactive:
                        os.tcsetpgrp(0, os.getpgrp())
                    phase = "asleep"
                    print("此对话已休眠。打开 Chat 或按键可恢复原会话。", flush=True)
                    if os.isatty(0):
                        saved_tty = termios.tcgetattr(0)
                        tty.setcbreak(0, termios.TCSANOW)
                    if wake_requested:
                        wake()
                inputs = [listener, reader]
                if phase == "asleep" and os.isatty(0) and time.monotonic() >= retry_at:
                    inputs.append(0)
                timeout = 0.25 if group_draining else None
                if phase == "asleep" and retry_at > time.monotonic():
                    timeout = max(0, retry_at - time.monotonic())
                ready = select.select(inputs, [], [], timeout)[0]
                if reader in ready:
                    reader.recv(256)
                if 0 in ready and phase == "asleep":
                    termios.tcflush(0, termios.TCIFLUSH)
                    wake()
                if listener not in ready:
                    continue
                conn, _ = listener.accept()
                with conn:
                    conn.settimeout(1)
                    try:
                        with conn.makefile("rb") as stream:
                            msg = json.loads(stream.readline(LIMIT))
                        if not isinstance(msg, dict) or msg.get("pane") != pane:
                            continue
                        if msg.get("action") in (provider+"-mode", "to-native", "to-structured"):
                            state = status()
                            if variant and phase == "awake" and child.poll() is None:
                                dest = msg["action"].removeprefix("to-")
                                changing = dest in ("native", "structured")
                                sid = modes.identity(pane, root_pid, child.pid, mode, switching=changing)
                                if not changing:
                                    state["session"] = sid
                                elif (sid and sid == msg.get("session") and dest != mode
                                      and time.monotonic() >= interface_hold
                                      and msg.get("child") == child.pid and child.poll() is None):
                                    if mode == "structured":
                                        guard = modes.chat_ipc.query(root_pid, pane, {"reserve_switch":sid}, provider)
                                        if guard.get("status") != "idle" or guard.get("session") != sid:
                                            conn.sendall(json.dumps(state).encode()+b"\n")
                                            continue
                                    # The existing park/wake path drains the old process group
                                    # before the new interface can acquire the same conversation.
                                    update(sid)
                                    session, phase, mode = sid, "parking", dest
                                    wake_requested = True
                                    os.killpg(child.pid, signal.SIGTERM)
                                    state = status()
                            conn.sendall(json.dumps(state).encode()+b"\n")
                            continue
                        if msg.get("action") == "input":
                            interface_hold = time.monotonic() + 3
                            hold_until = time.monotonic() + 60
                            if phase == "parking":
                                wake_requested = True
                            elif phase == "asleep":
                                wake()
                        if msg.get("action") == "park" and phase == "awake" and child.poll() is None:
                            sid = msg.get("session")
                            if (msg.get("child") == child.pid and isinstance(sid, str)
                                    and SESSION.fullmatch(sid) and time.monotonic() >= hold_until
                                    and native_can_park(sid) and child.poll() is None
                                    and can_park(msg.get("activity"))):
                                # Publish the exact identity before stopping. A simultaneous visit
                                # sees either the live child or a wakeable checkpoint.
                                update(sid)
                                session, phase = sid, "parking"
                                if provider == "hermes":
                                    # Never signal the shared gateway or other group members.
                                    child.terminate()
                                else:
                                    os.killpg(child.pid, signal.SIGTERM)
                        if msg.get("action") == "wake" and msg.get("session") == session:
                            if phase == "parking":
                                wake_requested = True
                            elif phase == "asleep":
                                wake()
                        if (msg.get("action") == "ready" and phase == "restoring" and session == msg.get("session")
                                and child.pid == msg.get("child") and child.poll() is None):
                            update("")
                            phase = "awake"
                        conn.sendall(json.dumps(status()).encode() + b"\n")
                    except (ValueError, OSError, subprocess.SubprocessError):
                        continue
        finally:
            if interactive:
                try:
                    os.tcsetpgrp(0, os.getpgrp())
                except OSError:
                    pass
            restore()
            signal.signal(signal.SIGTTOU, previous_ttou)
            signal.set_wakeup_fd(previous_fd)
            signal.signal(signal.SIGCHLD, handler)


def main():
    provider, template, *command = sys.argv[1:]
    pane = os.environ["TMUX_PANE"]
    def tmux(*args):
        return subprocess.check_output([tmux_program(), *args], text=True, timeout=3).strip()
    root_pid = tmux("display-message", "-p", "-t", pane, "#{pane_pid}")
    def update(sid):
        tmux("set-option", "-p", "-t", pane, "@tmuxweb_sleep", provider + "/" + sid)
    def can_park(activity):
        if type(activity) is not int:
            return False
        sample = tmux("display-message", "-p", "-t", pane,
                      "#{pane_pid} #{session_attached} #{window_activity}")
        return sample == f"{root_pid} 0 {activity}"
    try:
        if os.environ.get("TMUXWEB_SLEEP_CONTROLLER"):
            tmux("set-option", "-p", "-t", pane, "@tmuxweb_sleep_controller", os.environ["TMUXWEB_SLEEP_CONTROLLER"])
            tmux("set-option", "-p", "-t", pane, "@tmuxweb_sleep_build", os.environ["TMUXWEB_SLEEP_ARCHIVE"])
        update("")
        sys.exit(supervise(command, json.loads(template), pane, root_pid, provider,
                           update=update, can_park=can_park))
    finally:
        try:
            tmux("set-option", "-pu", "-t", pane, "@tmuxweb_sleep")
        except (OSError, subprocess.SubprocessError):
            pass


if __name__ == "__main__":
    main()
