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
    return ("answered · " in text and "↑/↓ select" in text) or (
        "↑/↓" in text and ("Enter to lock" in text or "Enter 锁定" in text or "Enter 鎖定" in text))


def parse(rows, plain):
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
                  [len(choices)-1] if multi else [], context, row, "^   ▸ ", [top, active, row, footer],
                  [""] * len(labels))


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
    return Layout(prompt["title"], labels, prompt["selected"], None, [], context, marked[0], "│ *❯ [0-9]",
                  [top, marked[0], end], [""] * len(labels))
