"""Opened pages as data: text, tables, links, JSON and CSV. No network here; programs get these objects to read."""
from __future__ import annotations

import csv as _csv
import io
import json
import re
import threading
from urllib.parse import urljoin

import lxml.html
from bs4 import BeautifulSoup

_SKIP = {"script", "style", "noscript", "template", "svg", "head", "iframe", "object"}
_BLOCK = {"address", "article", "aside", "blockquote", "br", "caption", "dd", "details", "dialog", "div", "dl", "dt",
          "fieldset", "figcaption", "figure", "footer", "form", "h1", "h2", "h3", "h4", "h5", "h6", "header", "hr",
          "li", "main", "nav", "ol", "option", "p", "section", "summary", "table", "tbody", "tfoot", "thead", "tr",
          "ul"}


class PageError(RuntimeError):
    """A page could not be opened; the message says why."""


class NeedsApproval(RuntimeError):
    """The page tried to send something that needs the caller's approval."""


def squash(text: str) -> str:
    return re.sub(r"\s+", " ", text or "").strip()


def _text_of(root, tables: bool = True) -> str:
    out: list[str] = []

    def walk(node, pre: bool) -> None:
        tag = node.tag if isinstance(node.tag, str) else None
        if tag is None or tag in _SKIP:
            return
        style = (node.get("style") or "").replace(" ", "").lower()
        if node.get("hidden") is not None or "display:none" in style:
            return
        block = tag in _BLOCK
        pre = pre or tag in ("pre", "textarea")
        if block:
            out.append("\n")
        if node.text:
            out.append(node.text if pre else re.sub(r"\s+", " ", node.text))
        for child in node:
            walk(child, pre)
            if child.tail:
                out.append(child.tail if pre else re.sub(r"\s+", " ", child.tail))
        if tables and tag in ("td", "th"):
            out.append(" | ")
        if block:
            out.append("\n")

    walk(root, False)
    lines = [line.rstrip() if line.startswith("  ") else line.strip() for line in "".join(out).split("\n")]
    lines = [re.sub(r"( \|)+$", "", line).rstrip() for line in lines]
    return "\n".join(line for line in lines if line.strip(" |"))


def _in_this_thead(tr, table) -> bool:
    for ancestor in tr.iterancestors():
        if ancestor is table:
            return False
        if ancestor.tag == "thead" and next((a for a in ancestor.iterancestors("table")), None) is table:
            return True
    return False


def _repeated_label(row: list[str]) -> bool:
    """A header row that says one thing in every filled cell is a title, not a column name."""
    labels = {cell for cell in row if cell}
    return len(row) > 1 and len(labels) == 1


def _merged_header(rows: list[list[str]]) -> list[str]:
    """One name per column from several header rows. Titles repeated across a row are left out."""
    chosen = [row for row in rows if not _repeated_label(row)]
    if not chosen:
        return rows[0]
    if len(chosen) == 1:
        return chosen[0]
    width = max(len(row) for row in chosen)
    names: list[str] = []
    for col in range(width):
        parts: list[str] = []
        for row in chosen:
            cell = row[col] if col < len(row) else ""
            if cell and cell not in parts:
                parts.append(cell)
        names.append(" ".join(parts))
    return names


def _column_header(grid: list[list[str]], heads: list[bool], in_thead: list[bool], first: int) -> list[str]:
    """The header row, plus later ``thead`` cells that name a column the first row does not.

    Rows outside ``thead`` stay as they are: the header is only the first header row. Data rows are
    chosen separately and are not moved here.
    """
    if not grid:
        return []
    if first >= len(grid) or not heads[first] or not in_thead[first]:
        return grid[first]
    rows: list[list[str]] = []
    for index in range(first, len(grid)):
        if not (in_thead[index] and heads[index]):
            break
        rows.append(grid[index])
    if len(rows) < 2:
        return grid[first]
    return _merged_header(rows)


class Table:
    """One HTML table with row and column spans filled in. ``header`` is a list, ``rows`` are lists of cell text.

    When ``thead`` has more than one header row, a later cell that names a single column is included in
    that column's header. A label repeated across a header row is a title, not a column name. ``rows``
    still leaves out every all-``th`` row.
    """

    def __init__(self, node):
        caption = node.find("./caption")
        self.caption = squash(caption.text_content()) if caption is not None else ""
        grid: list[list[str]] = []
        heads: list[bool] = []
        in_thead: list[bool] = []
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
            if row:
                grid.append(row)
                heads.append(bool(cells) and all(c.tag == "th" for c in cells))
                in_thead.append(_in_this_thead(tr, node))
        self.grid = grid
        first = next((i for i, h in enumerate(heads) if h), 0)
        self.header = _column_header(grid, heads, in_thead, first)
        self.rows = [r for i, r in enumerate(grid) if i != first and not (i < first) and not heads[i]]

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
            raw = self.html.encode("utf-8", "replace")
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
            return self._visible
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
