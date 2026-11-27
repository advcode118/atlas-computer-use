"""Shared conservative tokenisation and slot-span checks for deterministic task-shape reuse."""
from __future__ import annotations

import re
import unicodedata

# Operators are meaningful tokens, signed numbers keep their sign, and punctuation inside identifiers
# such as C++, Node.js and A&B stays attached to the token.
TASK_TOKEN = re.compile(
    r"(?u)<=|>=|!=|[<>=]|[+-]?\d+(?:[.,:/-]\d+)*(?!\w)|\w+(?:[._:/&-]\w+)*(?:\+\+|#)?|[£$€¥]")
_QUOTE_CLOSE = {"'": "'", '"': '"', "“": "”", "‘": "’"}
_QUOTE_CHARS = set(_QUOTE_CLOSE) | set(_QUOTE_CLOSE.values())


def canon(token: str) -> str:
    return unicodedata.normalize("NFKC", token).casefold()


def _quote_delimiter(text: str, i: int) -> bool:
    ch = text[i]
    if ch not in _QUOTE_CHARS:
        return False
    if ch in "'\"":
        before = text[i - 1] if i else ""
        after = text[i + 1] if i + 1 < len(text) else ""
        return not (before.isalnum() and after.isalnum())  # Harry's is an apostrophe, not a delimiter
    return True


def lex(text: str) -> list[tuple[str, int, int]]:
    """(canonical token, start, end), with quote style ignored for anchoring.

    Outside quotes the compact token regex keeps operators, signs and identifier punctuation explicit.
    Inside a quoted span every non-whitespace character belongs to the token, so quoted literals such as
    'C++', "Node.js", 'A&B' and 'x=y' keep their full interior punctuation instead of being fragmented.
    """
    out = []
    i, close = 0, None
    while i < len(text):
        ch = text[i]
        if _quote_delimiter(text, i):
            if close is not None and ch == close:
                close = None
            elif close is None and ch in _QUOTE_CLOSE and (
                    ch not in "'\"" or (i + 1 < len(text) and not text[i + 1].isspace())):
                close = _QUOTE_CLOSE[ch]
            i += 1
            continue
        if ch.isspace():
            i += 1
            continue
        if close is not None:
            j = i
            while j < len(text) and not text[j].isspace() and not _quote_delimiter(text, j):
                j += 1
            out.append((canon(text[i:j]), i, j))
            i = j
            continue
        m = TASK_TOKEN.match(text, i)
        if m:
            out.append((canon(m.group(0)), m.start(), m.end()))
            i = m.end()
        else:
            i += 1
    return out


_CURRENCY_VALUE = re.compile(
    r"(?:[£$€¥]\s*\d+(?:,\d{3})*(?:\.\d+)?|\d+(?:,\d{3})*(?:\.\d+)?\s*[£$€¥]|"
    r"\d+(?:,\d{3})*(?:\.\d+)?\s*(?:USD|EUR|GBP))", re.I)
_NUMBER_VALUE = re.compile(r"[+-]?\d+(?:[.,:/-]\d+)*")


def slot_value_kind(text: str) -> str:
    """The value family only when the WHOLE span is that value; prose around a number is text/identifier."""
    t = " ".join(str(text).split())
    if re.fullmatch(_CURRENCY_VALUE, t):
        return "currency"
    if re.fullmatch(_NUMBER_VALUE, t):
        return "number"
    if re.search(r"[A-Za-z]", t) and re.search(r"\d", t):
        return "identifier"
    return "text"


def currency_unit(text: str) -> list[str]:
    t = str(text).upper()
    return sorted(re.findall(r"[£$€¥]|USD|EUR|GBP", t))


_OPERATOR_SPAN = re.compile(r"<=|>=|!=|<|>|=")
_CLAUSE_SPAN = re.compile(r"\.\s|[?!;]|,(?=\s|$)|[\r\n]")


def _quote_delimiters(text: str) -> list[int]:
    """Quote delimiter positions, ignoring apostrophes embedded in words (Harry's)."""
    out = []
    for i, ch in enumerate(text):
        if ch not in _QUOTE_CHARS:
            continue
        if ch in "'\"":
            before = text[i - 1] if i else ""
            after = text[i + 1] if i + 1 < len(text) else ""
            if before.isalnum() and after.isalnum():
                continue
        out.append(i)
    return out


def _balanced_quoted_literal(text: str) -> bool:
    t = text.strip()
    if len(t) < 2 or _QUOTE_CLOSE.get(t[0]) != t[-1]:
        return False
    return not _quote_delimiters(t[1:-1])


def _enclosed_in_quotes(text: str, start: int, end: int) -> bool:
    left, right = start - 1, end
    while left >= 0 and text[left].isspace():
        left -= 1
    while right < len(text) and text[right].isspace():
        right += 1
    return left >= 0 and right < len(text) and _QUOTE_CLOSE.get(text[left]) == text[right]


def slot_span_ok(text: str, start: int, end: int) -> bool:
    """A slot substring must not cross quote, clause or comparison-operator boundaries.

    A fully quoted literal may contain punctuation. Otherwise quote delimiters inside the span mean the
    span stitched two quoted clauses together, and a comma/semicolon/question mark at a clause boundary
    or an unquoted comparison operator means the wildcard absorbed part of the question.
    """
    span = text[start:end]
    if not span.strip():
        return False
    t = span.strip()
    balanced = _balanced_quoted_literal(t)
    if _quote_delimiters(t) and not balanced:
        return False
    quoted = balanced or _enclosed_in_quotes(text, start, end)
    if not quoted and (_CLAUSE_SPAN.search(t) or _OPERATOR_SPAN.search(t)):
        return False
    return True


def mask_spans(text: str, spans: list[tuple[int, int]]) -> str:
    """Text with slot character spans replaced by a sentinel, so cues cannot join across the hole."""
    out, pos = [], 0
    for a, b in sorted(spans):
        if a < pos:
            continue
        out.append(text[pos:a])
        out.append(" \x00 ")
        pos = b
    out.append(text[pos:])
    return "".join(out)


def value_match_pattern(value: str) -> str:
    """Whitespace-flexible regex for one verbatim slot value.

    Numeric and currency values may not begin or end inside a signed or longer numeric token:
    without these boundaries, the stored value "5" also matches the "5" inside "-5".
    """
    parts = [re.escape(p) for p in str(value).split()]
    if not parts:
        return ""
    pattern = r"\s+".join(parts)
    if slot_value_kind(str(value)) in {"number", "currency"}:
        pattern = rf"(?<![\w.+-]){pattern}(?!\w|[.,:/-]\d)"
    return pattern


def unique_value_spans(text: str, values) -> tuple[str, list[tuple[int, int]]] | None:
    """Normalized text and the unique character span of every value in it; None when repeated/missing."""
    norm = " ".join(str(text).split())
    spans = []
    for value in values:
        pattern = value_match_pattern(str(value))
        ms = list(re.finditer(pattern, norm, re.I)) if pattern else []
        if len(ms) != 1:
            return None
        spans.append((ms[0].start(), ms[0].end()))
    spans.sort()
    if any(a[1] > b[0] for a, b in zip(spans, spans[1:])):
        return None
    return norm, spans


_CUE_WORDS = {
    "cheapest": "min", "lowest": "min", "min": "min", "minimum": "min",
    "expensive": "max", "highest": "max", "max": "max", "maximum": "max",
    "under": "lt", "below": "lt", "less": "lt", "fewer": "lt",
    "over": "gt", "above": "gt", "more": "gt", "greater": "gt",
    "ascending": "asc", "asc": "asc", "descending": "desc", "desc": "desc",
    "first": "first", "earliest": "first", "oldest": "first",
    "last": "last", "latest": "last", "newest": "last",
    "before": "before", "after": "after",
    "available": "available", "unavailable": "unavailable",
    "exclude": "exclude", "excluding": "exclude", "except": "exclude",
    "without": "exclude", "not": "exclude", "minus": "minus",
    "include": "include", "including": "include", "with": "include", "plus": "plus",
}
_CUE_OPS = {"<": "lt", "<=": "le", ">": "gt", ">=": "ge", "!=": "ne", "=": "eq"}
_CUE_TOKEN = re.compile(r"<=|>=|!=|[<>=]|\w+", re.I)


def comparison_cues(text: str) -> tuple[str, ...]:
    """Ordered canonical polarity/comparison/ordering/filter cues (slot values masked by callers)."""
    norm = (unicodedata.normalize("NFKC", str(text)).casefold()
            .replace("≤", "<=").replace("≥", ">=").replace("≠", "!="))
    tokens = _CUE_TOKEN.findall(norm)
    cues = []
    i = 0
    while i < len(tokens):
        if tokens[i:i + 3] == ["out", "of", "stock"]:
            cues.append("unavailable")
            i += 3
            continue
        if tokens[i:i + 2] == ["in", "stock"]:
            cues.append("available")
            i += 2
            continue
        cue = _CUE_WORDS.get(tokens[i]) or _CUE_OPS.get(tokens[i])
        if cue:
            cues.append(cue)
        i += 1
    return tuple(cues)


def same_static_cues(example: str, example_spans: list[tuple[int, int]], task_text: str,
                     task_spans: list[tuple[int, int]]) -> bool:
    """Whether the non-slot portions of two tasks carry the same ordered comparison/polarity cues."""
    return (comparison_cues(mask_spans(example, example_spans))
            == comparison_cues(mask_spans(task_text, task_spans)))
