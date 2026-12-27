"""Plugin support for TmuxWeb.

A plugin is a directory under ``plugins/`` with a manifest and a Python module:

    plugins/my-thing/plugin.toml
    plugins/my-thing/plugin.py

The manifest:

    name = "my-thing"          # must match the directory name
    version = "1.0.0"
    api = 1                     # the plugin API this was written against
    entry = "plugin.py"
    description = "one line for /api/plugins"
    default_enabled = false     # true only for first-party plugins

A plugin that provides a harness may declare it so the harness joins
the default-interface catalog (a settings row on Web/iOS, no client
update needed); disabling the plugin removes the row again:

    [harness]
    id = "my-cli"
    label = "My CLI"
    native_label = "原生 TUI"        # optional
    structured_label = "结构化 Chat"  # optional

and the module exposes a class (``PLUGIN`` or ``Plugin``) derived from :class:`Plugin`:

    from plugin_api import Plugin

    class MyThing(Plugin):
        def setup(self, ctx):
            ctx.log.info("hello")
            ctx.on_shutdown(lambda: ctx.log.info("bye"))

            @ctx.app.get("/api/my-thing/ping")
            async def ping(request):
                ctx.require_auth(request)
                return {"pong": ctx.config.get("greeting", "hi")}

Why so narrow: plugins run **in-process** with full access to the app, so they are only loaded when they
are explicitly enabled, a failing plugin is reported (never fatal), and the documented surface is the
:class:`PluginContext` — everything else is an implementation detail that may change.

Enable them with ``TMUX_WEB_PLUGINS``:

* unset/empty  → only plugins that declare ``default_enabled = true`` (first-party)
* ``all``      → every plugin found on disk
* ``a,b``      → exactly those (``-a`` to turn one off, e.g. ``all,-my-thing``)
* ``none``     → nothing
"""

from __future__ import annotations

import importlib.util
import inspect
import json
import logging
import os
import sys
import tomllib
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Iterable

from fastapi import Request      # module level: ``from __future__ import annotations`` makes handlers
                                 # resolve their annotations against this module's globals

API_VERSION = 1

# What a plugin may ask for in its manifest. Only these three are enforced here: everything else a plugin
# can do comes from being *in the same process* as the server, which is why plugins are opt-in.
PERMISSIONS = ("ui", "mcp", "assets")


class PluginError(RuntimeError):
    """A plugin could not be loaded; recorded and reported, never fatal."""


class PluginPermissionError(PluginError):
    """The plugin used something it did not declare in `permissions`."""


# --------------------------------------------------------------------------- context
@dataclass
class PluginServices:
    """The core capabilities a plugin may use. Grows carefully — treat every field as a stable promise."""

    require_auth: Callable[[Any], None]
    plugins_root: str
    data_root: str
    tmux: Any = None
    tmux_error: type[BaseException] = Exception
    remote_hosts: Any = None
    home_store: Any = None
    share_store: Any = None
    relay_log: Any = None
    relay_ask: Callable[..., Any] | None = None
    relay_target: Callable[..., Any] | None = None
    collect_pane_states: Callable[..., Any] | None = None
    resend: Any = None            # BackgroundResend: background Enter retry for a stuck paste
    version: str = ""
    relay_message: Callable[..., Any] | None = None
    translation_worker: Callable[..., Any] | None = None
    # needs_you(pane_id, title, kind, summary): record a finished turn
    # in the needs-you inbox history (unread, not open). Optional.
    needs_you: Callable[..., Any] | None = None


@dataclass
class PluginContext:
    """Everything a plugin is allowed to touch."""

    app: Any                      # the FastAPI application: add routes to it
    name: str
    version: str
    directory: Path
    config: dict[str, Any]
    services: Any                 # PluginServices: the documented core capabilities
    log: logging.Logger
    manager: Any = None           # PluginManager, for registration helpers
    _shutdown: list[Callable[[], None]] = field(default_factory=list)

    # -- convenience ------------------------------------------------------
    def require_auth(self, request) -> None:
        """Raise HTTP 401 unless the request carries a valid session (same check the console uses)."""
        self.services.require_auth(request)

    @property
    def data_dir(self) -> Path:
        """A per-plugin writable directory (created on demand)."""
        target = Path(self.services.data_root) / "plugins" / self.name
        target.mkdir(parents=True, exist_ok=True)
        return target

    # -- registration helpers --------------------------------------------
    def add_mcp_tool(self, name: str, description: str, input_schema: dict | None,
                     handler: Callable[[dict], Any]) -> None:
        """Expose a tool on the /mcp endpoint (visible only while this plugin is enabled)."""
        self.manager.add_tool(self.name, name, description, input_schema or {"type": "object"}, handler)

    def add_sidebar_button(self, label: str, href: str, *, icon: str = "plug", title: str = "") -> None:
        """Add a button to the sidebar of every page (console, board, multi-window)."""
        self.manager.add_button(self.name, label=label, href=href, icon=icon, title=title or label)

    @property
    def static_url(self) -> str:
        """Where this plugin's ``static/`` folder is served: ``/plugin-assets/<name>``."""
        return f"/plugin-assets/{self.name}"

    def on_shutdown(self, callback: Callable[[], None]) -> None:
        self._shutdown.append(callback)

    def run_shutdown(self) -> None:
        for callback in reversed(self._shutdown):
            try:
                callback()
            except Exception:                      # a broken hook must not stop the others
                self.log.exception("plugin %s: shutdown hook failed", self.name)


class Plugin:
    """Subclass this. Only ``setup`` is required."""

    def setup(self, ctx: PluginContext) -> None:      # pragma: no cover - interface
        raise NotImplementedError

    def shutdown(self) -> None:
        pass


# --------------------------------------------------------------------------- manifest
@dataclass
class PluginSpec:
    name: str
    directory: Path
    version: str = "0.0.0"
    api: int = API_VERSION
    entry: str = "plugin.py"
    description: str = ""
    default_enabled: bool = False
    permissions: tuple[str, ...] = ()
    error: str = ""
    display_name: str = ""
    # Optional [harness] table: {id, label, native_label,
    # structured_label}. When present the plugin's harness joins the
    # default-interface catalog (settings rows on every face).
    harness: dict = None

    @property
    def path(self) -> Path:
        return self.directory / self.entry


def read_manifest(directory: Path) -> PluginSpec:
    manifest = directory / "plugin.toml"
    spec = PluginSpec(name=directory.name, directory=directory)
    if not manifest.exists():
        spec.error = "plugin.toml is missing"
        return spec
    try:
        with manifest.open("rb") as handle:
            data = tomllib.load(handle)
    except (OSError, tomllib.TOMLDecodeError) as exc:
        spec.error = f"plugin.toml is unreadable: {exc}"
        return spec
    spec.name = str(data.get("name") or directory.name)
    spec.version = str(data.get("version") or "0.0.0")
    spec.api = int(data.get("api") or API_VERSION)
    spec.entry = str(data.get("entry") or "plugin.py")
    spec.description = str(data.get("description") or "")
    spec.display_name = str(data.get("display_name") or spec.name)
    harness = data.get("harness")
    if isinstance(harness, dict) and harness.get("id"):
        spec.harness = {str(k): str(v) for k, v in harness.items()}
    spec.default_enabled = bool(data.get("default_enabled", False))
    declared = data.get("permissions") or []
    spec.permissions = tuple(str(item) for item in declared) if isinstance(declared, list) else ()
    if spec.name != directory.name:
        spec.error = f"manifest name {spec.name!r} does not match directory {directory.name!r}"
    elif spec.api > API_VERSION:
        spec.error = f"needs plugin API {spec.api}, this build speaks {API_VERSION}"
    elif not spec.path.exists():
        spec.error = f"entry {spec.entry} is missing"
    return spec


def parse_enabled(raw: str | None) -> tuple[set[str], set[str], bool]:
    """Turn ``TMUX_WEB_PLUGINS`` into (explicit on, explicit off, load-all)."""
    text = (raw or "").strip()
    if not text:
        return set(), set(), False
    if text.lower() == "none":
        return set(), {"*"}, False
    on: set[str] = set()
    off: set[str] = set()
    load_all = False
    for token in text.replace(";", ",").split(","):
        item = token.strip()
        if not item:
            continue
        if item.startswith("-"):
            off.add(item[1:].strip())
        elif item.lower() == "all":
            load_all = True
        else:
            on.add(item)
    return on, off, load_all


def _plugin_config(directory: Path, name: str) -> dict[str, Any]:
    """``config.json`` in the plugin folder, with ``TMUX_WEB_PLUGIN_<NAME>_CONFIG`` (JSON) merged on top."""
    config: dict[str, Any] = {}
    path = directory / "config.json"
    if path.exists():
        try:
            loaded = json.loads(path.read_text())
            if isinstance(loaded, dict):
                config.update(loaded)
        except (OSError, ValueError):
            pass
    override = os.environ.get(f"TMUX_WEB_PLUGIN_{name.upper().replace('-', '_')}_CONFIG")
    if override:
        try:
            extra = json.loads(override)
            if isinstance(extra, dict):
                config.update(extra)
        except ValueError:
            pass
    return config


# --------------------------------------------------------------------------- manager
class PluginManager:
    """Finds, loads and reports plugins. One per application."""

    def __init__(self, app, services, *, directory: str | Path | None = None,
                 enabled: str | None = None, logger: logging.Logger | None = None,
                 state_path: str | Path | None = None) -> None:
        self.app = app
        self.services = services
        self.directory = Path(directory) if directory else Path(services.plugins_root)
        self.log = logger or logging.getLogger("tmuxweb.plugins")
        self.enabled_raw = enabled if enabled is not None else os.environ.get("TMUX_WEB_PLUGINS", "")
        self.state_path = Path(state_path) if state_path else None    # None: decisions live in memory only
        self.state: dict[str, bool] = self._read_state()   # what the settings panel decided
        self.specs: list[PluginSpec] = []
        self.loaded: dict[str, Plugin] = {}
        self.contexts: dict[str, PluginContext] = {}
        self.errors: dict[str, str] = {}
        self.paths: dict[str, str] = {}                    # route path -> plugin name
        self.tools: dict[str, dict] = {}                   # mcp tool name -> {owner, description, schema, handler}
        self.buttons: list[dict] = []                      # sidebar buttons contributed by plugins
        self._runner_factories: list = []                  # host -> runner, first registered wins
        self._host_status_providers: list = []             # host_id -> dict, first non-empty wins

    # -- persisted decisions ----------------------------------------------
    def _read_state(self) -> dict[str, bool]:
        if self.state_path is None:
            return {}
        try:
            loaded = json.loads(self.state_path.read_text())
        except (OSError, ValueError):
            return {}
        if not isinstance(loaded, dict):
            return {}
        return {str(k): bool(v) for k, v in loaded.items()}

    def _write_state(self) -> None:
        if self.state_path is None:
            return
        try:
            self.state_path.parent.mkdir(parents=True, exist_ok=True)
            temporary = self.state_path.with_suffix(self.state_path.suffix + ".tmp")
            temporary.write_text(json.dumps(self.state, indent=2, sort_keys=True))
            temporary.chmod(0o600)
            os.replace(temporary, self.state_path)
        except OSError as exc:                             # a read-only checkout still works, just not sticky
            self.log.warning("cannot save plugin state: %s", exc)

    # -- discovery --------------------------------------------------------
    def discover(self) -> list[PluginSpec]:
        found: list[PluginSpec] = []
        if not self.directory.is_dir():
            self.specs = found
            return found
        for child in sorted(self.directory.iterdir()):
            if not child.is_dir() or child.name.startswith((".", "_")):
                continue
            # Older installs can retain the demo directory with bytecode or settings only.
            if child.name == "example" and not (child / "plugin.toml").exists() and not (child / "plugin.py").exists():
                continue
            found.append(read_manifest(child))
        self.specs = found
        return found

    def _wanted(self, spec: PluginSpec) -> bool:
        if spec.name in self.state:            # the settings panel wins over the environment
            return self.state[spec.name]
        on, off, load_all = parse_enabled(self.enabled_raw)
        if "*" in off or spec.name in off:
            return False
        if spec.name in on:
            return True
        if on:                      # an explicit list means exactly those, plus nothing by default
            return False
        return load_all or spec.default_enabled

    # -- loading ----------------------------------------------------------
    def load_all(self) -> None:
        for spec in self.discover():
            if spec.error:
                self.errors[spec.name] = spec.error
                self.log.warning("plugin %s skipped: %s", spec.name, spec.error)
                continue
            if not self._wanted(spec):
                continue
            try:
                self._load(spec)
            except Exception as exc:              # one broken plugin must never take the app down
                self.errors[spec.name] = str(exc)
                self.log.exception("plugin %s failed to load", spec.name)

    def _load(self, spec: PluginSpec) -> None:
        module_name = f"tmuxweb_plugin_{spec.name.replace('-', '_')}"
        module_spec = importlib.util.spec_from_file_location(module_name, spec.path)
        if module_spec is None or module_spec.loader is None:
            raise PluginError(f"cannot import {spec.path}")
        module = importlib.util.module_from_spec(module_spec)
        sys.modules[module_name] = module
        # let the plugin import its own siblings: plugins/<name>/helper.py
        sys.path.insert(0, str(spec.directory))
        try:
            module_spec.loader.exec_module(module)
        finally:
            try:
                sys.path.remove(str(spec.directory))
            except ValueError:
                pass

        factory = getattr(module, "PLUGIN", None)
        if factory is None:
            # a module that does `from plugin_api import Plugin` has the base class in its namespace, so
            # look for a *subclass* rather than picking Plugin itself (which would raise NotImplementedError)
            factory = next((value for value in vars(module).values()
                            if isinstance(value, type) and issubclass(value, Plugin) and value is not Plugin),
                           None)
        if factory is None:
            raise PluginError("no plugin class found (expected PLUGIN or a Plugin subclass)")
        instance = factory() if isinstance(factory, type) else factory
        if not isinstance(instance, Plugin):
            raise PluginError("the plugin class must derive from plugin_api.Plugin")

        context = PluginContext(app=self.app, name=spec.name, version=spec.version,
                                directory=spec.directory, config=_plugin_config(spec.directory, spec.name),
                                services=self.services, log=self.log.getChild(spec.name), manager=self)
        before = {getattr(route, "path", "") for route in self.app.router.routes} if self.app else set()
        instance.setup(context)
        if self.app:
            for route in self.app.router.routes:
                path = getattr(route, "path", "")
                if path and path not in before:
                    self.paths[path] = spec.name
        self.loaded[spec.name] = instance
        self.contexts[spec.name] = context
        self._register_harness(spec)
        self.log.info("plugin %s %s loaded", spec.name, spec.version)

    def _register_harness(self, spec: PluginSpec) -> None:
        if not spec.harness:
            return
        from tmuxweb import interface_modes
        interface_modes.register_harness(
            spec.harness.get("id", ""),
            label=spec.harness.get("label", ""),
            native_label=spec.harness.get("native_label", "原生 TUI"),
            structured_label=spec.harness.get(
                "structured_label", "结构化 Chat"))

    # -- things plugins register -------------------------------------------
    def permissions_of(self, name: str) -> tuple[str, ...]:
        spec = next((item for item in self.specs if item.name == name), None)
        return spec.permissions if spec else ()

    def require_permission(self, owner: str, permission: str) -> None:
        if permission not in self.permissions_of(owner):
            raise PluginPermissionError(
                f"plugin {owner!r} did not declare the {permission!r} permission "
                f"(add permissions = [\"{permission}\"] to plugin.toml)")

    def add_tool(self, owner: str, name: str, description: str, schema: dict, handler: Callable) -> None:
        self.require_permission(owner, "mcp")
        if name in self.tools and self.tools[name]["owner"] != owner:
            raise PluginError(f"mcp tool {name!r} is already provided by {self.tools[name]['owner']}")
        self.tools[name] = {"owner": owner, "description": description, "schema": schema, "handler": handler}

    def add_button(self, owner: str, *, label: str, href: str, icon: str, title: str) -> None:
        self.require_permission(owner, "ui")
        self.buttons = [item for item in self.buttons if not (item["owner"] == owner and item["href"] == href)]
        self.buttons.append({"owner": owner, "label": label, "href": href, "icon": icon, "title": title})

    # -- runners and host status -----------------------------------------
    def register_runner_factory(self, factory) -> None:
        """A plugin offers a ``host -> runner`` factory; the first one wins.

        The core asks ``runner_factory()`` once, after all plugins load, and
        uses the result as ``make_remote_runner`` unless the caller passed an
        explicit ``remote_runner_factory`` (the tests do, so their fake wins).
        """
        self._runner_factories.append(factory)

    def runner_factory(self):
        """The first registered runner factory, or None when nobody offered one."""
        return self._runner_factories[0] if self._runner_factories else None

    def register_host_status(self, provider) -> None:
        """A plugin offers a ``host_id -> dict`` status provider; first non-empty wins."""
        self._host_status_providers.append(provider)

    def host_status(self, host_id: str) -> dict:
        """Live status for one host (agent online/last seen/...), or {} when unknown."""
        for provider in self._host_status_providers:
            try:
                result = provider(host_id)
            except Exception:                              # a broken provider must not break the list
                continue
            if result:
                return dict(result)
        return {}

    def tool_schemas(self) -> list[dict]:
        return [{"name": name, "description": tool["description"], "inputSchema": tool["schema"]}
                for name, tool in self.tools.items() if self.is_enabled(tool["owner"])]

    async def call_tool(self, name: str, arguments: dict) -> Any:
        tool = self.tools.get(name)
        if tool is None:
            raise KeyError(name)
        if not self.is_enabled(tool["owner"]):
            raise PluginError(f"plugin {tool['owner']} is disabled")
        result = tool["handler"](arguments or {})
        if inspect.isawaitable(result):
            result = await result
        return result

    def buttons_for_ui(self) -> list[dict]:
        return [{"plugin": item["owner"], "label": item["label"], "href": item["href"],
                 "icon": item["icon"], "title": item["title"]}
                for item in self.buttons if self.is_enabled(item["owner"])]

    def resolve_static(self, plugin: str, path: str) -> Path:
        """A file inside ``plugins/<name>/static``; refuses anything that escapes it."""
        spec = next((item for item in self.specs if item.name == plugin), None)
        if spec is None:
            raise KeyError(plugin)
        if "assets" not in spec.permissions:
            raise PluginPermissionError(f"plugin {plugin!r} did not declare the 'assets' permission")
        root = (spec.directory / "static").resolve()
        target = (root / path).resolve()
        if root != target and root not in target.parents:
            raise PluginError("path escapes the plugin's static folder")
        if not target.is_file():
            raise FileNotFoundError(path)
        return target

    # -- runtime switching -------------------------------------------------
    def is_enabled(self, name: str) -> bool:
        return name in self.loaded and not self._blocked(name)

    def _blocked(self, name: str) -> bool:
        """Disabled at runtime: the module stays imported, its endpoints answer 404."""
        return self.state.get(name) is False

    def enable(self, name: str) -> dict:
        spec = next((item for item in self.specs if item.name == name), None)
        if spec is None:
            raise KeyError(name)
        if spec.error:
            raise PluginError(spec.error)
        if name not in self.loaded:
            self._load(spec)                 # first time: import + setup now
        else:
            self._register_harness(spec)     # re-enable after disable
        self.state[name] = True
        self.errors.pop(name, None)
        self._write_state()
        self.log.info("plugin %s enabled", name)
        return self.row(name)

    def disable(self, name: str) -> dict:
        if name not in {item.name for item in self.specs}:
            raise KeyError(name)
        spec = next(item for item in self.specs if item.name == name)
        if spec.harness:
            from tmuxweb import interface_modes
            interface_modes.unregister_harness(spec.harness.get("id", ""))
        self.state[name] = False
        self._write_state()
        self.log.info("plugin %s disabled", name)
        return self.row(name)

    def guard(self, path: str) -> bool:
        """False when the request should be answered with 404 (its plugin is switched off)."""
        owner = self.paths.get(path)
        return not (owner and self._blocked(owner))

    # -- reporting --------------------------------------------------------
    def row(self, name: str) -> dict:
        spec = next(item for item in self.specs if item.name == name)
        return {
            "name": spec.name,
            "display_name": spec.display_name or spec.name,
            "version": spec.version,
            "description": spec.description,
            "api": spec.api,
            "enabled": self.is_enabled(spec.name),
            "loaded": spec.name in self.loaded,
            "first_party": spec.default_enabled,
            "error": self.errors.get(spec.name, spec.error),
            "permissions": list(spec.permissions),
            "tools": [name for name, tool in self.tools.items() if tool["owner"] == spec.name],
            "buttons": [item["href"] for item in self.buttons if item["owner"] == spec.name],
        }

    def status(self) -> list[dict]:
        return [self.row(spec.name) for spec in self.specs if spec.name in {item.name for item in self.specs}]

    def shutdown(self) -> None:
        for name, context in list(self.contexts.items()):
            context.run_shutdown()
            plugin = self.loaded.get(name)
            try:
                plugin.shutdown() if plugin else None
            except Exception:
                self.log.exception("plugin %s: shutdown failed", name)


def install_routes(app, manager: PluginManager, require_auth: Callable[[Any], None]) -> None:
    """``GET /api/plugins`` plus the runtime switches, and a guard that 404s a disabled plugin's paths."""
    from fastapi.responses import JSONResponse

    @app.get("/api/plugins")
    async def list_plugins(request: Request):
        require_auth(request)
        return {"api": API_VERSION, "plugins": manager.status(), "buttons": manager.buttons_for_ui()}

    @app.post("/api/plugins/{name}/enable")
    async def enable_plugin(request: Request, name: str):
        require_auth(request)
        try:
            return {"plugin": manager.enable(name)}
        except KeyError:
            return JSONResponse({"detail": f"no plugin named {name}"}, status_code=404)
        except PluginError as exc:
            return JSONResponse({"detail": str(exc)}, status_code=400)

    @app.post("/api/plugins/{name}/disable")
    async def disable_plugin(request: Request, name: str):
        require_auth(request)
        try:
            return {"plugin": manager.disable(name)}
        except KeyError:
            return JSONResponse({"detail": f"no plugin named {name}"}, status_code=404)

    @app.get("/plugin-assets/{plugin}/{path:path}")
    async def plugin_asset(request: Request, plugin: str, path: str):
        require_auth(request)          # plugin assets are part of the console, not a public CDN
        if not manager.is_enabled(plugin):
            return JSONResponse({"detail": "plugin is disabled"}, status_code=404)
        try:
            target = manager.resolve_static(plugin, path)
        except KeyError:
            return JSONResponse({"detail": "no such plugin"}, status_code=404)
        except PluginPermissionError as exc:
            return JSONResponse({"detail": str(exc)}, status_code=403)
        except PluginError as exc:
            return JSONResponse({"detail": str(exc)}, status_code=400)
        except FileNotFoundError:
            return JSONResponse({"detail": "not found"}, status_code=404)
        from fastapi.responses import FileResponse
        return FileResponse(target)

    @app.middleware("http")
    async def plugin_guard(request, call_next):
        # Disabling cannot unmount an already-registered route, so the switch is enforced here: the
        # module stays imported (nothing is re-executed later), its endpoints just stop answering.
        if not manager.guard(request.url.path):
            return JSONResponse({"detail": "plugin is disabled"}, status_code=404)
        return await call_next(request)


# kept for callers written against the old name
install_status_route = install_routes
