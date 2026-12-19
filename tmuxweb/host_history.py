"""Bounded host-directory observations. Never persist command lines or raw SSH errors."""
from __future__ import annotations

import json
import logging
from contextlib import closing
from pathlib import Path
import select
import sqlite3
import subprocess
import tempfile
import threading
import time

LOG = logging.getLogger(__name__)
LIMIT = 48
MARKER = b"TMUXWEB_LIST_READY\n"
PRELUDE = "printf 'TMUXWEB_LIST_READY\\n'; "


def elapsed(start):
    return round((time.monotonic() - start) * 1000)


def timed_ssh(command, timings, *, timeout, env, pass_fds):
    """Time the first output from the remote shell on the existing SSH call.

    Includes setup/authentication or reuse of a control socket. Keep stderr
    separate so a login warning cannot be mistaken for a ready session.
    """
    start = time.monotonic()
    timings.pop("ssh_ms", None)
    with tempfile.TemporaryFile() as errors, subprocess.Popen(
        command, stdout=subprocess.PIPE, stderr=errors, env=env,
        pass_fds=pass_fds, start_new_session=True,
    ) as proc:
        try:
            poller = select.poll()
            poller.register(proc.stdout, select.POLLIN)
            if poller.poll(max(0, timeout * 1000 - elapsed(start))):
                ready_ms = elapsed(start)
            else:
                raise subprocess.TimeoutExpired(command, timeout)
            out, _ = proc.communicate(timeout=max(0, timeout - (time.monotonic() - start)))
        except subprocess.TimeoutExpired as exc:
            proc.kill()
            proc.wait()
            if MARKER in (exc.output or b""):
                timings["ssh_ms"] = ready_ms
            raise
        if MARKER in out:
            timings["ssh_ms"] = ready_ms
            out = out.partition(MARKER)[2]
        errors.seek(0)
        return subprocess.CompletedProcess(command, proc.returncode, out, errors.read())


def reason_for(error):
    # Keep a finite vocabulary: exception text can contain paths, user names
    # or even a complete subprocess invocation.
    message = str(error).lower()
    if isinstance(error, (TimeoutError, subprocess.TimeoutExpired)) or any(
            s in message for s in ("timed out", "timeout", "did not answer within")):
        return "超时"
    for needle, reason in (
        ("permission denied", "权限被拒绝"), ("authentication failed", "认证失败"),
        ("too many authentication failures", "认证尝试过多"),
        ("host key verification failed", "主机密钥校验失败"),
        ("remote host identification has changed", "主机密钥变化"),
        ("本机密钥", "本机密钥不可用"), ("connection refused", "连接被拒绝"),
        ("connection reset", "连接被重置"), ("connection closed", "连接已关闭"),
        ("unreachable", "网络不可达"), ("no route to host", "无可用路由"),
        ("name or service not known", "域名解析失败"), ("too many open files", "文件句柄不足"),
        ("not found", "未找到命令或文件"), ("tmux", "tmux 查询失败"),
    ):
        if needle in message:
            return reason
    return "请求失败"


class HostHistory:
    """One row per host. Coalesce consecutive observations, including outages."""

    def __init__(self, db_path):
        self.lock = threading.Lock()
        self.rows = {}
        self.path = None
        self.saved = {}
        if db_path and str(db_path) != ":memory:":
            path = Path(str(db_path) + ".history.db")
            try:
                path.touch(mode=0o600, exist_ok=True)
                with closing(sqlite3.connect(path)) as db, db:
                    db.execute("CREATE TABLE IF NOT EXISTS history (id TEXT PRIMARY KEY, data TEXT NOT NULL)")
                    self.rows = {k: json.loads(v) for k, v in db.execute("SELECT id, data FROM history")}
                self.path = path
            except (OSError, sqlite3.Error, ValueError):
                LOG.warning("Host history unavailable on disk, using memory", exc_info=True)

    def _save(self, key):
        if not self.path:
            return
        try:
            with closing(sqlite3.connect(self.path, timeout=0.25)) as db, db:
                if key in self.rows:
                    db.execute("INSERT OR REPLACE INTO history VALUES (?,?)", (key, json.dumps(self.rows[key])))
                    self.saved[key] = time.monotonic()
                else:
                    db.execute("DELETE FROM history WHERE id=?", (key,))
                    self.saved.pop(key, None)
        except sqlite3.Error:
            LOG.warning("Could not persist host history", exc_info=True)

    def record(self, key, sample):
        with self.lock:
            rows = self.rows.setdefault(key, [])
            previous = rows[0] if rows else {}
            now = sample["at"]
            same = bool(previous) and 0 <= now - previous["at"] <= 180 and all(
                previous.get(k) == sample.get(k) for k in
                ("status", "listing", "stage", "reason", "route", "auth"))
            sample = dict(sample, since=previous["since"] if same else now,
                          count=previous["count"] + 1 if same else 1,
                          last_success=now if sample["listing"] == "fresh" else previous.get("last_success"))
            if same:
                rows[0] = sample
            else:
                rows.insert(0, sample)
                del rows[LIMIT:]
            # Persist every transition immediately, sustained healthy polling at most every 5 min.
            if not same or time.monotonic() - self.saved.get(key, 0) >= 300:
                self._save(key)

    def read(self, key):
        with self.lock:
            return list(self.rows.get(key, ()))

    def summaries(self):
        with self.lock:
            return {key: rows[0] for key, rows in self.rows.items() if rows}

    def remove(self, key):
        with self.lock:
            self.rows.pop(key, None)
            self._save(key)
