"""Recognize the live Kimi Code dock with a hidden hardware cursor."""
import re
from .screen_layout import Layout

SGR = re.compile(r"\x1b\[[0-9;:]*m")
RULE = re.compile(r" *─{8,} *")
QUESTION_HINT = re.compile(r"↑↓ select\s+1-(\d) / ↵ (choose|toggle)(?:\s+←/→/tab switch)?\s+esc cancel")
SINGLE = re.compile(r" *(→ )?\[(\d)\] (\S.*)")
MULTI = re.compile(r" *\[([ ✓])\] (\S.*)")
KIMI_HINTS = {"Trust this folder?": "↑↓ navigate · Enter select · Esc exit",
              "Select a model  (type to search)": "Tab toggle provider · ↑↓ navigate · Enter select · Alt+S session-only · Esc cancel"}


def _style(row):
    """Compare the theme's own accent and bold attributes at the first printed character."""
    prefix = re.match(r"(?: |\x1b\[[0-9;:]*m)*", row)[0]
    return tuple(SGR.findall(prefix))


CACHE_HINT = "↑↓ navigate · Enter select · Esc cancel"
CACHE_COST = "Cache expired — the next message re-sends the entire history at full price."
CACHE_TITLE_PREFIX = "This session has been idle for "
CACHE_TITLE = re.compile(r"This session has been idle for ([0-9]+[mhd](?: [0-9]+[mh])?) and is ~([0-9]+(?:\.[0-9]+)?[kM]?) tokens\.")
CACHE_CHOICES = [
    ("Compact and continue", "one-time compact cost · cheapest way to keep this topic", "压缩后继续，保留当前话题。"),
    ("Start a new session", "zero context cost · best for a new task", "新开会话，不沿用当前上下文。"),
    ("Continue as-is", "full history kept · highest cost per turn", "继续使用完整历史，本次会重新计费。"),
    ("Don't ask me again", "", "关闭今后的缓存过期提醒。"),
]


def _marked(prefix, label):
    """The selected row, spelled out. Kimi draws your own messages and its queue with the same
    ``❯`` marker, so the marker alone also matches the conversation above the menu. Only plain
    characters go in: the pattern is evaluated inside a tmux format."""
    return prefix + "".join(c if c.isalnum() or c == " " or ord(c) > 127 else "." for c in label[:60])


def _visible_prefix(text, expected, minimum):
    # Kimi truncates physical dock lines to the available width.
    if text == expected:
        return True
    prefix = text.removesuffix("...").removesuffix("…")
    return prefix != text and len(prefix) >= minimum and expected.startswith(prefix)


def _status_bar(status):
    """The dock sits directly above Kimi's status bar: the model and folder, then the context meter.
    The permission mode leads the bar only when it is not the default one."""
    if len(status) == 2:
        return status[-1].startswith("context: ")
    return len(status) == 1 and bool(re.search(r"(?:^(?:Always Ask|Ask When Needed|Never Ask)\b)|context: ", status[0]))


SWITCH_TITLE = re.compile(r"Switch model\?(?:\s{2,}\S.*)?|Switch effort from \S.* to \S.*\?")
SWITCH_NOTES = {"Start a new session": "新开会话，不沿用当前上下文。",
                "Compact and continue": "压缩后继续，保留当前话题。",
                "Continue as-is": "保留完整历史继续，用量可能增加。",
                "Confirm switch": "确认切换。",
                "Cancel": "不切换，保持当前设置。"}


def _switch(rows, plain, top, end, status):
    """Kimi asks how to carry the conversation over before it changes model or effort."""
    body = plain[top+1:end]
    if len(body) < 6 or body[2].strip() or body[-1].strip() or not _status_bar(status):
        return None
    title = body[0].strip()
    indent = len(body[0]) - len(body[0].lstrip())
    if (not SWITCH_TITLE.fullmatch(title) or not _visible_prefix(body[1].strip(), CACHE_HINT, 20)
            or not SGR.search(rows[top+1])):
        return None
    option = re.compile(" " * (indent+1) + r"(❯ |  )(\S.*)")
    first = len(body) - 1
    while first > 3 and option.fullmatch(body[first-1]):
        first -= 1
    choices = [option.fullmatch(line) for line in body[first:-1]]
    notes = [line.strip() for line in body[3:first]]
    if not 2 <= len(choices) <= 6 or any(not line or len(line) > 300 for line in notes):
        return None
    labels, descriptions, selected = [], [], []
    for n, match in enumerate(choices):
        label, _, detail = match[2].partition("  ")
        if match[1] == "❯ ":
            if not SGR.search(rows[top+1+first+n]):
                return None
            selected.append(n)
        labels.append(label)
        descriptions.append(SWITCH_NOTES.get(label, detail.strip()))
    if len(selected) != 1:
        return None
    row = top+1+first+selected[0]
    change = title.partition("?")[2].strip()
    summary = "\n".join(filter(None, [change, *notes, "Kimi 正在等你选择，选好后才会继续。"]))
    heading = "Kimi 切换模型前需要确认" if title.startswith("Switch model?") else "Kimi 切换推理强度前需要确认"
    return Layout(heading, labels, selected[0], None, [], [top, title, notes], row,
                  _marked("^ +❯ ", labels[selected[0]]), [top+1, top+2, row], descriptions, summary, confirmable=True)


def _cache_hint(rows, plain, top, end, status):
    body = [line.strip() for line in plain[top+1:end]]
    if len(body) != 9 or body[2] or body[-1]:
        return None
    if not _status_bar(status):
        return None
    title = CACHE_TITLE.fullmatch(body[0])
    if not title and not (body[0].startswith(CACHE_TITLE_PREFIX) and body[0].endswith(("...", "…"))
                          and re.fullmatch(r"[0-9]+[mhd]?[0-9mhd .a-z~kM…]*", body[0][len(CACHE_TITLE_PREFIX):])):
        return None
    if not (_visible_prefix(body[1], CACHE_HINT, 20) and _visible_prefix(body[3], CACHE_COST, 17)):
        return None
    selected = []
    labels, descriptions = [], []
    for i, (label, explanation, description) in enumerate(CACHE_CHOICES):
        row = top+5+i
        match = re.fullmatch(r" +(❯ )?" + re.escape(label) + r"(.*)", plain[row])
        if not match:
            return None
        suffix = match[2].strip()
        if not _visible_prefix(suffix, explanation, 0):
            return None
        if match[1]:
            if not SGR.search(rows[row]) or not SGR.search(rows[top+1]):
                return None
            selected.append(i)
        labels.append(label)
        descriptions.append(description)
    if len(selected) != 1:
        return None
    index = selected[0]
    row = top+5+index
    facts = f"已空闲 {title[1]}，上下文约 {title[2]} tokens。" if title else ""
    return Layout("Kimi 缓存已过期，如何继续？", labels, index, None, [], [top, body[0]], row,
                  _marked("^ +❯ ", labels[index]), [top+1, top+2, top+4, row], descriptions,
                  facts + "Kimi 正在等你选择。若刚发送了消息，请先处理此提示。",
                  blocking_reason="kimi_cache_expiry", confirmable=True)


def parse(rows, plain):
    # The active dock is the last ruled region, immediately above the status bar.
    rules = [i for i, row in enumerate(plain) if RULE.fullmatch(row)]
    if len(rules) < 2:
        return None
    top, end = rules[-2:]
    status = [s.strip() for s in plain[end + 1:] if s.strip()]
    if end > top+1 and plain[top+1].strip().startswith(CACHE_TITLE_PREFIX):
        return _cache_hint(rows, plain, top, end, status)
    if end > top+1 and plain[top+1].strip().startswith(("Switch model?", "Switch effort from ")):
        return _switch(rows, plain, top, end, status)
    if len(status) > 2 or (status and not re.fullmatch(r"context: .*", status[-1])):
        return None
    body = plain[top+1:end]
    if len(body) < 5:
        return None
    title = body[0].strip()
    if title == "▶ Run this command?":
        return _approval(rows, plain, top, end)
    if title == "question":
        if any(s.strip() == "Review your answer before submit" for s in body):
            return _review(rows, plain, top, end)
        return _kimi_question(rows, plain, top, end)
    if title not in KIMI_HINTS or body[1].strip() != KIMI_HINTS[title]:
        return None
    marked = [i for i in range(top+3, end) if re.fullmatch(r"   ❯ \S.*", plain[i])]
    if len(marked) != 1 or not _style(rows[marked[0]]):
        return None
    first = last = marked[0]
    while first > top+3 and re.fullmatch(r"     \S.*", plain[first-1]):
        first -= 1
    while last+1 < end and re.fullmatch(r"     \S.*", plain[last+1]):
        last += 1
    labels = [s[5:] for s in plain[first:last+1]]
    if title == "Trust this folder?" and labels != ["Trust and continue", "Exit"]:
        return None
    context = (body[:first-top-1], body[last-top:])
    summary = "\n".join(s.strip() for s in plain[top+3:first] if s.strip())
    if len(summary) > 2000:
        return None
    return Layout(title, labels, marked[0]-first, None, [], context, marked[0], _marked("^   ❯ ", labels[marked[0]-first]),
                  [top+1, top+2, marked[0]], [""] * len(labels), summary, confirmable=True)


QUEUE_FOOT = re.compile(r"\s*(?:\d+ queued \S )?↑ to edit \S (ctrl-s to steer immediately|will send after (?:current task|compaction))\s*")
QUEUE_ROW = re.compile(r"\s{0,4}❯ (\S.*)")


def native_queue(text):
    """Kimi's own queue, as drawn above its input box: the waiting messages (one line each,
    cut short by Kimi) and whether Ctrl+S would send them into the running turn now.
    None when the screen shows no queue. The rule Kimi draws above the block is required,
    so a transcript that merely quotes the hint is not taken for a queue."""
    lines = SGR.sub("", text).splitlines()
    for foot in range(len(lines) - 1, 0, -1):
        hint = QUEUE_FOOT.fullmatch(lines[foot])
        if not hint:
            continue
        items, row = [], foot - 1
        while row >= 0 and (found := QUEUE_ROW.fullmatch(lines[row])):
            items.append(found[1].rstrip())
            row -= 1
        if not items or row < 0 or not RULE.fullmatch(lines[row]):
            return None
        return {"items": items[::-1][:20], "steer": hint[1].startswith("ctrl-s")}
    return None


def possible(text):
    return (("Review your answer before submit" in text and "1/2 choose" in text)
            or any(title in text and hint in text for title, hint in KIMI_HINTS.items())
            or ("Compact and continue" in text and "Continue as-is" in text and "Cache expired" in text)
            or (("Switch model?" in text or "Switch effort from " in text) and "Enter select" in text)
            or ("Run this command?" in text and "↑/↓ select" in text and "choose · ↵ confirm" in text)
            or ("─" in text and "↑↓ select" in text and (" / ↵ choose" in text or " / ↵ toggle" in text)))


def _approval(rows, plain, top, end):
    nonempty = [i for i in range(top+1, end) if plain[i].strip()]
    if len(nonempty) < 6:
        return None
    header, footer = nonempty[0], nonempty[-1]
    hint = re.fullmatch(r"↑/↓ select · (1(?:/[2-9])+) choose · ↵ confirm", plain[footer].strip())
    if not hint or "\x1b[" not in rows[header] or "\x1b[" not in rows[footer]:
        return None
    choice = re.compile(r" *(▶ )?([1-9])\. (.+)")
    locations = [i for i in nonempty[1:-1] if choice.fullmatch(plain[i])]
    numbers = hint[1].split("/")
    if not locations or len(locations) != len(numbers) or locations != list(range(locations[0], locations[-1]+1)):
        return None
    labels, marked = [], []
    for j, i in enumerate(locations):
        m = choice.fullmatch(plain[i])
        if m[2] != numbers[j] or int(m[2]) != j+1:
            return None
        labels.append(m[3])
        if m[1]:
            marked.append(j)
    if (labels != ["Approve once", "Approve for this session", "Reject", "Reject with feedback"] or len(marked) != 1
            or any(plain[i].strip() for i in range(locations[-1]+1, footer))):
        return None
    body = [s.strip() for s in plain[header+1:locations[0]] if s.strip()]
    if not any(s.startswith("$ ") for s in body) or len("\n".join(body)) > 2000:
        return None
    if len(nonempty) > 24 or any(len(plain[i]) > 180 or "…" in plain[i] for i in nonempty):
        return None
    row = locations[marked[0]]
    return Layout("Run this command?", labels, marked[0], None, [3], [locations, body], row,
                  "^ +▶ [1-9]", nonempty, [""]*len(labels), "\n".join(body),
                  blocking_reason="command_approval", confirmable=True)


def _kimi_question(rows, plain, top, end):
    body = [(i, plain[i].strip()) for i in range(top+2, end) if plain[i].strip()]
    if len(body) < 5 or not _style(rows[top+1]):
        return None
    hint_row, hint = body[-1]
    match = QUESTION_HINT.fullmatch(hint)
    if not match:
        return None
    count, multi = int(match[1]), match[2] == "toggle"
    if not 2 <= count <= 5 or not re.search(r"(?:^|\s)Submit$", body[0][1]):
        return None
    first, question = body[1]
    if not question.startswith("? "):
        return None
    accent = _style(rows[first])
    if not accent:
        return None
    labels, chosen, checked, locations, descriptions = [], [], [], [], []
    for idx, text in body[2:-1]:
        option = (MULTI if multi else SINGLE).fullmatch(plain[idx])
        if not option:
            # Option descriptions are deeply indented; clipped or unrecognized rows stop navigation.
            if not labels or not plain[idx].startswith("        "):
                return None
            descriptions[-1] = (descriptions[-1] + " " + text).strip()
            continue
        locations.append(idx)
        descriptions.append("")
        if multi:
            is_checked = option[1] == "✓"
            checked.append(is_checked)
            style = _style(rows[idx])
            if not style:
                return None
            focused = ("\x1b[1m" in style) if is_checked else (style == accent)
        else:
            if int(option[2]) != len(labels)+1:
                return None
            focused = bool(option[1])
        if focused:
            chosen.append(len(labels))
        labels.append(option[2] if multi else option[3])
    if len(labels) != count or len(chosen) != 1 or labels[-1] != "Other":
        return None
    # The selected tab's background is part of the question identity, even for duplicate questions.
    context = [rows[body[0][0]], hint, [(i, plain[i]) for i in range(first, hint_row) if i not in locations], locations]
    guard = (hint_row, "^ +↑↓ select") if multi else (locations[chosen[0]], "^ +→ ")
    return Layout(question[2:], labels, chosen[0], checked if multi else None, [count-1],
                  context, *guard, [first, locations[chosen[0]], hint_row], descriptions,
                  blocking_reason="kimi_next" if multi else "question_next",
                  confirmable=not multi or "tab switch" in hint)


def _review(rows, plain, top, end):
    body = [i for i in range(top+2, end) if plain[i].strip()]
    if len(body) < 8 or not _style(rows[top+1]):
        return None
    tabs, title, *answers, prompt, one, two, footer = body
    if (not plain[tabs].strip().endswith("Submit") or plain[title].strip() != "Review your answer before submit"
            or not _style(rows[title]) or plain[prompt].strip() != "Ready to submit your answers?"
            or not re.fullmatch(r"↑↓ select\s+1/2 choose\s+↵ confirm\s+(?:←/→/tab switch\s+)?esc cancel",
                                plain[footer].strip()) or not _style(rows[footer])):
        return None
    labels = ["Submit", "Cancel"]
    marked = []
    for n,i in enumerate((one,two)):
        match = SINGLE.fullmatch(plain[i])
        if not match or int(match[2]) != n+1 or match[3] != labels[n] or not _style(rows[i]):
            return None
        if match[1]:
            marked.append(n)
    summary = "\n".join(plain[i].strip() for i in answers)
    if (len(marked) != 1 or len(summary) > 2000 or not summary.startswith("Q  ")
            or "Not answered" in summary or not any(plain[i].strip().startswith("→  ") for i in answers)):
        return None
    active = (one,two)[marked[0]]
    return Layout(plain[prompt].strip(), labels, marked[0], None, [], [plain[tabs], answers, one, two],
                  active, "^ +→ .[12]. (Submit|Cancel)$", [title, prompt, active, footer], ["", ""], summary, confirmable=True)
