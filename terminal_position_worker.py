"""One authenticated terminal-position request on a direct SSH or WS host.

The controller supplies a tested zipapp over standard input, so the remote host
only needs tmux and Python. All viewport reads, the lock and every key stay on
the machine that owns the pane.
"""
from __future__ import annotations

import json
import os
import re
import subprocess
import sys

import terminal_selection as nav


def run(payload):
    pane, pid, provider = payload["pane"], payload["pid"], payload["provider"]
    if (not re.fullmatch(r"%[0-9]+", pane) or not re.fullmatch(r"[0-9]+", pid)
            or (provider not in nav.FOREGROUNDS and provider != "runtime")):
        raise ValueError("invalid terminal selection")
    target, checked = payload.get("target"), payload.get("checked")
    if target is not None and (type(target) is not int or not 0 <= target < 20):
        raise ValueError("invalid target")
    if checked is not None and (not isinstance(checked, list) or not 2 <= len(checked) <= 20 or
                                any(type(v) is not bool for v in checked)):
        raise ValueError("invalid checklist")

    def command(args):
        return subprocess.run([os.environ.get("TMUX_BIN") or "tmux", *args], capture_output=True,
                              check=True, timeout=2).stdout.decode(errors="replace")

    def capture():
        return command(nav.cursor_frame_args(pane, foreground=True))

    def read():
        return nav.inspect(capture(), pane, pid, provider, owner=True)

    def send(menu, key):
        return not command(nav.guarded_key_args(menu, key)).strip()

    if payload.get("action") == "inspect":
        return nav.sample(capture, pane, pid, provider, owner=True)
    state, operation = payload["state"], payload["operation"]
    if not nav.HASH.fullmatch(state) or not nav.HASH.fullmatch(operation):
        raise ValueError("invalid screen or operation")
    confirm = payload.get("confirm_cache") is True
    menu, _ = nav.locked_reconcile(pane + "/" + pid, read, send, state, target, checked, operation=operation, confirm_cache=confirm, capture=capture)
    return {"confirmed": True} if confirm else menu.evidence()


if __name__ == "__main__":
    try:
        result = {"status":"ok", "menu":run(json.loads(sys.argv[1]))}
    except nav.Changed as exc:
        result = {"status":"changed", "detail":str(exc)}
    except ValueError:
        result = {"status":"invalid"}
    except (OSError, subprocess.SubprocessError):
        result = {"status":"unavailable"}
    print(json.dumps(result))
