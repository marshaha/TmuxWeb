"""Fixed CLI inventory and upgrade operations. Also runs via python3 -I - on a host."""
import concurrent.futures
import fcntl
import json
import os
from pathlib import Path
import re
import shutil
import sqlite3
import time
import subprocess
import sys

NAMES = ("codex", "claude", "hermes", "kimi", "opencode", "gemini")
PACKAGES = {"codex": "@openai/codex", "claude": "@anthropic-ai/claude-code",
            "kimi": "@moonshot-ai/kimi-code", "gemini": "@google/gemini-cli", "opencode": "opencode-ai"}
VERSION = re.compile(r"(?<![\w.])v?(\d+\.\d+\.\d+(?:[-+][\w.-]+)?)")


def executable(name):
    directories = [Path.home()/".local/bin", Path.home()/".kimi-code/bin",
                   Path.home()/".opencode/bin", Path("/opt/homebrew/bin"), Path("/usr/local/bin")]
    return shutil.which(name) or next((str(d/name) for d in directories
                                      if (d/name).is_file() and os.access(d/name, os.X_OK)), None)


def output(argv, timeout):
    return subprocess.run(argv, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                          stderr=subprocess.STDOUT, timeout=timeout, text=True, errors="replace",
                          cwd=Path.home(), env=dict(os.environ, CI="1", NO_COLOR="1", GIT_TERMINAL_PROMPT="0"))


def version(path):
    # The managed Hermes launcher can perform installation repair even for
    # --version. A tagged checkout referenced by this wrapper identifies the
    # installation without starting it or fetching anything.
    if Path(path).name == "hermes":
        checkout = Path.home()/".hermes/hermes-agent"
        launcher = str(checkout/".hermes/bin/hermes")
        try:
            with open(path, "rb") as stream:
                wrapper = stream.read(512)
            if launcher.encode() in wrapper and (checkout/".git").exists():
                desc = output(["git", "-C", str(checkout), "describe", "--tags", "--match", "v[0-9]*"], 5)
                found = VERSION.fullmatch(desc.stdout.strip())
                if desc.returncode == 0 and found:
                    return found[1]
        except OSError:
            pass
    proc = output([path, "--version"], 7)
    match = VERSION.search(proc.stdout) if proc.returncode == 0 else None
    return match[1] if match else ""


def updater(name, path):
    real = Path(path).resolve()
    if name == "kimi" and real.is_relative_to(Path.home()/".kimi-code"):
        return [path, "upgrade", "--yes"]
    if name in PACKAGES and "node_modules" in real.parts:
        npm = executable("npm")
        if npm:
            root = output([npm, "root", "-g"], 5)
            if root.returncode == 0 and real.is_relative_to(Path(root.stdout.strip()) / PACKAGES[name]):
                return [npm, "install", "-g", PACKAGES[name]+"@latest"]
        return []
    if name == "codex" and "standalone" in real.parts:
        return [path, "update"]
    if name == "claude" and "claude" in real.parts and "versions" in real.parts:
        return [path, "update"]
    if name == "hermes":
        return [path, "update", "--yes"]
    if name == "opencode":
        return [path, "upgrade"]
    if name == "kimi":
        uv = executable("uv")
        if uv:
            root = output([uv, "tool", "dir"], 5)
            if root.returncode == 0 and real.is_relative_to(Path(root.stdout.strip())/"kimi-cli"):
                return [uv, "tool", "upgrade", "kimi-cli"]
    brew = executable("brew")
    if brew and ("Cellar" in real.parts or "Caskroom" in real.parts):
        package = {"claude":"claude-code","gemini":"gemini-cli"}.get(name, name)
        if package in real.parts:
            return [brew, "upgrade", package]
    return []


def inspect(name):
    path = executable(name)
    if not path:
        return {"name": name, "installed": False}
    try:
        installed = version(path)
        return {"name": name, "installed": True, "version": installed,
                "upgrade": bool(installed and updater(name, path))}
    except (OSError, subprocess.TimeoutExpired):
        return {"name": name, "installed": True, "version": "", "upgrade": False}


def hermes_finished(session):
    """The last unfiltered record must be a completed assistant turn (also sees WAL)."""
    home = Path(os.environ.get("HERMES_HOME") or Path.home()/".hermes")
    try:
        db = sqlite3.connect((home/"state.db").resolve().as_uri()+"?mode=ro", uri=True, timeout=2)
        try:
            row = db.execute("SELECT role, finish_reason, tool_calls, timestamp FROM messages "
                             "WHERE session_id=? AND active=1 ORDER BY id DESC LIMIT 1", (session,)).fetchone()
        finally:
            db.close()
        return bool(row and row[0] == "assistant" and row[1] in ("stop", "end_turn")
                    and row[2] in (None, "", "null", "[]") and 0 < float(row[3]) <= time.time()-30)
    except (sqlite3.Error, OSError, ValueError, TypeError):
        return False


def perform(name="", expected=""):
    if not name:
        with concurrent.futures.ThreadPoolExecutor(max_workers=3) as pool:
            return {"items": list(pool.map(inspect, NAMES))}
    if name not in NAMES or not VERSION.fullmatch(expected):
        raise ValueError("无效的工具或版本")
    state = Path.home()/".local/state/tmuxweb/harness"
    state.mkdir(mode=0o700, parents=True, exist_ok=True)
    with (state/"upgrade.lock").open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise ValueError("主机上已有升级在执行")
        path = executable(name)
        if not path or version(path) != expected:
            raise ValueError("已安装版本发生变化，请刷新")
        cmd = updater(name, path)
        if not cmd:
            raise ValueError("无法确认此安装的升级方式")
        result = output(cmd, 180)
        if result.returncode:
            raise ValueError(f"升级命令退出码 {result.returncode}：" + result.stdout.strip()[-240:])
        current = inspect(name)
        if not current.get("version"):
            raise ValueError("升级命令已结束，但无法验证安装版本")
        return {"previous": expected, "current": current["version"]}


if __name__ == "__main__":
    try:
        if len(sys.argv) == 3 and sys.argv[1] == "hermes-finished":
            print(json.dumps(hermes_finished(sys.argv[2])))
        else:
            print(json.dumps(perform(*sys.argv[1:])))
    except (ValueError, OSError, subprocess.TimeoutExpired) as error:
        print(json.dumps({"error": str(error)}))
