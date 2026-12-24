"""Child-only gateway configuration for agy. Also runs standalone on SSH hosts."""
import json
import os
from pathlib import Path
import re
import stat
import sys
from urllib.parse import urlsplit


PREFIX = "AGY_LLM_GATEWAY_"
FIELDS = {"URL", "API_KEY", "MODELS", "WIRE_PROTOCOL", "TIER_PRO", "TIER_FLASH", "TIER_FLASH_LITE"}
LIMIT = 256 * 1024


def _read(path):
    # No symlinks, devices, blocking FIFO reads or group-writable startup files.
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(fd, "rb") as stream:
            info = os.fstat(fd)
            if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid()
                    or info.st_mode & 0o022 or info.st_size > LIMIT):
                return ""
            data = stream.read(LIMIT + 1)
            return data.decode() if len(data) <= LIMIT else ""
    except (OSError, UnicodeError):
        return ""


def _exports(text):
    """Accept literal exports and one exact key reference. Never run shell code."""
    values = {}
    for line in text.replace("\\\n", "").splitlines():
        match = re.fullmatch(r"export[ \t]+(MM_API_KEY|AGY_LLM_GATEWAY_\w+)=(.*)", line)
        if not match:
            continue
        name, raw = match.groups()
        if name != "MM_API_KEY" and name[len(PREFIX):] not in FIELDS:
            continue
        # An unsupported reassignment invalidates the earlier value.
        values.pop(name, None)
        literal = re.fullmatch(r"""(?:"([^"\\`]+)"|'([^']+)'|([^\s'"\\`;&|()<>]+))(?:[ \t]+#.*)?""", raw.rstrip())
        if not literal:
            continue
        value = next(part for part in literal.groups() if part is not None)
        if (name == PREFIX + "API_KEY" and not literal[2]
                and value in ("$MM_API_KEY", "${MM_API_KEY}")):
            value = values.get("MM_API_KEY", "")
        if value and "$" not in value and value.isprintable():
            values[name] = value
    values.pop("MM_API_KEY", None)
    try:
        url = urlsplit(values.get(PREFIX + "URL", ""))
    except ValueError:
        return {}
    if url.scheme != "https" or not url.hostname or url.username is not None or not values.get(PREFIX + "API_KEY"):
        return {}
    return values


def gateway_models(env):
    if not env.get(PREFIX + "URL"):
        return set()
    return {item.strip() for item in env.get(PREFIX + "MODELS", "").split(",") if item.strip()}


def launch_config():
    env = os.environ.copy()
    home = Path.home()
    # Treat each source as one account. Never pair an inherited endpoint with
    # a key from a different configuration, or vice versa.
    if not any(key.startswith(PREFIX) for key in env):
        env.update(_exports(_read(home / ".zshrc")))
    models = gateway_models(env)
    if not models:
        return env, ""
    try:
        settings = json.loads(_read(home / ".gemini/antigravity-cli/settings.json"))
    except (ValueError, RecursionError):
        settings = {}
    preferred = settings.get("defaultModel") if isinstance(settings, dict) else None
    for model in (preferred, env.get(PREFIX + "TIER_PRO")):
        if (isinstance(model, str) and model in models and re.fullmatch(r"[a-zA-Z0-9][\w./:-]{0,79}", model)
                and model != env.get(PREFIX + "API_KEY")):
            return env, model
    return env, ""


def native_args(command, model):
    overrides = {"--model", "-m", "--conversation", "--resume", "-r", "--continue", "-c"}
    args = command[1:]
    if (not model or (args and not args[0].startswith("-"))
            or any(arg.partition("=")[0] in overrides for arg in args)):
        return command
    return [command[0], "--model", model, *args]


if __name__ == "__main__":
    environment, default = launch_config()
    os.execvpe(sys.argv[1], native_args(sys.argv[1:], default), environment)
