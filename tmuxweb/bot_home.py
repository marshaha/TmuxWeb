"""Node-owned bot homes. Only opaque, server-validated IDs participate in paths."""
import fcntl
import hashlib
import json
import os
import re
import secrets
import stat
import tempfile
import unicodedata
from pathlib import Path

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
    return {"id": ident, "name": name, "agent": agent}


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


def create(name, agent):
    name = unicodedata.normalize("NFC", name.strip())
    if not 1 <= len(name) <= 64 or not name.isprintable() or agent not in PROFILES:
        raise ValueError("请填写 Bot 名称并选择已安装的 harness")
    ident = hashlib.sha256(name.casefold().encode()).hexdigest()[:24]
    path = directory(ident)
    record = {"id": ident, "name": name, "agent": agent}
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    # Publish only fully initialized homes. Concurrent creates can reuse the winner.
    with tempfile.TemporaryDirectory(dir=path.parent, prefix=".create-") as tmp:
        stage = Path(tmp)/"home"
        stage.mkdir(mode=0o700)
        (stage/"chats").mkdir(mode=0o700)
        profile = stage / PROFILES[agent][1]
        profile.mkdir(mode=0o700)
        memory = path / "MEMORY.md"
        (stage/"SOUL.md").write_text(f"# {name}\n\n开始新对话时读取 {memory}，将需要在本 Bot 的其他 Chat 使用的约定记入该文件。\n", encoding="utf-8")
        if agent == "hermes":
            (profile/"memories").mkdir()
            (profile/"memories/MEMORY.md").touch()
            (stage/"MEMORY.md").symlink_to(".hermes/memories/MEMORY.md")
            # Native editors that atomically replace SOUL.md keep the canonical file visible.
            (stage/"SOUL.md").rename(profile/"SOUL.md")
            (stage/"SOUL.md").symlink_to(".hermes/SOUL.md")
        else:
            (stage/"MEMORY.md").write_text("", encoding="utf-8")
            instructions = "CLAUDE.md" if agent == "claude" else "AGENTS.md"
            (profile/instructions).symlink_to("../SOUL.md")
        (stage/"bot.json").write_text(json.dumps(record, ensure_ascii=False), encoding="utf-8")
        try:
            stage.rename(path)
        except OSError:
            if not path.is_dir():
                raise
            existing = get(ident)
            if existing["agent"] != agent:
                raise ValueError("同名 Bot 已绑定其他 harness")
            return existing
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


def environment(bot):
    key, folder = PROFILES[bot["agent"]]
    return {key: str(directory(bot["id"])/folder)}


def status_options(pane):
    token = pane.get("bot_chat") or ""
    if not token or pane.get("host_id") not in (None, "localhost"):
        return {}
    return {"home":directory(token.partition("/")[0])}


def open_chat(backend, bot, chat_id, title, command, keep_open, in_session=""):
    """Serialize first-window selection and request replay across API workers."""
    base = directory(bot["id"])
    with (base/".launch.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        try:
            panes = backend.list_panes()
        except RuntimeError as exc:
            if "no server running" not in str(exc) and "No such file or directory" not in str(exc):
                raise
            panes = []
        members = [p for p in panes if (p.get("bot_chat") or "").startswith(bot["id"] + "/")]
        chat_id = chat_id or secrets.token_hex(12)
        token = bot["id"] + "/" + chat_id
        for pane in members:
            if pane["bot_chat"] == token:
                return {"session": pane["session"], "pane_id": pane["id"], "path": str(chat_path(bot["id"], chat_id))}
        try:
            path = reserve_chat(bot, chat_id)
        except FileExistsError as exc:
            raise ValueError("这个分 Chat 已分配目录但窗格未确认，请核对后重新打开创建窗口") from exc
        group = in_session or (members[0]["session"] if members else "")
        slug = re.sub("[^A-Za-z0-9_-]+", "-", bot["name"]).strip("-")[:34]
        session = "-".join(filter(None, ("bot", slug, bot["id"][:10])))
        return backend.create_session(title if group else session, str(path), command, False, keep_open,
                                      in_session=group, bot=bot, chat_title=title)
