"""Which model an agent pane is running, and how to switch it.

Every agent CLI we support takes the same slash command inside its TUI:

    /model <id>

The native picker accepts the argument-less form. Sources for suggestions vary
by harness: Claude aliases, a Codex host catalog, or configured Hermes endpoints.
"""

# Presets are deliberately short: they are the ids that were current when this
# was written.  "自定义" in the UI covers everything else.
# 值就是各 CLI 自己的 `/model` 参数：claude 认可 opus/sonnet/haiku 这类别名，
# kimi 认的是 /model 菜单里显示的名字（K3、K3-256k、K3.1 Pro …），codex 认模型 id。
# 清单只是几个常用项，"自定义" 覆盖其余；真正权威的是 agent 自己的 /model 菜单。
# All three tables come from the providers/ registry — one place to add a
# harness's models.
from functools import lru_cache
import threading

import providers as _providers

PRESETS = {spec.name: spec.model_presets for spec in _providers.all_specs()}
SWITCH_TEMPLATES = {spec.name: spec.model_switch_template
                    for spec in _providers.all_specs()}
PROVIDER_LABELS = {spec.name: spec.provider_label
                   for spec in _providers.all_specs()}

# How to ask that CLI to switch model. Kimi Code only understands the
# argument-less form: `/model <anything>` answers "Unknown model alias", so we
# open its own picker and let the user choose there. A provider whose
# template takes no {model} is picker-only.
PICKER_ONLY = {name for name, template in SWITCH_TEMPLATES.items()
               if "{model}" not in template}


def provider_label(provider: str, configured: str = "") -> str:
    """Group heading for the picker: the vendor, or the route Hermes is using."""
    configured = (configured or "").strip()
    if configured:
        return configured
    return PROVIDER_LABELS.get((provider or "").lower(), (provider or "").capitalize())


# 内网/Tailscale 的模型网关要绕开 http_proxy。这份后缀表在"本机请求"和
# "在远端机器上跑的那段脚本"里都要用，只写一份，避免两边漂移。
PRIVATE_SUFFIXES = (".local", ".internal", ".lan", ".home.arpa", ".intranet")


def _is_private_host(host: str) -> bool:
    """True when a model endpoint lives on the LAN/tailnet, not the internet.

    ``aff8e08`` fixed the relay probe scripts with ``--noproxy '*'`` because
    an HTTP proxy answers other subnets with 200/502 and the probe then picks
    the wrong address. The same proxy sits in front of every urllib call in
    this file, so a private model gateway gets the same treatment.
    """
    import ipaddress

    host = (host or "").strip().lower().rstrip(".")
    if not host:
        return False
    if host.endswith(PRIVATE_SUFFIXES):
        return True
    try:
        return not ipaddress.ip_address(host).is_global
    except ValueError:
        return False


def _opener_for(url: str):
    """An opener that bypasses the HTTP proxy for private hosts, else None.

    None means "use the default opener" (proxy settings from the environment,
    as before) - public model endpoints keep going through the proxy.
    """
    import urllib.parse
    import urllib.request

    host = urllib.parse.urlparse(url).hostname or ""
    if _is_private_host(host):
        return urllib.request.build_opener(urllib.request.ProxyHandler({}))
    return None


def providers() -> tuple[str, ...]:
    return tuple(PRESETS)


def preset_for(provider: str) -> list[str]:
    return list(PRESETS.get((provider or "").lower(), ()))


def picker_only(provider: str) -> bool:
    return (provider or "").lower() in PICKER_ONLY


def switch_command(provider: str, model: str = "", route: str = "") -> str:
    """The exact line to type into the pane.

    ``route`` is the provider the model belongs to: Hermes keeps several of them
    in one config and needs ``/model <id> --provider <name>`` to cross over.
    """
    provider = (provider or "").lower()
    template = SWITCH_TEMPLATES.get(provider)
    if template is None:
        raise ValueError("this pane is not an agent: cannot switch its model")
    if "{model}" not in template:
        return template            # picker-only providers ignore the argument
    if model == "" and not route:
        return "/model"
    model = (model or "").strip()
    if not model:
        raise ValueError("model is required")
    if len(model) > 80 or any(ch in model for ch in "\r\n\t"):
        raise ValueError("that model id is not usable")
    route = (route or "").strip()
    if route:
        if len(route) > 60 or any(ch in route for ch in "\r\n\t ") or not all(
                ch.isalnum() or ch in "._-/" for ch in route):
            raise ValueError("that provider name is not usable")
        return template.format(model=model) + " --provider " + route
    return template.format(model=model)


def hermes_route(home=None) -> str:
    """`model.provider` from ~/.hermes/config.yaml (the route Hermes is on).

    Read with a regex instead of a YAML parser: the console's venv does not ship
    PyYAML, and we only need the one scalar.
    """
    import os
    import re
    from pathlib import Path

    home = home or os.path.expanduser("~")
    path = Path(home) / ".hermes" / "config.yaml"
    try:
        text = path.read_text(errors="replace")
    except OSError:
        return ""
    inside = False
    for line in text.splitlines():
        if not inside:
            if re.match(r"^model:\s*$", line):
                inside = True
            continue
        if line and not line[0].isspace():
            break                      # 下一个顶层键，model 块结束
        found = re.match(r'^\s+provider:\s*"?([\w./-]+)"?', line)
        if found:
            return found.group(1)
    return ""


def codex_catalog_file(path):
    """Self-contained projection, also executed on SSH and agent hosts."""
    import json
    from pathlib import Path
    try:
        with Path(path).open("rb") as handle:
            raw = handle.read(4 * 1024 * 1024 + 1)
        if len(raw) > 4 * 1024 * 1024:
            return []
        catalog = json.loads(raw)
    except (OSError, ValueError):
        return []
    models = catalog.get("models") if isinstance(catalog, dict) else None
    if not isinstance(models, list):
        return []
    names = []
    for item in models:
        if not isinstance(item, dict) or item.get("visibility") != "list":
            continue
        slug = item.get("slug")
        if isinstance(slug, str) and slug and len(slug) <= 80 and all(c.isprintable() and not c.isspace() for c in slug):
            names.append(slug)
    return list(dict.fromkeys(names))


def codex_catalog(transcript_path, runner=None):
    """Read visible slugs from the catalog next to the session's rollout."""
    import json
    from pathlib import Path
    if not transcript_path:
        return []
    root = next((p.parent for p in Path(transcript_path).parents if p.name == "sessions"), None)
    if root is None or not root.is_absolute():
        return []
    path = root / "models_cache.json"
    if runner is None:
        try:
            stat = path.stat()
        except OSError:
            return []
        return list(_local_catalog(str(path), stat.st_mtime_ns, stat.st_size))
    import inspect
    import shlex
    import time
    host = runner.host.get("id")
    key = (host, str(path))
    lock = _catalog_locks[hash(key) % len(_catalog_locks)]
    with lock:
        with _catalog_cache_lock:
            hit = _catalog_cache.get(key)
        if hit and time.monotonic() < hit[0]:
            return list(hit[1])
        script = inspect.getsource(codex_catalog_file) + "\nimport sys,json\nprint(json.dumps(codex_catalog_file(sys.argv[1])))"
        try:
            result = runner.run("python3 -c " + shlex.quote(script) + " " + shlex.quote(str(path)), timeout=5)
            names = json.loads(result.stdout) if result.returncode == 0 else []
        except (OSError, ValueError, RuntimeError):
            names = []
        if not isinstance(names, list) or not all(isinstance(n, str) for n in names):
            names = []
        with _catalog_cache_lock:
            if len(_catalog_cache) >= 128:
                _catalog_cache.pop(next(iter(_catalog_cache)))
            _catalog_cache[key] = (time.monotonic() + 30, names)
        return list(names)


@lru_cache(maxsize=32)
def _local_catalog(path, mtime_ns, size):
    return tuple(codex_catalog_file(path))


_catalog_cache = {}
_catalog_cache_lock = threading.Lock()
_catalog_locks = [threading.Lock() for _ in range(16)]


def supported(provider: str) -> bool:
    return (provider or "").lower() in SWITCH_TEMPLATES


# ---------------------------------------------------------------- Hermes 的模型清单
#
# Hermes 没有"可选模型"的静态列表：每个 provider 都是一条 OpenAI 兼容的
# /v1/models。下拉要列全，就得去问 provider 本人（`hermes model` 也是这么干的）。

MODELS_CACHE_TTL = 900
_MODELS_CACHE = {}


def provider_map(text: str) -> dict:
    """{provider: {base_url, key_env, ...}} from config.yaml's ``providers:`` block."""
    providers = {}
    lines = text.splitlines()
    index = 0
    while index < len(lines):
        if lines[index].startswith("providers:"):
            index += 1
            current = None
            while index < len(lines):
                line = lines[index]
                if line and not line[0].isspace():
                    break                      # 下一个顶层键
                stripped = line.strip()
                index += 1
                if not stripped or stripped.startswith("#"):
                    continue
                indent = len(line) - len(line.lstrip())
                key, _, value = stripped.partition(":")
                value = value.strip().strip('"').strip("'")
                if indent <= 2:
                    current = key
                    providers.setdefault(current, {})
                elif current:
                    providers[current][key] = value
            break
        index += 1
    return providers


def _key_for(entry: dict, environ=None) -> str:
    import os
    environ = os.environ if environ is None else environ
    name = entry.get("key_env") or ""
    if name and environ.get(name):
        return environ[name]
    if name:
        from pathlib import Path
        home = Path(environ.get("HOME") or "~").expanduser()
        try:
            for line in (home / ".hermes" / ".env").read_text(errors="replace").splitlines():
                if line.startswith(name + "="):
                    return line.split("=", 1)[1].strip().strip('"').strip("'")
        except OSError:
            pass
    return entry.get("api_key", "")


def fetch_models(base_url: str, key: str, timeout: float = 8.0) -> list:
    """Ask an OpenAI-compatible endpoint for its model ids."""
    import json
    import urllib.request

    if not base_url:
        return []
    headers = {"User-Agent": "TmuxWeb/1.0"}   # 有的网关直接 403 掉 python-urllib 的默认 UA
    if key:
        headers["Authorization"] = "Bearer " + key
    request = urllib.request.Request(base_url.rstrip("/") + "/models", headers=headers)
    opener = _opener_for(base_url)
    try:
        if opener is not None:
            with opener.open(request, timeout=timeout) as response:
                payload = json.load(response)
        else:
            with urllib.request.urlopen(request, timeout=timeout) as response:
                payload = json.load(response)
    except Exception:  # noqa: BLE001 - a dead provider must not break the picker
        return []
    items = payload.get("data") if isinstance(payload, dict) else None
    if not isinstance(items, list):
        return []
    names = []
    for item in items:
        name = (item or {}).get("id") if isinstance(item, dict) else None
        if isinstance(name, str) and name.strip():
            names.append(name.strip())
    return names


def hermes_models(home=None, runner=None, route: str = "", ttl: int = MODELS_CACHE_TTL) -> list:
    """Models behind the provider Hermes is currently pointed at (cached)."""
    import time

    home = home or ""
    if runner is None:
        cache_key = ("local", route)
    else:
        host = getattr(runner, "host_id", None) or getattr(runner, "host", {}).get("id") \
            or getattr(runner, "address", "") or str(id(runner))
        cache_key = (host, route)
    cached = _MODELS_CACHE.get(cache_key)
    now = time.time()
    if cached and now - cached[0] < ttl:
        return cached[1]
    if runner is not None:
        names = _remote_models(runner, route)
    else:
        from pathlib import Path
        base = Path(home or "~").expanduser()
        try:
            text = (base / ".hermes" / "config.yaml").read_text(errors="replace")
        except OSError:
            text = ""
        providers = provider_map(text)
        route = route or hermes_route(str(base))
        entry = providers.get(route, {})
        try:
            names = fetch_models(entry.get("base_url", ""), _key_for(entry))
        except Exception:  # noqa: BLE001 - a broken provider must not break the picker
            names = []
    if names:
        _MODELS_CACHE[cache_key] = (now, names)
    return names


REMOTE_MODELS_SCRIPT = r"""
python3 - <<'PYX'
import ipaddress, json, os, re, sys, urllib.parse, urllib.request

def direct_open(url, headers):
    # 内网模型网关直连，不走环境里的 HTTP 代理（代理会把别的网段答成 200/502）。
    host = (urllib.parse.urlparse(url).hostname or "").lower().rstrip(".")
    private = host.endswith((__PRIVATE_SUFFIXES__))
    if not private:
        try:
            private = not ipaddress.ip_address(host).is_global
        except ValueError:
            private = False
    request = urllib.request.Request(url, headers=headers)
    if private:
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        return opener.open(request, timeout=8)
    return urllib.request.urlopen(request, timeout=8)

def block(text, key):
    out, inside = [], False
    for line in text.splitlines():
        if not inside:
            if re.match(r"^%s:\s*$" % key, line):
                inside = True
            continue
        if line and not line[0].isspace():
            break
        out.append(line)
    return out

home = os.path.expanduser("~")
try:
    cfg = open(os.path.join(home, ".hermes", "config.yaml"), errors="replace").read()
except OSError:
    sys.exit(0)

route = os.environ.get("TMUXWEB_ROUTE", "").strip()
providers, current = {}, ""

# model.provider（命令行 --provider 已经在调用前给了就优先，config 只是默认值）
if not route:
    for line in block(cfg, "model"):
        m = re.match(r'\s+provider:\s*"?([\w./-]+)"?', line)
        if m:
            route = m.group(1)
            break

# providers.<route>.{base_url,key_env}
lines = cfg.splitlines()
inside, current = False, ""
for line in lines:
    if not inside:
        if line.startswith("providers:"):
            inside = True
        continue
    if line and not line[0].isspace():
        break
    stripped = line.strip()
    if not stripped or stripped.startswith("#"):
        continue
    indent = len(line) - len(line.lstrip())
    key, _, value = stripped.partition(":")
    value = value.strip().strip('"').strip("'")
    if indent <= 2:
        current = key
        providers.setdefault(current, {})
    elif current:
        providers[current][key] = value

def key_for(entry):
    name = entry.get("key_env", "")
    key = os.environ.get(name, "") if name else ""
    if not key and name:
        try:
            for line in open(os.path.join(home, ".hermes", ".env"), errors="replace"):
                if line.startswith(name + "="):
                    key = line.split("=", 1)[1].strip().strip('"').strip("'")
                    break
        except OSError:
            pass
    return key


order = []
for name in ([route] if route else []) + list(providers):
    if name and name in providers and name not in order:
        order.append(name)

for name in order:
    entry = providers.get(name) or {}
    base_url = entry.get("base_url", "")
    if not base_url:
        continue
    headers = {"User-Agent": "TmuxWeb/1.0"}   # 默认 urllib UA 会被部分网关 403
    key = key_for(entry)
    if key:
        headers["Authorization"] = "Bearer " + key
    try:
        with direct_open(base_url.rstrip("/") + "/models", headers) as response:
            payload = json.load(response)
    except Exception:
        continue
    names = [(item or {}).get("id") if isinstance(item, dict) else None
             for item in (payload.get("data") or [])]
    for model in names:
        if model:
            print("%s<::>%s" % (name, model))
PYX
"""

# 后缀表只写一份：脚本里的 __PRIVATE_SUFFIXES__ 用同一份常量填进去
REMOTE_MODELS_SCRIPT = REMOTE_MODELS_SCRIPT.replace(
    "__PRIVATE_SUFFIXES__", ", ".join(repr(suffix) for suffix in PRIVATE_SUFFIXES))


def hermes_groups(home=None, runner=None, route: str = "", ttl: int = MODELS_CACHE_TTL) -> list:
    """[{provider, models}] for every provider in config.yaml (current route first)."""
    import time
    host = ((getattr(runner, "host", {}) or {}).get("id") or getattr(runner, "host_id", None)
            or getattr(runner, "address", "") or id(runner)) if runner else str(home or "local")
    cache_key = (host, "__all__", route)
    with _catalog_locks[hash(cache_key) % len(_catalog_locks)]:
        cached = _MODELS_CACHE.get(cache_key)
        if cached and time.monotonic() - cached[0] < (ttl if cached[1] else min(ttl, 5)):
            return cached[1]
        groups = _load_hermes_groups(home, runner, route)
        with _catalog_cache_lock:
            if len(_MODELS_CACHE) >= 256 and cache_key not in _MODELS_CACHE:
                _MODELS_CACHE.pop(next(iter(_MODELS_CACHE)), None)
            _MODELS_CACHE[cache_key] = (time.monotonic(), groups)
        return groups


def _load_hermes_groups(home, runner, route):
    groups = []
    if runner is not None:
        for line in _remote_group_lines(runner, route):
            name, _, model = line.partition("<::>")
            if not model:
                continue
            if not groups or groups[-1]["provider"] != name:
                groups.append({"provider": name, "models": []})
            groups[-1]["models"].append(model)
    else:
        from concurrent.futures import ThreadPoolExecutor
        from pathlib import Path

        base = Path(home or "~").expanduser()
        try:
            text = (base / ".hermes" / "config.yaml").read_text(errors="replace")
        except OSError:
            text = ""
        providers = provider_map(text)
        order = ([route] if route else []) + [name for name in providers if name != route]
        order = [name for name in order if name in providers]

        def load(name):
            entry = providers.get(name) or {}
            try:
                return name, fetch_models(entry.get("base_url", ""), _key_for(entry))
            except Exception:  # noqa: BLE001 - one dead provider must not hide the rest
                return name, []

        if order:
            with ThreadPoolExecutor(max_workers=min(6, len(order))) as pool:
                for name, models in pool.map(load, order):
                    if models:
                        groups.append({"provider": name, "models": models})
    return groups


def _remote_group_lines(runner, route: str = "") -> list:
    script = REMOTE_MODELS_SCRIPT.lstrip("\n")
    command = script
    if route:
        command = "TMUXWEB_ROUTE='%s' " % route.replace("'", "") + script
    try:
        result = runner.run(command, timeout=45)
    except Exception:  # noqa: BLE001 - remote listing is a nicety, never a blocker
        return []
    output = getattr(result, "stdout", b"") or b""
    if isinstance(output, bytes):
        output = output.decode("utf-8", "replace")
    return [line.strip() for line in output.splitlines() if "<::>" in line]


def _remote_models(runner, route: str = "") -> list:
    # 注意 lstrip：脚本常量以换行开头，直接拼前缀会让 `VAR=x` 单独成行（不生效）
    script = REMOTE_MODELS_SCRIPT.lstrip("\n")
    command = script
    if route:
        command = "TMUXWEB_ROUTE='%s' " % route.replace("'", "") + script
    try:
        result = runner.run(command, timeout=25)
    except Exception:  # noqa: BLE001 - remote listing is a nicety, never a blocker
        return []
    output = getattr(result, "stdout", b"") or b""
    if isinstance(output, bytes):
        output = output.decode("utf-8", "replace")
    models = []
    for line in output.splitlines():
        name, _, model = line.partition("<::>")
        if model.strip():
            models.append(model.strip())
    return models
