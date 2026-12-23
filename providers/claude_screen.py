"""Verify active Claude Code model and question menus against their physical screen layout."""
import re

from .screen_layout import Layout

FOOTER = "s to use this session only · Enter to save · Esc to cancel"
QUESTION_FOOTER = "Enter to select · ↑/↓ to navigate · Esc to cancel"
ANSWER = re.compile(r"(❯ |  )([1-9])\. (?:\[([ ✔])\] )?(\S.*)")
RULE = re.compile(r"─{8,}")
OPTION = re.compile(r"  (❯ |  )([1-9])\. (\S.*)")
# Claude Code 2.1.3xx draws AskUserQuestion as "Ask · Header" (one question) or
# as a tab strip "Ask  A  B  Submit" (several), with the footer on the last row.
ASK_FOOT = re.compile(r"  ↑/↓ to navigate · (?:.+ · )?esc to cancel")
ASK_ROW = re.compile(r"  (❯ |  )([1-9])\. (?:\[([ ✔])\] )?(\S.*)")
ASK_END = re.compile(r"  (❯ |  )   (Submit|Next)")
ASK_TAB = re.compile(r"\x1b\[1;7m (.+?) \x1b\[0m")
ASK_FREE = ("Type something else", "Type something.", "Type something")


def possible(text):
    return (("Do you want to proceed?" in text and "Esc to cancel" in text) or "Enter to save · Esc to cancel" in text or QUESTION_FOOTER in text
            or ("↑/↓ to navigate · " in text and "esc to cancel" in text))


def parse(rows, plain):
    occupied = [i for i,r in enumerate(plain) if r.strip()]
    if occupied and plain[occupied[-1]].strip() == "Esc to cancel":
        return _approval(rows, plain, occupied)
    if occupied and plain[occupied[-1]].strip() == QUESTION_FOOTER:
        return _question(rows, plain, occupied)
    if occupied and ASK_FOOT.fullmatch(plain[occupied[-1]]):
        return _ask(rows, plain, occupied)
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
                  row, "^  ❯ [0-9]", [head, row, footer], descriptions, confirmable=True)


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
                  [len(labels)-1], context, focused, "^❯ [1-9]",
                  [title, focused, tail[0], footer], descriptions, confirmable=not multi)


def _approval(rows, plain, occupied):
    # Only the foreground, styled Bash dialog with the command visible can grant permission.
    heads = [i for i in occupied if plain[i].strip() == "Bash command" and "\x1b[" in rows[i]]
    if not heads:
        return None
    visible = [i for i in occupied if i >= heads[-1]]
    if not 7 <= len(visible) <= 24 or any(len(plain[i]) > 180 or "…" in plain[i] for i in visible):
        return None
    head, *body, question, one, two, three, footer = visible
    if (plain[question].strip() != "Do you want to proceed?" or "\x1b[" not in rows[footer]
            or not body or any(not plain[i].startswith(" ") for i in body)):
        return None
    labels = ["Yes", "Yes, and don't ask again this session", "No, and tell Claude what to do differently"]
    selected = []
    for n,i in enumerate((one, two, three)):
        match = re.fullmatch(r" *(❯ )?([1-3])\. (.+)", plain[i])
        if not match or int(match[2]) != n+1 or match[3] != labels[n]:
            return None
        if match[1] and "\x1b[" in rows[i]:
            selected.append(n)
        elif match[1]:
            return None
    summary = "\n".join(plain[i].strip() for i in body)
    if len(selected) != 1 or len(summary) > 2000:
        return None
    active = (one, two, three)[selected[0]]
    return Layout(plain[question].strip(), labels, selected[0], None, [], [head, question, footer],
                  active, "^ *❯ [1-3]", visible, [""]*3, summary,
                  blocking_reason="command_approval", confirmable=True)


def _ask(rows, plain, occupied):
    footer = occupied[-1]
    borders = [i for i in occupied if RULE.fullmatch(plain[i])]
    if not borders or "\x1b[" not in rows[footer]:
        return None
    body = [i for i in occupied if borders[-1] < i < footer]
    if len(body) < 4 or not rows[body[0]].startswith("  \x1b[1mAsk\x1b[0m"):
        return None
    head, items = body[0], body[1:]
    if plain[head].startswith("  Ask · "):
        tabs = plain[head]
    else:
        # Answering a question adds a tick to its tab. The active tab and the
        # names identify the question; the ticks do not.
        active = ASK_TAB.findall(rows[head])
        if len(active) != 1 or not plain[head].endswith("Submit"):
            return None
        tabs = " ".join(plain[head].replace("✔", " ").split()) + " | " + active[0].replace("✔", "").strip()
        if active[0].strip() == "Submit":
            return _ask_review(rows, plain, head, items, footer, tabs)
    first = next((n for n, i in enumerate(items) if ASK_ROW.fullmatch(plain[i])), 0)
    if not first or any(not plain[i].startswith("  ") for i in items[:first]):
        return None
    title = " ".join(plain[i].strip() for i in items[:first])
    if len(title) > 160:
        title = title[:159] + "…"
    labels, checked, descriptions, locations, selected = [], [], [], [], []
    multi, end = None, None
    for i in items[first:]:
        row = plain[i]
        closing = ASK_END.fullmatch(row)
        if closing and multi and i == items[-1]:
            end = closing
            continue
        option = ASK_ROW.fullmatch(row)
        if not option:
            if not labels or not row.startswith("     "):
                return None
            descriptions[-1] = (descriptions[-1] + " " + row.strip()).strip()
            continue
        if multi is None:
            multi = option[3] is not None
        if int(option[2]) != len(labels)+1 or (option[3] is not None) != multi:
            return None
        if option[1] == "❯ ":
            selected.append(len(labels))
        labels.append(option[4] if len(option[4]) <= 160 else option[4][:159] + "…")
        checked.append(option[3] == "✔")
        descriptions.append("")
        locations.append(i)
    if not 3 <= len(labels) <= 9 or labels[-1] not in ASK_FREE or bool(end) != bool(multi):
        return None
    locked, submit = [len(labels)-1], None
    if multi:
        # The answer is confirmed on the row under the options, so it takes part in navigation.
        submit = len(labels)
        if end[1] == "❯ ":
            selected.append(submit)
        labels.append(end[2])
        checked.append(False)
        descriptions.append("")
        locations.append(items[-1])
        locked.append(submit)
    if len(selected) != 1 or any(len(value) > 400 for value in descriptions):
        return None
    focused = locations[selected[0]]
    return Layout(title, labels, selected[0], checked if multi else None, locked,
                  [tabs, locations, descriptions, bool(multi)], focused, "^  ❯ ",
                  [head, focused, footer], descriptions, confirmable=True, submit=submit)


def _ask_review(rows, plain, head, items, footer, tabs):
    if len(items) < 3:
        return None
    answers, choices = items[:-2], items[-2:]
    found = [ASK_ROW.fullmatch(plain[i]) for i in choices]
    if (not all(found) or [m[2] for m in found] != ["1", "2"] or any(m[3] is not None for m in found)
            or [m[4] for m in found] != ["Submit answers", "Cancel"]
            or any(ASK_ROW.fullmatch(plain[i]) or not plain[i].startswith("  ") for i in answers)):
        return None
    selected = [n for n, m in enumerate(found) if m[1] == "❯ "]
    summary = "\n".join(" ".join(plain[i].split()) for i in answers)
    if len(selected) != 1 or len(summary) > 2000:
        return None
    focused = choices[selected[0]]
    return Layout("确认提交这些回答？", ["Submit answers", "Cancel"], selected[0], None, [], [tabs, summary],
                  focused, "^  ❯ ", [head, focused, footer], ["", ""], summary, confirmable=True)
