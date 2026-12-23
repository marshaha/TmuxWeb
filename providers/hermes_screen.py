"""Hermes clarify widgets on the Ink and classic terminal surfaces."""
import re

import agent_prompts
from .screen_layout import Layout

HEAD = re.compile(r" +ask ([1-9]) questions?")
HEADING = re.compile(r" [▸·✓] (\S.*)")
OPTION = re.compile(r"   (▸ |  )(?:\[([ x])\] )?([1-9])\. (\S.*)")
HINT = re.compile(r"(\d)/(\d) answered · (Space toggle · )?↑/↓ select · Enter "
                  r"(?:lock answer|confirm and continue) · Tab/Shift\+Tab switch question · Esc/Ctrl\+C cancel")


def possible(text):
    return ("↑/↓ select · Enter confirm" in text and "╚" in text) or ("answered · " in text and "↑/↓ select" in text) or (
        "↑/↓" in text and ("Enter to lock" in text or "Enter 锁定" in text or "Enter 鎖定" in text))


def parse(rows, plain):
    if any("↑/↓ select · Enter confirm · 1-" in line for line in plain):
        return _approval(rows, plain)
    headings = [i for i,row in enumerate(plain) if HEAD.fullmatch(row)]
    if not headings:
        return _classic(plain)
    top = headings[-1]
    count = int(HEAD.fullmatch(plain[top])[1])
    footer = next((i for i in range(top+2, len(plain)) if re.match(r" +\d/\d answered · ", plain[i])), None)
    if footer is None or "\x1b[1m" not in rows[top]:
        return None
    status = next((i for i in range(footer+1, len(plain)) if re.match(r" *─+ waiting for input…", plain[i])), None)
    if status is None or any(s.strip() for s in plain[status+1:]) or status-footer > 5:
        return None
    hint = " ".join(row.strip() for row in plain[footer:status] if row.strip())
    match = HINT.fullmatch(hint)
    if not match or int(match[2]) != count or int(match[1]) >= count:
        return None
    multi = bool(match[3])
    groups = [i for i in range(top+1, footer) if HEADING.fullmatch(plain[i])]
    if len(groups) != count:
        return None
    choices = [i for i in range(top+1, footer) if OPTION.fullmatch(plain[i])]
    if not 2 <= len(choices) <= 9 or choices != list(range(choices[0], choices[-1]+1)):
        return None
    active = next((i for i in reversed(groups) if i < choices[0]), None)
    if active is None or plain[active].lstrip().startswith("·") or "\x1b[1m" not in rows[active]:
        return None
    labels, checked, selected = [], [], []
    for n, i in enumerate(choices):
        row = OPTION.fullmatch(plain[i])
        other = n == len(choices)-1
        if int(row[3]) != n+1 or (row[2] is not None) != (multi and not other):
            return None
        labels.append(row[4])
        checked.append(row[2] == "x")
        if row[1] == "▸ ":
            selected.append(n)
    if len(selected) != 1 or labels[-1] != "Other (type your answer)":
        return None
    row = choices[selected[0]]
    if "\x1b[" not in rows[row]:
        return None
    context = [choices, [(i, plain[i]) for i in range(top, footer) if i not in choices], hint]
    return Layout(HEADING.fullmatch(plain[active])[1], labels, selected[0], checked if multi else None,
                  [len(choices)-1], context, row, "^   ▸ ", [top, active, row, footer],
                  [""] * len(labels), confirmable=True)


def _classic(plain):
    prompt = agent_prompts.hermes_question("\n".join(plain), {"provider":"hermes", "id":"screen"})
    if not prompt:
        return None
    headers = [i for i,r in enumerate(plain) if r.strip().startswith("╭") and
               any(s in r for s in (" needs your input", "需要你的回答", "需要你的回覆"))]
    top = headers[-1]
    end = next((i for i in range(top+1, len(plain)) if plain[i].strip().startswith("╰")), None)
    if end is None:
        return None
    marked = [i for i in range(top+1, end) if re.search(r"│\s*❯ \d\.", plain[i])]
    if len(marked) != 1:
        return None
    labels = [o["label"] for o in prompt["options"]]
    context = [re.sub(r"(│\s*)❯ (\d\.)", r"\1  \2", row).strip(" │") for row in plain[top:end]]
    # The classic renderer may pad the entire box when changing the current row.
    context = [re.sub(r"^❯ (?=\d\.)", "", line).strip() for line in context]
    return Layout(prompt["title"], labels, prompt["selected"], None, [len(labels)-1], context, marked[0], "│ *❯ [0-9]",
                  [top, marked[0], end, end+1], [""] * len(labels), confirmable=True)


def _approval(rows, plain):
    """Hermes Ink draws the active approval immediately above its live status line."""
    occupied = [i for i, line in enumerate(plain) if line.strip()]
    if not occupied or not re.match(r" *─+ approval needed(?:\s|$)", plain[occupied[-1]]):
        return None
    edges = [i for i in occupied if re.fullmatch(r" *╔═{8,}╗", plain[i])]
    if not edges:
        return None
    start, end = edges[-1], occupied[-2]
    if (not re.fullmatch(r" *╚═{8,}╝", plain[end]) or not 7 <= end-start <= 23
            or occupied[-1]-end > 5):
        return None
    content = []
    for i in range(start+1,end):
        match = re.fullmatch(r" *║ (.*)║", plain[i])
        if not match or len(plain[i]) > 180 or "…" in plain[i]:
            return None
        content.append(match[1].rstrip())
    title, footer = content[0], content[-1]
    hint = re.fullmatch(r"↑/↓ select · Enter confirm · 1-([345]) quick pick · Esc/Ctrl\+C deny", footer)
    if (not hint or not title.startswith("⚠ approval required · ")
            or "\x1b[" not in rows[start+1] or "\x1b[" not in rows[end-1]):
        return None
    count = int(hint[1])
    labels = ["Allow once", "Allow this session", "Always allow"][:count-2]
    labels += ["Deny", "No, and tell Hermes what to do instead"]
    command = content[1:-count-1]
    if not command or any(not line.startswith(" ") or "press v to" in line for line in command):
        return None
    summary = "\n".join(line[1:] for line in command)
    if not summary.strip() or len(summary)>2000:
        return None
    selected = []
    for n, label in enumerate(labels):
        text = content[-count-1+n]
        if text[2:] != f"{n+1}. {label}" or text[:2] not in ("▸ ", "  "):
            return None
        if text.startswith("▸ "):
            selected.append(n)
    if len(selected)!=1:
        return None
    focused = end-1-count+selected[0]
    return Layout(title, labels, selected[0], None, [count-1], [start, end, footer, command],
                  focused, "^ *║ ▸ [1-5]", list(range(start+1,end)), [""]*count,
                  summary, blocking_reason="command_approval", confirmable=True)
