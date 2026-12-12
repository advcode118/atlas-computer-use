"""Opened pages as data: text, tables, links, JSON and CSV. No network here; programs get these objects to read."""
from __future__ import annotations

import csv as _csv
import io
import json
import re
import threading
from html.parser import HTMLParser
from urllib.parse import urljoin

import lxml.html
from bs4 import BeautifulSoup

_SKIP = {"script", "style", "noscript", "template", "svg", "head", "iframe", "object"}


class _NoscriptSpans(HTMLParser):
    """Locate ``<noscript>`` elements the way a browser with scripting on does: raw text until ``</noscript>``."""

    def __init__(self):
        try:
            super().__init__(convert_charrefs=False, scripting=False)
        except TypeError:
            super().__init__(convert_charrefs=False)
        self.spans: list[tuple[int, int]] = []
        self._at: int | None = None

    def _raw_noscript(self) -> None:
        try:
            self.set_cdata_mode("noscript", escapable=False)
        except TypeError:
            self.set_cdata_mode("noscript")

    def parse_starttag(self, i):
        k = super().parse_starttag(i)
        if k < 0 or self.lasttag != "noscript" or self._at is not None:
            return k
        if self.rawdata[i:k].rstrip().endswith("/>"):
            return k
        if self.cdata_elem != "noscript":
            self._raw_noscript()
        self._at = i
        return k

    def parse_endtag(self, i):
        closing = self.cdata_elem == "noscript" and self._at is not None
        k = super().parse_endtag(i)
        if closing and k >= 0:
            self.spans.append((self._at, k))
            self._at = None
        return k


def _html_without_noscript(html: str) -> str:
    """Remove ``<noscript>`` before lxml sees it.

    lxml parses the inside as markup. An unclosed ``div``, ``table``, ``script``,
    ``style`` or comment there swallows the following body into the noscript
    element, and ``_text_of`` then skips that visible text with the element.
    Scripting-on HTML treats the element as raw text up to the next ``</noscript>``,
    so the body after it stays in the document. Text that exists only inside the
    element stays out of ``Page.text``.
    """
    if "noscript" not in html.lower():
        return html
    parser = _NoscriptSpans()
    try:
        parser.feed(html)
        parser.close()
    except Exception:
        return html
    spans = list(parser.spans)
    if parser._at is not None:
        spans.append((parser._at, len(html)))
    if not spans:
        return html
    parts: list[str] = []
    cursor = 0
    for start, end in spans:
        if start < cursor or end < start or end > len(html):
            return html
        parts.append(html[cursor:start])
        cursor = end
    parts.append(html[cursor:])
    return "".join(parts)


_BLOCK = {"address", "article", "aside", "blockquote", "br", "caption", "dd", "details", "dialog", "div", "dl", "dt",
          "fieldset", "figcaption", "figure", "footer", "form", "h1", "h2", "h3", "h4", "h5", "h6", "header", "hr",
          "li", "main", "nav", "ol", "option", "p", "section", "summary", "table", "tbody", "tfoot", "thead", "tr",
          "ul"}
# Table structure inside a cell is part of that cell. Emitting it as its own rows would add a column and slide the
# following outer cell under the wrong header.
_NESTED_TABLE = {"caption", "table", "tbody", "tfoot", "thead", "tr"}


class PageError(RuntimeError):
    """A page could not be opened; the message says why."""


class NeedsApproval(RuntimeError):
    """The page tried to send something that needs the caller's approval."""


def squash(text: str) -> str:
    return re.sub(r"\s+", " ", text or "").strip()


def _text_of(root, tables: bool = True) -> str:
    out: list[str] = []

    def walk(node, pre: bool, in_cell: bool = False) -> None:
        tag = node.tag if isinstance(node.tag, str) else None
        if tag is None or tag in _SKIP:
            return
        style = (node.get("style") or "").replace(" ", "").lower()
        aria_hidden = (node.get("aria-hidden") or "").strip().lower() == "true"
        if node.get("hidden") is not None or "display:none" in style or aria_hidden:
            return
        nested = tables and in_cell and tag in _NESTED_TABLE
        block = tag in _BLOCK and not nested
        pre = pre or tag in ("pre", "textarea")
        if block:
            out.append("\n")
        if node.text:
            out.append(node.text if pre else re.sub(r"\s+", " ", node.text))
        deeper = in_cell or tag in ("td", "th")
        for child in node:
            walk(child, pre, deeper)
            if child.tail:
                out.append(child.tail if pre else re.sub(r"\s+", " ", child.tail))
        if tables and tag in ("td", "th") and not in_cell:
            out.append(" | ")
        if block:
            out.append("\n")

    walk(root, False)
    lines = [line.rstrip() if line.startswith("  ") else line.strip() for line in "".join(out).split("\n")]
    lines = [re.sub(r"( \|)+$", "", line).rstrip() for line in lines]
    return "\n".join(line for line in lines if line.strip(" |"))


def _concealed(node) -> bool:
    """Same elements ``_text_of`` walks past: skipped tags, ``hidden`` and ``display:none``."""
    tag = node.tag if isinstance(node.tag, str) else None
    if tag is None or tag in _SKIP:
        return True
    style = (node.get("style") or "").replace(" ", "").lower()
    return node.get("hidden") is not None or "display:none" in style


def _controls_drops_textarea(node, root, flat: str) -> bool:
    """True when ``controls()`` will not print this textarea's text.

    That list uses aria-label, placeholder, or title, then a ``label for`` this id, and only then the
    textarea's own text, cut at 60 characters. A control inside ``footer`` is left out of the list.
    """
    if any(getattr(ancestor, "tag", None) == "footer" for ancestor in node.iterancestors()):
        return True
    chosen = node.get("aria-label") or node.get("placeholder") or node.get("title") or ""
    if not chosen and node.get("id"):
        wanted = node.get("id")
        named = next((lab for lab in root.iter("label") if lab.get("for") == wanted), None)
        if named is not None:
            chosen = "".join(named.itertext())
    shown = squash(chosen or flat)[:60]
    return flat[:60] not in shown


def _with_textarea_text(visible: str, root) -> str:
    """Add textarea text that neither the visible string nor the control list kept.

    A browser's ``innerText`` leaves a textarea's text content out. A label or placeholder then keeps that
    same text out of the control list, so a rendered page can lose it entirely. Text already in either place,
    and text inside a hidden or skipped element, stays as it was.
    """
    body = next(iter(root.iter("body")), root)
    folded = squash(visible)
    extra: list[str] = []
    for node in body.iter("textarea"):
        if _concealed(node) or any(_concealed(ancestor) for ancestor in node.iterancestors()):
            continue
        piece = _text_of(node, tables=False).strip()
        flat = squash(piece)
        if not flat or flat in folded or not _controls_drops_textarea(node, root, flat):
            continue
        extra.append(piece)
        folded = f"{folded} {flat}".strip()
    if not extra:
        return visible
    tail = "\n".join(extra)
    return f"{visible.rstrip()}\n{tail}" if visible.strip() else tail


class Table:
    """One HTML table with row and column spans filled in. ``header`` is a list, ``rows`` are lists of cell text."""

    def __init__(self, node):
        caption = node.find("./caption")
        self.caption = squash(caption.text_content()) if caption is not None else ""
        grid: list[list[str]] = []
        heads: list[bool] = []
        thead_rows: list[list[str]] = []
        carry: dict[int, tuple[int, str]] = {}
        for tr in node.iter("tr"):
            owner = next((a for a in tr.iterancestors("table")), None)
            if owner is not node:
                continue
            row: list[str] = []
            cells = [c for c in tr if c.tag in ("td", "th")]
            col = 0

            def fill() -> None:
                nonlocal col
                while col in carry:
                    left, value = carry[col]
                    row.append(value)
                    if left <= 1:
                        del carry[col]
                    else:
                        carry[col] = (left - 1, value)
                    col += 1

            for cell in cells:
                fill()
                value = squash(_text_of(cell, tables=False))
                for _ in range(max(1, min(_int(cell.get("colspan")), 200))):
                    row.append(value)
                    span = min(_int(cell.get("rowspan")), 2000)
                    if span > 1:
                        carry[col] = (span - 1, value)
                    col += 1
            fill()
            # A row of empty strings is not a row. An all-th row stays, so a later data row is not
            # promoted into the header when the labels themselves are blank.
            headerish = bool(cells) and all(c.tag == "th" for c in cells)
            if any(row) or headerish:
                grid.append(row)
                heads.append(headerish)
                if headerish and tr.getparent().tag == "thead":
                    thead_rows.append(row)
        if not any(cell for one in grid for cell in one):
            grid, heads = [], []
        self.grid = grid
        first = next((i for i, h in enumerate(heads) if h), 0)
        self.header = grid[first] if grid else []
        if len(thead_rows) > 1 and self.header is thead_rows[0]:
            # Skip full-width titles; keep group names and collapse repeated rowspan cells.
            labels = [r for r in thead_rows if len(r) == 1 or len(set(r)) > 1]
            if labels:
                self.header = [
                    " ".join(dict.fromkeys(r[i] for r in labels if i < len(r) and r[i]))
                    for i in range(max(map(len, labels)))
                ]
        self.rows = [r for i, r in enumerate(grid) if i != first and not (i < first) and not heads[i] and any(r)]

    def dicts(self) -> list[dict[str, str]]:
        names: list[str] = []
        for i, name in enumerate(self.header):
            names.append(name if name and name not in names else f"{name or 'col'}_{i}")
        return [dict(zip(names, row)) for row in self.rows]

    def __repr__(self) -> str:
        return f"Table(caption={self.caption!r}, header={self.header!r}, {len(self.rows)} rows)"


def _int(value) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return 1


class Page:
    """One opened page: ``url`` (final), ``status``, ``title``, ``text``, ``html``, ``tables``, ``links``, ``soup``."""

    def __init__(self, asked: str, url: str, status: int, content_type: str, body: str, *, rendered: bool = False,
                 visible_text: str | None = None, hops: list[str] | None = None):
        self.asked, self.url, self.status, self.content_type = asked, url, status, content_type.lower()
        self.html, self.rendered, self.hops = body, rendered, hops or []
        self._visible = visible_text
        self.rendered_rows: tuple[tuple[str, ...], ...] | None = None
        self._cache: dict[str, object] = {}
        self._lock = threading.RLock()

    def _memo(self, key: str, make):
        with self._lock:
            if key not in self._cache:
                self._cache[key] = make()
            return self._cache[key]

    @property
    def is_html(self) -> bool:
        return "html" in self.content_type or (not self.content_type and "<html" in self.html[:2000].lower())

    @property
    def _root(self):
        def make():
            raw = _html_without_noscript(self.html).encode("utf-8", "replace")
            if not raw.strip():
                return lxml.html.fromstring("<html><body></body></html>")
            return lxml.html.document_fromstring(raw, parser=lxml.html.HTMLParser(encoding="utf-8", huge_tree=True))
        return self._memo("root", make)

    @property
    def title(self) -> str:
        if not self.is_html:
            return ""
        return self._memo("title", lambda: squash(self._root.findtext(".//title") or ""))

    @property
    def text(self) -> str:
        if not self.is_html:
            return self.html
        if self._visible is not None:
            return self._memo("text", lambda: _with_textarea_text(self._visible, self._root))
        return self._memo("text", lambda: _text_of(next(iter(self._root.iter("body")), self._root)))

    @property
    def lines(self) -> list[str]:
        return self.text.splitlines()

    @property
    def soup(self) -> BeautifulSoup:
        return self._memo("soup", lambda: BeautifulSoup(self.html, "lxml"))

    def select(self, css: str):
        return self.soup.select(css)

    @property
    def tables(self) -> list[Table]:
        if not self.is_html:
            return []
        return self._memo("tables", lambda: [t for t in (Table(n) for n in self._root.iter("table")) if t.grid])

    @property
    def links(self) -> list[tuple[str, str]]:
        if not self.is_html:
            return []

        def make():
            base = next((b.get("href") for b in self._root.iter("base") if b.get("href")), None)
            root = urljoin(self.url, base) if base else self.url
            found = []
            for a in self._root.iter("a"):
                href = (a.get("href") or "").strip()
                if href and not href.lower().startswith(("javascript:", "mailto:", "tel:")):
                    try:
                        found.append((squash(a.text_content()), urljoin(root, href)))
                    except ValueError:
                        continue
            return found
        return self._memo("links", make)

    def json(self):
        return json.loads(self.html)

    def ld_json(self) -> list:
        found = []
        for node in self._root.iter("script"):
            if "ld+json" in (node.get("type") or ""):
                try:
                    found.append(json.loads(node.text or ""))
                except ValueError:
                    continue
        return found

    @property
    def evidence(self) -> str:
        """What the page holds for a reader or a program: title, visible text and embedded structured data."""
        data = [json.dumps(d, ensure_ascii=False) for d in self.ld_json()] if self.is_html else []
        return "\n".join([self.title, self.text, *data]).strip()

    def csv(self, delimiter: str = ",") -> list[dict[str, str]]:
        return list(_csv.DictReader(io.StringIO(self.html.lstrip("﻿")), delimiter=delimiter))

    def csv_rows(self, delimiter: str = ",") -> list[list[str]]:
        return list(_csv.reader(io.StringIO(self.html.lstrip("﻿")), delimiter=delimiter))

    def find(self, pattern: str, before: int = 150, after: int = 400, limit: int = 5) -> list[str]:
        return _around(self.text, pattern, before, after, limit)

    def find_html(self, pattern: str, before: int = 300, after: int = 700, limit: int = 3) -> list[str]:
        return _around(self.html, pattern, before, after, limit)

    wait_for = ""  # what the page was asked to show before it was read

    def packed(self) -> dict:
        """The page as plain data, to hand it to the process a program runs in."""
        return {"asked": self.asked, "url": self.url, "status": self.status, "content_type": self.content_type,
                "body": self.html, "rendered": self.rendered, "visible_text": self._visible, "hops": self.hops}

    def __repr__(self) -> str:
        return f"Page({self.url!r}, status={self.status}, title={self.title!r}, {len(self.text)} chars of text)"


def _around(text: str, pattern: str, before: int, after: int, limit: int) -> list[str]:
    try:
        rx = re.compile(pattern, re.I)
    except re.error:
        rx = re.compile(re.escape(pattern), re.I)
    found, last = [], -1
    for m in rx.finditer(text):
        if m.start() < last:
            continue
        last = m.end() + after
        found.append(text[max(0, m.start() - before):last])
        if len(found) >= limit:
            break
    return found
