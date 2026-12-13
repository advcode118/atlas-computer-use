"""One read-only Chromium visit. Cache the browser process, never the document or answer."""
from __future__ import annotations

import re
import time
from urllib.parse import urlsplit

from . import table_evidence
from .pagedoc import Page, squash
from .pageweb import BrowserThread, Web, _context
from .table_evidence import TableHit, lookup_table
from .volatility import volatility

# innerText and the AX tree can both include off-screen or covered text. Require every
# text run to occupy visible space in the viewport and hit its own cell, too.
_READ = r"""() => {
  if (!document.body || document.readyState !== 'complete' ||
      document.querySelectorAll('table').length !== 1 ||
      document.querySelector('dialog[open],[aria-modal=true],[role=dialog],[aria-busy=true],iframe,[style],style,' +
                             'script,noscript,svg,math,template,canvas,img,input,button,textarea,select,object,embed,video,audio') ||
      document.adoptedStyleSheets.length || document.styleSheets.length ||
      document.getAnimations().length) return null;
  // Chromium can reparent trailing metadata and merge duplicate body tags.
  // Inspect the effective document, not just the source parser's ancestors.
  if (document.querySelector('meta[http-equiv],[text],[bgcolor],[background],[color],[link],[alink],[vlink],[dir]'))
    return null;
  const table = document.querySelector('table');
  // The table contract is native HTML with ordinary inline formatting only.
  // Flattening an author-defined semantic subtree can invent a third value.
  for (const el of [table, ...table.querySelectorAll('*')]) {
    if (el.getAttributeNames().some(n => n === 'role' || n.startsWith('aria-') ||
        ['title','inert','hidden','alt','headers'].includes(n))) return null;
  }
  if (table.closest('[inert],[hidden],[aria-hidden],[aria-busy],[role],[aria-label],[aria-describedby]') ||
      document.querySelector('[role=feed i],[role=search i],[aria-live],search')) return null;
  if (table.querySelector('[headers],[aria-describedby],[aria-description],[aria-details],[aria-labelledby]') ||
      table.querySelector('th[scope]:not([scope=col i])')) return null;
  if (table.rows.length > 5001 || table.querySelectorAll('td,th').length > 30000) return null;
  const visible = document.body.innerText;
  if (visible.length > 300000) return null;
  if ([...document.querySelectorAll('*')].some(el => el.shadowRoot ||
      el.getAttributeNames().some(n => n.startsWith('on')))) return null;
  const rows = [];
  for (const row of table.rows) {
    const cells = [];
    for (const cell of row.cells) {
      if (cell.rowSpan !== 1 || cell.colSpan !== 1) return null;
      const walker = document.createTreeWalker(cell, NodeFilter.SHOW_TEXT);
      while (walker.nextNode()) {
        const text = walker.currentNode;
        if (!text.data.trim()) continue;
        const el = text.parentElement;
        if (!el.checkVisibility({opacityProperty:true,visibilityProperty:true,contentVisibilityAuto:true}))
          return null;
        const style = getComputedStyle(el);
        if (parseFloat(style.fontSize) < 6 || style.color === style.backgroundColor ||
            style.textDecorationLine.includes('line-through')) return null;
        const range = document.createRange();
        range.selectNodeContents(text);
        const boxes = [...range.getClientRects()];
        if (!boxes.length || boxes.some(r => r.width < 1 || r.height < 1 ||
            r.left < 0 || r.top < 0 || r.right > innerWidth || r.bottom > innerHeight ||
            !cell.contains(document.elementFromPoint(r.left+r.width/2,r.top+r.height/2)))) return null;
      }
      cells.push(cell.innerText);
    }
    rows.push(cells);
  }
  return {rows, visible, title: document.title, url: location.href};
}"""


def _accessible_rows(tab) -> tuple[tuple[str, ...], ...] | None:
    session = tab.context.new_cdp_session(tab)
    try:
        nodes = session.send("Accessibility.getFullAXTree")["nodes"]
    finally:
        session.detach()
    by_id = {node["nodeId"]: node for node in nodes}

    def role(node):
        return node["role"]["value"] if not node["ignored"] else "ignored"

    tables = [node for node in nodes if role(node) == "table"]
    if len(tables) != 1:
        return None
    # Cell names alone lose author-supplied labels and descriptions on rows,
    # links and other descendants. Only accept names derived from text content.
    subtree = [tables[0]]
    while subtree:
        node = subtree.pop()
        name = node.get("name", {})
        if (node.get("description", {}).get("value")
                or any(p.get("name") == "roledescription" for p in node.get("properties", []))):
            return None
        if role(node) in {"table", "rowgroup"} and name.get("value"):
            return None
        if any(source["type"] != "contents" and "value" in source and not source.get("superseded")
               for source in name.get("sources", [])):
            return None
        subtree.extend(by_id[child] for child in node.get("childIds", []))
    pending = list(reversed(tables[0]["childIds"]))
    rows = []
    while pending:
        node = by_id[pending.pop()]
        if role(node) in {"rowgroup", "ignored"}:
            pending.extend(reversed(node["childIds"]))
        elif role(node) == "row":
            cells = [by_id[i] for i in node["childIds"]]
            expected = "cell" if rows else "columnheader"
            if not cells or any(role(c) != expected for c in cells):
                return None
            row = tuple(squash(c["name"]["value"]) for c in cells)
            label = squash(node.get("name", {}).get("value", ""))
            if label and label != squash(" ".join(row)):
                return None
            rows.append(row)
        else:
            return None
    return tuple(rows)


def capture_table(tab, response, url: str) -> Page | None:
    """Require two identical layout samples bracketing an independent Chromium AX read."""
    if (not response or response.status != 200 or response.request.redirected_from or "refresh" in response.headers
            or response.url != url or tab.url != url):
        return None
    mime = response.headers.get("content-type", "").split(";")[0].strip().lower()
    if mime != "text/html":
        return None
    source = response.text()
    # Check original markup before any noscript stripping or DOM serialization.
    # Foreign content can change parser modes; a script can also remove itself.
    if len(source) > 2_000_000 or re.search(r"<(?:script|noscript|svg|math|template)\b", source, re.I):
        return None
    sample = tab.evaluate(_READ)
    # Chromium and the source parser disagree on title RCDATA and foreign
    # content. A nonempty browser title is context outside the proved rows.
    if (not sample or sample["url"] != url or sample["title"] or len(sample["rows"]) < 2
            or volatility(url, sample["visible"]) == "high"):
        return None
    rows = tuple(tuple(squash(cell) for cell in row) for row in sample["rows"])
    if _accessible_rows(tab) != rows or tab.evaluate(_READ) != sample:
        return None
    page = Page(url, url, 200, mime, source, rendered=True, visible_text=sample["visible"])
    page.rendered_rows = rows
    return page


def open_table_page(url: str, *, timeout_s: float, allow_local: bool = False) -> Page | None:
    deadline = time.monotonic() + timeout_s
    local = allow_local and urlsplit(url).hostname in {"127.0.0.1", "localhost"}
    web = Web(url if local else "", read_only=True, deadline=deadline)

    def visit(browser):
        web._allowed(url)
        context = _context(browser, web)
        try:
            tab = context.new_page()
            response = tab.goto(url, wait_until="load", timeout=web._left(timeout_s) * 1000)
            return capture_table(tab, response, url)
        finally:
            context.close()

    thread = BrowserThread.shared()
    try:
        future = thread.submit(visit)
        future.add_done_callback(lambda _: thread.done())
        page = future.result(timeout=web._left(timeout_s))
        return page if time.monotonic() < deadline else None
    except Exception:
        # Browser failures, missing accessibility data and timeouts are never proof.
        return None


def read_table(url: str, *, key: str, value: str, field: str,
               expected_headers: tuple[str, ...] | None = None, implicit_key: bool = False,
               timeout_s: float = 12.0, allow_local: bool = False) -> TableHit | None:
    if not table_evidence.RENDERED_PROOF_APPROVED or timeout_s <= 0:
        return None
    deadline = time.monotonic() + timeout_s
    page = open_table_page(url, timeout_s=timeout_s, allow_local=allow_local)
    if page is None or time.monotonic() >= deadline:
        return None
    hit = lookup_table(page, key=key, value=value, field=field, expected_headers=expected_headers,
                       implicit_key=implicit_key, exact_labels=True)
    return hit if time.monotonic() < deadline else None
