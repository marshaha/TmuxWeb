"""Shared search syntax for cached and live sidebar documents and Home."""
import re
from pathlib import Path


# This same table is embedded in the versioned sidebar bundle, including for
# offline transcript searches. Each class consumes exactly one original character.
_TABLE = Path(__file__).resolve().parents[1] / "web/vendor/opencc/variants.txt"
HAN_GROUPS = _TABLE.read_text(encoding="utf-8").splitlines()
_CLASSES = {c: "[" + group + "]" for group in HAN_GROUPS for c in group}


def literal(word):
    if word.isascii() or not any(c in _CLASSES for c in word):
        return word
    return re.compile("".join(_CLASSES.get(c) or re.escape(c) for c in word), re.IGNORECASE)


def compile_groups(terms):
    return [[literal(word) for word in parts(term)] for term in terms]


def tokens(query):
    return re.findall(r'"[^"]+"|“[^”]+”|\S+', query.lower())


def parts(token):
    if len(token) > 2 and (token[0], token[-1]) in (('"', '"'), ('“', '”')):
        return [token[1:-1]]
    return [part for part in token.split("*") if part] or [token]


def positions(text, groups):
    """AND between groups, ordered literal pieces inside one wildcard group."""
    folded = None
    found = []
    for words in groups:
        offset = 0
        for word in words:
            if isinstance(word, str):
                if folded is None:
                    folded = text.lower()
                at = folded.find(word, offset)
                if at < 0:
                    return None
                offset = at + len(word)
            else:
                hit = word.search(text, offset)
                if not hit:
                    return None
                at, offset = hit.span()
            found.append((at, offset))
    return sorted(found)


def excerpt(text, spans, limit):
    first, last = spans[0][0], spans[-1][1]
    if last - first > limit and len(spans) > 1:
        left = max(0, first - 12)
        right = last - limit // 2 + 12
        return (("…" if left else "") + text[left:left + limit // 2] + "…" +
                text[right:right + limit // 2] + ("…" if right + limit // 2 < len(text) else ""))
    start = max(0, first - limit // 4, min(first, last - limit))
    return ("…" if start else "") + text[start:start + limit] + ("…" if start + limit < len(text) else "")


class HomeMatcher:
    """The UI opts into shared syntax. Keep implicit regex for legacy API callers."""
    def __init__(self, query, shared):
        self.regex = None
        self.terms = tokens(query)
        self.mode = "literal"
        explicit = query.startswith("re:") and len(query) > 3
        legacy = (not shared and len(self.terms) == 1 and query[0] not in '"“'
                  and any(char in ".+?[](){}|^$\\" for char in query))
        if explicit or legacy:
            source = query[3:] if explicit else query
            try:
                self.regex = re.compile(source, re.IGNORECASE)
                self.mode = "regex"
            except re.error:
                self.regex = re.compile(re.escape(source), re.IGNORECASE)
                self.mode = "literal-fallback"
        elif any(len(parts(term)) > 1 for term in self.terms):
            self.mode = "ordered"
        elif len(self.terms) > 1:
            self.mode = "all"
        elif parts(self.terms[0]) != self.terms:
            self.mode = "phrase"
        self.groups = [] if self.regex else compile_groups(self.terms)

    def find(self, text):
        if self.regex:
            hit = self.regex.search(text)
            return [hit.span()] if hit else None
        return positions(text, self.groups)

    def __call__(self, text):
        return bool(self.find(str(text or "")))
