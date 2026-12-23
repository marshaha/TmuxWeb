"""Numbered menus rendered by the foreground Codex TUI. Only a complete command approval allows Enter."""
import re

import agent_prompts
from .screen_layout import Layout

BACK = "Press enter to confirm or esc to go back"
APPROVE = "Press enter to confirm or esc to cancel"
COMMAND = "Would you like to run the following command?"
TITLES = re.compile(r"Select Model and Effort|Update Model Permissions|Select Reasoning Level for [\w./:+-]{1,100}")
QUESTION = re.compile(r"  Question ([1-9][0-9]?)/([1-9][0-9]?) \(([0-9]+) unanswered\)")
QUESTION_OPTION = re.compile(r"  (› |  )([1-9])\. (\S.*)")
OPTION = re.compile(r"^(› |  )([1-9][0-9]?)\. (\S.*)$")


def possible(text):
    return BACK in text or APPROVE in text or ("tab to add notes" in text and "esc to interrupt" in text)


def parse(rows, plain):
    nonempty = [i for i, row in enumerate(plain) if row.strip()]
    if len(nonempty) < 5:
        return None
    end = nonempty[-1]
    footer = plain[end].strip()
    if footer.endswith("esc to interrupt"):
        return _question(rows, plain, nonempty)
    if footer not in (BACK, APPROVE) or "\x1b[" not in rows[end]:
        return None
    candidates = [i for i in nonempty[-50:-1] if (TITLES.fullmatch(plain[i].strip()) if footer == BACK else plain[i].strip() == COMMAND)]
    if not candidates:
        return None
    header = candidates[-1]
    title = plain[header].strip()
    if "\x1b[1m" not in rows[header] and "\x1b[0;1m" not in rows[header]:
        return None
    choices = [i for i in range(header+1, end) if OPTION.fullmatch(plain[i])]
    if not 2 <= len(choices) <= 20:
        return None
    labels, details, selected = [], [], []
    for n, i in enumerate(choices):
        match = OPTION.fullmatch(plain[i])
        if int(match[2]) != n + 1:
            return None
        if match[1] == "› ":
            selected.append(n)
        content = re.split(r" {2,}", match[3], maxsplit=1)
        labels.append(content[0])
        desc = content[1:]
        stop = choices[n+1] if n+1 < len(choices) else end
        for row in plain[i+1:stop]:
            if row.strip() and not row.startswith("    "):
                return None
            if row.strip():
                desc.append(row.strip())
        details.append(" ".join(desc))
    if len(selected) != 1:
        return None
    summary = revision = ""
    anchors = [header, choices[selected[0]], end]
    if footer == APPROVE:
        text = "\n".join(plain[header:end+1])
        approval = agent_prompts.codex_command_approval(text)
        if not approval or approval["selected"] != selected[0]:
            return None
        summary = "\n".join(row.strip() for row in plain[header+1:choices[0]] if row.strip())
        if not summary or len(summary) > 2000:
            return None
        # Bind the entire visible command and all choices, including wrapped prefixes.
        # Keep the final tmux predicates bounded. A clipped command stays preview-only.
        anchors = [i for i in nonempty if i >= header]
        if (len(anchors) <= 24 and all(len(plain[i]) <= 180 for i in anchors)
                and sum(plain[i].lstrip().startswith("$ ") for i in anchors) == 1
                and not any(token in summary for token in ("…", "... omitted", "… truncated"))):
            revision = approval["revision"]
        labels = [o["label"] for o in approval["options"]]
        details = [("" if n == 0 else o.get("description","")) for n,o in enumerate(approval["options"])]
    if any(len(desc) > 400 for desc in details):
        return None
    marked = choices[selected[0]]
    context = [title, plain[header+1:choices[0]], details, choices, footer]
    return Layout(title, labels, selected[0], None, [], context, marked, "^› [0-9]",
                  anchors if revision else [header, marked, end], details, summary,
                  confirmable=footer == BACK or bool(revision), command_revision=revision)


def _question(rows, plain, occupied):
    start = next((i for i in reversed(occupied) if QUESTION.fullmatch(plain[i])), None)
    if start is None or "\x1b[" not in rows[start]:
        return None
    number, count, unanswered = map(int, QUESTION.fullmatch(plain[start]).groups())
    if number > count or unanswered > count:
        return None
    body = [i for i in occupied if i > start]
    if len(body) < 4:
        return None
    title, *content = body
    if not plain[title].startswith("  ") or "\x1b[" not in rows[title]:
        return None
    footer = next((i for i in content if plain[i].strip().startswith("tab to add notes")), None)
    if footer is None or "\x1b[" not in rows[footer]:
        return None
    # Narrow terminals wrap the footer at a separator and drop the separator glyph.
    hints = [part.strip() for i in content if i >= footer for part in plain[i].split("|") if part.strip()]
    if (hints[:1] != ["tab to add notes"] or len(hints) < 3 or hints[1] not in
            ("enter to submit answer", "enter to submit all") or
            hints[2:] != (["←/→ to navigate questions"] if count > 1 else []) + ["esc to interrupt"]):
        return None
    locations, labels, descriptions, selected = [], [], [], []
    for i in content:
        if i >= footer:
            break
        option = QUESTION_OPTION.fullmatch(plain[i])
        if not option:
            if not labels or not plain[i].startswith("        "):
                return None
            descriptions[-1] = (descriptions[-1]+" "+plain[i].strip()).strip()
            continue
        if int(option[2]) != len(labels)+1:
            return None
        if option[1] == "› ":
            selected.append(len(labels))
        columns = re.split(r" {2,}", option[3], maxsplit=1)
        locations.append(i)
        labels.append(columns[0])
        descriptions.append(columns[1] if len(columns)>1 else "")
    if (len(selected) != 1 or not 2 <= len(labels) <= 9 or labels[-1] != "None of the above"
            or descriptions[-1] != "Optionally, add details in notes (tab)." or any(len(d)>400 for d in descriptions)):
        return None
    focused = locations[selected[0]]
    if "\x1b[1m" not in rows[focused]:
        return None
    return Layout(plain[title].strip(), labels, selected[0], None, [len(labels)-1],
                  [plain[start], locations, hints, descriptions], focused, "^  › [1-9]",
                  [start, title, focused, footer], descriptions, confirmable=True)
