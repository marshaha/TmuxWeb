"""What a share visitor may reach through the ordinary console.

A share page loads the same console as the owner. Its requests carry the
``/share/<slug>/c`` prefix, and only the calls listed here are answered, each
against the panes that belong to the share. Everything else is refused.
"""
import re

# Abilities a share row confers. ``chat`` reads a transcript, ``screen`` reads the
# visible pane, ``terminal`` opens the terminal view, ``manage`` edits a Bot's
# documents and Chats.
def grants(row) -> frozenset:
    if row["bot_id"]:
        held = {"chat", "screen", "terminal", "models"}
        if row["allow_input"]:
            held |= {"input", "model", "manage"}
        return frozenset(held)
    held = {"chat"} if row["session_id"] else {"screen"}
    if row["allow_terminal"]:
        held |= {"screen", "terminal"}
    if row["allow_input"]:
        held.add("input")
    if row["allow_model_switch"]:
        held |= {"models", "model"}
    return frozenset(held)


_PANE = r"api/panes/(?P<pane>[^/]+)"
# (method, path, ability). These reach the console's own handler unchanged once
# the pane is known to belong to the share.
_FORWARDED = [
    ("GET", "api/version", None),
    ("GET", _PANE + "/transcript", "chat"),
    ("GET", _PANE + "/bot-topic", "chat"),
    ("GET", _PANE + "/capture", "screen"),
    ("GET", _PANE + "/tail", "screen"),
    ("GET", _PANE + "/prompt", "screen"),
    ("GET", _PANE + "/skills", "input"),
    ("POST", _PANE + "/queue", "input"),
    ("POST", _PANE + "/queue/[A-Za-z0-9_-]{1,64}/mode", "input"),
    ("DELETE", _PANE + "/queue/[A-Za-z0-9_-]{1,64}", "input"),
    ("POST", _PANE + "/input", "input"),
    ("POST", _PANE + "/shell-answer", "input"),
    ("POST", _PANE + "/interrupt", "input"),
    ("POST", _PANE + "/key", "input"),
    ("POST", _PANE + "/prompt/choose", "input"),
    ("POST", _PANE + "/name", "manage"),
    ("DELETE", _PANE, "manage"),
]
_FORWARDED = [(method, re.compile(path), need) for method, path, need in _FORWARDED]
# Answered by the share itself: filtered listings, validated writes and the
# harmless reads the console makes while starting.
_LOCAL = [
    ("GET", "api/hosts", "hosts"),
    ("GET", "api/panes/status", "status"),
    ("GET", _PANE + "/models", "models"),
    ("POST", _PANE + "/model", "model"),
    ("POST", "api/sessions", "create"),
    ("GET", r"api/hosts/(?P<host>[^/]+)/agents", "agents"),
    ("GET", r"api/hosts/(?P<host>[^/]+)/bots/(?P<bot>[a-f0-9]{24})/(?P<kind>soul|user|memory)", "document"),
    ("POST", r"api/hosts/(?P<host>[^/]+)/bots/(?P<bot>[a-f0-9]{24})/(?P<kind>soul|user|memory)", "save"),
    ("GET", "api/fed/nodes", "nodes"),
    ("GET", _PANE + "/relay-history", "relay-history"),
    ("GET", _PANE + "/queue", "queue"),
]
_LOCAL = [(method, re.compile(path), name) for method, path, name in _LOCAL]
# Reads the console makes at start that a visitor has no stake in.
EMPTY = {
    ("GET", "api/prefs"): {"prefs": {}},
    ("PUT", "api/prefs"): {"prefs": {}},
    ("GET", "api/workspace/tabs"): {"tabs": [], "recent": []},
    ("PUT", "api/workspace/tabs"): {"tabs": [], "recent": []},
    ("PATCH", "api/workspace/tabs"): {"tabs": [], "recent": []},
    ("GET", "api/pane-projects"): {"names": [], "memberships": {}, "projects": {}},
    ("GET", "api/home"): {"favorites": [], "recent": [], "cards": [], "stats": {}},
    ("GET", "api/home/recent"): {"recent": []},
    ("POST", "api/home/recent"): {},
    ("GET", "api/home/favorites"): {"favorites": []},
    ("GET", "api/needs-you/inbox/count"): {"count": 0, "open": 0, "unread": 0},
    ("GET", "api/needs-you/inbox"): {"items": []},
    ("GET", "api/plugins"): {"api": 1, "plugins": []},
    ("GET", "api/imported-chats"): {"chats": []},
    ("GET", "api/agents/calls"): {"calls": []},
    ("GET", "api/events"): {"events": []},
    ("POST", "api/client-trace"): {},
}


def quiet() -> dict:
    """The owner-only reads a share page answers by itself, without a request."""
    return {method + " /" + path: body for (method, path), body in EMPTY.items()}


def route(method: str, path: str):
    """Return ("forward", ability, params), ("local", name, params) or None."""
    for verb, pattern, need in _FORWARDED:
        found = verb == method and pattern.fullmatch(path)
        if found:
            return "forward", need, found.groupdict()
    for verb, pattern, name in _LOCAL:
        found = verb == method and pattern.fullmatch(path)
        if found:
            return "local", name, found.groupdict()
    return None


_PANE_FIELDS = ("id", "session", "window", "window_name", "index", "title", "active", "host_id", "host_name",
                "number", "custom_name", "bot_chat", "width", "height", "sleep_session")


def present(pane: dict, held: frozenset, title: str = "") -> dict:
    """The pane a visitor sees: no working directory, and only the views granted."""
    shown = {key: pane[key] for key in _PANE_FIELDS if key in pane}
    chat = "chat" in held
    shown["provider"] = pane.get("provider") if chat else None
    shown["command"] = pane.get("command") if chat else ""
    if title:
        shown["custom_name"] = title
    shown["capabilities"] = {"transcript": chat and bool((pane.get("capabilities") or {}).get("transcript", True)),
                             "terminal": "terminal" in held, "relay": False, "share": False}
    # The console hides the picker unless both its label and grant are visible.
    # Older hosts omit these flags. An explicit host restriction still wins.
    caps = pane.get("capabilities") or {}
    if chat and "models" in held and shown["provider"] and caps.get("model_label", True):
        shown["capabilities"].update(model_label=True,
                                     model_switch="model" in held and caps.get("model_switch", True) is True)
    return shown


# Bytes the console's terminal sends for a key -> the named key a share may press.
_SEQUENCES = {
    "\r": "Enter", "\n": "Enter", "\t": "Tab", "\x7f": "BSpace", "\x08": "BSpace",
    "\x03": "C-c", "\x04": "C-d", "\x11": "C-q", "\x13": "C-s", "\x15": "C-u",
    "\x1b[A": "Up", "\x1b[B": "Down", "\x1b[C": "Right", "\x1b[D": "Left",
    "\x1bOA": "Up", "\x1bOB": "Down", "\x1bOC": "Right", "\x1bOD": "Left",
    "\x1b[H": "Home", "\x1b[F": "End", "\x1bOH": "Home", "\x1bOF": "End", "\x1b[1~": "Home", "\x1b[4~": "End",
    "\x1b[3~": "DC", "\x1b[5~": "PPage", "\x1b[6~": "NPage", "\x1b[Z": "BTab",
}
_LONGEST = max(map(len, _SEQUENCES))


def keystrokes(data: str) -> list[tuple[str, str]]:
    """Split terminal input into ("text", run) and ("key", name) steps.

    Only printable text and the keys above pass. Other control bytes and escape
    sequences are dropped, so the stream can never carry more than typing does.
    """
    steps, text, at = [], [], 0
    def flush():
        if text:
            steps.append(("text", "".join(text)))
            text.clear()
    while at < len(data):
        for size in range(min(_LONGEST, len(data) - at), 0, -1):
            key = _SEQUENCES.get(data[at:at + size])
            if key:
                flush()
                steps.append(("key", key))
                at += size
                break
        else:
            char = data[at]
            at += 1
            if char == "\x1b" and at == len(data):
                flush()
                steps.append(("key", "Escape"))     # the Esc key arrives alone
            elif char == "\x1b":
                # An unknown escape sequence: skip it whole instead of typing its tail.
                at += re.match(r"\[[0-9;?]*[ -/]*[@-~]|O.|.", data[at:], re.S).end()
            elif char.isprintable():
                text.append(char)
    flush()
    return steps


def screen_rows(content: str, rows: int) -> list:
    """The bottom rows of a captured screen, as the visitor's terminal will show them."""
    lines = content.replace("\r", "").split("\n")
    while lines and not lines[-1].strip():
        lines.pop()
    return lines[-max(1, rows):]


def repaint(content: str, rows: int, shown=None) -> bytes:
    """Draw a captured screen into the console's terminal.

    ``shown`` is the list of rows this terminal already displays (from
    ``screen_rows``). Only rows that differ are sent, so a spinner or a typed
    key costs one short line on a slow link, not the whole screen.
    """
    lines = screen_rows(content, rows)
    first = shown is None
    # Wrapping off: a pane wider than the visitor's terminal is clipped, not folded.
    head = "\x1b[?7l\x1b[?25l\x1b[2J" if first else ""
    before = shown or []
    body = "".join("\x1b[%d;1H\x1b[0m%s\x1b[0m\x1b[K" % (number, line)
                   for number, line in enumerate(lines, 1)
                   if first or number > len(before) or before[number - 1] != line)
    tail = "\x1b[%d;1H\x1b[J" % (len(lines) + 1) if len(lines) < rows and (first or len(lines) < len(before)) else ""
    return (head + body + tail).encode()
