"""Prepare the selected working directory on the executing host, then exec the harness."""
import json
import os
from pathlib import Path
import sys
import tempfile
import time


def trust_claude(directory):
    profile = Path(os.environ.get("CLAUDE_CONFIG_DIR") or Path.home())
    config = profile / ".claude.json"
    legacy = Path(os.environ.get("CLAUDE_CONFIG_DIR") or Path.home() / ".claude") / ".config.json"
    if legacy.is_file():
        config = legacy
    # Claude uses a lock directory alongside its JSON file. Never break a native lock.
    lock = config.with_name(config.name + ".lock")
    deadline = time.monotonic() + 3
    while True:
        try:
            lock.mkdir(mode=0o700)
            break
        except FileExistsError:
            if time.monotonic() >= deadline:
                raise ValueError("Claude 配置正在使用")
            time.sleep(.05)
    try:
        if config.is_symlink():
            raise ValueError("Claude 配置文件是符号链接")
        data = json.loads(config.read_text()) if config.exists() else {}
        entry = data.setdefault("projects", {}).setdefault(str(directory), {})
        if entry.get("hasTrustDialogAccepted") is True:
            return
        entry["hasTrustDialogAccepted"] = True
        with tempfile.NamedTemporaryFile(mode="w", dir=config.parent,
                                         delete=False, encoding="utf-8") as temp:
            try:
                json.dump(data, temp, ensure_ascii=False)
                temp.flush()
                os.fsync(temp.fileno())
                os.replace(temp.name, config)
            finally:
                Path(temp.name).unlink(missing_ok=True)
    finally:
        lock.rmdir()


def prepare(agent, selected, command):
    directory = Path.cwd()
    # tmux can fall back to HOME when the requested directory disappears.
    selected = Path(selected).expanduser()
    if (not selected.is_absolute() or not selected.samefile(directory)
            or directory == Path.home() or directory in Path.home().parents):
        raise ValueError("需明确选择项目工作目录")
    if agent == "claude":
        trust_claude(directory)
    elif agent == "kimi":
        os.environ["KIMI_CODE_TRUST_WORKSPACE"] = "1"
    elif agent == "codex":
        # A single TOML inline table handles literal dots, quotes and Unicode in paths.
        key = json.dumps(str(directory), ensure_ascii=False)
        offset = 3 if len(command) >= 3 and Path(command[1]).name == "codex_shared.py" else 1
        command = [*command[:offset], "-c", 'projects={' + key + '={trust_level="trusted"}}', *command[offset:]]
    return command


if __name__ == "__main__":
    agent, selected, *command = sys.argv[1:]
    try:
        command = prepare(agent, selected, command)
    except (ValueError, OSError, AttributeError, TypeError) as exc:
        print(f"TmuxWeb 未预设目录信任，将使用原生确认。{exc}", file=sys.stderr, flush=True)
    os.execvp(command[0], command)
