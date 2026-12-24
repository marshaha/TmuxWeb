"""Which coding agents a host can actually run.

The console lets you start a tmux session *with* an agent, so it has to know what
is installed where.  Probing is deliberately dumb: a single POSIX ``sh`` snippet
that asks the shell for each binary on PATH plus the usual per-user install
directories.  No ``python3`` on the far side (a remote host may only have sshd +
tmux), no version calls (``claude --version`` alone costs a few hundred ms and
macOS has no ``timeout`` to bound it).
"""

import json
import os
import shlex
import shutil
import sys
from functools import lru_cache
from pathlib import Path

import providers

# name -> what to look for.  Order is the order the UI shows.
# The four supported harnesses come from the providers/ registry (bins
# and labels); opencode and gemini stay catalog-only — a binary on PATH
# and nothing else — because no other layer honors them: opencode has
# no verified transcript source yet, and gemini has no working binary
# on any host (see providers/README.md). Do not "support" them by
# listing them here; add a real provider module instead.
AGENTS = (
    {"name": "hermes", "label": providers.get("hermes").label,
     "bins": providers.get("hermes").bins},
    {"name": "claude", "label": providers.get("claude").label,
     "bins": providers.get("claude").bins},
    {"name": "codex", "label": providers.get("codex").label,
     "bins": providers.get("codex").bins},
    {"name": "kimi", "label": providers.get("kimi").label,
     "bins": providers.get("kimi").bins},
    # Native agy is terminal-only. Live Chat requires its pane-bound ACP owner.
    {"name": "agy", "label": "Antigravity CLI (agy)", "bins": ("agy",)},
    {"name": "opencode", "label": "OpenCode", "bins": ("opencode",)},
    {"name": "gemini", "label": "Gemini CLI", "bins": ("gemini",)},
)

BY_NAME = {spec["name"]: spec for spec in AGENTS}

# Install locations that a non-interactive shell often misses: tmux starts a
# login-ish shell, but the PATH it inherits may predate a pip/npm install.
# ``$HOME`` (not ``~``) because these are quoted inside the probe script.
EXTRA_DIRS = ("$HOME/.local/bin", "$HOME/.kimi-code/bin", "$HOME/.opencode/bin",
              "/opt/homebrew/bin", "/usr/local/bin")

# Prints "<name>\t<path>" per hit; safe on macOS's sh (no bashisms, no timeout).
PROBE_SCRIPT = "".join([
    'for spec in %s; do\n' % " ".join("%s:%s" % (spec["name"], spec["bins"][0]) for spec in AGENTS),
    '  name=${spec%%:*}; bin=${spec##*:}; path=$(command -v "$bin" 2>/dev/null)\n',
    '  if [ -z "$path" ]; then\n',
    '    for dir in %s; do\n' % " ".join('"%s"' % item for item in EXTRA_DIRS),
    '      if [ -x "$dir/$bin" ]; then path="$dir/$bin"; break; fi\n',
    '    done\n',
    '  fi\n',
    '  [ -n "$path" ] && printf "%s\\t%s\\n" "$name" "$path"\n',
    'done\n',
    'exit 0\n',
])


def spec_for(agent: str) -> dict | None:
    """Case-insensitive lookup; ``None`` means "no such agent"."""
    return BY_NAME.get((agent or "").strip().lower())


def parse_probe(text: str) -> list[dict]:
    """Turn the probe output into ``[{name, label, path}]``, in catalog order."""
    found = {}
    for line in (text or "").splitlines():
        name, _, path = line.partition("\t")
        name = name.strip().lower()
        path = path.strip()
        if name in BY_NAME and path:
            found[name] = path
    return [{"name": spec["name"], "label": spec["label"], "path": found[spec["name"]]}
            for spec in AGENTS if spec["name"] in found]


def probe_local() -> list[dict]:
    """Same answer as PROBE_SCRIPT, resolved in-process."""
    found = {}
    for spec in AGENTS:
        for binary in spec["bins"]:
            hit = shutil.which(binary)
            if not hit:
                for directory in EXTRA_DIRS:
                    candidate = Path(os.path.expandvars(directory)).expanduser() / binary
                    if candidate.is_file() and candidate.stat().st_mode & 0o111:
                        hit = str(candidate)
                        break
            if hit:
                found[spec["name"]] = hit
                break
    return [{"name": spec["name"], "label": spec["label"], "path": found[spec["name"]]}
            for spec in AGENTS if spec["name"] in found]


def command_for(agent: str, args_text: str = "", binary: str = "", *, full_access: bool = False) -> list[str]:
    """``agent`` + its free-form arguments, as an argv list.

    ``binary`` is the absolute path the probe found on *that* host.  Using it
    matters: a tmux pane does not necessarily inherit the PATH that ``command -v``
    saw over ssh, so a bare ``claude`` can fail with 127 and take the whole
    session down with it.

    Raises ``ValueError`` for an unknown agent or unbalanced quoting, both of
    which the caller turns into a 422 instead of starting something surprising.
    """
    spec = spec_for(agent)
    if spec is None:
        raise ValueError("unknown agent: %s" % (agent or "(empty)"))
    try:
        extra = shlex.split(args_text or "")
    except ValueError as exc:
        raise ValueError("agent arguments are not valid shell words: %s" % exc) from exc
    head = (binary or "").strip() or spec["name"]
    if full_access:
        name = spec["name"]
        options = extra[:extra.index("--")] if "--" in extra else extra
        if name == "kimi" and ("--yolo" in options or "-y" in options):
            raise ValueError("Kimi 完整授权使用 --auto。要使用 --yolo，请取消完整授权。")
        flags = [flag for flag in FULL_ACCESS_FLAGS[name] if flag not in options]
        if name == "codex" and "--yolo" in options:
            flags = [flag for flag in flags if flag != "--dangerously-bypass-approvals-and-sandbox"]
        return [head, *flags, *extra]
    return [head, *extra]


def render(command: list[str]) -> str:
    """One shell-safe string, which is what ``tmux new-session`` wants."""
    return shlex.join(command)


FULL_ACCESS_FLAGS = {
    "claude": ("--dangerously-skip-permissions",),
    "codex": ("--no-daemon", "--dangerously-bypass-approvals-and-sandbox"),
    "hermes": ("--yolo",),
    "kimi": ("--auto",),
}


@lru_cache(maxsize=1)
def _remote_trust_source():
    return Path(__file__).with_name("launch_trust.py").read_text(encoding="utf-8")


def claude_native_command(command):
    if (not command or Path(command[0]).name != "claude" or not sys.platform.startswith("linux")
            or any(a.split("=")[0] in ("--settings", "--print", "-p", "--input-format", "--output-format",
                                       "--bare", "--disable-slash-commands", "--") for a in command[1:])):
        return command
    script = Path(__file__).resolve().parents[1]/"claude_hook.py"
    hook = {"type":"command", "command":shlex.join([sys.executable, "-I", str(script)]), "timeout":620}
    settings = {"hooks":{"PermissionRequest":[{"hooks":[hook]}]}}
    return [command[0], "--settings", json.dumps(settings, separators=(",", ":")), *command[1:]]


def session_shell(command, keep_open, agent="", directory="", *, remote=False, supervisor=None):
    if not remote:
        command = claude_native_command(command)
    launch = command
    if command and Path(command[0]).name == "agy":
        script = Path(__file__).with_name("agy_gateway.py").resolve()
        if remote:
            # Resolve the account on the destination. Only source code crosses SSH.
            helper = render(["python3", "-I", "-c", script.read_text(encoding="utf-8"), *command])
            launch = ["sh", "-c", f"if command -v python3 >/dev/null 2>&1; then {helper}; else {render(command)}; fi"]
        else:
            launch = [sys.executable, "-I", str(script), *command]
    elif directory and agent in ("codex", "kimi", "claude"):
        if remote and supervisor:
            launch = ["python3", "-I", "-c", _remote_trust_source(), agent, directory, *command]
        elif remote:
            # SSH and WS nodes need no installed copy of this web server.
            wrapped = render(["python3", "-I", "-c", _remote_trust_source(), agent, directory, *command])
            original = render(command)
            wrapped = f"if command -v python3 >/dev/null 2>&1; then {wrapped}; else {original}; fi"
            launch = ["sh", "-c", wrapped]
        else:
            script = str(Path(__file__).with_name("launch_trust.py").resolve())
            launch = [sys.executable, "-I", script, agent, directory, *command]
    if supervisor:
        launch = [*supervisor, *launch]
    return with_keep_open(launch, display_name=command[0]) if keep_open else render(launch)


def with_keep_open(command: list[str], *, display_name="") -> str:
    """Agent command + a shell that survives it.

    An agent started in a tmux session *is* the session: if it exits (no PATH,
    not logged in, a typo in the arguments) tmux closes the session and the user
    is left staring at a console that "created something" and then lost it.  Keep
    the pane, print why it ended, and drop into a shell.
    """
    name = shlex.quote(display_name or (command[0] if command else "agent"))
    return (f"{render(command)}; __tmuxweb_rc=$?; "
            "printf '\n[%s 已退出，code %s] 会话保留，可直接继续输入\n' "
            f"{name} \"$__tmuxweb_rc\"; exec \"${{SHELL:-bash}}\"")
