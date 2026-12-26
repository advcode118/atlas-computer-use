"""Exact, read-only questions about a visible table. No page or answer survives the call."""
from __future__ import annotations

import re
import time
from urllib.parse import urlsplit

from atlas.compass.pageweb import squash
from compass.actions import REST_MS, Tab, _PRELUDE, _low, turned_away
from compass.verify import PageEvidence, is_empty_answer


_QUESTION = re.compile(
    r"(?:what(?: is|'s)|tell me|give me|show me|find|read) (?:the )?"
    r"([\w][\w ()%.-]{0,47}?) (?:of|for) ([\w][\w '&().-]{0,79}?)[?.]?", re.I)


def question(task: str, url: str) -> tuple[str, str] | None:
    if task[:3].lower() == "on " and task[3:].startswith(url + " "):
        task = task[len(url) + 4:]
    m = _QUESTION.fullmatch(task)
    if not m or re.search(r"\b(?:and|or|then|not|except|excluding|before|after)\b", task, re.I) or re.search(
            r"\b(?:of|for)\b", m[2], re.I):
        return None
    return _low(m[2]), _low(m[1])


# Match in Python: the page never receives the list of things the caller asked about.
# Reject irregular grids rather than infer which column a spanned or hidden cell occupies.
_TABLES = "() => {" + _PRELUDE + r"""
  if (document.readyState !== 'complete' || document.querySelector('[aria-busy=true]')) return null;
  const tables = [], shown = e => vis(e) && e.checkVisibility({checkOpacity:true, checkVisibilityCSS:true});
  let budget = 8000;
  for (const t of document.querySelectorAll('table')) {
    if (!shown(t) || t.rows.length < 2) continue;
    if (t.querySelector('table,del,s,strike,input,select,textarea,[contenteditable],td[aria-hidden=true],th[aria-hidden=true]')) return null;
    const rows = [], width = t.rows[0].cells.length;
    if (width < 2 || (budget -= width * t.rows.length) < 0) return null;
    for (const r of t.rows) {
      if (r.cells.length !== width || !shown(r)) return null;
      const row = [];
      for (const c of r.cells) {
        if (c.rowSpan !== 1 || c.colSpan !== 1 || !shown(c) || c.innerText.length > 240 ||
            (!rows.length && c.tagName !== 'TH') || (rows.length && row.length && c.tagName !== 'TD' && !r.closest('tfoot')) ||
            [c, ...c.querySelectorAll('*')].some(x => getComputedStyle(x).textDecorationLine.includes('line-through'))) return null;
        row.push(norm(c.innerText));
      }
      if (r.parentElement.tagName === 'TFOOT' && row.every((v,i) => v === rows[0][i])) continue;
      rows.push(row);
    }
    tables.push(rows);
  }
  return [location.href, performance.timeOrigin, tables, window.__compassWrote?.at(-1)?.[0] || 0]; }"""


class TableBatch:
    """Only the serial seed may populate this call's answers. All later jobs just read them."""

    def __init__(self, url: str, tasks: list[str]):
        self.url = url
        self.seed = tasks[0]
        self.wanted = {q for task in tasks if (q := question(task, url))}
        self.answers: dict[tuple[str, str], tuple[str, PageEvidence]] = {}

    def read(self, tab: Tab) -> None:
        if tab.status() != 200 or tab.locked() or tab.session.refresh or tab._pending:
            return
        tab.catch_up()
        before = tab.on(lambda p: p.evaluate(_TABLES))
        if not before or not before[2] or urlsplit(before[0])[:2] != urlsplit(self.url)[:2]:
            return
        if before[3]:
            tab.on(lambda p: p.wait_for_timeout(REST_MS))
        obs = tab.observe_readonly()
        if turned_away(obs, tab.status()):
            return
        tab.catch_up()
        url, text = tab.state()
        if url != before[0] or tab.on(lambda p: p.evaluate(_TABLES)) != before:
            return
        busy = tab.session._busy
        if busy or busy.leaving() or tab._pending or tab.locked() or tab.session.refresh or tab.status() != 200:
            return
        lines = {squash(line) for line in text.splitlines()}
        seen = set()
        answers = {}
        now = time.time()
        for header, *rows in before[2]:
            columns = list(map(_low, header))
            for row in rows:
                for i, value in enumerate(row[1:], 1):
                    key = _low(row[0]), columns[i]
                    if key not in self.wanted:
                        continue
                    if key in seen:
                        answers.pop(key, None)
                        continue
                    seen.add(key)
                    if is_empty_answer(value) or len(value) > 100 or " ".join(row) not in lines or re.fullmatch(
                            r"(?:[-. ]+|loading.*|please wait.*|pending|unknown|n/?a)", value, re.I):
                        continue
                    snippet = f"{row[0]} | {header[i]}: {value}"
                    answers[key] = value, PageEvidence(url=url, title="", status=200, opened_with="browser",
                                                       snippet=snippet, captured_at=now)
        self.answers = answers
