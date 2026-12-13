"""Fail-closed single-row evidence lookup in one plain HTML table.

Only Chromium's visible cells corroborated by its accessibility tree can supply an
answer. The original document is a conservative veto, never an answer source.
"""
from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass
from html import unescape

from .pagedoc import Page, _concealed, squash
from .pageweb import _placeholder_line
from .volatility import volatility

# Three failed reviews. No runtime option may substitute for the blind release gate.
RENDERED_PROOF_APPROVED = False

_MAX_INPUT_CHARS = 2_048
_MAX_HEADER_CHARS = 512
_MAX_CELL_CHARS = 2_048
_MAX_HTML_CHARS = 2_000_000
_MAX_VISIBLE_TEXT_CHARS = 300_000  # Keep the complete table inside Pilot's receipt excerpt.
_MAX_COLUMNS = 100
_MAX_DATA_ROWS = 5_000
_MAX_TOTAL_CELLS = 30_000
_MAX_TABLE_TEXT_CHARS = 200_000
_PRICE = re.compile(r"([$\u00a3\u20ac]|(?:USD|EUR|GBP|CAD|AUD|JPY) )?[0-9]+(?:[.,][0-9]{2})?")
_MONEY_FIELD = re.compile(r"price|pricing|cost|amount|fee|fare|msrp|tariff|\brate\b", re.I)
_IDENTIFIER = re.compile(r"[A-Za-z0-9]+(?:[ -][A-Za-z0-9]+)?")
_QUALIFIER = re.compile(
    r"\b(?:units?|per|packs?|qty|quantity|scale|multiplier|hundreds?|thousands?|millions?|billions?|"
    r"notice|note|warning|now|revised|updated|effective|current|instead|correction|each|bulk|"
    r"cents?|pence|tbd|pending|unknown|unavailable)\b", re.I)
_LOOKALIKE = str.maketrans({"0": "o", "1": "l", "i": "l", " ": "", "-": ""})
_STALE = re.compile(r"\b(?:obsolete|stale|expired|superseded|outdated|previous|old|was|discontinued|"
                    r"archived?|historical|replaced|withdrawn|former|corrected)\b", re.I)

# Phrasing markup whose text preserves the cell's inline reading order. Anything
# richer is outside the plain-table contract and is treated as uncertain.
_INLINE_TAGS = frozenset({
    "a", "abbr", "b", "cite", "code", "data", "dfn", "em", "i", "kbd",
    "mark", "nobr", "samp", "small", "span", "strong", "time", "tt", "u", "var",
})
# Only ordinary flow containers. Static text also includes fallback children of media and controls.
_TABLE_CONTAINERS = frozenset({
    "html", "body", "main", "section", "article", "aside", "nav", "header", "footer",
    "div", "figure", "figcaption", "details", "dialog", "blockquote", "form", "fieldset",
    "ul", "ol", "li", "dl", "dd", "address", "center",
})
_PRESENTATION_ATTRIBUTES = frozenset({
    "style", "popover", "color", "bgcolor", "background", "text", "link", "alink", "vlink", "dir",
})


@dataclass(frozen=True)
class TableHit:
    headers: tuple[str, ...]
    row_index: int
    answer: str


def _bounded_input(text: object) -> str | None:
    if not isinstance(text, str) or len(text) > _MAX_INPUT_CHARS:
        return None
    folded = squash(text)
    return folded if folded else None


def _static_document(root) -> bool:
    # Page.text is derived from this same DOM. It cannot confirm CSS visibility or a later script update.
    for node in root.iter():
        if not isinstance(node.tag, str):
            continue
        # Hit testing ignores pointer-events:none overlays, even when they cover every pixel.
        if "style" in node.attrib or node.tag in {"script", "style", "iframe", "object", "embed"}:
            return False
        # A shadow root can replace a sibling table without any script or CSS.
        if node.tag == "template" and ("shadowrootmode" in node.attrib or "shadowroot" in node.attrib):
            return False
        if node.tag == "link" and "stylesheet" in node.get("rel", "").lower().split():
            return False
        if node.tag == "meta" and node.get("http-equiv", "").strip().lower() == "refresh":
            return False
        if any(name.startswith("on") for name in node.attrib):
            return False
    return True


def _locally_concealed(node) -> bool:
    return (_concealed(node) or not _PRESENTATION_ATTRIBUTES.isdisjoint(node.attrib)
            or node.get("aria-hidden", "").strip().lower() == "true"
            or node.get("aria-busy", "").strip().lower() == "true"
            or (node.tag == "details" and "name" in node.attrib)
            or (node.tag in {"details", "dialog"} and node.get("open") is None))


def _has_concealed_content(table) -> bool:
    # Column declarations can hide cells without being ancestors of the affected rows.
    return (any(node.tag not in _TABLE_CONTAINERS or _locally_concealed(node) for node in table.iterancestors())
            or any(isinstance(node.tag, str) and _locally_concealed(node) for node in table.iter()))


def _loose_text(node) -> bool:
    if squash(node.text or ""):
        return True
    return any(squash(child.tail or "") for child in node)


def _plain_structure(table) -> bool:
    """Only caption/colgroup, at most one thead, tbody sections and rows may surround the cells."""
    if squash(table.text or ""):
        return False
    thead = 0
    for child in table:
        if squash(child.tail or ""):
            return False
        if not isinstance(child.tag, str):
            continue
        if child.tag == "thead":
            thead += 1
        elif child.tag not in {"tbody", "tr", "caption", "colgroup"}:
            return False
        if thead > 1:
            return False
        if child.tag in {"thead", "tbody"}:
            rows = [grand for grand in child if isinstance(grand.tag, str)]
            if not rows or any(grand.tag != "tr" for grand in rows) or _loose_text(child):
                return False
    return True


def _direct_cells(row):
    if _loose_text(row):
        return None
    cells = []
    for child in row:
        if not isinstance(child.tag, str):
            continue
        if child.tag not in {"td", "th"}:
            return None
        cells.append(child)
    return cells or None


def _plain_span(cell) -> bool:
    for name in ("colspan", "rowspan"):
        raw = cell.get(name)
        if raw is not None and raw.strip() != "1":
            return False
    return True


def _simple_inline(cell) -> bool:
    return all(not isinstance(node.tag, str) or node.tag in _INLINE_TAGS
               for node in cell.iter() if node is not cell)


def _cell_text(cell) -> str | None:
    """Displayed cell text without Page.text's inter-cell pipe cleanup.

    Rows are already known to be visible and simple here. In particular a literal
    trailing pipe is cell data, not a table delimiter, so it must survive extraction.
    """
    value = squash(cell.text_content())
    if len(value) > _MAX_CELL_CHARS or not value.isprintable():
        return None
    # lxml leaves some HTML5 entities literal. Never infer what a second decoding would display.
    if unescape(value) != value:
        return None
    # Reject invisible marks rather than stripping them and changing a key or disguising a placeholder.
    if any(unicodedata.category(ch).startswith("M") or ch in "\u115f\u1160\u2800\u3164\uffa0" for ch in value):
        return None
    return value


def _read_plain_table(table):
    """Read the table only when every row is visible, rectangular, unspanned and simple."""
    if not _plain_structure(table):
        return None
    rows = list(table.iter("tr"))
    if not rows or len(rows) - 1 > _MAX_DATA_ROWS:
        return None
    headers: tuple[str, ...] | None = None
    width = 0
    data: list[tuple[str, ...]] = []
    total_cells = 0
    total_text = 0
    for position, row in enumerate(rows):
        parent = row.getparent()
        if parent is None or parent.tag not in {"table", "thead", "tbody"}:
            return None
        if position > 0 and parent.tag == "thead":
            return None
        cells = _direct_cells(row)
        if cells is None or len(cells) > _MAX_COLUMNS:
            return None
        total_cells += len(cells)
        if total_cells > _MAX_TOTAL_CELLS:
            return None
        if any(not _plain_span(cell) or not _simple_inline(cell) for cell in cells):
            return None
        texts = []
        for cell in cells:
            text = _cell_text(cell)
            if text is None:
                return None
            total_text += len(text)
            if total_text > _MAX_TABLE_TEXT_CHARS:
                return None
            texts.append(text)
        if position == 0:
            if any(cell.tag != "th" for cell in cells) or not texts or any(not text for text in texts):
                return None
            if any(len(text) > _MAX_HEADER_CHARS for text in texts):
                return None
            headers = tuple(texts)
            width = len(headers)
        else:
            if any(cell.tag != "td" for cell in cells) or len(cells) != width or not any(texts):
                return None
            data.append(tuple(texts))
    if headers is None:
        return None
    return headers, data


def _expected_headers_exact(expected: object, headers: tuple[str, ...]) -> bool:
    if expected is None:
        return True
    if not isinstance(expected, tuple) or len(expected) > _MAX_COLUMNS:
        return False
    if any(not isinstance(header, str) or len(header) > _MAX_HEADER_CHARS for header in expected):
        return False
    return expected == headers


def _table_fingerprint_visible(page: Page, headers: tuple[str, ...], rows: list[tuple[str, ...]]) -> bool:
    """The whole parsed table must appear, in order, in the visible Page.text."""
    try:
        visible = page.text
    except Exception:
        return False
    if not isinstance(visible, str) or len(page.title) + 1 + len(visible) > _MAX_VISIBLE_TEXT_CHARS:
        return False
    # Compare complete lines: a final cell of "9" is not evidence for "90" or vice versa.
    lines = [squash("\t".join(row)) for row in (headers, *rows)]
    fingerprint = "\n".join(lines)
    shown = "\n".join(squash(line) for line in visible.splitlines())
    return f"\n{fingerprint}\n" in f"\n{shown}\n"


def verified_headers(page: Page) -> tuple[str, ...] | None:
    """A trustworthy schema observation is independent of whether a requested row exists."""
    if not isinstance(page, Page) or page.status != 200 or not page.is_html:
        return None
    if page.asked != page.url or page.hops or not page.rendered or not page.rendered_rows:
        return None
    if volatility(page.url, page.title + "\n" + page.text) == "high":
        return None
    if len(page.html) > _MAX_HTML_CHARS:
        return None
    try:
        root = page._root
        if not _static_document(root):
            return None
        tables = list(root.iter("table"))
    except Exception:
        return None
    if len(tables) != 1:
        return None
    table = tables[0]
    if _has_concealed_content(table):
        return None
    try:
        parsed = _read_plain_table(table)
    except Exception:
        return None
    if parsed is None:
        return None
    headers, *rows = page.rendered_rows
    if any(not any(c.isalpha() for c in label) or any(unicodedata.category(c) == "Sc" for c in label)
           for label in headers):
        return None
    if parsed[0] != headers or parsed[1] != rows or any(row[-1].endswith(" |") for row in rows):
        return None
    if len(headers) > _MAX_COLUMNS or not _table_fingerprint_visible(page, headers, rows):
        return None
    labels = [header.casefold() for header in headers]
    if len(set(labels)) != len(labels):
        return None
    return headers


def _identifier(value: str) -> bool:
    # Do not guess at equivalence across scripts or Unicode punctuation.
    return bool(_IDENTIFIER.fullmatch(value) and not _QUALIFIER.search(value))


def _collision_key(value: str) -> str:
    # Use the lossy form only to veto ambiguity, never to select a row.
    folded = re.sub(r"(?<![0-9])0+(?=[0-9])", "", value.casefold())
    return folded.translate(_LOOKALIKE).replace("rn", "m")


def _descriptor(label: str, value: str, keys: set[str]) -> bool:
    if label == "stock":
        return value.casefold() in {"in stock", "out of stock"}
    if label in {"brand", "color", "colour"}:
        return _identifier(value) and value.isalpha()
    # A model is a code or an exact cross-reference, not free-form prose.
    # Cross-references are still ambiguous for implicit key lookups.
    return label == "model" and _identifier(value) and (" " not in value or value in keys)


def _plain_binding(page: Page, key: int, field: int, index: int, implicit: bool) -> bool:
    """Require a self-contained table, not a value whose meaning depends on other content."""
    headers, *rows = page.rendered_rows
    if page.title or _STALE.search(page.text):
        return False
    if squash(page.text) != squash(" ".join(" ".join(r) for r in page.rendered_rows)):
        return False
    table = next(page._root.iter("table"))
    if any(len(cell) for cell in table.iter("td", "th")) or not all(h.isascii() for h in headers):
        return False
    # A column must be homogeneous across the entire table. A second row may
    # be a unit legend or a correction, even when the target looks ordinary.
    target = _collision_key(rows[index][key])
    number = _PRICE.fullmatch(rows[index][field])
    if _MONEY_FIELD.search(headers[field]) and (not number or not number[1]):
        return False
    extras = [(i, label.casefold()) for i, label in enumerate(headers) if i not in (key, field)]
    keys = {row[key] for row in rows}
    for pos, row in enumerate(rows):
        if not _identifier(row[key]) or any(not _descriptor(label, row[i], keys) for i, label in extras):
            return False
        if number:
            other = _PRICE.fullmatch(row[field])
            if not other or other[1] != number[1]:
                return False
        elif not _identifier(row[field]) or any(c.isdigit() for c in row[field]):
            return False
        if pos != index and any(_collision_key(v) == target for v in (row if implicit else (row[key],))):
            return False
    return True


def lookup_table(page: Page, *, key: str, value: str, field: str,
                 expected_headers: tuple[str, ...] | None = None, implicit_key: bool = False,
                 exact_labels: bool = False) -> TableHit | None:
    """The legacy helper folds labels; all user-facing reads require exact units (MW != mW)."""
    if not RENDERED_PROOF_APPROVED:
        return None
    key_text = _bounded_input(key)
    value_text = _bounded_input(value)
    field_text = _bounded_input(field)
    if key_text is None or value_text is None or field_text is None:
        return None
    headers = verified_headers(page)
    if not headers or not _expected_headers_exact(expected_headers, headers):
        return None
    if exact_labels and (key_text not in headers or field_text not in headers):
        return None
    rows = page.rendered_rows[1:]
    labels = [header.casefold() for header in headers]
    try:
        key_column = labels.index(key_text.casefold())
        field_column = labels.index(field_text.casefold())
    except ValueError:
        return None
    if key_column == field_column:
        return None
    matches = [(index, row) for index, row in enumerate(rows) if row[key_column] == value_text]
    if len(matches) != 1:
        return None
    # Without a named key, the same literal could identify another row by a different column.
    if implicit_key and any(value_text in row for row in rows if row[key_column] != value_text):
        return None
    row_index, row = matches[0]
    answer = row[field_column]
    if not answer or _placeholder_line(answer):
        return None
    if exact_labels and not _plain_binding(page, key_column, field_column, row_index, implicit_key):
        return None
    return TableHit(headers=headers, row_index=row_index, answer=answer)


__all__ = ["TableHit", "lookup_table", "verified_headers"]
