"""Read installed skill manifest metadata on the pane's host (stdlib only)."""
import ast
import itertools
import shutil
import json
import os
from pathlib import Path
import re
import stat
import sys


PROVIDERS = ("codex", "claude", "hermes", "kimi")
NAME = re.compile(r"[\w][\w.-]{0,95}")


def roots(provider, cwd, profile_home=None):
    home = Path.home()

    def profile(variable, default):
        if profile_home:
            return Path(profile_home)/default/"skills"
        return Path(os.environ.get(variable) or home / default) / "skills"

    project = Path(cwd) if cwd and Path(cwd).is_absolute() else None
    parents = []
    if project and project.is_dir():
        for directory in (project, *project.parents):
            if directory == home or directory == directory.parent:
                break
            parents.append(directory)
            if (directory / ".git").exists():
                break
        if parents and not (parents[-1] / ".git").exists():
            parents = [project]

    if provider == "codex":
        installed = profile("CODEX_HOME", ".codex")
        return [p / ".agents/skills" for p in parents] + [home / ".agents/skills", installed, installed / ".system"]
    if provider == "claude":
        return [p / ".claude/skills" for p in parents] + [profile("CLAUDE_CONFIG_DIR", ".claude")]
    if provider == "kimi":
        return ([parents[-1] / sub for sub in (".kimi-code/skills", ".agents/skills")] if parents else []) + [
            profile("KIMI_CODE_HOME", ".kimi-code"), home / ".agents/skills"]
    if provider == "hermes":
        # Hermes controls project-skill trust separately from filesystem visibility.
        return [profile("HERMES_HOME", ".hermes")]
    return []


def manifest_fields(path):
    # A manifest can be provided by an untrusted checkout. Never block on a FIFO
    # or follow a manifest symlink to a different file.
    fd = os.open(path, os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW)
    with os.fdopen(fd, "rb") as stream:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            return None
        lines = stream.read(8192).decode("utf-8-sig", "replace").splitlines()
    fields = {}
    if lines and lines[0].strip() == "---":
        for line in lines[1:]:
            if line.strip() == "---":
                return fields
            key, sep, value = line.partition(":")
            if sep and key in ("name", "description", "user-invocable", "type"):
                fields[key] = value.partition(" #")[0].strip().strip("\"'")
        return None
    return fields


def catalog(provider, cwd, profile_home=None):
    found = {}
    visited = set()
    budget = 4096

    def walk(folder, depth):
        nonlocal budget
        if budget <= 0 or len(found) >= 512:
            return
        try:
            identity = folder.stat()
            inode = (identity.st_dev, identity.st_ino)
            if inode in visited:
                return
            visited.add(inode)
            with os.scandir(folder) as entries:
                children = sorted(itertools.islice(entries, budget), key=lambda e: e.name)
            budget -= len(children)
        except OSError:
            return
        for entry in children:
            if entry.name.startswith(".") or len(found) >= 512:
                continue
            path = Path(entry.path)
            try:
                if entry.is_dir():
                    manifest = path / "SKILL.md"
                    if not manifest.is_file():
                        if depth and not entry.is_symlink():
                            walk(path, depth - 1)
                        continue
                    fallback = path.name
                elif provider == "kimi" and path.suffix == ".md":
                    manifest, fallback = path, path.stem
                else:
                    continue
                fields = manifest_fields(manifest)
            except OSError:
                continue
            if fields is None or fields.get("user-invocable", "").lower() == "false":
                continue
            if provider == "kimi" and fields.get("type", "prompt") not in ("prompt", "inline", "flow"):
                continue
            if provider in ("codex", "kimi") and manifest.name == "SKILL.md" and not (
                fields.get("name") and fields.get("description")
            ):
                continue
            name = fields.get("name", fallback)
            if NAME.fullmatch(name):
                found.setdefault(name, None)

    for folder in roots(provider, cwd, profile_home):
        walk(folder, 4 if provider == "hermes" else 0)
    return sorted(found, key=str.casefold)


# Static entries are common CLI commands; a readable Hermes installation supersedes them.
COMMON_COMMANDS = {
    "hermes": "help model reload-mcp skills new clear history retry undo compress usage status",
    "claude": "help model effort context compact clear status usage memory init mcp agents tasks plan diff review permissions resume skills",
    "kimi": "help version changelog model editor theme feedback login logout export import task compact",
    "codex": "model permissions status diff review compact new resume fork init mcp skills plan",
}


def hermes_commands(path):
    # Parse the registry as data. Never import or launch the harness to complete a draft.
    with path.open("rb") as stream:
        raw = stream.read(512 * 1024 + 1)
    if len(raw) > 512 * 1024:
        return []
    for stmt in ast.parse(raw).body:
        targets = stmt.targets if isinstance(stmt, ast.Assign) else [stmt.target] if isinstance(stmt, ast.AnnAssign) else []
        if not any(isinstance(t, ast.Name) and t.id == "COMMAND_REGISTRY" for t in targets):
            continue
        if not isinstance(stmt.value, (ast.List, ast.Tuple)):
            continue
        names = []
        for call in stmt.value.elts:
            if not isinstance(call, ast.Call) or not isinstance(call.func, ast.Name) or call.func.id != "CommandDef":
                continue
            kwargs = {kw.arg: kw.value for kw in call.keywords}
            if getattr(kwargs.get("gateway_only"), "value", False):
                continue
            name = call.args[0] if call.args else kwargs.get("name")
            aliases = getattr(kwargs.get("aliases"), "elts", [])
            for item in [name, *aliases]:
                text = getattr(item, "value", None)
                if isinstance(text, str) and NAME.fullmatch(text):
                    names.append(text)
        return sorted(set(names))
    return []


def command_names(provider):
    if provider == "hermes":
        home = Path.home()
        roots = [Path(os.environ.get("HERMES_HOME") or home / ".hermes") / "hermes-agent",
                 home / ".hermes/hermes-agent", home / "hermes-agent", home / "workspace/hermes-agent"]
        for prefix in dict.fromkeys([Path(sys.base_prefix), Path("/usr/local"), Path("/usr")]):
            roots.extend([prefix / "lib/hermes-agent", prefix / "share/hermes-agent"])
        binary = shutil.which("hermes")
        if binary:
            roots.extend(Path(binary).resolve().parents[:4])
        for root in dict.fromkeys(roots):
            path = root / "hermes_cli/commands.py"
            try:
                if path.is_file():
                    names = hermes_commands(path)
                    if names:
                        return names
            except (OSError, ValueError, SyntaxError, RecursionError):
                continue
    return COMMON_COMMANDS.get(provider, "").split()


def suggestions(provider, cwd, profile_home=None):
    return {"provider": provider, "skills": catalog(provider, cwd, profile_home), "commands": command_names(provider)}


if __name__ == "__main__":
    print(json.dumps(suggestions(*sys.argv[1:]), ensure_ascii=False))
