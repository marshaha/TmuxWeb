"""Cross-server tmux relay.

One TmuxWeb instance can see panes on every host it manages (local + SSH). This
module turns that into an agent-to-agent message bus: inject a question into a
pane on any host, wait for the agent to finish, and return its answer to the
caller — including callers on a different server.

The reply protocol is deliberately transport-agnostic: it only needs
``capture()`` and ``send()``, so the same code drives a local ``tmux`` call and
a pane behind SSH.
"""
from __future__ import annotations

import json
import re
import secrets
import time

import agent_prompts

ANSI_RE = re.compile(r"\x1b(?:\[[0-?]*[ -/]*[@-~]|\][^\x07]*(?:\x07|\x1b\\))")
PROMPT_LINE_RE = re.compile(r"^\s*[❯›>]\s*\S?")
BARE_PROMPT_RE = re.compile(r"^\s*[$#%❯›>]\s*$")
SHELL_PROMPT_RE = re.compile(r"^\s*(?:\([^)]*\)\s*)?[^\s@]+@[^\s:]+[^\s]*[$#]\s*$")
# Shown only while a turn runs, next to the interrupt key: reliable.
BUSY_HINTS = (
    "esc to interrupt", "esc to cancel", "ctrl+c to cancel", "ctrl-c to cancel",
    "esc·interrupt", "esc interrupt",
)
# Progress wording is only trusted with an ellipsis and only near the bottom: status
# bars say things like "K3.1 Pro thinking: high" while the agent sits idle.
SOFT_BUSY_HINTS = (
    "thinking…", "thinking...", "generating…", "generating...", "working…", "working...",
    "compacting…", "compacting...", "running…", "running...", "waiting for",
)
# An agent's input box ("│ > 拉取新的pr") also means "ready for input".
PROMPT_BOX_RE = re.compile(r"^\s*[│|]\s*[>❯›]\s*\S?")
SPINNER_CHARS = "⠋⠙⠹⠸⠼⠴⠦⠧⠇⠏⣾⣽⣻⢿⡿⣟⣯⣷"
REPLY_PREFIX = "TMUXWEB_REPLY_"


class RelayError(RuntimeError):
    pass


class RelayBusy(RelayError):
    def __init__(self, message: str, tail: str = ""):
        super().__init__(message)
        self.tail = tail


class RelayTimeout(RelayError):
    def __init__(self, message: str, tail: str = "", reason: str = "timeout"):
        super().__init__(message)
        self.tail = tail
        self.reason = reason


class RelayNoReply(RelayTimeout):
    """The agent finished (idle) or is stuck waiting for input, but never
    printed the reply marker. Raised as soon as that is clear instead of
    burning the whole timeout: a compile that errored out minutes ago must
    reach the asker now, with the pane tail carrying the original error."""


def strip_ansi(text: str) -> str:
    return ANSI_RE.sub("", text or "")


def at_shell_prompt(command: str | None, text: str | None) -> bool:
    """A foreground shell back at its prompt supersedes progress in its scrollback."""
    if not text or (command or "").rsplit("/", 1)[-1].lstrip("-") not in {
        "sh", "bash", "zsh", "dash", "ash", "ksh", "fish", "csh", "tcsh"
    }:
        return False
    last = strip_ansi(text).rstrip().rsplit("\n", 1)[-1].strip()
    return bool(BARE_PROMPT_RE.fullmatch(last) or SHELL_PROMPT_RE.fullmatch(last))


def classify(text: str) -> str:
    """Best-effort agent state from the visible tail: idle, busy or unknown.

    Ordering matters: an explicit interrupt hint beats everything, a spinner only
    counts near the bottom (scrollback is full of old frames), progress wording needs
    an ellipsis, and anything unmatched is *unknown* rather than a fake "busy".
    """
    tail = [line.rstrip() for line in strip_ansi(text or "").splitlines() if line.strip()][-14:]
    if not tail:
        return "unknown"
    joined = "\n".join(tail).lower()
    if any(hint in joined for hint in BUSY_HINTS):
        return "busy"
    if any(char in line for line in tail[-3:] for char in SPINNER_CHARS):
        return "busy"
    for line in tail[-3:]:
        lowered = line.strip().lower()
        if any(hint in lowered for hint in SOFT_BUSY_HINTS):
            return "busy"
    for line in tail[-4:]:
        stripped = line.strip()
        if (PROMPT_LINE_RE.match(stripped) or BARE_PROMPT_RE.match(stripped)
                or SHELL_PROMPT_RE.match(stripped) or PROMPT_BOX_RE.match(line)):
            return "idle"
    return "unknown"


def fresh_room_composer(provider: str, command: str, screen: str) -> bool:
    """Positive empty-input evidence for an explicit first role prompt."""
    process = command.rsplit("/", 1)[-1].lower()
    allowed = {"kimi": ("kimi", "kimi-code"), "codex": ("codex",),
               "claude": ("claude",), "hermes": ("hermes",)}
    if process not in allowed.get(provider, ()):
        return False
    lines = [s.strip() for s in strip_ansi(screen).splitlines() if s.strip()][-5:]
    if provider == "kimi":
        return any(re.fullmatch(r"│\s*>\s*│", s) and 0 < i < len(lines)-1
                   and re.fullmatch(r"╭─+╮", lines[i-1]) and re.fullmatch(r"╰─+╯", lines[i+1])
                   for i, s in enumerate(lines))
    return any(re.fullmatch(r"[❯›>](?: Ask Codex to do anything)?", s) for s in lines)


def codex_empty_composer(frame: str, pane_id: str, pid: str) -> bool:
    """Verify the focused Codex placeholder above a wrapping status footer.

    A long working directory can push the prompt out of classify's last
    four lines. Do not widen that heuristic to include old turns or drafts.
    """
    lines = frame.rstrip("\n").split("\n")
    if len(lines) < 6 or lines[0] != lines[-1]:
        return False
    meta = lines[0].split()
    if (len(meta) != 10 or meta[:2] != [pane_id, str(pid)]
            or meta[4] != "2" or meta[6:9] != ["1", "0", "codex"]
            or not all(re.fullmatch(r"[0-9]{1,12}", m) for m in meta[1:6] + meta[9:])):
        return False
    width, height, y = int(meta[2]), int(meta[3]), int(meta[5])
    if not (24 <= width <= 2000 and height == len(lines)-2
            and 0 < y < height-1 and height-y <= 10):
        return False
    rows = [strip_ansi(line).rstrip() for line in lines[1:-1]]
    return (rows[y] == "› Ask Codex to do anything"
            and rows[y-1] == rows[y+1] == "─" * width
            and rows[-1].endswith("? for shortcuts")
            and classify("\n".join(rows)) != "busy")


def marker(token: str) -> str:
    return f"{REPLY_PREFIX}{token}:"


def build_prompt(question: str, token: str, source: str = "") -> str:
    origin = f" · {source}" if source else ""
    return (
        f"[TMUXWEB_RELAY{origin}]\n"
        f"{question}\n\n"
        "直接在本会话回一行：以下标记后紧跟完整答案（JSON 字符串，换行用 \\n）。\n"
        f"{marker(token)}\n"
    )


def extract_reply(text: str, token: str, ignore: set[str] | None = None) -> str | None:
    """Return the last valid marked reply in a pane capture, if any.

    The injected prompt also mentions the marker, so instruction lines are
    skipped, only complete JSON values are accepted, and the
    newest match wins.
    """
    prefix = marker(token)
    decoder = json.JSONDecoder()
    found: str | None = None
    for line in strip_ansi(text or "").splitlines():
        if ignore and line.strip() in ignore:
            continue
        position = line.find(prefix)
        if position < 0:
            continue
        candidate = line[position + len(prefix):].strip().strip("`*_ ")
        if not candidate:
            continue
        value = None
        try:
            parsed, end = decoder.raw_decode(candidate)
        except (ValueError, RecursionError):
            continue
        if isinstance(parsed, str):
            value = parsed
        elif isinstance(parsed, dict):
            for key in ("reply", "answer", "message", "response", "result", "text"):
                if isinstance(parsed.get(key), str):
                    value = parsed[key]
                    break
        if value is None and isinstance(parsed, (dict, list)) and not candidate[end:].strip():
            # Keep the MCP reply string contract and the exact numeric precision.
            value = candidate[:end]
        if value:
            found = value
    return found


def inspect(transport, pane_id: str, provider: str | None = None, lines: int = 60, pane: dict | None = None) -> dict:
    text = transport.capture(pane_id, lines, pane=pane)
    idle_shell = not provider and at_shell_prompt((pane or {}).get("command"), text)
    return {"pane": pane_id, "provider": provider, "status": "idle" if idle_shell else classify(text),
            "tail": strip_ansi(text)}


def ask(transport, pane_id: str, question: str, *, source: str = "", provider: str | None = None,
        timeout: int = 180, poll_interval: float = 0.8, force: bool = False, progress=None, waiting=None, token: str | None = None,
        idle_grace: float = 15.0, blocked_grace: float = 30.0, unstarted_grace: float = 90.0) -> dict:
    question = (question or "").strip()
    if not question:
        raise RelayError("question must not be empty")
    timeout = max(5, min(int(timeout), 600))
    state = inspect(transport, pane_id, provider)
    if state["status"] == "busy" and not force:
        raise RelayBusy(f"{pane_id} is busy; pass force=true only after inspecting it", tail=state["tail"])
    token = token or secrets.token_hex(12)
    started = time.monotonic()
    prompt = build_prompt(question, token, source)
    # The instruction lines contain the marker; never mistake them for a reply.
    instruction_lines = {line.strip() for line in prompt.splitlines() if line.strip()}
    def report(stage):
        if progress:
            progress(stage)

    if agent_prompts.codex_tool_menu(state["tail"]) or (waiting and waiting()):
        raise RelayBusy(f"{pane_id} is waiting for user input", tail=state["tail"])
    if transport.send(pane_id, prompt, True) is False:
        report("unsubmitted")
        raise RelayError(f"{pane_id}: pasted but Enter submission was not confirmed")
    phase = "submitted"
    report(phase)
    next_deep = started + 8
    delay = poll_interval
    began = state["status"] == "busy"
    deadline = started + timeout
    # Early no-reply detection: once the turn has run and the pane sits idle
    # with an unchanged screen, the agent is done and simply did not print
    # the marker (compile error reported in prose, crashed turn, ...).
    # Waiting out the full timeout only delays that error reaching the
    # asker. Same for a pane stuck on an approval/input prompt, and for a
    # question that never started a turn at all.
    stable_since = None
    stable_digest = None
    blocked_since = None
    while time.monotonic() < deadline:
        time.sleep(min(delay, max(0, deadline-time.monotonic())))
        now = time.monotonic()
        deep = now >= next_deep or now >= deadline
        text = transport.capture(pane_id, 1200 if deep else 100)
        if deep:
            next_deep = now + 8
        blocked = bool((waiting and waiting()) or
                       (provider == "codex" and (agent_prompts.codex_tool_menu(text)
                                                or agent_prompts.codex_command_approval(text))))
        status = classify(text)
        if not blocked and status == "busy":
            began = True
        stage = "blocked" if blocked else "working" if began else "submitted"
        if phase != stage:
            report(stage)
            phase = stage
        delay = min(3, delay * 1.4)
        reply = extract_reply(text, token, instruction_lines)
        if reply is not None:
            return {"reply": reply, "pane": pane_id, "token": token, "source": source,
                    "elapsed": round(time.monotonic() - started, 2)}
        digest = hash("\n".join(strip_ansi(text).splitlines()[-40:]))
        if blocked:
            blocked_since = blocked_since if blocked_since is not None else now
            stable_since = None
            if now - blocked_since >= blocked_grace:
                raise RelayNoReply(
                    f"{pane_id} is waiting for user input and has not printed {marker(token)}; "
                    "not waiting out the timeout",
                    tail=strip_ansi(transport.capture(pane_id, 200)), reason="blocked")
        elif status == "idle":
            blocked_since = None
            if digest != stable_digest:
                stable_digest, stable_since = digest, now
            grace = idle_grace if began else unstarted_grace
            if stable_since is not None and now - stable_since >= grace:
                why = ("finished without printing" if began
                       else "never started a turn and did not print")
                raise RelayNoReply(
                    f"{pane_id} {why} {marker(token)}; pane tail carries its last output",
                    tail=strip_ansi(transport.capture(pane_id, 200)),
                    reason="idle" if began else "unstarted")
        else:
            blocked_since = None
            stable_since = None
            stable_digest = None
    raise RelayTimeout(
        f"timed out after {timeout}s waiting for {pane_id} to print {marker(token)}",
        tail=strip_ansi(transport.capture(pane_id, 200)),
    )
