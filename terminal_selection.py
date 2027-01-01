"""Apply explicit Chat selections to matching, live foreground menus."""
from __future__ import annotations

from dataclasses import dataclass
import fcntl
import hashlib
import hmac
import json
import os
from pathlib import Path
import re
import stat
import struct
import time

import agent_prompts
from providers import claude_screen, codex_screen, hermes_screen, kimi_screen, runtime_identity
from providers.screen_layout import Layout

SGR = re.compile(r"\x1b\[[0-9;:]*m")
HASH = re.compile(r"[a-f0-9]{64}")
BIDI_FORMAT = re.compile(r"[\u202a-\u202e\u2066-\u2069]")
FOREGROUNDS = {"kimi": {"kimi", "kimi-code"}, "codex": {"codex"}, "claude": {"claude"},
               "hermes": {"hermes"}, "opencode": {"opencode"}, "gemini": {"gemini"}}

SCREEN_ADAPTERS = {"kimi": kimi_screen, "codex": codex_screen, "claude": claude_screen, "hermes": hermes_screen}


class Changed(ValueError):
    """The user must inspect a fresh frame before another write."""


def cursor_frame_args(pane_id: str, *, foreground: bool = False) -> tuple[str, ...]:
    """Bracket the physical viewport capture with matching pane and cursor metadata."""
    if not re.fullmatch(r"%[0-9]+", pane_id):
        raise ValueError("invalid pane id")
    mode = ("#{?pane_in_mode,1,#{?synchronize-panes,2,#{?pane_synchronized,2,#{?pane_input_off,2,0}}}}"
            if foreground else "#{pane_in_mode}")
    metadata = ("display-message", "-p", "-t", pane_id,
                "#{pane_id} #{pane_pid} #{pane_width} #{pane_height} #{cursor_x} #{cursor_y} #{cursor_flag} " + mode
                + (" #{pane_current_command} #{pid}" if foreground else ""))
    return (*metadata, ";", "capture-pane", "-p", "-e", "-t", pane_id, ";", *metadata)


def digest(value):
    return hashlib.sha256(json.dumps(value, ensure_ascii=True, separators=(",", ":")).encode()).hexdigest()


def ticket(secret, pane, snapshot, period=None):
    slot = int(time.time() // 10) if period is None else period
    return hmac.new(secret, f"position/{slot}/{pane}/{snapshot}".encode(), hashlib.sha256).hexdigest()


def accepts(secret, pane, snapshot, presented):
    slot = int(time.time() // 10)
    return any(hmac.compare_digest(ticket(secret, pane, snapshot, epoch), presented)
               for epoch in (slot, slot - 1))


def provider_hint(pane, declared):
    if declared in FOREGROUNDS:
        return declared
    command = pane.get("command") or ""
    return next((name for name, commands in FOREGROUNDS.items() if command in commands),
                "runtime" if runtime_identity.RUNTIME.fullmatch(command) else "")


def possible(text, provider=""):
    if not text:
        return False
    # The cursor parser can only use the foreground adapter or a generic
    # menu. Keep the broad check for wrappers and sleep/adoption guards.
    adapter = SCREEN_ADAPTERS.get(provider)
    if adapter:
        return adapter.possible(text) or agent_prompts.possible_cursor_menu(text)
    return any(adapter.possible(text) for adapter in SCREEN_ADAPTERS.values()) or agent_prompts.possible_cursor_menu(text)


@dataclass
class Menu:
    meta: str
    question: str
    labels: list[str]
    selected: int
    checked: list[bool] | None
    locked: list[int]
    identity: str
    guard_row: int
    guard_pattern: str
    printed_rows: tuple[tuple[int, str], ...]
    descriptions: list[str]
    summary: str
    caret_bound: bool
    unavailable: str
    blocking_reason: str = ""
    confirmable: bool = False
    submit: int | None = None
    command_revision: str = ""

    @property
    def guardable(self):
        return not self.unavailable

    @property
    def snapshot(self):
        # A hidden cursor often follows a spinner or the last character repainted.
        # Only the generic editor-adjacent recognizer uses its location to establish focus.
        caret = self.meta.split()[4:6] if self.caret_bound else None
        return digest([self.identity, self.selected, self.checked, caret])

    def evidence(self, snapshot=None):
        result = {"question": self.question, "choices": self.labels, "selected": self.selected,
                  "checked": self.checked, "descriptions": self.descriptions, "summary": self.summary}
        if self.blocking_reason:
            result["blocking_reason"] = self.blocking_reason
        if self.guardable:
            result["navigation"] = {"identity": self.identity, "snapshot": snapshot or self.snapshot,
                                    "state": self.snapshot, "checked": self.checked, "locked": self.locked}
            # The field keeps its first name on the wire: hosts and child nodes exchange it.
            if self.confirmable:
                result["navigation"]["confirm_cache"] = True
            if self.command_revision:
                result["navigation"]["command_revision"] = self.command_revision
            if self.submit is not None:
                result["navigation"]["submit"] = self.submit
        else:
            result["position_unavailable"] = self.unavailable
        return result


def from_evidence(evidence, allow_navigation):
    """Accept only the small DTO. Child metadata and terminal key names never enter the UI."""
    notice = agent_prompts.cursor_notice_from_evidence(evidence)
    if not notice:
        return None
    if any(BIDI_FORMAT.search(value) for value in (notice["hint"], *notice["choices"])):
        return None
    summary = evidence.get("summary", "")
    if (not isinstance(summary, str) or len(summary) > 2000 or BIDI_FORMAT.search(summary)
            or re.search(r"[\x00-\x09\x0b-\x1f\x7f-\x9f]", summary)):
        return notice
    if evidence.get("blocking_reason") == "kimi_cache_expiry":
        notice["blocking_reason"] = "kimi_cache_expiry"
    if summary:
        notice["summary"] = summary
    descriptions = evidence.get("descriptions")
    if descriptions is not None:
        if (not isinstance(descriptions, list) or len(descriptions) != len(notice["choices"]) or
                any(not isinstance(d, str) or len(d) > 400 or BIDI_FORMAT.search(d)
                    or re.search(r"[\x00-\x1f\x7f-\x9f]", d) for d in descriptions)):
            return notice
        if any(descriptions):
            notice["descriptions"] = descriptions
    visible_checks = evidence.get("checked")
    if visible_checks is not None:
        if (not isinstance(visible_checks, list) or len(visible_checks) != len(notice["choices"])
                or any(type(v) is not bool for v in visible_checks)):
            return notice
        notice["checked"] = visible_checks
    if summary or notice.get("descriptions") or visible_checks is not None:
        notice["revision"] = "cursor-" + digest([notice["revision"], summary, descriptions, visible_checks])[:32]
    reason = evidence.get("position_unavailable")
    notes = {"input_mode": "窗格当前不允许单独输入，请查看实时终端。",
             "overlapping_menu": "画面中有重复菜单，请在实时终端核对当前选择。",
             "unverified_process": "无法核对当前前台进程，请在实时终端选择。"}
    if isinstance(reason, str) and reason in notes:
        notice["revision"] += "-" + reason
        notice["navigation_note"] = notes[reason]
        return notice
    if not allow_navigation:
        return notice
    nav = evidence.get("navigation")
    if not isinstance(nav, dict):
        return notice
    if any(not isinstance(nav.get(k), str) or not HASH.fullmatch(nav[k]) for k in ("identity", "snapshot", "state")):
        return notice
    count = len(notice["choices"])
    checked, locked = nav.get("checked"), nav.get("locked")
    if checked is not None and (not isinstance(checked, list) or len(checked) != count
                                or any(type(v) is not bool for v in checked)):
        return notice
    if visible_checks is not None and checked != visible_checks:
        return notice
    if not isinstance(locked, list) or len(locked) > count or any(type(v) is not int or not 0 <= v < count for v in locked):
        return notice
    notice.update(revision="position-" + nav["identity"],
                  navigation={k: nav[k] for k in ("identity", "snapshot", "state", "checked", "locked")})
    if nav.get("confirm_cache") is True:
        notice["navigation"]["confirm_cache"] = True
        notice["read_only"] = False
        if evidence.get("blocking_reason") in ("kimi_next", "question_next"):
            notice["navigation"]["next_question"] = True
        revision = nav.get("command_revision")
        if isinstance(revision, str) and HASH.fullmatch(revision) and checked is None and count in (2, 3):
            notice["navigation"]["command_revision"] = revision
        submit = nav.get("submit")
        if checked is not None and type(submit) is int and submit in locked:
            notice["navigation"]["submit"] = submit
    return notice


def inspect(frame, pane_id, pid, provider, *, owner=False):
    lines = frame.split("\n")
    if lines and not lines[-1]:
        lines.pop()
    if len(lines) < 5 or lines[0] != lines[-1]:
        return None
    meta = lines[0].split()
    if (len(meta) != 10 or meta[:2] != [pane_id, str(pid)] or not re.fullmatch(r"%[0-9]+", pane_id)
            or any(not re.fullmatch(r"[0-9]{1,12}", v) for v in meta[1:8] + meta[9:])
            or meta[7] not in ("0", "2")):
        return None
    runtime = ""
    if meta[8] not in FOREGROUNDS.get(provider, ()):
        proof = runtime_identity.foreground(pid, meta[8], FOREGROUNDS) if owner else None
        # Behind a shell wrapper the agent found must be the one this pane is known to run.
        if not proof or (meta[8] in runtime_identity.SHELLS and proof[0] != provider):
            return None
        provider, runtime = proof
    width, height, x, y = map(int, meta[2:6])
    rows = lines[1:-1]
    # tmux reports x == width while a TUI's hidden cursor is waiting to wrap.
    if len(rows) != height or not (0 < width <= 2000 and 0 <= x < width + (meta[6] == "0")
                                   and 0 <= y < height <= 500) or meta[6] not in ("0", "1"):
        return None
    plain = [SGR.sub("", row).rstrip() for row in rows]
    if any(BIDI_FORMAT.search(row) or re.search(r"[\x00-\x1f\x7f-\x9f]", row) for row in plain):
        return None
    parsed = None
    caret_flag = meta[6]
    adapter = SCREEN_ADAPTERS.get(provider)
    # Claude shows the caret while its free-text answer row is focused; the dialog is still the same one.
    if adapter and (meta[6] == "0" or provider in ("hermes", "claude")):
        parsed = adapter.parse(rows, plain)
        if parsed and provider == "claude":
            caret_flag = "0"  # moving onto or off the free-text row must not look like another dialog
    if not parsed and meta[6] == "1":
        parsed = _generic(meta, rows, plain, pane_id, pid, y)
    if not parsed:
        return None
    labels = parsed.labels
    if len(set(labels)) != len(labels) or not agent_prompts.cursor_notice_from_evidence(
            {"question": parsed.title, "choices": labels, "selected": parsed.selected}):
        return None
    if owner and not runtime:
        runtime = runtime_identity.foreground_stamp(pid)
    identity = digest([*meta[:4], caret_flag, *meta[7:], parsed.title, labels, parsed.context, parsed.locked, parsed.summary, runtime])
    guards = tuple((i, plain[i]) for i in parsed.anchor_rows)
    # tmux 3.x searches the viewport from its first row. When a copied or older
    # identical marker shadows the live one, retain the options as read-only.
    probes = [(parsed.guard_row, parsed.pattern), *((i, _row_pattern(row)) for i, row in guards)]
    unavailable = ""
    if meta[7] != "0":
        unavailable = "input_mode"
    elif owner and not runtime:
        unavailable = "unverified_process"
    elif any(re.search(pattern, row) for idx, pattern in probes for row in plain[:idx]):
        unavailable = "overlapping_menu"
    return Menu(lines[0], parsed.title, labels, parsed.selected, parsed.checked, parsed.locked, identity,
                parsed.guard_row, parsed.pattern, guards, [value[:400] for value in parsed.descriptions], parsed.summary, parsed.caret_bound, unavailable, parsed.blocking_reason,
                parsed.confirmable, parsed.submit, parsed.command_revision)


def sample(capture, pane_id, pid, provider, *, owner):
    frame = capture()
    menu = inspect(frame, pane_id, pid, provider, owner=owner)
    if not menu and possible(frame):
        # A repaint can span two tmux messages. Retry only a read, once, while
        # this very viewport still contains a recognized navigation hint.
        time.sleep(.035)
        frame = capture()
        menu = inspect(frame, pane_id, pid, provider, owner=owner)
    if menu:
        return menu.evidence()
    rows = frame.split("\n")
    if rows and not rows[-1]:
        rows.pop()
    if len(rows) < 3 or rows[0] != rows[-1] or len(rows[0].split()) not in (8, 10):
        return None
    rows[0] = rows[-1] = " ".join(rows[0].split()[:8])
    notice = agent_prompts.cursor_menu_notice("\n".join(rows), pane_id, pid)
    if notice:
        return {"question": notice["hint"], "choices": notice["choices"], "selected": notice["selected"]}
    return None


def _generic(meta, rows, plain, pane_id, pid, y):
    old = " ".join(meta[:8])
    notice = agent_prompts.cursor_menu_notice("\n".join([old, *rows, old]), pane_id, pid)
    if not notice:
        return None
    title, labels, selected = notice["hint"], notice["choices"], notice["selected"]
    # Generic menus require the caret, explicit navigation hints and a bounded editor.
    hints = [i for i,s in enumerate(plain) if agent_prompts.MOVE_HINT_RE.search(s)
             and agent_prompts._CURSOR_HINT.search(s)]
    if len(hints) != 1:
        return None
    hint = plain[hints[0]]
    guard_row, pattern = hints[0], "(↑.*↓|↓.*↑|[Aa]rrow)"
    boxes = [agent_prompts.CHECKBOX_RE.fullmatch(s) for s in labels]
    checked, locked = None, []
    if any(boxes):
        if not all(boxes) or not agent_prompts.SPACE_TOGGLE_RE.search(hint):
            return None
        checked = [b["box"] not in ("[ ]", "☐") for b in boxes]
        labels = [b["label"] for b in boxes]
    context = [hint, hints[0], y-selected]
    # Only an unambiguous Enter action may commit a generic foreground selection.
    # A hint that also advertises shortcuts or a free-text editor stays navigable.
    confirm = re.fullmatch(
        r"(?:↑/?↓|↓/?↑|arrow keys|arrows)\s+(?:to )?(?:move|navigate|select|选择|選擇)"
        r"(?:\s*·\s*|\s+)(?:Space (?:to )?toggle(?:\s*·\s*|\s+))?"
        r"(?:Enter (?:to )?(?:select|confirm|submit|accept)|回[车車](?:确认|確認|提交|选择|選擇))"
        r"(?:(?:\s*·\s*|\s+)Esc (?:to )?cancel)?", hint.strip(), re.I)
    title_row = y - selected - 1
    explicit = (confirm and title_row >= 0 and plain[title_row].strip() == title
                and (checked is None or agent_prompts.ENTER_SUBMIT_RE.search(hint)))
    return Layout(title, labels, selected, checked, locked, context, guard_row, pattern,
                  [title_row, y, hints[0]] if explicit else [y,hints[0]], [""] * len(labels),
                  caret_bound=True, confirmable=bool(explicit))


def _row_pattern(row):
    # No tmux format delimiters or ASCII regex operators can come from the pane.
    prefix = "".join(c if c.isalnum() or c == " " or ord(c)>127 else "." for c in row[:180])
    return "^"+prefix+("$" if len(row)<=180 else "")


def completion_key(menu):
    # Derived from the owner-side parser, never from client-supplied key names.
    return "Tab" if menu.blocking_reason == "kimi_next" else "Enter"


def guarded_key_args(menu, key):
    """tmux evaluates these metadata/visible-row predicates in the same command queue as send-keys."""
    if not menu.guardable:
        raise Changed("当前画面仅供查看，请在终端选择")
    if key not in ("Up", "Down", "Space") and not (key == completion_key(menu) and menu.confirmable):
        raise ValueError("unsupported navigation key")
    fields = ("pane_id", "pane_pid", "pane_width", "pane_height", "cursor_x", "cursor_y", "cursor_flag",
              "pane_in_mode", "pane_current_command", "pid")
    values = menu.meta.split()
    checks = [f"#{{==:#{{{field}}},{value}}}" for field, value in zip(fields, values)
              if menu.caret_bound or menu.checked is not None or field not in ("cursor_x", "cursor_y")]
    checks.extend(("#{!=:#{synchronize-panes},1}", "#{!=:#{pane_synchronized},1}", "#{!=:#{pane_input_off},1}"))
    guard = f"#{{==:#{{C/r:{menu.guard_pattern}}},{menu.guard_row+1}}}"
    for idx, row in menu.printed_rows:
        # Build a bounded literal-like ERE with no tmux format or command metacharacters.
        # This also catches option changes while a hidden hardware caret stays put.
        checks.append(f"#{{==:#{{C/r:{_row_pattern(row)}}},{idx+1}}}")
    for check in checks:
        guard = f"#{{&&:{check},{guard}}}"
    return ("if-shell", "-F", "-t", values[0], guard, f"send-keys -t {values[0]} {key}", "display-message -p refused")


def reconcile(read, send, snapshot, target, checked, validate=None, budget=6.0, *, confirm_cache=False):
    deadline = time.monotonic() + budget
    menu = read()
    if not menu or not menu.guardable or not (validate(menu.snapshot, snapshot) if validate else menu.snapshot == snapshot):
        raise Changed("选项已变化，请按当前画面重新选择")
    if confirm_cache and not menu.confirmable:
        raise Changed("这个菜单需要在终端确认")
    if (target is None) == (checked is None):
        raise ValueError("请选择一个定位目标或一组勾选项")
    if target is not None:
        if menu.checked is not None or not 0 <= target < len(menu.labels) or target in menu.locked:
            raise ValueError("当前菜单不支持这个位置")
    elif (menu.checked is None or len(checked) != len(menu.labels) or
          any(checked[i] != menu.checked[i] for i in menu.locked)):
        raise ValueError("当前选项需要在终端填写")
    if confirm_cache and checked is not None and not any(value for i,value in enumerate(checked) if i not in menu.locked):
        raise ValueError("请至少勾选一个答案")
    steps = 0
    while True:
        dest = target
        if checked is not None:
            pending = [i for i,v in enumerate(checked) if v != menu.checked[i]]
            if not pending:
                # Claude has a separate Submit row. Hermes locks from a choice.
                if not confirm_cache or menu.selected == menu.submit:
                    break
                dest = menu.submit
                if dest is None:
                    if menu.selected not in menu.locked:
                        break
                    dest = next(i for i,value in enumerate(checked) if value and i not in menu.locked)
            else:
                dest = min(pending, key=lambda i: (abs(i-menu.selected), i))
        if menu.selected == dest and checked is None:
            break
        if steps >= 40 or time.monotonic() >= deadline:
            raise Changed("已停止定位，请查看终端当前选项")
        direction = (dest > menu.selected) - (dest < menu.selected)
        key = "Down" if direction > 0 else "Up" if direction < 0 else "Space"
        expected = None if menu.checked is None else list(menu.checked)
        if key == "Space":
            expected[dest] = checked[dest]
        if not send(menu, key):
            raise Changed("终端已变化，已停止定位")
        steps += 1
        until = min(deadline, time.monotonic() + 1.2)
        matched = None
        blank_since = None
        while True:
            after = read()
            now = time.monotonic()
            if not after:
                # TUI redraws can span multiple tmux captures. Only read during this interval.
                blank_since = now if blank_since is None else blank_since
                matched = None
                if now - blank_since >= .2:
                    raise Changed("终端已切换或菜单已关闭，已停止定位")
            elif not after.guardable or after.identity != menu.identity:
                raise Changed("终端菜单已更换，已停止定位")
            elif after.selected == menu.selected+direction and after.checked == expected:
                if matched == after.snapshot:
                    menu = after
                    break
                matched = after.snapshot
                blank_since = None
            elif after.snapshot != menu.snapshot:
                raise Changed("终端未显示预期选择，已停止定位")
            else:
                matched = blank_since = None
            if now >= until:
                raise Changed("未能核对终端选择，已停止定位")
            time.sleep(.035)
    if confirm_cache:
        current = read()
        if (not current or current.snapshot != menu.snapshot or not current.guardable or not current.confirmable
                or current.blocking_reason != menu.blocking_reason):
            raise Changed("选项已变化，请重新查看")
        if not send(current, completion_key(current)):
            raise Changed("终端已变化，未提交选择")
    return menu, steps


RECEIPT = struct.Struct("!d32s")
RECEIPT_LIMIT = 64


def _claim_operation(fd, operation):
    now = time.monotonic()
    raw = os.pread(fd, RECEIPT.size * RECEIPT_LIMIT, 0)
    # A short final pwrite never authorizes a key. Keep every complete claim,
    # then reuse its incomplete tail slot on the next successful write.
    complete = len(raw) - len(raw) % RECEIPT.size
    entries = list(RECEIPT.iter_unpack(raw[:complete]))
    key = bytes.fromhex(operation)
    free = len(entries)
    for slot, (stamp, recorded) in enumerate(entries):
        if 0 <= now - stamp < 40:
            if recorded == key:
                raise Changed("这次请求已经开始处理，请按当前选项重新选择")
        else:
            free = slot
    if free >= RECEIPT_LIMIT:
        raise Changed("当前操作较多，请稍后按最新画面重新选择")
    if os.pwrite(fd, RECEIPT.pack(now, key), free * RECEIPT.size) != RECEIPT.size:
        raise OSError("terminal navigation receipt incomplete")


def command_departed(menu, capture):
    """Observe the approval leaving a stable viewport. Never retry Enter."""
    deadline = time.monotonic() + 1.4
    cleared = 0
    before = menu.meta.split()
    while time.monotonic() < deadline:
        time.sleep(.065)
        lines = capture().splitlines()
        after = lines[0].split() if lines else []
        if (len(lines) != int(before[3]) + 2 or lines[0] != lines[-1] or len(after) != 10
                or before[:4] != after[:4] or before[7:] != after[7:]):
            cleared = 0
            continue
        text = SGR.sub("", "\n".join(lines[1:-1])).strip()
        if not text or menu.question in text or codex_screen.APPROVE in text or "Yes, proceed (y)" in text:
            cleared = 0
            continue
        cleared += 1
        if cleared >= 2:
            return
    raise Changed("已发送确认键，尚未核实审批是否结束。请查看终端，勿重复提交。")


def locked_reconcile(pane_ref, read, send, snapshot, target, checked, validate=None, *, operation=None,
                     confirm_cache=False, capture=None):
    # OS releases the lock even on worker exit. Bounded stripes also cover multiple ASGI workers.
    # SSH, WS and the local service can have separate /tmp namespaces. The pane
    # owner's state directory is shared and test harnesses supply a private HOME.
    root = Path.home() / ".local" / "state" / "tmuxweb" / "terminal-position"
    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    owned = root.lstat()
    if not stat.S_ISDIR(owned.st_mode) or owned.st_uid != os.getuid() or owned.st_mode & 0o077:
        raise OSError("invalid terminal navigation lock directory")
    fd = os.open(root / digest(pane_ref)[:2], os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise Changed("另一位用户正在定位，请稍后再试") from exc
        first_write = True

        def send_once(menu, key):
            nonlocal first_write
            if operation and first_write:
                # Preserve recent claims in the same inode as the cross-process lock. A transport
                # cannot replay an uncertain write if a second connection sees the old screen.
                _claim_operation(fd, operation)
                first_write = False
            if confirm_cache and key == completion_key(menu):
                if (menu.command_revision or menu.blocking_reason == "command_approval") and not capture:
                    raise Changed("无法核对终端结果")
                _claim_operation(fd, digest(["cache-enter", menu.identity]))
            return send(menu, key)

        result = reconcile(read, send_once, snapshot, target, checked, validate, confirm_cache=confirm_cache)
        if confirm_cache and (result[0].command_revision or result[0].blocking_reason == "command_approval"):
            command_departed(result[0], capture)
        elif confirm_cache:
            # A blocked TUI can ignore Enter. Wait only for the current dialog to leave.
            until = time.monotonic() + 1.2
            while True:
                time.sleep(.06)
                after = read()
                if after is None or after.identity != result[0].identity:
                    break
                if time.monotonic() >= until:
                    raise Changed("已发送按键，尚未看到下一步。请核对终端，勿重复提交。")
        return result
    finally:
        os.close(fd)
