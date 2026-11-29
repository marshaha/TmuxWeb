"""Verify active Claude Code model and question menus against their physical screen layout."""
import re

from .screen_layout import Layout

FOOTER = "s to use this session only · Enter to save · Esc to cancel"
QUESTION_FOOTER = "Enter to select · ↑/↓ to navigate · Esc to cancel"
ANSWER = re.compile(r"(❯ |  )([1-9])\. (?:\[([ ✔])\] )?(\S.*)")
RULE = re.compile(r"─{8,}")
OPTION = re.compile(r"  (❯ |  )([1-9])\. (\S.*)")


def possible(text):
    return "Enter to save · Esc to cancel" in text or QUESTION_FOOTER in text


def parse(rows, plain):
    occupied = [i for i,r in enumerate(plain) if r.strip()]
    if occupied and plain[occupied[-1]].strip() == QUESTION_FOOTER:
        return _question(rows, plain, occupied)
    if len(occupied) < 6 or plain[occupied[-1]].strip() != FOOTER:
        return None
    footer = occupied[-1]
    heads = [i for i in occupied[:-1] if plain[i].strip() == "Select model"]
    if not heads:
        return None
    head = heads[-1]
    if (not head or not re.fullmatch(r"▔{8,}", plain[head-1].strip())
            or "\x1b[1m" not in rows[head] or "\x1b[" not in rows[footer]
            or head+1 >= footer or "--model" not in plain[head+1]):
        return None
    locations = [i for i in range(head+2, footer) if OPTION.fullmatch(plain[i])]
    if not 2 <= len(locations) <= 9:
        return None
    labels, descriptions, selected = [], [], []
    for j, i in enumerate(locations):
        match = OPTION.fullmatch(plain[i])
        if int(match[2]) != j+1:
            return None
        if match[1] == "❯ ":
            selected.append(j)
        columns = re.split(r" {2,}", match[3], maxsplit=1)
        labels.append(columns[0])
        details = columns[1:]
        next_row = locations[j+1] if j+1 < len(locations) else footer
        for row in plain[i+1:next_row]:
            if row.startswith("      ") and row.strip():
                details.append(row.strip())
            elif row.strip() and not (j+1 == len(locations) and "←/→ to adjust" in row):
                return None
        descriptions.append(" ".join(details))
    if len(selected) != 1 or any(len(desc) > 400 for desc in descriptions):
        return None
    row = locations[selected[0]]
    return Layout("Select model", labels, selected[0], None, [], [locations, descriptions, plain[head+1]],
                  row, "^  ❯ [0-9]", [head, row, footer], descriptions)


def _question(rows, plain, occupied):
    footer = occupied[-1]
    borders = [i for i in occupied if RULE.fullmatch(plain[i])]
    if len(borders) < 2 or "\x1b[" not in rows[footer]:
        return None
    start, end = borders[-2:]
    tail = [i for i in occupied if end < i < footer]
    if len(tail) != 1 or not re.fullmatch(r"  [1-9]\. Chat about this", plain[tail[0]]):
        return None
    body = [i for i in occupied if start < i < end]
    if len(body) < 5:
        return None
    tabs, title, *items = body
    if (not re.search(r"[☐☒] \S", plain[tabs]) or "\x1b[" not in rows[tabs]
            or "\x1b[1m" not in rows[title]):
        return None
    multi = plain[items[-1]] == "     Submit"
    if multi:
        if "✔ Submit" not in plain[tabs]:
            return None
        items.pop()
    labels, checked, descriptions, locations, selected = [], [], [], [], []
    for i in items:
        option = ANSWER.fullmatch(plain[i])
        if not option:
            if not labels or not plain[i].startswith("     "):
                return None
            descriptions[-1] = (descriptions[-1] + " " + plain[i].strip()).strip()
            continue
        if int(option[2]) != len(labels)+1 or (option[3] is not None) != multi:
            return None
        if option[1] == "❯ ":
            selected.append(len(labels))
        labels.append(option[4])
        checked.append(option[3] == "✔")
        descriptions.append("")
        locations.append(i)
    if (len(selected) != 1 or not 3 <= len(labels) <= 6
            or labels[-1] != ("Type something" if multi else "Type something.")
            or plain[tail[0]] != f"  {len(labels)+1}. Chat about this"
            or any(len(value)>400 for value in descriptions)):
        return None
    focused = locations[selected[0]]
    # In a multi-select, toggling the first answer changes the tick on its tab.
    # Preserve active tab styling and all labels across these legitimate redraws.
    context = [rows[tabs].replace("☒", "☐"), locations, descriptions, multi]
    return Layout(plain[title], labels, selected[0], checked if multi else None,
                  [len(labels)-1] if multi else [], context, focused, "^❯ [1-9]",
                  [title, focused, tail[0], footer], descriptions)
