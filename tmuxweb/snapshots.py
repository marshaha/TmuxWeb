"""Host-local, user-owned recovery points. CLI and Web use the same locked operations."""

from __future__ import annotations

import argparse
import hashlib
from contextlib import closing
import fcntl
import json
import os
from pathlib import Path
import re
import secrets
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import time

import providers
from tmuxweb import snapshot_identity as native, sleep_owner, hibernation

ROOT = Path.home() / ".local/share/tmuxweb/snapshots"
ID = re.compile("[0-9]{13}-[0-9a-f]{10}")
FIELDS = "pane_id pane_pid pane_tty session_name window_index window_name window_active pane_index pane_active pane_current_path window_layout window_width window_height pane_dead pane_current_command @tmuxweb_name @tmuxweb_bot_chat @tmuxweb_sleep"
FORMAT = "\t".join("#{" + k + "}" for k in FIELDS.split())
ERRORS = (OSError, ValueError, KeyError, TypeError, AttributeError, sqlite3.Error, subprocess.SubprocessError)
RESERVED = {"tmuxweb", "tmuxweb-agent"}


def require(condition, message):
    if not condition:
        raise ValueError(message)


def write(path, data):
    body = data if isinstance(data, bytes) else json.dumps(data, ensure_ascii=False).encode()
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as stream:
        tmp = Path(stream.name)
        stream.write(body)
        stream.flush()
        os.fsync(stream.fileno())
    os.replace(tmp, path)


def tmux(*args):
    return subprocess.check_output(
        [sleep_owner.tmux_program(), *args], text=True, errors="replace", stderr=subprocess.PIPE, timeout=5
    ).rstrip("\n")


def boot():
    if sys.platform == "darwin":
        return subprocess.check_output(
            ["/usr/sbin/sysctl", "-n", "kern.bootsessionuuid"], text=True, timeout=3
        ).strip()
    return Path("/proc/sys/kernel/random/boot_id").read_text().strip()


def inventory():
    try:
        raw = tmux("list-panes", "-a", "-F", FORMAT)
    except subprocess.CalledProcessError as error:
        if any(
            s in (error.stderr or "")
            for s in ("no server running", "No such file or directory", "no sessions")
        ):
            return []
        raise
    rows = []
    for line in raw.splitlines():
        (
            p,
            pid,
            tty,
            name,
            w,
            title,
            active,
            i,
            focus,
            cwd,
            layout,
            width,
            height,
            dead,
            command,
            label,
            bot,
            marker,
        ) = line.split("\t")
        require(re.fullmatch(r"%\d+", p) and pid.isdigit(), "无法核对 tmux 清单")
        rows.append(
            dict(
                pane=p,
                pid=pid,
                tty=tty,
                session=name,
                window=int(w),
                title=title,
                active=active == "1",
                index=int(i),
                focus=focus == "1",
                cwd=cwd,
                layout=layout,
                width=int(width),
                height=int(height),
                dead=dead == "1",
                command=command,
                label=label,
                bot=bool(bot),
                sleep=marker,
            )
        )
    return rows


def inspect(auto=False):
    rows = inventory()
    resolver = native.Native()
    resolver.processes()
    sessions = {}
    for row in rows:
        if row["session"] in RESERVED:
            continue

        def screen():
            short = (
                row["dead"]
                or row["command"].lstrip("-") in native.SHELLS
                and not any(parent == row["pid"] for parent, _ in resolver.table.values())
            )
            return tmux("capture-pane", "-J", "-p", "-t", row["pane"], "-S", "-80" if short else "-2500")

        try:
            agent, sid, evidence = resolver.identify(row, screen, not auto)
            if sid and not resolver.path(agent, sid, row["cwd"]):
                sid, evidence = "", "missing"
        except ERRORS:
            agent, sid, evidence = "unsupported", "", "unverified"
        data = {
            k: row[k]
            for k in (
                "pane",
                "window",
                "title",
                "active",
                "index",
                "focus",
                "cwd",
                "layout",
                "width",
                "height",
                "label",
            )
        }
        data.update(agent=agent, sid=sid, evidence=evidence)
        sessions.setdefault(row["session"], []).append(data)
    signature = lambda ls: [
        (r["pane"], r["pid"], r["session"], r["window"], r["cwd"], r["sleep"]) for r in ls
    ]
    require(signature(rows) == signature(inventory()), "保存期间窗格已变化，请重试")
    return [
        {"name": s, "panes": sorted(ps, key=lambda p: (p["window"], p["index"]))}
        for s, ps in sessions.items()
    ]


def backup_files(directory, sessions):
    # Preserve a separate, private recovery copy. Never replace newer live data.
    resolver = native.Native()
    copied = set()
    for group in sessions:
        for row in group["panes"]:
            if not row["sid"]:
                continue
            agent = row["agent"]
            src = resolver.path(agent, row["sid"], row["cwd"])
            require(src is not None, "原始记录已变化")
            if src in copied:
                continue
            copied.add(src)
            target = directory / "records" / src.relative_to(native.HOME)
            target.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            if agent == "hermes":
                with native.hermes_db() as db, closing(sqlite3.connect(target)) as out:
                    db.backup(out, pages=1024, sleep=0.05)
                    require(out.execute("PRAGMA quick_check").fetchone() == ("ok",), "Hermes 副本校验失败")
            elif agent == "kimi":
                before = src.stat().st_mtime_ns
                shutil.copytree(
                    src.parents[2],
                    target.parents[2],
                    symlinks=True,
                    dirs_exist_ok=True,
                    ignore=lambda folder, names: [n for n in names if (Path(folder) / n).is_symlink()],
                )
                require(
                    before == src.stat().st_mtime_ns and target.stat().st_size == src.stat().st_size,
                    "Kimi 正在写入，请稍后再保存记录副本",
                )
            else:
                before = src.stat().st_mtime_ns
                shutil.copyfile(src, target)
                require(
                    before == src.stat().st_mtime_ns and target.stat().st_size == src.stat().st_size,
                    "记录正在写入，请稍后再保存副本",
                )


def summary(doc):
    rows = [r for group in doc["sessions"] for r in group["panes"]]
    return dict(
        id=doc["id"],
        at=doc["at"],
        label=doc["label"],
        auto=doc["auto"],
        backup=doc["backup"],
        sessions=len(doc["sessions"]),
        panes=len(rows),
        bound=sum(bool(r["sid"]) for r in rows),
        uncertain=sum(r["evidence"] in native.MANUAL for r in rows),
    )


def directory(key):
    require(ID.fullmatch(key), "无效的快照编号")
    target = ROOT / key
    require(target.is_dir() and not target.is_symlink(), "快照不存在")
    return target


def documents():
    items = []
    for path in ROOT.iterdir():
        info = path / "info.json"
        if not ID.fullmatch(path.name) or path.is_symlink() or not info.is_file():
            continue
        item = json.loads(info.read_text())
        require(item["id"] == path.name, "快照编号不一致")
        items.append(item)
    return sorted(items, key=lambda s: (s["at"], s["id"]), reverse=True)


def check_keep(value):
    require(type(value) is int and 1 <= value <= 1000, "请填写 1 至 1000 的整数份数")
    return value


def retention():
    # Separate from scheduler policy, which older installed timers may rewrite.
    path = ROOT / "retention.json"
    limits = json.loads(path.read_text()) if path.exists() else {"layout": 10, "history": 5}
    return {kind: check_keep(limits[kind]) for kind in ("layout", "history")}


def set_retention(backup, keep):
    limits = retention()
    limits["history" if backup else "layout"] = check_keep(keep)
    write(ROOT / "retention.json", limits)
    return limits


def fingerprint(sessions):
    """Canonical restore-relevant state only: no timestamps or
    volatile diagnostics, no transcript hashing (performance)."""
    canon = []
    for group in sorted(sessions, key=lambda g: g["name"]):
        panes = []
        for r in sorted(group["panes"], key=lambda r: (r.get("window") or 0, r.get("index") or 0)):
            panes.append([r.get(k) for k in (
                "pane", "window", "index", "title", "active", "focus",
                "cwd", "layout", "width", "height", "label",
                "agent", "sid", "evidence")])
        canon.append([group["name"], panes])
    body = json.dumps(canon, ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(body.encode()).hexdigest()


def save(label="", backup=False, auto=False, keep=None):
    kind = "history" if backup else "layout"
    limit = 12 if auto else retention()[kind] if keep is None else check_keep(keep)
    sessions = inspect(auto)
    if auto and not sessions:
        return {"skipped": "没有可恢复的会话"}
    require(sessions and sum(len(g["panes"]) for g in sessions) <= 1024, "没有可保存的会话或窗格过多")
    now = time.time()
    key = str(int(now * 1000)) + "-" + secrets.token_hex(5)
    doc = dict(id=key, at=now, label=label, auto=auto, boot=boot(), backup=backup, sessions=sessions)
    info = summary(doc)
    if auto and not any(r["sid"] or r["agent"] == "shell" for g in sessions for r in g["panes"]):
        return {"skipped": "没有可恢复的记录"}
    if auto and not backup:
        # Incremental: unchanged automatic layout snapshot from
        # the same boot only refreshes its confirmed time; no new
        # package, no retention slot consumed. Manual saves and
        # history backups are always separate recovery points,
        # and before_boot is never overwritten here.
        try:
            head = next((d for d in documents()
                         if d["auto"] is True and d["backup"] is False), None)
            if head is not None:
                old_doc = load(head["id"])
                if (old_doc.get("boot") == doc["boot"]
                        and fingerprint(old_doc["sessions"]) == fingerprint(sessions)):
                    refreshed = dict(old_doc, at=max(now, old_doc["at"]))
                    info = summary(refreshed)
                    write(directory(head["id"]) / "snapshot.json", refreshed)
                    write(directory(head["id"]) / "info.json", info)
                    return dict(info, deduped=True)
        except ERRORS:
            pass  # corrupt/missing head: fail open, publish fresh
    with tempfile.TemporaryDirectory(dir=ROOT) as temp:
        stage = Path(temp) / "data"
        stage.mkdir(mode=0o700)
        if backup:
            require(info["bound"], "未识别到可备份的对话，请取消记录副本后保存布局")
            backup_files(stage, sessions)
        write(stage / "snapshot.json", doc)
        write(stage / "info.json", info)
        os.rename(stage, ROOT / key)
    # Only rotate after publication. Always keep this save, even on clock rollback.
    try:
        if not auto and keep is not None:
            set_retention(backup, keep)
        protected = policy().get("before_boot")
        older = [s for s in documents() if s["id"] not in (protected, key)
                 and s["auto"] is auto and s["backup"] is backup]
        for old in older[limit - 1:]:
            shutil.rmtree(directory(old["id"]))
    except ERRORS:
        # A published snapshot is usable even if cleanup could not complete.
        info["warning"] = "保留设置或旧快照清理未完成，请刷新核对"
    return info


def plan(doc, auto=False):
    live = inventory()
    names = {r["session"] for r in live}
    resolver = native.Native()
    resolver.processes()
    opened = set()
    for item in live:
        try:
            a, s, _ = resolver.identify(
                item, lambda: tmux("capture-pane", "-J", "-p", "-t", item["pane"], "-S", "-2500"), False
            )
            if a in providers.names():
                opened.add((a, s or item["cwd"]))
        except ERRORS:
            continue
    groups = []
    for g in doc["sessions"]:
        name = g["name"]
        problem = ""
        if not re.fullmatch(r"[\w +@()-]{1,128}", name) or name in RESERVED:
            problem = "会话名不支持"
        review = False
        for r in g["panes"]:
            a, s = r["agent"], r["sid"]
            if any(
                "#(" in text or "#{" in text or text.endswith(";") or not text.isprintable()
                for text in (r["cwd"], r["title"], r["label"])
            ):
                problem = problem or "路径或名称含特殊字符"
            if not Path(r["cwd"]).is_absolute() or not Path(r["cwd"]).is_dir():
                problem = problem or "原工作目录不存在"
            if a in ("shell", "ssh"):
                continue
            if a not in providers.names() or not s:
                problem = problem or "原会话身份未确认或不支持"
                continue
            if name not in names and ((a, s) in opened or (a, r["cwd"]) in opened):
                problem = problem or "原对话已经打开"
            if r["evidence"] in native.MANUAL:
                review = True
            try:
                if not resolver.path(a, s, r["cwd"]):
                    problem = problem or "原始记录不可用"
            except ERRORS:
                problem = problem or "无法读取原始记录"
            if not shutil.which(a):
                problem = problem or "找不到 " + a
        if name in names:
            problem = problem or "已有同名会话"
        if auto and review:
            problem = problem or "需手动确认"
        groups.append(dict(g, problem=problem, review=review))
    return groups


def launch_supervisor(controller, agent):
    """Use a persistent, versioned owner, even from a temporary Web runner."""
    import hashlib
    import pkgutil
    from tmuxweb import sleep_bundle

    if getattr(sys.modules[__name__].__loader__, "archive", None):
        data = pkgutil.get_data("tmuxweb", "owner.pyz")
    else:
        data = sleep_bundle.archive()[1]
    folder = Path.home() / ".local/share/tmuxweb/sleep"
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    require(
        not folder.is_symlink() and folder.stat().st_uid == os.getuid() and not folder.stat().st_mode & 0o077,
        "请检查休眠目录权限",
    )
    path = folder / (hashlib.sha256(data).hexdigest() + ".pyz")
    if not path.is_file() or path.is_symlink() or path.read_bytes() != data:
        write(path, data)
    return [
        sys.executable,
        "-I",
        str(path),
        "own",
        controller,
        agent,
        json.dumps(providers.get(agent).resume_template),
    ]


def launch(row, controller=""):
    agent = row["agent"]
    if agent in ("shell", "ssh"):
        return []
    require(agent in providers.names() and native.SID.fullmatch(row["sid"]), "无效的原会话")
    binary = shutil.which(agent)
    require(bool(binary), "CLI 不可用")
    # Use tmux's multiple-argument form (execvp), never a saved shell command.
    command = [binary, *providers.get(agent).resume_argv(row["sid"])]
    if agent in ("hermes", "kimi") and hibernation.supports_launch(command):
        # Fixed wrapper preserves the pane and CLI diagnostics on a failed startup.
        keep = '"$@"; code=$?; printf "\nHarness exited (%s)\n" "$code"; exec "${SHELL:-/bin/sh}"'
        return ["/bin/sh", "-c", keep, "tmuxweb-resume", *launch_supervisor(controller, agent), *command]
    return command


def recreate(group, controller=""):
    from itertools import groupby

    session = active = None
    mapping = []
    for index, chunk in groupby(group["panes"], key=lambda row: row["window"]):
        rows = list(chunk)
        first = rows[0]
        if session is None:
            cmd = [
                "new-session",
                "-d",
                "-s",
                group["name"],
                "-x",
                str(first["width"]),
                "-y",
                str(first["height"]),
            ]
        else:
            cmd = ["new-window", "-d", "-t", session + ":" + str(index)]
        cmd += ["-n", first["title"]]
        focused = None
        for i, row in enumerate(rows):
            if i:
                cmd = ["split-window", "-d", "-t", window]
            result = tmux(
                *cmd,
                "-P",
                "-F",
                "#{session_id} #{window_id} #{window_index} #{pane_id}",
                "-c",
                row["cwd"],
                "--",
                *launch(row, controller),
            )
            owner, win, num, pane = result.split()
            if not i:
                session, window = owner, win
                if int(num) != index:
                    tmux("move-window", "-s", window, "-t", session + ":" + str(index))
            if row["label"]:
                tmux("set-option", "-p", "-t", pane, "@tmuxweb_name", row["label"])
            if row["focus"]:
                focused = pane
            if i:
                tmux("select-layout", "-t", window, "tiled")
            mapping.append(dict(old=row["pane"], new=pane))
        if len(rows) > 1:
            tmux("select-layout", "-t", window, first["layout"])
        if focused:
            tmux("select-pane", "-t", focused)
        if first["active"]:
            active = window
    if active:
        tmux(
            "select-window",
            "-t",
            session + ":" + str(next(r["window"] for r in group["panes"] if r["active"])),
        )
    return mapping


def restore(doc, selected, auto=False, controller=""):
    result = []
    used = set()
    for group in plan(doc, auto):
        name = group["name"]
        if not auto and name not in selected:
            continue
        ids = [(r["agent"], r["sid"]) for r in group["panes"] if r["sid"]]
        reason = group["problem"]
        if len(set(ids)) != len(ids) or used.intersection(ids):
            reason = reason or "重复的对话 ID"
        if reason:
            result.append(dict(name=name, status="skipped", detail=reason))
            continue
        used.update(ids)
        try:
            mapping = recreate(group, controller)
            result.append(dict(name=name, status="created", mapping=mapping))
        except ERRORS:
            result.append(dict(name=name, status="failed", detail="创建未完成，请核对已创建的窗口"))
    return result


def scheduler(interval):
    """Install or remove only our named per-user job. Never require root."""
    import plistlib
    from tmuxweb import sleep_bundle

    program = ROOT / "snapshot.pyz"
    command = [sys.executable, "-I", str(program), "tick"]
    if interval:
        src = Path(sys.argv[0])
        data = src.read_bytes() if src.suffix == ".pyz" else sleep_bundle.archive(True)[1]
        write(program, data)

    def run(*args, optional=False):
        return subprocess.run(
            args, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=12, check=not optional
        ).returncode

    if sys.platform == "darwin":
        domain = "gui/" + str(os.getuid())
        label = "io.tmuxweb.snapshots"
        plist = Path.home() / "Library/LaunchAgents" / (label + ".plist")
        require(run("launchctl", "print", domain, optional=True) == 0, "需要登录 macOS 图形桌面")
        if run("launchctl", "print", domain + "/" + label, optional=True) == 0:
            run("launchctl", "bootout", domain + "/" + label)
        if interval:
            plist.parent.mkdir(parents=True, exist_ok=True)
            write(
                plist,
                plistlib.dumps(
                    dict(
                        Label=label,
                        ProgramArguments=command,
                        RunAtLoad=True,
                        StartInterval=interval * 60,
                        AbandonProcessGroup=True,
                    )
                ),
            )
            run("launchctl", "bootstrap", domain, str(plist))
        else:
            plist.unlink(missing_ok=True)
    else:
        require(sys.platform.startswith("linux") and shutil.which("systemctl"), "需要 systemd 用户服务")
        require(run("systemctl", "--user", "show", optional=True) == 0, "systemd 用户服务不可用")
        folder = Path.home() / ".config/systemd/user"
        service = folder / "tmuxweb-snapshots.service"
        timer = folder / "tmuxweb-snapshots.timer"
        if timer.exists():
            run("systemctl", "--user", "disable", "--now", timer.name)
        if interval:
            folder.mkdir(parents=True, exist_ok=True)
            line = " ".join(json.dumps(arg, ensure_ascii=False).replace("%", "%%") for arg in command)
            write(
                service,
                (
                    "[Unit]\nDescription=TmuxWeb session snapshots\n[Service]\n"
                    "Type=oneshot\nKillMode=process\nUMask=0077\nExecStart=:" + line + "\n"
                ).encode(),
            )
            write(
                timer,
                (
                    "[Unit]\nDescription=TmuxWeb session timer\n[Timer]\nOnStartupSec=30s\n"
                    f"OnUnitActiveSec={interval}min\n[Install]\nWantedBy=timers.target\n"
                ).encode(),
            )
        else:
            timer.unlink(missing_ok=True)
            service.unlink(missing_ok=True)
        run("systemctl", "--user", "daemon-reload")
        if interval:
            run("systemctl", "--user", "enable", "--now", timer.name)


def policy():
    path = ROOT / "policy.json"
    return json.loads(path.read_text()) if path.exists() else {"interval": 0, "recover": False}


def load(key):
    doc = json.loads((directory(key) / "snapshot.json").read_text())
    require(doc["id"] == key, "快照不一致")
    return doc


def tick():
    cfg = policy()
    if not cfg["interval"]:
        return {"disabled": True}
    if cfg.get("tmux"):
        os.environ["TMUX_BIN"] = cfg["tmux"]
    current = boot()
    require(current, "无法确认系统启动标识")
    if cfg.get("boot") != current:
        # Claim once before creating any pane. Do not overwrite the last good
        # snapshot with a nearly empty server during login.
        cfg.update(
            boot=current, last_boot=time.time(), restored=[], last_error="", before_boot=cfg.get("latest")
        )
        write(ROOT / "policy.json", cfg)
        if cfg["recover"]:
            key = cfg.get("latest")
            if key:
                doc = load(key)
                if doc["boot"] != current:
                    cfg["restored"] = restore(doc, [], auto=True, controller=cfg.get("controller", ""))
        write(ROOT / "policy.json", cfg)
        return cfg
    saved = save(auto=True)
    if saved.get("id"):
        cfg.update(latest=saved["id"], last_save=saved["at"], last_error="")
    write(ROOT / "policy.json", cfg)
    return saved


def action(payload):
    op = payload["action"]
    if op == "list":
        cfg = policy()
        cfg.pop("tmux", None)
        cfg.pop("boot", None)
        return dict(items=documents(), policy=cfg, platform=sys.platform, retention=retention())
    if op == "retention":
        return {"retention": set_retention(payload.get("backup", False), payload["keep"])}
    if op == "inspect":
        return {"groups": inspect()}
    if op == "save":
        return save(payload.get("label", "")[:64], payload.get("backup", False), keep=payload.get("keep"))
    if op == "plan":
        return {"groups": plan(load(payload["id"]))}
    if op == "tick":
        try:
            return tick()
        except ERRORS:
            cfg = policy()
            cfg["last_error"] = time.time()
            write(ROOT / "policy.json", cfg)
            raise
    require(payload.get("confirm") is True, "请先确认操作")
    if op == "restore":
        require(payload.get("sessions"), "请选择会话")
        return {
            "results": restore(
                load(payload["id"]), payload["sessions"], controller=payload.get("controller", "")
            )
        }
    if op == "delete":
        key = payload["id"]
        cfg = policy()
        directory(key)
        if key in (cfg.get("latest"), cfg.get("before_boot")):
            for field in ("latest", "before_boot"):
                if key == cfg.get(field):
                    cfg.pop(field, None)
            write(ROOT / "policy.json", cfg)
        shutil.rmtree(directory(key))
        return {"deleted": key}
    if op == "configure":
        minutes = payload["interval"]
        require(minutes in (0, 5, 15, 30, 60), "定时间隔无效")
        cfg = dict(interval=minutes, recover=bool(minutes and payload.get("recover")), boot=boot())
        if minutes:
            require(cfg["boot"], "无法确认系统启动标识")
            initial = save(auto=True)
            require(initial.get("id"), "没有可定时保存的会话")
            cfg.update(
                latest=initial["id"],
                last_save=initial["at"],
                tmux=sleep_owner.tmux_program(),
                controller=payload.get("controller", ""),
            )
        # A failed installation must leave the worker inert.
        write(ROOT / "policy.json", dict(interval=0, recover=False))
        scheduler(minutes)
        write(ROOT / "policy.json", cfg)
        return {"interval": minutes, "recover": cfg["recover"]}
    raise ValueError("无效操作")


def execute(payload):
    os.umask(0o077)
    os.environ["PATH"] = ":".join(
        [os.environ.get("PATH") or "/usr/bin:/bin"]
        + [str(Path.home() / d) for d in (".local/bin", ".kimi-code/bin", ".npm-global/bin", ".cargo/bin")]
        + ["/opt/homebrew/bin", "/usr/local/bin", "/usr/bin", "/bin"]
    )
    os.environ.pop("TMUX", None)
    os.environ.pop("TMUX_PANE", None)
    if payload["action"] == "inspect":
        return action(payload)
    ROOT.mkdir(mode=0o700, parents=True, exist_ok=True)
    require(
        ROOT.resolve() == ROOT and ROOT.stat().st_uid == os.getuid() and not ROOT.stat().st_mode & 0o077,
        "请检查快照目录权限",
    )
    with (ROOT / ".lock").open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise ValueError("另一个快照任务正在执行")
        return action(payload)


def main():
    parser = argparse.ArgumentParser(description="TmuxWeb 会话快照与恢复")
    parser.add_argument(
        "action", choices=["list", "inspect", "save", "plan", "restore", "delete", "configure", "tick", "api"]
    )
    parser.add_argument("id", nargs="?", default="")
    parser.add_argument("--session", dest="sessions", action="append", default=[])
    parser.add_argument("--label", default="")
    parser.add_argument("--backup", action="store_true")
    parser.add_argument("--confirm", action="store_true")
    parser.add_argument("--recover", action="store_true")
    parser.add_argument("--interval", type=int, choices=[0, 5, 15, 30, 60])
    args = vars(parser.parse_args())
    api = args["action"] == "api"
    try:
        payload = json.loads(args["id"]) if api else args
        result = execute(payload)
        print(json.dumps(result, ensure_ascii=False, indent=None if api else 2))
    except ERRORS as error:
        message = (
            str(error)
            if type(error) is ValueError and str(error)[:1] and ord(str(error)[0]) > 127
            else "检查 tmux、原始记录、用户服务及磁盘空间"
        )
        print(json.dumps({"error": message}, ensure_ascii=False))
        if not api:
            sys.exit(1)


if __name__ == "__main__":
    main()
