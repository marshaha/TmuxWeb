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


def parse(rows, plain):
    # The active dock is the last ruled region, immediately above the status bar.
    rules = [i for i, row in enumerate(plain) if RULE.fullmatch(row)]
    if len(rules) < 2:
        return None
    top, end = rules[-2:]
    status = [s.strip() for s in plain[end + 1:] if s.strip()]
    if len(status) > 2 or (status and not re.fullmatch(r"context: .*", status[-1])):
        return None
    body = plain[top+1:end]
    if len(body) < 5:
        return None
    title = body[0].strip()
    if title == "▶ Run this command?":
        return _approval(rows, plain, top, end)
    if title == "question":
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
    return Layout(title, labels, marked[0]-first, None, [], context, marked[0], "^   ❯ ",
                  [top+1, top+2, marked[0]], [""] * len(labels))


def possible(text):
    return (("Run this command?" in text and "↑/↓ select" in text and "choose · ↵ confirm" in text)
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
    row = locations[marked[0]]
    return Layout("Run this command?", labels, marked[0], None, [3], [locations, body], row,
                  "^ +▶ [1-9]", [header, row, footer], [""]*len(labels), "\n".join(body))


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
    return Layout(question[2:], labels, chosen[0], checked if multi else None, [count-1] if multi else [],
                  context, *guard, [first, locations[chosen[0]], hint_row], descriptions)
