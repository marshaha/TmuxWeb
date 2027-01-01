"""Node-owned bot homes. Only opaque, server-validated IDs participate in paths."""
import ctypes
import fcntl
import hashlib
import json
import os
import re
import secrets
import shutil
import stat
import tempfile
import unicodedata
from contextlib import ExitStack, contextmanager
from pathlib import Path

from tmuxweb import bot_defaults

PROFILES = {
    "claude": ("CLAUDE_CONFIG_DIR", ".claude"),
    "codex": ("CODEX_HOME", ".codex"),
    "hermes": ("HERMES_HOME", ".hermes"),
    "kimi": ("KIMI_CODE_HOME", ".kimi-code"),
}
ID = re.compile(r"[0-9a-f]{24}")


def root():
    return Path(os.environ.get("TMUXWEB_BOTS_DIR") or Path.home()/".local/share/tmuxweb/bots").expanduser().absolute()


def directory(ident):
    if not isinstance(ident, str) or not ID.fullmatch(ident):
        raise ValueError("Bot 编号无效")
    return root() / ident


def get(ident):
    path = directory(ident)
    if path.is_symlink() or not path.is_dir():
        raise ValueError("Bot 不存在")
    flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
    with os.fdopen(os.open(path/"bot.json", flags), "rb") as manifest:
        if not stat.S_ISREG(os.fstat(manifest.fileno()).st_mode):
            raise ValueError("Bot 配置无效")
        raw = manifest.read(4097)
    if len(raw) > 4096:
        raise ValueError("Bot 配置过大")
    record = json.loads(raw)
    if not isinstance(record, dict) or record.get("id") != ident:
        raise ValueError("Bot 配置无效")
    agent, name = record.get("agent"), record.get("name")
    if not isinstance(agent, str) or agent not in PROFILES or not isinstance(name, str) or not (
            name.isprintable() and 0 < len(name) <= 64):
        raise ValueError("Bot 名称或 harness 无效")
    bot = {"id": ident, "name": name, "agent": agent}
    if record.get("node_account") is True:
        bot["node_account"] = True
    if agent == "hermes":
        for key in ("inherit_skills", "inherit_mcp"):
            if isinstance(record.get(key), bool):
                bot[key] = record[key]
    return bot


def share_instance(ident):
    # Bot names determine IDs. Bind links to this manifest, including for legacy Bots.
    info = (directory(ident) / "bot.json").stat(follow_symlinks=False)
    return hashlib.sha256(f"{info.st_dev}:{info.st_ino}:{info.st_ctime_ns}".encode()).hexdigest()


def check_instance(ident, expected):
    if expected and share_instance(ident) != expected:
        raise DocumentConflict("原 Bot 已变更")


def listing():
    base = root()
    if not base.is_dir():
        return []
    bots = []
    for path in base.iterdir():
        if not ID.fullmatch(path.name):
            continue
        try:
            bots.append(dict(get(path.name), home=str(path)))
        except (OSError, ValueError):
            # A removed or damaged profile must not hide the other bots or the host's agents.
            continue
    return sorted(bots, key=lambda item: item["name"].casefold())


def profile_id(name):
    canonical = unicodedata.normalize("NFC", name.strip()).casefold()
    return hashlib.sha256(canonical.encode()).hexdigest()[:24]


def create(name, agent, inherit_skills=True, inherit_mcp=True):
    name = unicodedata.normalize("NFC", name.strip())
    if not 1 <= len(name) <= 64 or not name.isprintable() or agent not in PROFILES:
        raise ValueError("请填写 Bot 名称并选择已安装的 harness")
    ident = profile_id(name)
    path = directory(ident)
    def existing_bot():
        existing = get(ident)
        if existing["agent"] != agent:
            raise ValueError("同名 Bot 已绑定其他 harness")
        if agent == "hermes" and any(key in existing and existing[key] != value for key, value in (
                ("inherit_skills", inherit_skills), ("inherit_mcp", inherit_mcp))):
            raise ValueError("同名 Bot 已使用其他工具继承选项，请选择已有 Bot 或更换名称")
        return existing

    if path.exists():
        return existing_bot()
    record = {"id": ident, "name": name, "agent": agent, "node_account": True}
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    # Publish only fully initialized homes. Concurrent creates can reuse the winner.
    with tempfile.TemporaryDirectory(dir=path.parent, prefix=".create-") as tmp, ExitStack() as unpublished:
        stage = Path(tmp)/"home"
        stage.mkdir(mode=0o700)
        (stage/"chats").mkdir(mode=0o700)
        profile = stage / PROFILES[agent][1]
        if agent == "hermes":
            _, profiles = _hermes_paths()
            profiles.mkdir(parents=True, exist_ok=True, mode=0o700)
            native = Path(tempfile.mkdtemp(prefix=f"tmuxweb-{ident}-", dir=profiles))
            unpublished.callback(shutil.rmtree, native)
            profile.symlink_to(native, target_is_directory=True)
        else:
            profile.mkdir(mode=0o700)
        memory = path / "MEMORY.md"
        (stage/"SOUL.md").write_text(
            f"# {name}\n\n在这里描述{name}的用途、说话方式，以及它绝不能做的事。\n\n"
            f"开始新对话时读取 {path / 'USER.md'} 中的用户偏好和 {memory}，将需要在本 Bot 的其他 Chat 使用的约定记入该文件。\n",
            encoding="utf-8",
        )
        if agent == "hermes":
            (profile/"memories").mkdir()
            (profile/"memories/MEMORY.md").touch()
            (profile/"memories/USER.md").touch()
            (stage/"USER.md").symlink_to(".hermes/memories/USER.md")
            (stage/"MEMORY.md").symlink_to(".hermes/memories/MEMORY.md")
            # Native editors that atomically replace SOUL.md keep the canonical file visible.
            (stage/"SOUL.md").rename(profile/"SOUL.md")
            (stage/"SOUL.md").symlink_to(".hermes/SOUL.md")
        else:
            (stage/"MEMORY.md").write_text("", encoding="utf-8")
            (stage/"USER.md").touch()
            instructions = "CLAUDE.md" if agent == "claude" else "AGENTS.md"
            (profile/instructions).symlink_to("../SOUL.md")
        key, folder = PROFILES[agent]
        if agent == "hermes":
            folder += os.environ.get("HERMES_DATA_DIR_SUFFIX", "")
        default = Path.home() / folder
        source = Path(os.environ.get(key) or default).expanduser()
        bot_defaults.seed(agent, source, profile)
        if agent == "hermes":
            bot_defaults.inherit_tools(source, profile, inherit_skills, inherit_mcp)
            record.update(inherit_skills=inherit_skills, inherit_mcp=inherit_mcp)
        (stage/"bot.json").write_text(json.dumps(record, ensure_ascii=False), encoding="utf-8")
        try:
            stage.rename(path)
            unpublished.pop_all()
        except OSError:
            if not path.is_dir():
                raise
            return existing_bot()
    return record


def chat_path(bot_id, chat_id):
    if not ID.fullmatch(chat_id):
        raise ValueError("Chat 编号无效")
    return directory(bot_id)/"chats"/chat_id


def reserve_chat(bot, chat_id=""):
    chat_id = chat_id or secrets.token_hex(12)
    path = chat_path(bot["id"], chat_id)
    if path.parent.is_symlink() or not path.parent.is_dir():
        raise ValueError("Bot 的 chats 目录无效")
    path.mkdir(mode=0o700)
    return path


def conversation_title(messages):
    """A short topic from a human turn, without TUI output, relay envelopes or tool results."""
    for msg in reversed(messages):
        text = msg.get("text")
        if msg.get("role") != "user" or not isinstance(text, str):
            continue
        line = next((s.strip() for s in text.splitlines() if s.strip()), "")
        if not line or line.startswith(("/", "<", "[TMUXWEB", "[TmuxWeb", "TMUXWEB_", "# AGENTS.md")):
            continue
        title = " ".join("".join(c for c in line if c.isprintable() or c.isspace()).split())
        if len(title) >= 4 and title.casefold() not in ("continue", "继续执行", "go ahead", "thanks"):
            return title if len(title) <= 36 else title[:35] + "…"
    return ""


def binding(pane):
    """A tmux pane option survives cwd changes and service restarts."""
    token = pane.get("bot_chat") or ""
    if not token:
        return None
    bot, sep, chat = token.partition("/")
    if not sep:
        raise ValueError("Bot Chat 标识无效")
    path = chat_path(bot, chat)
    if path.is_symlink() or path.parent.is_symlink() or not path.is_dir():
        raise ValueError("原 Bot Chat 目录不可用")
    return get(bot), path


def sleep_profile(pane, provider):
    """Resolve an existing profile without creating, migrating or reconfiguring it."""
    bound = binding(pane)
    folder = PROFILES[provider][1]
    if not bound:
        return Path.home() / folder
    bot, chat = bound
    if bot["agent"] != provider or str(chat.resolve()) != pane.get("path"):
        raise ValueError("Bot 与当前目录不匹配")
    base = directory(bot["id"])
    path = base / folder
    if provider == "hermes" and path.is_symlink():
        return _native_profile(base, _hermes_paths()[1])
    if path.is_symlink() or not path.is_dir():
        raise ValueError("Bot 数据目录不可用")
    return path


def _hermes_paths():
    source = Path(os.environ.get("HERMES_HOME") or
                  Path.home() / (".hermes" + os.environ.get("HERMES_DATA_DIR_SUFFIX", ""))).expanduser()
    if not source.is_absolute():
        raise ValueError("主机 Hermes 数据目录需要绝对路径")
    owner = source.parent.parent if source.parent.name == "profiles" else source
    return source, (owner / "profiles").resolve()


def _native_profile(base, profiles):
    """Only follow our Bot-to-profile link, never another bot's or a substituted directory."""
    path = (base / ".hermes").readlink()
    if (path.parent != profiles or not re.fullmatch("tmuxweb-" + base.name + r"-[a-z0-9_]{8,16}", path.name)
            or path.is_symlink() or not path.is_dir()):
        raise ValueError("Hermes profile 名称已被其他目录使用")
    return path


@contextmanager
def _reserve_hermes_home(target):
    """Hold Hermes' runtime lock across moves of its physical home and database."""
    lock_path = target / "gateway.lock"
    fd = os.open(lock_path, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600)
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_nlink != 1:
            raise ValueError("Hermes gateway 锁文件无效")
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            yield False
            return
        if not os.path.samestat(info, lock_path.lstat()):
            raise ValueError("Hermes gateway 锁已变更，请重试")
        yield True
    finally:
        os.close(fd)


def _exchange_hermes_profile(target, profiles):
    if target.stat().st_dev != profiles.stat().st_dev:
        raise ValueError("旧 Hermes Bot 与原生 profiles 不在同一文件系统，请停用该 Bot 后迁移数据")
    native = profiles / ("tmuxweb-" + target.parent.name + "-" + secrets.token_hex(6))
    exchange = getattr(ctypes.CDLL(None, use_errno=True), "renameat2", None)
    if exchange is None:
        raise ValueError("此系统无法原子迁移旧 Hermes profile")
    native.symlink_to(native, target_is_directory=True)
    if exchange(-100, os.fsencode(target), -100, os.fsencode(native), 2) != 0:  # RENAME_EXCHANGE
        code = ctypes.get_errno()
        native.unlink()
        raise OSError(code, os.strerror(code))
    return native


def _pin_legacy_alias(legacy, expected, destination):
    if legacy.is_symlink() and legacy.readlink() == expected:
        with tempfile.TemporaryDirectory(dir=legacy.parent) as tmp:
            replacement = Path(tmp) / "link"
            replacement.symlink_to(destination, target_is_directory=True)
            replacement.replace(legacy)


def hermes_profile(base):
    """Return the physical Bot home, deferring migration while a gateway owns it."""
    if base != directory(base.name) or base.is_symlink() or not base.is_dir():
        raise ValueError("Hermes Bot 配置目录无效")
    source, profiles = _hermes_paths()
    profiles.mkdir(parents=True, exist_ok=True, mode=0o700)
    target = base / ".hermes"
    legacy = profiles / ("tmuxweb-" + base.name)
    # Separate from the launch lock: launch, resume and interaction helpers all enter here.
    with (base / "bot.json").open("rb") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        if target.is_symlink():
            native = _native_profile(base, profiles)
        else:
            if not target.is_dir():
                raise ValueError("Hermes Bot 配置目录无效")
            if os.path.lexists(legacy) and (not legacy.is_symlink() or legacy.readlink() != target):
                raise ValueError("Hermes profile 名称已被其他目录使用")
            if (profiles / ".deleted" / legacy.name).exists():
                raise ValueError("此 Bot 的 Hermes profile 已标记删除")
            with _reserve_hermes_home(target) as reserved:
                native = _exchange_hermes_profile(target, profiles) if reserved else target
        if native != target:
            if (profiles / ".deleted" / native.name).exists():
                raise ValueError("此 Bot 的 Hermes profile 已标记删除")
            _pin_legacy_alias(legacy, target, native)
        bot_defaults.inherit_missing_hermes(source, native)
    return native


def environment(bot):
    key, folder = PROFILES[bot["agent"]]
    base = directory(bot["id"])
    profile = hermes_profile(base) if bot["agent"] == "hermes" else base / folder
    env = {key: str(profile)}
    if bot["agent"] == "claude" and bot.get("node_account"):
        # Claude uses the empty override for the ordinary OS keychain service;
        # spelling ~/.claude explicitly selects a different keychain identifier.
        env["CLAUDE_SECURESTORAGE_CONFIG_DIR"] = os.environ.get(
            "CLAUDE_SECURESTORAGE_CONFIG_DIR", os.environ.get("CLAUDE_CONFIG_DIR", ""))
    return env


def status_options(pane):
    token = pane.get("bot_chat") or ""
    if not token or pane.get("host_id") not in (None, "localhost"):
        return {}
    return {"home":directory(token.partition("/")[0])}


@contextmanager
def _locked_home(base):
    fd = os.open(base, os.O_DIRECTORY | os.O_RDONLY | os.O_NOFOLLOW)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        if not os.path.samestat(os.fstat(fd), base.stat()):
            raise ValueError("Bot 已变更，请刷新列表")
        yield
    finally:
        os.close(fd)


def live_chats(backend, ident):
    try:
        panes = backend.list_panes()
    except RuntimeError as exc:
        detail = str(exc)
        if "no server running" in detail or ("error connecting to " in detail and "No such file or directory" in detail):
            return []
        raise
    return [p for p in panes if (p.get("bot_chat") or "").startswith(ident + "/")]


class BotInUse(ValueError):
    pass


def archive(backend, ident):
    base = directory(ident)
    with _locked_home(base), ExitStack() as locks:
        bot = get(ident)
        if live_chats(backend, ident):
            raise BotInUse("请先关闭这个 Bot 的所有 Chat，再删除 Bot")
        archived = base.with_name(".deleted-" + ident + "-" + secrets.token_hex(8))
        if bot["agent"] == "hermes":
            # A gateway can keep serving this Bot after its last pane closes.
            # Serialize against profile migration before deciding which directory moves.
            profile_lock = locks.enter_context((base / "bot.json").open("rb"))
            fcntl.flock(profile_lock, fcntl.LOCK_EX)
            target = base / ".hermes"
            if not target.is_symlink() and not locks.enter_context(_reserve_hermes_home(target)):
                raise BotInUse("Hermes gateway 仍在使用这个 Bot 的数据库，请先停止该 Bot 的 gateway 再删除")
            _, profiles = _hermes_paths()
            legacy = profiles / ("tmuxweb-" + ident)
            _pin_legacy_alias(legacy, base / ".hermes", archived / ".hermes")
        try:
            base.rename(archived)
        except OSError:
            if bot["agent"] == "hermes":
                _pin_legacy_alias(legacy, archived / ".hermes", base / ".hermes")
            raise
    return {"removed": True}


def open_chat(backend, bot, chat_id, title, command, keep_open, in_session="", *, expected_instance=""):
    """Serialize first-window selection and request replay across API workers."""
    base = directory(bot["id"])
    with _locked_home(base):
        check_instance(bot["id"], expected_instance)
        members = live_chats(backend, bot["id"])
        chat_id = chat_id or secrets.token_hex(12)
        token = bot["id"] + "/" + chat_id
        for pane in members:
            if pane["bot_chat"] == token:
                return {"session": pane["session"], "pane_id": pane["id"], "path": str(chat_path(bot["id"], chat_id))}
        if bot["agent"] == "hermes":
            hermes_profile(base)
        try:
            path = reserve_chat(bot, chat_id)
        except FileExistsError as exc:
            raise ValueError("这个分 Chat 已分配目录但窗格未确认，请核对后重新打开创建窗口") from exc
        group = in_session or (members[0]["session"] if members else "")
        slug = re.sub("[^A-Za-z0-9_-]+", "-", bot["name"]).strip("-")[:34]
        session = "-".join(filter(None, ("bot", slug, bot["id"][:10])))
        return backend.create_session(title if group else session, str(path), command, False, keep_open,
                                      in_session=group, bot=bot, chat_title=title)


class DocumentConflict(ValueError):
    pass


def import_tools(ident, skills, mcp):
    base = directory(ident)
    with _locked_home(base):
        if get(ident)["agent"] != "hermes":
            raise ValueError("此 Bot 没有 Hermes profile")
        source, _ = _hermes_paths()
        profile = hermes_profile(base)
        if any((profile / name).is_symlink() for name in ("config.yaml", ".env")):
            raise ValueError("Bot 配置链接无法安全更新")
        bot_defaults.inherit_tools(source, profile, skills, mcp)
    return {"ok": True}


def document(ident, kind, content=None, revision=None, *, expected_instance=""):
    """Operate only on canonical profile files while holding the bot directory lock."""
    bot = get(ident)
    if kind not in ("soul", "user", "memory"):
        raise ValueError("未知 Bot 文档")
    folders = []
    if bot["agent"] == "hermes":
        folders = [".hermes"] if kind == "soul" else [".hermes", "memories"]
    name = kind.upper() + ".md"
    limit = 65536
    updated = content.encode("utf-8") if content is not None else None
    if updated is not None and len(updated) > limit:
        raise ValueError("文档最多支持 64 KiB")
    flags = os.O_DIRECTORY | os.O_RDONLY | os.O_NOFOLLOW
    with ExitStack() as stack:
        parent = os.open(directory(ident), flags)
        stack.callback(os.close, parent)
        fcntl.flock(parent, fcntl.LOCK_EX if updated is not None else fcntl.LOCK_SH)
        check_instance(ident, expected_instance)
        if folders and (directory(ident) / ".hermes").is_symlink():
            _, profiles = _hermes_paths()
            native = _native_profile(directory(ident), profiles)
            parent = os.open(native, flags)
            stack.callback(os.close, parent)
            folders = folders[1:]
        for folder in folders:
            parent = os.open(folder, flags, dir_fd=parent)
            stack.callback(os.close, parent)
        try:
            fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=parent)
        except FileNotFoundError:
            if kind != "user":
                raise
            data = b""  # Older profiles may not have recorded user preferences yet.
        else:
            with os.fdopen(fd, "rb") as src:
                info = os.fstat(src.fileno())
                if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
                    raise ValueError("Bot 文档路径无效")
                data = src.read(limit + 1)
        if len(data) > limit:
            raise ValueError("文档超过 64 KiB")
        if updated is not None:
            if hashlib.sha256(data).hexdigest() != revision:
                raise DocumentConflict("文档已更新，请保留草稿并重新载入")
            tmp = ".edit-" + secrets.token_hex(16)
            fd = os.open(tmp, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600, dir_fd=parent)
            try:
                with os.fdopen(fd, "wb") as dst:
                    dst.write(updated)
                    dst.flush()
                    os.fsync(dst.fileno())
                os.replace(tmp, name, src_dir_fd=parent, dst_dir_fd=parent)
            finally:
                try:
                    os.unlink(tmp, dir_fd=parent)
                except FileNotFoundError:
                    pass
            data = updated
        return {"content": data.decode("utf-8"), "revision": hashlib.sha256(data).hexdigest()}
