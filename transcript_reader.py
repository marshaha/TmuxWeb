"""Structured transcript readers for agent CLIs.

The same file runs in two places:

* imported by ``tmux_web.py`` to read panes on the local host;
* piped over SSH to ``python3 -`` on a remote host, so remote panes get real
  structured transcripts instead of an ANSI ``capture-pane`` fallback.

Because the remote side may run an older interpreter, this module deliberately
avoids type annotations, ``from __future__ import annotations`` and 3.8+ syntax
(walrus, dict union, positional-only markers). Keep it dependency-free: only
the standard library and ``tmux`` itself.
"""
from collections import OrderedDict, deque
import threading
import hashlib
import json
import os
import re
import sqlite3
import subprocess
import sys
from pathlib import Path

HARNESS_TITLE_FORMAT = "#{?#{&&:#{!=:#{@tmuxweb_name},},#{==:#{pane_title},#{@tmuxweb_name}}},#{@tmuxweb_original_title},#{pane_title}}"

PROVIDERS = ("claude", "codex", "hermes", "kimi")
CLAUDE_SKIP_PREFIXES = ("<task-notification>", "<local-command-")
CODEX_SKIP_PREFIXES = (
    "<environment_context>", "<skills_instructions>", "<permissions instructions>",
    "<model_switch>", "<collaboration_mode>",
)
ANSI_RE = re.compile(r"\x1b(?:\[[0-?]*[ -/]*[@-~]|\][^\x07]*(?:\x07|\x1b\\))")
PANED_ID_RE = re.compile(r"^%[0-9]+$")


class Adapter(object):
    """一个 agent CLI 在"读 transcript"这件事上的全部差异。

    这个模块会被 ``python3 -`` 管道到远端主机执行，所以不能用 dataclass /
    类型注解：保持一个 __slots__ 的普通类，3.6 也能跑。

    字段就是声明：怎么找进程、怎么读、怎么解析远端 tail、模型写在哪。
    新增一个 CLI = 末尾 register 一个 Adapter，下面没有一处 if/elif 需要改。
    """
    __slots__ = ("name", "read", "parse", "command_prefixes", "argv_names",
                 "payload_parsers", "remote_reversed", "takes_title", "takes_hint",
                 "takes_screen", "model_source", "note")

    def __init__(self, name, read, parse, command_prefixes=(), argv_names=(),
                 payload_parsers=None, remote_reversed=False, takes_title=True,
                 takes_hint=False, takes_screen=False, model_source="tail", note=""):
        self.name = name
        self.read = read
        self.parse = parse
        self.command_prefixes = tuple(command_prefixes) or (name,)
        self.argv_names = tuple(argv_names) or (name,)
        self.payload_parsers = dict(payload_parsers or {})
        self.remote_reversed = bool(remote_reversed)
        self.takes_title = bool(takes_title)
        self.takes_hint = bool(takes_hint)
        self.takes_screen = bool(takes_screen)
        self.model_source = model_source
        self.note = note

    def summary(self):
        """给 /api/transcript/adapters 用的形状（纯数据）。"""
        return {
            "name": self.name,
            "command_prefixes": list(self.command_prefixes),
            "argv_names": list(self.argv_names),
            "remote_reversed": self.remote_reversed,
            "payload_formats": sorted(self.payload_parsers) or [],
            "model_source": self.model_source,
            "note": self.note,
        }


ADAPTERS = {}


def register(adapter, replace=False):
    """装一个 adapter。重名要显式 replace，免得两个模块悄悄互相覆盖。"""
    if not isinstance(adapter, Adapter):
        raise TypeError("register() takes an Adapter")
    if adapter.name in ADAPTERS and not replace:
        raise ValueError("adapter already registered: %s" % adapter.name)
    ADAPTERS[adapter.name] = adapter
    return adapter


def adapters():
    """注册顺序（也决定了 provider_from_argv 的优先顺序）。"""
    return list(ADAPTERS.values())


def agent_names():
    names = []
    for adapter in adapters():
        for name in adapter.argv_names:
            if name not in names:
                names.append(name)
    return tuple(names)


def adapter_for(name):
    adapter = ADAPTERS.get((name or "").strip().lower())
    if adapter is None:
        raise TranscriptError("no adapter for provider %s" % (name or ""))
    return adapter


class TranscriptError(RuntimeError):
    pass


def provider_for_command(command):
    """Map a pane's foreground command to a transcript adapter (or None).

    Looks at ``ADAPTERS`` — adding a CLI is one registration, not a new branch
    in this chain. Hermes also matches a plain ``python`` interpreter because
    both expose their history through ``~/.hermes/state.db``.
    """
    command = (command or "").strip().lower()
    for adapter in adapters():
        for prefix in adapter.command_prefixes:
            if command.startswith(prefix):
                return adapter.name
    return None


def parse_process_table(raw):
    """pid -> (ppid, argv) 的进程表；ps 行格式 ``pid ppid args...``。"""
    table = {}
    for line in (raw or "").splitlines():
        parts = line.strip().split(None, 2)
        if len(parts) < 3:
            continue
        pid, ppid, argv = parts
        if pid.isdigit() and ppid.isdigit():
            table[pid] = (ppid, argv)
    return table


def provider_for_pane(pane, table=None):
    """哪个 agent CLI 在这个 pane 里跑。

    只看 pane_current_command 不够：Codex / Claude 有时是被 shell 包着启动的
    （`zsh -c 'codex …'`、后台进程、runtime 外壳），tmux 报的前台命令就退化成
    `zsh`/`bash`，于是控制台拿不到 transcript，对话视图是空的。
    退路是看进程树：pane_pid 的后代里谁叫 codex/claude/kimi/hermes。
    """
    provider = provider_for_command(pane.get("command"))
    if provider:
        return provider
    root = str(pane.get("pane_pid") or "").strip()
    if table and root.isdigit() and root in table:
        children = {}
        for pid, (ppid, argv) in table.items():
            children.setdefault(ppid, []).append((pid, argv))
        seen = set()
        # the root process itself can be the agent: `tmux new-session 'claude …'`
        # runs it directly, with no wrapping shell above it
        queue = [((root, table[root][1]), 0)]
        queue.extend((child, 1) for child in children.get(root, []))
        while queue:
            (pid, argv), depth = queue.pop(0)
            if pid in seen or depth > 6:
                continue
            seen.add(pid)
            found = provider_from_argv(argv)
            if found:
                return found
            queue.extend((child, depth + 1) for child in children.get(pid, []))
    # 不看窗口/会话名：名字里带 codex 但实际是普通 shell 的情况太多（误判会让
    # 对话视图去读不存在的东西），只认真正在跑的进程。
    return None


def _provider_for_argv_name(name):
    """argv 里那个可执行名 -> adapter 名字。

    名字不总等于 provider：``kimi-code`` 是 kimi，``fakecli`` 也可能是 ``fake``；
    所以这里比对的是 adapter 声明的 argv_names，返回的是 adapter.name。
    """
    for adapter in adapters():
        for token in adapter.argv_names:
            if name == token or name.startswith(token + ".") or name.startswith(token + "-"):
                return adapter.name
    return None


def provider_from_argv(argv):
    """一条 argv 是哪个 agent：``codex``、``/x/bin/codex``、``node .../@openai/codex/bin/codex.js`` 都算。"""
    found = _provider_for_argv_name(app_name(argv))
    if found:
        return found
    for token in str(argv or "").split():
        base = os.path.basename(token).lower()
        if not base or base.startswith("-"):
            continue
        # kimi-code / hermes-agent / claude-code：包一层壳也算同一个 agent
        found = _provider_for_argv_name(base)
        if found:
            return found
    return None


def app_name(argv):
    """``/opt/homebrew/bin/codex --flag`` → ``codex``。"""
    if not argv:
        return ""
    first = str(argv).strip().split(None, 1)[0]
    return os.path.basename(first).lower()


def limit_cap(limit, ceiling=None):
    """Clamp a requested message count to the configured maximum."""
    if ceiling is None:
        try:
            ceiling = int(os.environ.get("TMUX_WEB_TRANSCRIPT_LIMIT_MAX", "3000"))
        except ValueError:
            ceiling = 3000
    return max(1, min(int(limit), max(1, ceiling)))


def reverse_lines(path, chunk_size=64 * 1024, max_line=8 * 1024 * 1024, *, end=None, budget=16 * 1024 * 1024):
    """Yield non-empty lines from the end of a file without reading all of it."""
    with Path(path).open("rb") as handle:
        handle.seek(0, os.SEEK_END)
        position = handle.tell()
        if end is not None:
            if not 0 <= end <= position:
                raise ValueError("transcript changed during read")
            position = end
        floor = max(0, position - budget)
        remainder = b""
        skipping = False
        while position > floor:
            size = min(chunk_size, position - floor)
            position -= size
            handle.seek(position)
            block = handle.read(size)
            if skipping:
                cut = block.rfind(b"\n")
                if cut < 0:
                    continue
                block = block[:cut]
                skipping = False
            parts = (block + remainder).split(b"\n")
            remainder = parts[0]
            if len(remainder) > max_line:
                remainder = b""
                skipping = True
            for raw in reversed(parts[1:]):
                if raw and len(raw) <= max_line:
                    yield raw.decode(errors="replace")
        if not floor and remainder and not skipping:
            yield remainder.decode(errors="replace")


def file_contains(path, needle):
    # Titles tend to occur near the beginning, screen text near the end.
    target = needle.encode()
    with Path(path).open("rb") as handle:
        if target in handle.read(256 * 1024):
            return True
        end = handle.seek(0, os.SEEK_END)
        handle.seek(max(0, end - 512 * 1024))
        return target in handle.read(512 * 1024)


def content_text(content, allowed_types):
    if isinstance(content, str):
        return content.strip()
    if not isinstance(content, list):
        return ""
    parts = []
    for block in content:
        if not isinstance(block, dict) or block.get("type") not in allowed_types:
            continue
        text = block.get("text")
        if isinstance(text, str) and text:
            parts.append(text)
    return "\n".join(parts).strip()


MODEL_RE = None


def tail_model(path, tail: int = 262144) -> str:
    """最后一条记录里的 ``"model": "…"``。

    Every agent records the model it used in its own session file (claude jsonl,
    codex rollout, kimi wire, hermes state.db); the model picker only needs the
    newest one, so a tail read is enough and costs nothing next to the transcript.
    """
    global MODEL_RE
    if MODEL_RE is None:
        import re as _re
        MODEL_RE = _re.compile(r'"model"\s*:\s*"([^"]{1,80})"')
    try:
        size = os.path.getsize(path)
        with open(path, "rb") as handle:
            handle.seek(max(0, size - tail))
            chunk = handle.read(tail).decode("utf-8", "replace")
        found = MODEL_RE.findall(chunk)
        if not found:
            with open(path, "rb") as handle:
                found = MODEL_RE.findall(handle.read(min(65536, tail)).decode("utf-8", "replace"))
    except OSError:
        return ""
    return found[-1].strip() if found else ""


def _mtime(path):
    try:
        return Path(path).stat().st_mtime_ns
    except OSError:
        return 0


def _pane_env(pane):
    """Return (command, cwd, title, pane_pid) for a tmux pane."""
    if not PANED_ID_RE.match(pane or ""):
        raise TranscriptError("invalid pane id")
    completed = subprocess.run(
        ["tmux", "display-message", "-p", "-t", pane,
         "#{pane_current_command}\t#{pane_current_path}\t" + HARNESS_TITLE_FORMAT + "\t#{pane_pid}"],
        capture_output=True, check=False,
    )
    if completed.returncode != 0:
        detail = completed.stderr.decode(errors="replace").strip()
        raise TranscriptError(detail or "tmux display-message failed")
    fields = completed.stdout.decode(errors="replace").rstrip("\n").split("\t", 3)
    while len(fields) < 4:
        fields.append("")
    return fields[0], fields[1], fields[2], fields[3]


def agent_name_in_argv(argv):
    """Strict version of :func:`provider_from_argv`: only the executable (or
    the script an interpreter runs) names the agent. A shell whose ``-c``
    string merely mentions an agent is not the agent — its child is, and the
    tree walk finds that child instead of rebuilding a command from the
    shell's own argv."""
    if not argv:
        return None
    first = os.path.basename(str(argv[0])).lower()
    for agent in AGENT_NAMES:
        if first == agent or first.startswith(agent + ".") or first.startswith(agent + "-"):
            return agent
    if first in ("node", "nodejs", "python", "python3", "bash", "sh", "zsh", "dash"):
        # an interpreter runs a script: `bash /path/to/claude …` (a shebang
        # script is exec'd this way) names the agent through the script token
        for token in argv[1:]:
            base = os.path.basename(str(token)).lower()
            if base.startswith("-"):
                if base in ("-c", "--command", "-e"):
                    return None  # the next token is a command string, not a script
                continue
            for agent in AGENT_NAMES:
                if base == agent or base.startswith(agent + ".") or base.startswith(agent + "-"):
                    return agent
            break  # only the first non-flag token can be the script
    return None


def agent_argv_from_table(root, table):
    """macOS has ps/pgrep but no /proc. Walk only this pane's process tree."""
    import shlex
    pending = [str(root)]
    seen = set()
    while pending:
        pid = pending.pop()
        if pid in seen or pid not in table:
            continue
        seen.add(pid)
        try:
            argv = shlex.split(table[pid][1])
        except ValueError:
            argv = []
        name = agent_name_in_argv(argv)
        if name:
            return name, argv
        pending.extend(child for child, (parent, _) in table.items() if parent == pid)
    return None


def explicit_resume_id(provider, argv):
    """Read only an actual CLI argument, never text inside a shell wrapper."""
    flags = {"--resume", "--session-id", "-r"}
    if provider == "kimi":
        flags.update(("--session", "-S"))
    if provider == "codex":
        flags.add("resume")
    for index, token in enumerate(argv):
        name, equal, value = token.partition("=")
        if name in flags:
            candidate = value if equal else (argv[index+1] if index+1 < len(argv) else "")
            if re.fullmatch(r"[0-9A-Za-z][0-9A-Za-z_-]{7,63}", candidate):
                return candidate
    return ""


def agent_argv(pane_pid, proc_root=None):
    """(provider, argv) of the agent running in a pane's process tree.

    The pane root is often a shell (``zsh -c 'claude …'``, the keep-open
    wrapper, a runtime shim), so the agent itself is a descendant. Walks the
    tree like :func:`resume_session_hint` and returns the first process whose
    argv names a known agent, with its argv split on the NUL separators so
    arguments containing spaces survive. ``None`` when no agent runs there.
    """
    proc_root = Path(proc_root) if proc_root is not None else Path("/proc")
    try:
        queue = [int(pane_pid)]
    except (TypeError, ValueError):
        return None
    seen = set()
    while queue:
        pid = queue.pop(0)
        if pid in seen:
            continue
        seen.add(pid)
        try:
            raw = (proc_root / str(pid) / "cmdline").read_bytes()
        except OSError:
            raw = b""
        argv = [token.decode(errors="replace")
                for token in raw.split(b"\0") if token]
        if argv:
            provider = agent_name_in_argv(argv)
            if provider:
                return provider, argv
        try:
            children = subprocess.run(
                ["pgrep", "-P", str(pid)], capture_output=True, check=False
            ).stdout.split()
        except OSError:
            children = []
        for child in children:
            try:
                queue.append(int(child))
            except ValueError:
                continue
    return None


def resume_session_hint(pane_pid, proc_root=None):
    """Find a ``--resume <id>`` flag in the pane's process tree."""
    proc_root = Path(proc_root) if proc_root is not None else Path("/proc")
    try:
        queue = [int(pane_pid)]
    except (TypeError, ValueError):
        return None
    seen = set()
    while queue:
        pid = queue.pop(0)
        if pid in seen:
            continue
        seen.add(pid)
        try:
            cmdline = (proc_root / str(pid) / "cmdline").read_bytes().replace(b"\0", b" ").decode(errors="replace")
        except OSError:
            cmdline = ""
        match = re.search(r"--resume\s+([0-9A-Za-z][0-9A-Za-z_-]{7,63})", cmdline)
        if match is None:
            match = re.search(r"(?:^|\s)-r\s+([0-9a-f-]{36})", cmdline)
        if match is None:
            # `codex resume <id>` is a subcommand, not a flag
            match = re.search(r"(?:^|\s)resume\s+([0-9A-Za-z][0-9A-Za-z_-]{7,63})", cmdline)
        if match:
            return match.group(1)
        try:
            children = subprocess.run(
                ["pgrep", "-P", str(pid)], capture_output=True, check=False
            ).stdout.split()
        except OSError:
            children = []
        for child in children:
            try:
                queue.append(int(child))
            except ValueError:
                continue
    return None


def _claude_session_path(home, cwd, title, screen, hint):
    projects = Path(home) / ".claude" / "projects"
    if hint:
        matches = sorted(projects.glob("*/%s.jsonl" % hint))
        if matches:
            return matches[0]
    project_dir = projects / re.sub(r"[^A-Za-z0-9]", "-", cwd or "")
    candidates = list(project_dir.glob("*.jsonl")) if project_dir.is_dir() else []
    title = re.sub(r"^[^A-Za-z0-9\u4e00-\u9fff]+", "", title or "").strip()
    if title:
        title_matches = []
        for path in candidates:
            try:
                if file_contains(path, title):
                    title_matches.append(path)
            except OSError:
                continue
        if len(title_matches) == 1:
            return title_matches[0]
    # Only capture the pane when the cheap probes failed.
    text = screen() if callable(screen) else (screen or "")
    probes = [line.strip() for line in str(text).splitlines() if len(line.strip()) >= 24]
    for probe in reversed(probes):
        matches = []
        for path in candidates:
            try:
                if file_contains(path, probe):
                    matches.append(path)
            except OSError:
                continue
        if len(matches) == 1:
            return matches[0]
    raise TranscriptError("could not determine Claude session id")


def question_record(call_id, arguments, timestamp):
    """A recorded question is history. It carries no authority to answer a live request."""
    if not isinstance(call_id, str) or not call_id:
        return None
    if isinstance(arguments, str):
        try:
            arguments = json.loads(arguments)
        except ValueError:
            return None
    questions = arguments.get("questions") if isinstance(arguments, dict) else None
    if not isinstance(questions, list):
        return None
    lines = []
    for item in questions[:8]:
        if not isinstance(item, dict):
            continue
        question = item.get("question") or item.get("title")
        if not isinstance(question, str) or not question.strip():
            continue
        mode = "多选" if item.get("multiSelect") else "选择" if item.get("options") else "填写"
        lines.append("【" + mode + "】" + question[:480])
        options = item.get("options")
        if not isinstance(options, list):
            continue
        for opt in options[:12]:
            if isinstance(opt, str):
                lines.append("• " + opt[:160])
                continue
            if not isinstance(opt, dict) or not isinstance(opt.get("label"), str):
                continue
            desc = opt.get("description")
            lines.append("• " + opt["label"][:160] + (" — " + desc[:240] if isinstance(desc, str) and desc else ""))
    if lines:
        return {"id": "question:" + call_id, "role": "interaction",
                "text": "\n".join(lines)[:4800], "timestamp": timestamp}
    return None


def _token_count(value):
    if value >= 1_000_000:
        return "%.1fM" % (value / 1_000_000)
    return "%dk" % round(value / 1000) if value >= 1000 else str(value)


def compaction_record(key, timestamp, before=None, after=None, *, automatic=False, running=False):
    """A divider row: the harness summarised the conversation here. Earlier messages stay in the file,
    so Chat keeps showing them; the row says the agent itself no longer sees them in full."""
    text = "正在压缩上下文…" if running else "上下文已自动压缩" if automatic else "上下文已压缩"
    if not running and type(before) is int and type(after) is int and before > after > 0:
        text += " · %s → %s tokens" % (_token_count(before), _token_count(after))
    return {"id": "compaction:%s" % key, "role": "status", "kind": "compaction", "text": text, "timestamp": timestamp}


CLAUDE_COMMAND = re.compile(r"<command-name>(/[^<\s]{1,64})</command-name>(?:.*?<command-args>(.*?)</command-args>)?", re.S)


# Keep operational metadata out of the conversation used by search, handoff,
# waiting, queue acknowledgement and MCP. A result confirms a return, not success.
STEP_LIMIT = 32
QUESTION_TOOLS = ("askuserquestion", "ask_user", "request_user_input", "request_user_input_async", "clarify")


def tool_failed(result):
    if not isinstance(result, dict):
        return False
    return (result.get("is_error") is True or result.get("isError") is True or bool(result.get("error"))
            or result.get("success") is False or result.get("status") in ("failed", "error", "cancelled")
            or any(type(result.get(k)) is int and result[k] != 0 for k in ("exit_code", "exitCode")))


# Forward only structured activity and a short, filtered display hint.
PROGRAMS = "python python3 node ruby perl bash sh zsh ls cat head tail sed awk grep rg find ps top git make cmake ninja npm pnpm cargo go pytest curl wget ssh scp sleep docker pip uv".split()
PROCESS_ACTIONS = "list poll log logs wait status kill stop send write submit read".split()
AGENT_TOOLS = ("task", "agent", "spawn_agent", "delegate_task", "subagent", "launch_agent", "createagent", "runagent")


def step_args(value):
    if isinstance(value, str) and len(value) <= 262144:
        try:
            value = json.loads(value)
        except (ValueError, RecursionError):
            return {}
    return value if isinstance(value, dict) else {}


def exec_input_args(value):
    """Codex `exec` is a custom tool whose input is JS wrapping
    tools.exec_command({cmd: "..."}); pull the first command string out so
    step_preview can filter it like any other command tool."""
    import re
    if not isinstance(value, str) or len(value) > 262144:
        return None
    match = re.search(
        r"""(?:cmd|command)\s*:\s*("(?:\\.|[^"\\])*"|'(?:\\.|[^'\\])*'|`(?:\\.|[^`\\])*`)""",
        value)
    if not match:
        return None
    raw = match[1]
    try:
        command = json.loads(raw) if raw[0] == '"' else raw[1:-1].encode().decode("unicode_escape")
    except (ValueError, UnicodeDecodeError):
        return None
    return {"command": command} if isinstance(command, str) and command else None


def step_preview(name, args):
    """Shared with the isolated Hermes reader. Never serialize the argument object."""
    import re
    if not isinstance(name, str) or not isinstance(args, dict):
        return None
    kind = name.lower().split(".")[-1]
    if kind in ("terminal", "exec", "exec_command", "shell_command", "run_command",
                "execute_command", "bash", "shell"):
        source = "command"
        value = args.get("command") or args.get("cmd")
    elif kind in ("read", "read_file", "readfile", "readmediafile", "view_image", "write", "writefile",
                  "write_file", "edit", "editfile", "edit_file", "multiedit", "patch", "strreplacefile",
                  "str_replace_file", "list_directory", "globdirectory", "apply_patch"):
        source = "file"
        value = args.get("path") or args.get("file_path") or args.get("filePath")
    elif kind in AGENT_TOOLS:
        source = "task"
        tasks = args.get("tasks")
        if isinstance(tasks, list) and tasks and isinstance(tasks[0], dict):
            args = tasks[0]
        value = args.get("description") or args.get("goal") or args.get("prompt") or args.get("message")
    else:
        return None
    if not isinstance(value, str) or not value or len(value) > 16384:
        return None
    # Reject sensitive indicators before clipping, including after the visible prefix.
    if re.search(r"(?i)pass(?:word|wd|phrase)|secret|token|credential|bearer|authorization|cookie|"
                 r"api[_ -]?key|private|ssh[_-]?key|(?:^|[^a-z])key(?:$|[^a-z])|auth[_-]?code|\.env\b|\.ssh\b|id_(?:rsa|ed25519)|\.pem\b|"
                 r"密码|密碼|密钥|密鑰|令牌|口令|凭证|憑證|://|@|[A-Za-z0-9_-]{24,}|[A-Za-z0-9+]{20,}", value):
        return None
    first = value.strip().splitlines()
    if not first:
        return None
    text = first[0].strip()
    clipped = len(first) > 1
    if source == "file":
        text = text.replace("\\", "/").rstrip("/").split("/")[-1]
    elif source == "command":
        words = text.split()
        if not words or words[0] not in PROGRAMS or words[0] in ("curl", "wget", "ssh", "scp"):
            return None
        safe = [words[0]]
        for word in words[1:]:
            if (len(safe) >= 6 or word in ("-c", "-e", "-p", "-u", "-H", "--eval", "--header")
                    or not re.fullmatch(r"[a-zA-Z0-9_./-]{1,128}", word)):
                clipped = True
                break
            if "/" in word:
                word = word.rstrip("/").split("/")[-1] or "/"
            safe.append(word)
        if len(safe) == 1:
            return None
        text = " ".join(safe)
    elif re.search(r"[=<>$\x60]|(?:^|\s)(?:/|[A-Za-z]:\\)", text):
        return None
    if not text or re.search(r"[\x00-\x1f\x7f\u202a-\u202e\u2066-\u2069\ud800-\udfff]", text):
        return None
    return text[:55] + "…" if len(text) > 56 or clipped else text


def step_metadata(name, raw):
    short = name.lower().split(".")[-1]
    args = step_args(raw)
    calls = args.get("calls")
    if short == "tool_call" and isinstance(calls, list) and calls:
        if len(calls) > 1:
            return name, {"batch": len(calls)}
        nested = calls[0]
        if isinstance(nested, dict) and isinstance(nested.get("name"), str):
            name = nested["name"]
            short = name.lower().split(".")[-1]
            args = step_args(nested.get("arguments"))
    hint = step_preview(name, args)
    details = {"preview": hint} if hint else {}
    if short in AGENT_TOOLS or short == "wait_agent":
        tasks = args.get("tasks" if short != "wait_agent" else "ids")
        if isinstance(tasks, list) and tasks:
            details["agents"] = len(tasks)
    if short == "process_manage" and args.get("action") in PROCESS_ACTIONS:
        return name, {"action": args["action"]}
    if short in ("terminal", "exec", "exec_command", "shell_command", "run_command",
                 "execute_command", "bash", "shell"):
        command = args.get("command") or args.get("cmd")
        if isinstance(command, str):
            first = command[:64].split(None, 1)
            if first and first[0] in PROGRAMS:
                details["program"] = first[0]
    return name, details


def step_time(stamp):
    if type(stamp) in (float, int) or (isinstance(stamp, str) and len(stamp) <= 40):
        return stamp


class ToolSteps(object):
    """Bounded, single-pass pairing across forward and reverse transcript readers."""
    def __init__(self, reverse=False):
        self.reverse = reverse
        self.rows = deque()
        self.calls = {}
        self.results = {}
        self.closed = self.truncated = False

    def user(self):
        if self.reverse:
            self.closed = True
        else:
            self.calls.clear()
            self.rows.clear()
            self.truncated = False

    def call(self, key, name, stamp, args=None, metadata=None):
        if self.closed or not isinstance(name, str) or not isinstance(key, str) or not key or len(key) > 512:
            return
        if key in self.calls:
            return
        name, details = step_metadata(name, args)
        if name.lower().split(".")[-1] in QUESTION_TOOLS:
            return
        if len(self.rows) >= STEP_LIMIT:
            self.truncated = True
            if self.reverse:
                self.closed = True
                return
            self.calls.pop(self.rows.popleft(), None)
        # Tool output and model reasoning never become activity hints.
        safe = name if re.fullmatch(r"[a-zA-Z0-9_][a-zA-Z0-9_.:-]{0,119}", name) else "tool"
        row = dict(name=safe, status="called", **details)
        if metadata:
            preview = metadata.get("preview")
            if isinstance(preview, str) and 0 < len(preview) <= 56:
                row["preview"] = preview
            for field, allowed in (("program", PROGRAMS), ("action", PROCESS_ACTIONS)):
                if metadata.get(field) in allowed:
                    row[field] = metadata[field]
            for field in ("batch", "agents"):
                count = metadata.get(field)
                if type(count) is int and 0 < count <= 262144:
                    row[field] = count
        if step_time(stamp) is not None:
            row["timestamp"] = stamp
        row.update(self.results.pop(key, {}))
        self.calls[key] = row
        self.rows.append(key)

    def result(self, key, failed, stamp=None):
        if self.closed or not isinstance(key, str) or not key or len(key) > 512:
            return
        result = {"status": "failed" if failed else "returned"}
        if step_time(stamp) is not None:
            result["returned_at"] = stamp
        if self.reverse:
            if len(self.results) < STEP_LIMIT * 2:
                self.results.setdefault(key, result)
        elif key in self.calls:
            self.calls[key].update(result)

    def openai(self, message, stamp):
        if self.closed or not isinstance(message, dict):
            return
        if message.get("role") == "tool":
            self.result(message.get("tool_call_id"), tool_failed(message), stamp)
            return
        if message.get("role") != "assistant":
            return
        calls = message.get("tool_calls")
        if isinstance(calls, str) and len(calls) <= 262144:
            try:
                calls = json.loads(calls)
            except (ValueError, RecursionError):
                return
        if not isinstance(calls, list):
            return
        for call in (reversed(calls) if self.reverse else calls):
            if isinstance(call, dict):
                fn = call.get("function") or call
                if isinstance(fn, dict):
                    self.call(call.get("id"), fn.get("name"), stamp, fn.get("arguments"))

    def attach(self, messages):
        if not self.rows or not messages:
            return {}
        anchor = next((m["id"] for m in reversed(messages) if m.get("role") == "user"), None)
        keys = reversed(self.rows) if self.reverse else self.rows
        return {"tool_steps": {"anchor": anchor, "truncated": self.truncated,
                               "items": [self.calls[key] for key in keys]}}


def parse_claude(lines, limit, session_id="", mtime=0):
    """Parse Claude Code JSONL. ``lines`` must be newest-first."""
    max_records = limit_cap(limit)
    records = []
    seen = set()
    steps = ToolSteps(reverse=True)
    has_more = False
    for line in lines:
        try:
            event = json.loads(line)
        except ValueError:
            continue
        role = event.get("type")
        uuid = event.get("uuid")
        if event.get("isCompactSummary"):
            continue
        if role == "system" and event.get("subtype") == "compact_boundary":
            meta = event.get("compactMetadata") if isinstance(event.get("compactMetadata"), dict) else {}
            record = compaction_record(uuid or event.get("timestamp"), event.get("timestamp"), meta.get("preTokens"),
                                       meta.get("postTokens"), automatic=meta.get("trigger") == "auto")
            if record["id"] not in seen:
                seen.add(record["id"])
                records.append(record)
            continue
        if role not in ("user", "assistant") or (uuid and uuid in seen):
            continue
        content = (event.get("message") or {}).get("content")
        batch = []
        if not steps.closed and isinstance(content, list):
            for block in reversed(content):
                if not isinstance(block, dict):
                    continue
                if role == "assistant" and block.get("type") == "tool_use":
                    steps.call(block.get("id"), block.get("name"), event.get("timestamp"), block.get("input"))
                if role == "user" and block.get("type") == "tool_result":
                    steps.result(block.get("tool_use_id"), tool_failed(block), event.get("timestamp"))
        if not uuid:
            continue
        if role == "assistant" and isinstance(content, list):
            for block in content:
                if isinstance(block, dict) and block.get("type") == "tool_use" and block.get("name") == "AskUserQuestion":
                    record = question_record(block.get("id"), block.get("input"), event.get("timestamp"))
                    if record and record["id"] not in seen:
                        seen.add(record["id"])
                        batch.append(record)
        text = content_text(content, ("text",))
        if role == "user" and text and text.startswith("<command-name>"):
            # A slash command is stored wrapped in tags; show what the person typed.
            command = CLAUDE_COMMAND.match(text)
            if command:
                text = (command[1] + " " + (command[2] or "").strip()).strip()
        if text and not text.startswith(CLAUDE_SKIP_PREFIXES):
            if role == "user":
                steps.user()
            final = role == "assistant" and event["message"].get("stop_reason") == "end_turn"
            batch.insert(0, {"id": uuid, "role": role, "text": text, "timestamp": event.get("timestamp"),
                             **({"turn_final": True} if final else {})})
        if batch:
            seen.add(uuid)
            records.extend(reversed(batch))
        if len(records) > max_records:
            has_more = True
            break
    records = records[:max_records]
    records.reverse()
    return {"provider": "claude", "session_id": session_id, "messages": records, **steps.attach(records),
            "mtime": mtime, "has_more": has_more}


def read_claude(home, cwd, title, limit, hint=None, screen=None):
    path = _claude_session_path(home, cwd, title, screen, hint)
    data = parse_claude(reverse_lines(path), limit, path.stem, _mtime(path))
    data["path"] = str(path)
    return data


def codex_live_thread(home, pane_pid, proc_root="/proc"):
    """Read a native Codex writer's *open* lock, not stale lock files on disk.

    None means no native binding (e.g. daemon client). An empty string means
    a writer is starting or ambiguous, so even the title must not be guessed.
    Also embedded in the remote discovery script.
    """
    root = Path(proc_root)
    if not str(pane_pid).isdigit() or not root.is_dir():
        return None
    profile = (Path(home) / ".codex").resolve()
    locks = profile / "thread-writer-locks"
    pending = [str(pane_pid)]
    seen = set()
    found = set()
    starting = False
    while pending and len(seen) < 32:
        pid = pending.pop(0)
        if pid in seen or not pid.isdigit():
            continue
        seen.add(pid)
        process = root / pid
        try:
            name = (process / "comm").read_text().strip()
            if name != "codex" and not name.startswith("codex-"):
                pending.extend((process / "task" / pid / "children").read_text().split())
                continue
            args = (process / "cmdline").read_bytes().split(b"\0")
            if b"app-server" in args or b"exec" in args:
                continue
            if b"--no-daemon" in args and b"resume" not in args and locks.is_dir():
                starting = True
            for fd in (process / "fd").iterdir():
                try:
                    target = Path(os.readlink(str(fd)))
                except OSError:
                    continue
                if target.parent == locks and target.suffix == ".lock":
                    sid = target.stem
                elif (target.name.startswith("rollout-") and target.suffix == ".jsonl"
                      and profile / "sessions" in target.parents):
                    sid = target.stem[-36:]
                else:
                    continue
                if re.fullmatch(r"[0-9a-f]{8}-(?:[0-9a-f]{4}-){3}[0-9a-f]{12}", sid):
                    found.add(sid)
        except OSError:
            continue
    if len(found) == 1:
        return found.pop()
    return "" if starting or found else None


def _codex_session_path(home, cwd, title, hint=None):
    codex_home = Path(home) / ".codex"
    if hint is not None and (not hint or re.fullmatch(r"[0-9a-fA-F-]{36}", str(hint))):
        # A new writer already has an ID before its first rollout exists.
        # Never consult a sibling's title or cwd when this ID is known.
        if hint:
            matches = [p for p in (codex_home / "sessions").rglob("*" + str(hint) + ".jsonl")
                       if p.stem == hint or p.stem.endswith("-" + str(hint))]
            if matches:
                return str(hint), max(matches, key=_mtime)
        raise TranscriptError("this session has no messages yet")
    title = (title or "").split(" | ", 1)[0].strip()
    session_id = None
    index_path = codex_home / "session_index.jsonl"
    if index_path.exists() and title:
        for line in reverse_lines(index_path, budget=1024 * 1024):
            try:
                entry = json.loads(line)
            except ValueError:
                continue
            if entry.get("thread_name") == title:
                session_id = entry.get("id")
                break
    files = list((codex_home / "sessions").rglob("*.jsonl"))
    if hint:
        # the pane's own argv beats both the title index and the cwd guess
        matches = [path for path in files if str(hint) in path.name]
        if matches:
            return str(hint), max(matches, key=_mtime)
    if session_id:
        matches = [path for path in files if session_id in path.name]
        if matches:
            return str(session_id), max(matches, key=_mtime)
    # Newest-first so the first cwd match is the same session the scan-heavy
    # implementation would have selected, without reading every session file.
    for path in sorted(files, key=_mtime, reverse=True):
        try:
            with path.open(errors="replace") as handle:
                first = json.loads(handle.readline(262144))
        except (OSError, ValueError):
            continue
        payload = first.get("payload") or {}
        if first.get("type") == "session_meta" and payload.get("cwd") == cwd:
            return str(payload.get("id") or payload.get("session_id")), path
    raise TranscriptError("Codex transcript not found")


def parse_codex(lines, limit, session_id="", mtime=0, checkpoint=None):
    """Parse Codex rollout JSONL (oldest-first input)."""
    cap = limit_cap(limit)
    state = checkpoint if checkpoint is not None else {}
    records = state.get("records", deque(maxlen=cap + 1))
    seen = state.get("seen", set())
    model = state.get("model", "")
    pending = state.get("pending", {})
    steps = state.get("steps", ToolSteps())
    delivered_question = state.get("question")
    for line in lines:
        if isinstance(line, _OversizedRow):
            records.append({"id": "oversize:%s" % line.offset, "role": "status",
                            "text": "单条记录超过 8 MiB，已跳过。原文保留在会话文件中。"})
            continue
        try:
            event = json.loads(line)
        except (ValueError, RecursionError):
            continue
        if not isinstance(event, dict):
            continue
        if event.get("type") == "event_msg":
            marker = event.get("payload")
            if isinstance(marker, dict) and marker.get("type") in ("task_started", "task_complete", "turn_aborted"):
                pending.clear()
                if marker["type"] != "task_complete":
                    delivered_question = None
                    state["turn_boundary"] = True
            if isinstance(marker, dict) and marker.get("type") == "item_completed":
                item = marker.get("item")
                if isinstance(item, dict) and item.get("type") == "AgentMessage" and item.get("delivery") == "async":
                    record = question_record(item.get("id"), item, event.get("timestamp"))
                    if record:
                        delivered_question = {"id": record["id"], "text": record["text"]}
                        if record["id"] not in seen:
                            seen.add(record["id"])
                            records.append(record)
        if event.get("type") == "turn_context":
            context = event.get("payload")
            if isinstance(context, dict) and isinstance(context.get("model"), str):
                model = context["model"]
        if event.get("type") != "response_item":
            continue
        payload = event.get("payload") or {}
        if not isinstance(payload, dict):
            continue
        kind = payload.get("type")
        if kind in ("function_call", "custom_tool_call"):
            args = payload.get("arguments")
            if payload.get("name") == "apply_patch" and isinstance(payload.get("input"), str):
                path = re.search(r"(?m)^\*\*\* (?:Update|Add|Delete) File: (.+)$", payload["input"][:1024])
                args = {"path": path[1]} if path else None
            elif payload.get("name") == "exec" and isinstance(payload.get("input"), str):
                args = exec_input_args(payload["input"])
            steps.call(payload.get("call_id"), payload.get("name"), event.get("timestamp"), args)
        elif kind in ("web_search_call", "local_shell_call", "image_generation_call"):
            key = payload.get("call_id") or payload.get("id")
            steps.call(key, kind[:-5], event.get("timestamp"))
            if payload.get("status") in ("completed", "failed", "cancelled"):
                steps.result(key, tool_failed(payload), event.get("timestamp"))
        elif kind in ("function_call_output", "custom_tool_call_output"):
            output = payload.get("output")
            failed = tool_failed(payload) or tool_failed(output)
            if isinstance(output, str):
                # Only the runner's exit-code envelope, never words in stdout.
                match = re.search(r"(?m)^Process exited with code (-?\d+)\r?$", output[:320].split("Output:",1)[0])
                failed = failed or bool(match and match.group(1) != "0")
            steps.result(payload.get("call_id"), failed, event.get("timestamp"))
        if payload.get("type") == "function_call" and payload.get("name") in (
                "request_user_input", "request_user_input_async", "functions.request_user_input",
                "functions.request_user_input_async"):
            record = question_record(payload.get("call_id"), payload.get("arguments"), event.get("timestamp"))
            if record and record["id"] not in seen:
                seen.add(record["id"])
                records.append(record)
                if payload["name"].split(".")[-1] == "request_user_input":
                    pending[payload["call_id"]] = record
        elif payload.get("type") == "function_call_output" and isinstance(payload.get("call_id"), str):
            pending.pop(payload["call_id"], None)
        if payload.get("type") != "message" or payload.get("role") not in ("user", "assistant"):
            continue
        message_id = payload.get("id")
        if not isinstance(message_id, (str, int)):
            message_id = None
        text = content_text(payload.get("content"), ("input_text", "output_text", "text"))
        if not text or text.startswith(CODEX_SKIP_PREFIXES):
            continue
        if not message_id:
            identity = [session_id, event.get("timestamp"), payload["role"], text]
            message_id = hashlib.sha256(json.dumps(identity).encode()).hexdigest()
        if message_id in seen:
            continue
        seen.add(message_id)
        if payload["role"] == "user":
            steps.user()
        records.append({"id": message_id, "role": payload["role"], "text": text,
                        "timestamp": event.get("timestamp"),
                        **({"turn_final": True} if payload.get("phase")=="final_answer" else {})})
    if checkpoint is not None:
        checkpoint.update(records=records, seen=seen, model=model, pending=pending,
                          steps=steps, question=delivered_question)
    return {"provider": "codex", "session_id": session_id, "model": model, **steps.attach(records),
            "async_question_record": delivered_question,
            "open_questions": [{"id": item["id"], "text": item["text"]} for item in pending.values()],
            "messages": list(records)[-cap:], "mtime": mtime, "has_more": len(records) > cap}


# Codex rollouts are append-only and often hundreds of MB. Retain only parsed
# chat state, never the raw JSONL, reasoning, or tool outputs. Serialize readers
# of the same file so concurrent federation polls cannot start duplicate scans.
_CODEX_CACHE = OrderedDict()
_CODEX_LOCK = threading.Lock()
_CODEX_STRIPES = [threading.Lock() for _ in range(32)]
_CODEX_HEADER = re.compile(br'^\{"timestamp":"[0-9TZ:.+-]+","type":"([a-z_]+)","payload":\{(?:"type":"([A-Za-z_]+)")?')
_CODEX_CACHE_BYTES = 64 * 1024 * 1024
_CODEX_LINE_BYTES = 8 * 1024 * 1024
_CODEX_COLD = threading.BoundedSemaphore(2)


class _OversizedRow:
    def __init__(self, offset):
        self.offset = offset


def _codex_lines(handle, remaining):
    """Read to the stat boundary. Drain oversized rows without allocating them."""
    # BufferedReader.readline/tell for each event is costly on remote
    # filesystems. Keep at most one split row plus the current block.
    partial = bytearray()
    row_size = 0
    while remaining > 0:
        block = handle.read(min(remaining, 1024 * 1024))
        if not block:
            raise TranscriptError("Codex rollout changed during read")
        remaining -= len(block)
        rows = block.split(b"\n")
        tail = rows.pop()
        pos = handle.tell() - len(block)
        for line in rows:
            if row_size:
                if row_size + len(line) <= _CODEX_LINE_BYTES:
                    partial.extend(line)
                    yield bytes(partial)
                else:
                    # Never decode a suffix of a huge attachment as an event.
                    header = _CODEX_HEADER.match(partial)
                    if not header or header[1] not in (b"compacted", b"token_usage_record", b"world_state"):
                        yield _OversizedRow(pos - row_size)
                partial.clear()
                row_size = 0
            elif line:
                yield line
            pos += len(line) + 1
        row_size += len(tail)
        if row_size <= _CODEX_LINE_BYTES:
            partial.extend(tail)
    if row_size:
        handle.seek(-row_size, os.SEEK_CUR)


def _codex_appends(handle, remaining, history_only=False):
    for line in _codex_lines(handle, remaining):
        if isinstance(line, _OversizedRow):
            yield line
            continue
        header = _CODEX_HEADER.match(line)
        if header:
            event, kind = header.groups()
            if history_only and (event == b"turn_context" or
                    (event == b"response_item" and kind and kind not in (b"message", b"function_call"))):
                continue
            if event in (b"compacted", b"token_usage_record", b"world_state", b"session_meta"):
                continue
            if event == b"response_item" and kind == b"reasoning":
                continue
            if event == b"event_msg" and kind and kind not in (b"task_started", b"task_complete", b"turn_aborted"):
                if kind != b"item_completed" or b'AgentMessage' not in line:
                    continue
        yield line.decode(errors="replace")


def _codex_cold_tail(handle, end, capacity, session_id, mtime):
    """Start at a complete row near EOF. Only page backwards when the
    suffix is self-contained for tool calls, model and outstanding questions.
    Otherwise the caller uses a bounded suffix aligned to a record boundary.
    """
    block = 8 * 1024 * 1024
    if end <= 2 * block:
        return None

    def boundary(stop):
        handle.seek(max(0, stop - block))
        if handle.tell():
            # Discard only a partial row, never an unbounded attachment.
            if not handle.readline(block // 2).endswith(b"\n"):
                return None
        return handle.tell()

    start = boundary(end)
    if start is None:
        return None
    state = {}
    parse_codex(_codex_appends(handle, end - start), capacity, session_id, mtime, state)
    if not (state.get("turn_boundary") and state["model"] and
            any(m["role"] == "user" for m in state["records"])):
        return None
    offset = handle.tell()
    records = state["records"]
    # Older calls cannot affect the latest user turn. Parse each older block
    # once and retain just the missing messages. No tool output is cached.
    while start and end - start < 16 * 1024 * 1024 and len(records) < capacity + 1:
        stop = start
        start = boundary(stop)
        if start is None:
            return None
        older = {}
        parse_codex(_codex_appends(handle, stop - start, history_only=True),
                    capacity, session_id, mtime, older)
        if handle.tell() != stop:
            return None
        if not older["seen"].isdisjoint(state["seen"]):
            # Cross-block replay needs the original first-occurrence order.
            return None
        state["seen"].update(older["seen"])
        for message in reversed(older["records"]):
            records.appendleft(message)
            if len(records) == capacity + 1:
                break
    handle.seek(offset)
    state["truncated"] = bool(start)
    return state


def _codex_weight(state):
    # Budget the retained objects, not the JSONL size. A chat can exceed a
    # million characters without losing its checkpoint on every poll.
    size = sys.getsizeof
    return (16384 + size(state["seen"]) + sum(map(size, state["seen"])) +
            sum(size(m) + sum(map(size, m.values())) for m in state["records"]) +
            sum(size(k) + size(v) + sum(map(size, v.values())) for k, v in state["pending"].items()) +
            size(state["model"]) + size((state["question"] or {}).get("text")))


def _codex_anchor(handle, offset):
    # A shared old suffix alone doesn't identify a truncated/rebuilt file.
    samples = []
    for pos in sorted(set((0, max(0, offset // 2 - 128), max(0, offset - 512)))):
        handle.seek(pos)
        samples.append(handle.read(min(512, offset - pos)))
    handle.seek(offset)
    return tuple(samples)


def _codex_page(path, session_id, limit):
    import copy
    cap = limit_cap(limit)
    key = (str(path), session_id)
    lock = _CODEX_STRIPES[hash(key) % len(_CODEX_STRIPES)]
    with lock, path.open("rb") as handle:
        stat = os.fstat(handle.fileno())
        stamp = (stat.st_dev, stat.st_ino, stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns)
        with _CODEX_LOCK:
            cached = _CODEX_CACHE.pop(key, None)
        state = {}
        capacity = cap
        if cached:
            old, offset, anchor, previous, weight = cached
            appended = stamp[:2] == old[:2] and stat.st_size > old[2] and stat.st_mtime_ns >= old[3]
            if (stamp == old or appended) and previous["records"].maxlen > cap:
                if stamp == old or (stat.st_size - offset <= 16 * 1024 * 1024 and _codex_anchor(handle, offset) == anchor):
                    state = previous
                    handle.seek(offset)
                    capacity = previous["records"].maxlen - 1
        cold = not state
        if cold:
            # Bound concurrent cold scans without delaying a warm reader.
            with _CODEX_COLD:
                state = _codex_cold_tail(handle, stat.st_size, capacity, session_id, stat.st_mtime)
                if state is None:
                    start = max(0, stat.st_size - 16 * 1024 * 1024)
                    handle.seek(start)
                    if start:
                        handle.readline(stat.st_size - start)
                    state = {"truncated": bool(start)}
                    lines = _codex_appends(handle, stat.st_size - handle.tell())
                else:
                    lines = ()
                page = parse_codex(lines, capacity, session_id, stat.st_mtime, state)
        else:
            start = handle.tell()
            lines = _codex_appends(handle, stat.st_size - start)
            page = parse_codex(lines, capacity, session_id, stat.st_mtime, state)
        offset = handle.tell()
        if cold or offset != start:
            anchor = _codex_anchor(handle, offset)
            weight = _codex_weight(state)
        visible = state
        if 0 < stat.st_size - offset <= _CODEX_LINE_BYTES:
            # A valid final line without a newline must remain visible, but
            # never commit a partial line into the append checkpoint.
            visible = copy.deepcopy(state)
            page = parse_codex([handle.readline(stat.st_size - offset).decode(errors="replace")], capacity,
                               session_id, stat.st_mtime, visible)
        if weight <= _CODEX_CACHE_BYTES // 2:
            with _CODEX_LOCK:
                _CODEX_CACHE[key] = stamp, offset, anchor, state, weight
                used = sum(entry[-1] for entry in _CODEX_CACHE.values())
                while len(_CODEX_CACHE) > 64 or used > _CODEX_CACHE_BYTES:
                    used -= _CODEX_CACHE.popitem(last=False)[1][-1]
        page["has_more"] = bool(state.get("truncated") or page["has_more"] or len(page["messages"]) > cap)
        page["messages"] = page["messages"][-cap:]
        if page.get("tool_steps"):
            recent = list(visible["records"])[-cap-1:]
            page["tool_steps"]["anchor"] = next((m["id"] for m in reversed(recent) if m["role"] == "user"), None)
        return copy.deepcopy(page)


def read_codex(home, cwd, title, limit, hint=None):
    session_id, path = _codex_session_path(home, cwd, title, hint)
    data = _codex_page(path, session_id, limit)
    if not hint or str(hint) != session_id or not (path.stem == hint or path.stem.endswith("-" + str(hint))):
        # The title/cwd fallback can locate a sibling. Only a pane's own
        # resume argument can turn historical records into a pending notice.
        data["open_questions"] = []
    data["path"] = str(path)
    return data


def _kimi_session_path(home, cwd, title, hint=None, kimi_home=None):
    sessions_root = (Path(kimi_home) if kimi_home else Path(home)/".kimi-code") / "sessions"
    candidates = []
    if hint and not re.fullmatch(r"[0-9A-Za-z_-]{1,160}", hint):
        raise TranscriptError("invalid Kimi session id")
    layout = "wd_*/session_*/state.json" if not hint else "wd_*/" + (hint if hint.startswith("session_") else "session_"+hint) + "/state.json"
    for state_path in sessions_root.glob(layout):
        try:
            state = json.loads(state_path.read_text(errors="replace"))
        except (OSError, ValueError):
            continue
        if state.get("archived") or state.get("cwd") != cwd:
            continue
        if hint and hint not in (state.get("id"), state_path.parent.name):
            continue
        wire_path = state_path.parent / "agents" / "main" / "wire.jsonl"
        if not wire_path.is_file():
            continue
        stamp = state.get("updatedAt") or state.get("createdAt") or 0
        try:
            stamp = float(stamp) / 1000 if float(stamp) > 10**11 else float(stamp)
        except (TypeError, ValueError):
            stamp = 0.0
        candidates.append((state, wire_path, stamp))
    if not candidates:
        raise TranscriptError("could not determine Kimi session id")
    title = (title or "").strip()
    preferred = [item for item in candidates if item[0].get("title", "").strip() == title]
    # the live session is the newest one: several can share a cwd (and a title),
    # and the older ones end in an aborted turn with no messages
    pool = preferred or candidates
    pool.sort(key=lambda item: item[2], reverse=True)
    return pool[0][0], pool[0][1]


def _kimi_time(value):
    """kimi 写的是毫秒；老版本偶尔是秒或 ISO 串。"""
    if isinstance(value, str):
        text = value.strip()
        if text.isdigit():
            value = int(text)
        else:
            return 0.0
    try:
        number = float(value)
    except (TypeError, ValueError):
        return 0.0
    return number / 1000 if number > 10**11 else number


def parse_kimi(lines, limit, session_id="", mtime=0):
    """Parse Kimi wire.jsonl. ``lines`` must be newest-first.

    Two layouts exist and both are still in the wild:

    * kimi 1.x — one ``agent.message.appended`` per chat message, with
      ``message.meta.source`` telling user input (``input``) from model output (``llm``).
    * kimi 2.x (2.3.3 here) — user turns land as ``context.append_message``; the
      assistant answer is streamed as ``context.append_loop_event`` events whose
      ``event.type`` is ``content.part`` and ``event.part.type`` is ``text`` (``think``
      parts are the model's private reasoning and are dropped).  Parts of one step
      belong to one answer, so they are joined back together.
    """
    max_records = limit_cap(limit)
    items: list[dict] = []
    seen: set[str] = set()
    has_more = False
    seq = 0

    def add(record):
        nonlocal seq
        record["_seq"] = seq
        seq += 1
        items.append(record)

    steps = ToolSteps(reverse=True)
    step_parts: dict[str, list[str]] = {}
    step_time: dict[str, float] = {}
    step_order: list[str] = []
    compaction_done = False

    for line in lines:
        try:
            event = json.loads(line)
        except ValueError:
            continue
        kind = event.get("type")
        if kind == "full_compaction.complete":
            compaction_done = True
            continue
        if kind == "full_compaction.begin":
            # Newest-first: a finished compaction met its "complete" already. One still
            # running is the last thing in the file; an abandoned one has chat after it.
            if compaction_done or not (items or step_parts):
                add(compaction_record(event.get("time"), _kimi_time(event.get("time")),
                                      automatic=event.get("source") not in (None, "manual"),
                                      running=not compaction_done))
            compaction_done = False
            continue
        if kind == "agent.message.appended":                       # kimi 1.x
            envelope = event.get("message") or {}
            message = envelope.get("message") or {}
            meta = envelope.get("meta") or {}
            role = message.get("role")
            source = meta.get("source")
            if role == "tool" or source == "llm":
                steps.openai(message, _kimi_time(event.get("time")))
            if role == "user" and source != "input":
                continue
            if role == "assistant" and source != "llm":
                continue
            if role not in ("user", "assistant"):
                continue
            text = content_text(message.get("content"), ("text",))
            if not text:
                continue
            if role == "user":
                steps.user()
            message_id = meta.get("userMessageId") or meta.get("messageId")
            if not message_id:
                import hashlib
                message_id = hashlib.sha256(
                    ("%s:%s:%s" % (event.get("time"), role, text)).encode()).hexdigest()
            add({"id": str(message_id), "role": role, "text": text,
                 "timestamp": _kimi_time(event.get("time"))})
        elif kind == "context.append_message":                     # kimi 2.x user turn
            message = event.get("message") or {}
            role = message.get("role")
            origin = (message.get("origin") or {}).get("kind")
            steps.openai(message, _kimi_time(event.get("time")))
            if role not in ("user", "assistant"):
                continue
            if role == "user" and origin and origin != "user":
                continue
            text = content_text(message.get("content"), ("text",))
            if not text:
                continue
            if role == "user":
                steps.user()
            message_id = message.get("id") or message.get("promptId") or ""
            if not message_id:
                import hashlib
                message_id = hashlib.sha256(
                    ("%s:%s" % (event.get("time"), text)).encode()).hexdigest()
            add({"id": str(message_id), "role": role, "text": text,
                 "timestamp": _kimi_time(event.get("time"))})
        elif kind in ("context.append_loop_event", "tool.call", "tool.result"):
            inner = (event.get("event") or {}) if kind == "context.append_loop_event" else event
            if not isinstance(inner, dict):
                continue
            if inner.get("type") == "tool.call":
                steps.call(inner.get("toolCallId"), inner.get("name"), _kimi_time(event.get("time")),
                           inner.get("args") or inner.get("argsRaw"))
            elif inner.get("type") == "tool.result":
                steps.result(inner.get("toolCallId"), tool_failed(inner) or tool_failed(inner.get("result")),
                             _kimi_time(event.get("time")))
            if inner.get("type") != "content.part":
                continue
            part = inner.get("part") or {}
            if part.get("type") != "text":
                continue
            text = part.get("text")
            if not isinstance(text, str) or not text.strip():
                continue
            step_id = str(inner.get("stepUuid") or "%s:%s" % (inner.get("turnId"), inner.get("step")))
            if step_id not in step_parts:
                step_parts[step_id] = []
                step_order.append(step_id)
                step_time[step_id] = _kimi_time(event.get("time"))
            step_parts[step_id].append(text)
        else:
            continue
        if len(items) + len(step_parts) > max_records:
            break

    for step_id in step_order:
        text = "\n\n".join(part.strip() for part in reversed(step_parts[step_id]) if part.strip()).strip()
        if not text:
            continue
        add({"id": step_id, "role": "assistant", "text": text, "timestamp": step_time.get(step_id, 0.0)})

    items.sort(key=lambda record: (record.get("timestamp") or 0.0, -record["_seq"]), reverse=True)
    records = []
    for record in items:
        if record["id"] in seen:
            continue
        seen.add(record["id"])
        record.pop("_seq", None)
        records.append(record)
        if len(records) > max_records:
            has_more = True
            records.pop()
            break
    records.reverse()
    return {"provider": "kimi", "session_id": session_id, "messages": records, **steps.attach(records),
            "mtime": mtime, "has_more": has_more}


def read_kimi(home, cwd, title, limit, hint=None, kimi_home=None):
    state, path = _kimi_session_path(home, cwd, title, hint, kimi_home)
    session_id = str(state.get("id") or path.parents[1].name)
    data = parse_kimi(reverse_lines(path), limit, session_id, _mtime(path))
    data["path"] = str(path)
    return data


def _hermes_session(connection, cwd, hint):
    """Pick the Hermes session that belongs to a pane.

    Sessions come from the CLI, the local/web gateway and one-shot runs, and a
    bare cwd lookup can land on a freshly created empty row. Prefer the session
    the pane was resumed from, then the most recently active session that
    actually contains messages.
    """
    if hint:
        row = connection.execute("SELECT id FROM sessions WHERE id = ?", (hint,)).fetchone()
        if row is not None:
            return row
    query = (
        "SELECT s.id AS id FROM sessions s WHERE s.cwd = ? "
        "ORDER BY NOT EXISTS (SELECT 1 FROM messages m WHERE m.session_id = s.id AND m.active = 1 "
        "          AND COALESCE(m.content, '') <> ''), "
        "         COALESCE(s.last_activity_at, s.started_at) DESC LIMIT 1"
    )
    try:
        return connection.execute(query, (cwd,)).fetchone()
    except sqlite3.OperationalError:
        # Older Hermes schemas may not have every column this ordering touches.
        return connection.execute(
            "SELECT id FROM sessions WHERE cwd = ? "
            "ORDER BY COALESCE(last_activity_at, started_at) DESC LIMIT 1",
            (cwd,),
        ).fetchone()


# Read a bounded slice for tool metadata independently of the visible message
# limit. Python runs the same preview filter in SQLite locally and over SSH.
# The standalone sqlite CLI substitutes NULL and never exports argument JSON.
HERMES_STEPS_SQL = """
WITH chat AS (
    SELECT id, role, content, timestamp, __FINAL__ AS turn_final
    FROM messages WHERE session_id=?1 AND active=1 AND role IN ('user','assistant')
    AND coalesce(content,'')<>'' ORDER BY id DESC LIMIT ?2
), recent AS (
    SELECT id, role, timestamp, tool_call_id, tool_name,
           CASE WHEN role='assistant' AND length(tool_calls)<=262144 THEN tool_calls END AS calls,
           CASE WHEN role='tool' THEN substr(content,1,4096) END AS result
    FROM messages WHERE session_id=?1 AND active=1 ORDER BY id DESC LIMIT 96
), raw_calls AS (
    SELECT r.id, r.timestamp, j.key AS idx, json_extract(j.value,'$.id') AS call_id,
           coalesce(json_extract(j.value,'$.function.name'),json_extract(j.value,'$.name')) AS name,
           coalesce(json_extract(j.value,'$.function.arguments'),json_extract(j.value,'$.arguments')) AS raw
    FROM recent r JOIN json_each(CASE WHEN json_valid(r.calls) THEN r.calls ELSE '[]' END) j
    WHERE j.type='object' AND j.key < 64
), normalized AS (
    SELECT id, timestamp, idx, call_id, name, CASE WHEN json_valid(raw) THEN raw END AS args
    FROM raw_calls
), unwrapped AS (
    SELECT id, timestamp, idx, call_id,
           CASE WHEN name='tool_call' AND json_array_length(args,'$.calls')=1
                THEN coalesce(json_extract(args,'$.calls[0].name'),name) ELSE name END AS name,
           CASE WHEN name='tool_call' AND json_array_length(args,'$.calls')=1
                THEN json_extract(args,'$.calls[0].arguments') ELSE args END AS raw
    FROM normalized
), calls AS (
    SELECT id, timestamp, idx, call_id, name, CASE WHEN json_valid(raw) THEN raw END AS args
    FROM unwrapped
), details AS (
    SELECT id, timestamp, idx, call_id, name, __PREVIEW__ AS preview,
           CASE WHEN name IN ('terminal','exec','exec_command','shell_command','run_command','execute_command','bash','shell')
                THEN ltrim(substr(coalesce(json_extract(args,'$.command'),json_extract(args,'$.cmd')),1,64)) END AS cmd,
           CASE WHEN name='process_manage' THEN json_extract(args,'$.action') END AS action,
           CASE WHEN name='tool_call' THEN json_array_length(args,'$.calls') END AS batch,
           CASE WHEN name='delegate_task' THEN json_array_length(args,'$.tasks') END AS agents
    FROM calls
    -- Keep the optimizer from repeatedly expanding the JSON expressions above.
    LIMIT -1 OFFSET 0
)
SELECT id, role, content, timestamp, turn_final, NULL AS call_id, NULL AS name, NULL AS failed,
       -1 AS idx, NULL AS program, NULL AS action, NULL AS batch, NULL AS agents, NULL AS preview FROM chat
UNION ALL
SELECT id, role, NULL, timestamp, 0, substr(tool_call_id,1,512), substr(tool_name,1,120),
       CASE WHEN json_valid(result) THEN
           json_extract(result,'$.is_error')=1 OR json_extract(result,'$.isError')=1
           OR json_extract(result,'$.exit_code')!=0 OR json_extract(result,'$.success')=0
           OR length(json_extract(result,'$.error'))>0 END, 0, NULL, NULL, NULL, NULL, NULL
FROM recent WHERE role='tool'
UNION ALL
SELECT id, 'call', NULL, timestamp, 0, substr(call_id,1,512), substr(name,1,120), 0, idx,
       CASE WHEN substr(cmd,1,instr(cmd||' ',' ')-1) IN __PROGRAMS__ THEN substr(cmd,1,instr(cmd||' ',' ')-1) END,
       CASE WHEN action IN __ACTIONS__ THEN action END, batch, agents, preview
FROM details
ORDER BY id DESC, idx DESC
""".replace("__PROGRAMS__", str(tuple(PROGRAMS))).replace("__ACTIONS__", str(tuple(PROCESS_ACTIONS)))


def hermes_rows(connection, sid, limit, history_id=None):
    if history_id:
        # Include only the boundary and the next older page. Activity is
        # requested separately on the live tail, never on a history page.
        return connection.execute(
            "SELECT id, role, content, timestamp FROM messages "
            "WHERE session_id=? AND active=1 AND id<=? AND role IN ('user','assistant') "
            "AND coalesce(content,'')<>'' ORDER BY id DESC LIMIT ?", (sid, int(history_id), limit)).fetchall()
    columns = {r[1] for r in connection.execute("PRAGMA table_info(messages)")}
    final = ("(finish_reason IN ('stop','end_turn') AND COALESCE(tool_calls,'') IN ('','null','[]'))"
             if {"finish_reason", "tool_calls"} <= columns else "0")
    if {"tool_calls", "tool_call_id", "tool_name"} <= columns:
        try:
            connection.create_function("tw_preview", 2, lambda name, raw: step_preview(name, step_args(raw)))
            query = HERMES_STEPS_SQL.replace("__FINAL__", final).replace(
                "__PREVIEW__", "tw_preview(name,args)")
            return connection.execute(query, {"1": sid, "2": limit}).fetchall()
        except sqlite3.OperationalError as exc:
            if "no such function: json" not in str(exc) and "no such table: json" not in str(exc):
                raise
    return connection.execute(
        "SELECT id, role, content, timestamp, " + final + " AS turn_final FROM messages "
        "WHERE session_id=? AND active=1 AND role IN ('user','assistant') "
        "AND coalesce(content,'')<>'' ORDER BY id DESC LIMIT ?", (sid, limit)).fetchall()


def read_hermes(home, cwd, limit, hint=None, history_id=None):
    db_path = Path(home) / ".hermes" / "state.db"
    if not db_path.exists():
        raise TranscriptError("Hermes state database not found")
    with sqlite3.connect("file:%s?mode=ro" % db_path, uri=True, timeout=5) as connection:
        connection.row_factory = sqlite3.Row
        session = _hermes_session(connection, cwd, hint)
        if session is None:
            raise TranscriptError("Hermes session not found")
        session_id = session["id"]
        rows = hermes_rows(connection, session_id, max(1, min(int(limit), 1000)) + 1, history_id)
    return parse_hermes_rows([dict(row) for row in rows], limit, session_id, _mtime(db_path))


def parse_hermes_rows(rows, limit, session_id="", mtime=0):
    """Rows from state.db messages (id, role, content, timestamp), newest first."""
    steps = ToolSteps(reverse=True)
    declared = {row.get("call_id") for row in rows if row.get("role") == "call"}
    for row in rows:
        role = row.get("role")
        if role == "user" and (row.get("content") or "").strip():
            break
        if role == "tool":
            key = row.get("call_id") or row.get("tool_call_id") or "row-" + str(row.get("id"))
            steps.result(key, bool(row.get("failed")) or tool_failed(row), row.get("timestamp"))
            # Some Hermes versions persist just the tool result and its name.
            if key not in declared and (row.get("name") or row.get("tool_name")):
                steps.call(key, row.get("name") or row.get("tool_name"), row.get("timestamp"))
        elif role == "call":
            steps.call(row.get("call_id"), row.get("name"), row.get("timestamp"), metadata=row)
        elif role == "assistant":
            steps.openai(row, row.get("timestamp"))
    messages = [
        {"id": str(row.get("id")), "role": row.get("role"), "text": row.get("content"),
         "timestamp": row.get("timestamp"), **({"turn_final": True} if row.get("role")=="assistant" and row.get("turn_final")==1 else {})}
        for row in reversed(rows)
        if row.get("role") in ("user", "assistant") and (row.get("content") or "").strip()
    ]
    cap = limit_cap(limit)
    return {"provider": "hermes", "session_id": session_id, **steps.attach(messages[-cap:]),
            "messages": messages[-cap:], "mtime": mtime, "has_more": len(messages) > cap}


def parse_hermes_session(lines, limit, session_id="", mtime=0):
    """~/.hermes/sessions/<id>.jsonl: {"role","content","timestamp"} per line."""
    messages = []
    steps = ToolSteps()
    for line in lines:
        try:
            event = json.loads(line)
        except ValueError:
            continue
        role = event.get("role")
        steps.openai(event, event.get("timestamp"))
        if role not in ("user", "assistant"):
            continue
        text = event.get("content")
        if isinstance(text, list):
            text = content_text(text, ("text",))
        if not isinstance(text, str) or not text.strip():
            continue
        if role == "user":
            steps.user()
        messages.append({"id": "%s-%d" % (session_id, len(messages)), "role": role,
                         "text": text.strip(), "timestamp": event.get("timestamp")})
    cap = limit_cap(limit)
    return {"provider": "hermes", "session_id": session_id, **steps.attach(messages[-cap:]),
            "messages": messages[-cap:], "mtime": mtime, "has_more": len(messages) > cap}


def parse_remote_payload(provider, payload_format, payload, limit, session_id="", mtime=0):
    """Parse bytes pulled from a remote host with the same code paths as local files.

    命名格式（hermes-rows 之类整段 JSON）先查 adapter 的 payload_parsers；
    其余一律按行交给 adapter.parse，要不要反转由 adapter 的 remote_reversed 决定
    —— 这几个解析器对行序的要求不一样，写死一个方向必然错一半。
    """
    adapter = adapter_for(provider)
    lines = payload.splitlines()
    if payload_format:
        parser = adapter.payload_parsers.get(payload_format)
        if parser is not None:
            # 命名格式的 parser 也吃行列表：hermes-jsonl 是逐行 JSON，
            # hermes-rows 是整段 JSON 数组（自己再拼回去），契约只有一种。
            return parser(lines, limit, session_id, mtime)
        if payload_format in _special_payload_formats():
            # 别的 provider 专属格式跑到这里来了，说明调用方认错了对象 —— 别硬解析
            raise TranscriptError("no parser for provider %s / format %s"
                                  % (provider, payload_format))
        # 普通格式（jsonl/plain）：按 provider 的默认解析器走，和以前一致
    if adapter.remote_reversed:
        lines = list(reversed(lines))
    return adapter.parse(lines, limit, session_id, mtime)


def _special_payload_formats():
    formats = set()
    for adapter in adapters():
        formats.update(adapter.payload_parsers)
    return formats


def _parse_hermes_rows_payload(lines, limit, session_id, mtime):
    payload = "\n".join(lines)
    try:
        rows = json.loads(payload) if payload.strip() else []
    except ValueError as exc:
        raise TranscriptError("remote message rows are not valid JSON") from exc
    if not isinstance(rows, list):
        raise TranscriptError("remote message rows have an unexpected shape")
    return parse_hermes_rows(rows, limit, session_id, mtime)


register(Adapter(
    "claude", read_claude, parse_claude,
    command_prefixes=("claude",), argv_names=("claude",),
    remote_reversed=True, takes_hint=True, takes_screen=True,
    note="~/.claude/projects/*/*.jsonl，按进程树/screen 里的 session id 定位"))
register(Adapter(
    "codex", read_codex, parse_codex,
    command_prefixes=("codex",), argv_names=("codex",),
    remote_reversed=False, takes_hint=True, takes_screen=False,
    note="~/.codex/sessions/**/rollout-*.jsonl，远端 tail 本来就是 oldest-first"))
register(Adapter(
    "kimi", read_kimi, parse_kimi,
    command_prefixes=("kimi",), argv_names=("kimi",),
    remote_reversed=True, takes_hint=True, takes_screen=False,
    note="~/.kimi/sessions/**/wire.jsonl，解析器吃 newest-first"))
register(Adapter(
    "hermes", read_hermes, parse_hermes_session,
    command_prefixes=("hermes", "python"), argv_names=("hermes",),
    payload_parsers={"hermes-rows": _parse_hermes_rows_payload,
                     "hermes-jsonl": parse_hermes_session},
    remote_reversed=False, takes_title=False, takes_hint=True, takes_screen=False,
    model_source="sqlite",
    note="~/.hermes/state.db（sqlite 优先，单会话 jsonl 兜底）"))

# 老名字保留：外部（tmux_web / 测试 / 远端脚本）还在用
READERS = {adapter.name: adapter.read for adapter in adapters()}
PROVIDERS = tuple(adapter.name for adapter in adapters())
AGENT_NAMES = agent_names()


def read_transcript(provider, cwd, title, limit=200, home=None, hint=None, screen=None, kimi_home=None, history_id=None):
    """Read a provider transcript for one pane.

    Everything provider-specific comes from the adapter: which function reads,
    whether it can use a session-id hint, and where the model name lives.
    """
    try:
        adapter = adapter_for(provider)
    except TranscriptError:
        raise TranscriptError("structured transcript is not supported for this pane")
    home = Path(home) if home is not None else Path.home()
    kwargs = {}
    if provider == "hermes" and history_id:
        kwargs["history_id"] = history_id
    if provider == "kimi" and kimi_home:
        kwargs["kimi_home"] = kimi_home
    if adapter.takes_hint:
        kwargs["hint"] = hint
    if adapter.takes_screen:
        kwargs["screen"] = screen
    args = [home, cwd] + ([title] if adapter.takes_title else []) + [limit]
    data = adapter.read(*args, **kwargs)
    if not data.get("messages"):
        raise TranscriptError("this session has no messages yet")
    if not data.get("model"):
        filled = ""
        primary = data.get("path") or ""
        if primary and provider != "codex":
            filled = tail_model(primary)
        if not filled and adapter.model_source == "sqlite":
            filled = hermes_model(Path(home), data.get("session_id") or "")
        data["model"] = filled
    return data


def hermes_model(home, session_id) -> str:
    """Hermes keeps the model on the session row, not in the messages."""
    if not session_id:
        return ""
    db_path = Path(home) / ".hermes" / "state.db"
    try:
        with sqlite3.connect("file:%s?mode=ro" % db_path, uri=True, timeout=5) as connection:
            row = connection.execute("select model from sessions where id = ?", (session_id,)).fetchone()
    except sqlite3.Error:
        return ""
    return (row[0] or "").strip() if row else ""


def pane_screen(pane, lines=80):
    completed = subprocess.run(
        ["tmux", "capture-pane", "-p", "-J", "-t", pane, "-S", "-%d" % max(20, int(lines))],
        capture_output=True, check=False,
    )
    if completed.returncode != 0:
        return ""
    return ANSI_RE.sub("", completed.stdout.decode(errors="replace"))


def main(argv):
    """CLI used over SSH: read the transcript of a remote pane as JSON."""
    import argparse

    parser = argparse.ArgumentParser(description="Read an agent CLI transcript for a tmux pane")
    parser.add_argument("--pane")
    parser.add_argument("--command")
    parser.add_argument("--cwd")
    parser.add_argument("--title")
    parser.add_argument("--pane-pid")
    parser.add_argument("--limit", type=int, default=200)
    parser.add_argument("--provider")
    args = parser.parse_args(argv)

    command, cwd, title, pane_pid = args.command, args.cwd, args.title, args.pane_pid
    if args.pane:
        try:
            command, cwd, title, pane_pid = _pane_env(args.pane)
        except TranscriptError as exc:
            print(json.dumps({"ok": False, "error": str(exc)}))
            return 1
    provider = args.provider or provider_for_command(command)
    payload = {"ok": False, "provider": provider, "command": command}
    try:
        if provider == "claude":
            hint = resume_session_hint(pane_pid) if pane_pid else None
            payload["transcript"] = read_claude(
                Path.home(), cwd, title, args.limit, hint=hint,
                screen=pane_screen(args.pane) if args.pane else None,
            )
            if not payload["transcript"].get("messages"):
                raise TranscriptError("this session has no messages yet")
        elif provider == "hermes":
            hint = resume_session_hint(pane_pid) if pane_pid else None
            payload["transcript"] = read_hermes(Path.home(), cwd, args.limit, hint=hint)
            if not payload["transcript"].get("messages"):
                raise TranscriptError("this session has no messages yet")
        elif provider is None:
            raise TranscriptError("structured transcript is not supported for this pane")
        else:
            hint = None
            if provider == "codex" and pane_pid:
                hint = codex_live_thread(Path.home(), pane_pid)
                if hint is None:
                    hint = resume_session_hint(pane_pid)
            payload["transcript"] = read_transcript(provider, cwd, title, args.limit, hint=hint)
        payload["ok"] = True
    except (TranscriptError, OSError, ValueError, sqlite3.Error) as exc:
        payload["error"] = str(exc)
    print(json.dumps(payload, ensure_ascii=False))
    return 0 if payload["ok"] else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
