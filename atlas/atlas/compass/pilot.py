"""The code pilot: solve a web task by writing one small program, then repeat visits just run it again.

First visit: the pages named in the goal are opened at once. Two solvers work at the same time without seeing each
other; each reads what was opened, opens more with code, and ends with ``solve(web)``, a program that opens the pages
and computes the answer from them. The answer is given only when both agree; a disagreement is settled by re-reading
the goal and the pages, and if it cannot be settled there is no answer.

Repeat visit: the saved program opens the live pages again and computes the answer again, with no model call. If it
fails or its answer changed, the task is solved afresh with the old program as a hint.

Opt in with ``Pilot(table_replay=True)`` or ``ATLAS_PILOT_TABLE_REPLAY=1`` to read simple tables directly.
For example, "On https://example.org/items, what is the Price for Name = Blue Widget?" can teach the
first-column key for "On https://example.org/items, find the Price for Green Widget." Only the column
layout is saved. Each answer comes from the current page, not a previously returned cell.
``ATLAS_PILOT_TABLE_REPLAY=direct`` allows explicit lookups without reading or saving layouts.
``run(..., plan_reuse=False)`` bypasses all saved programs, hints and layouts for that invocation.

``python -m atlas.compass.pilot --cache-check`` only looks up whether this exact question is already saved.
``--commit-approved`` right after it looks up the commit-approved key; anywhere later it is part of the question.
"""
from __future__ import annotations

import concurrent.futures
import hashlib
import json
import os
import re
import sys
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from .. import llm
from . import progrun
from .models import CompassResult
from .pageweb import BrowserThread, Page, Web, registrable, squash
from .progworker import plain
from .rendered_table import open_table_page
from .safety import external_commit_intent
from .table_evidence import lookup_table, verified_headers
from .table_query import parse_table_query
from .volatility import table_drift, volatility

VERSION = 1
# The second solver starts this much later, so it reads the shared opening from the prompt cache at 1/25 of the price.
HEAD_START_S = 0.6
SYSTEM = '''You answer a question about web pages by writing Python that opens the pages and computes the answer from them.

You get the question and a digest of the pages it names. Reply with exactly one ```python block, nothing else.
- If you still need to see something, write code that print()s it (open more pages, print the HTML or rows you need). You get the printed text back. Look at several things in one go; you have few turns.
- As soon as you can, define `def solve(web):` that opens every page the question tells you to open and returns the final answer as a dict with exactly the asked keys. Defining solve ends the task if it runs, so do not guess: if a detail that decides the answer is unseen, print it first. You may also print checks inside solve.
- If the question asks for an action that sends, buys, books, posts or submits something and says it is not approved, reply only: APPROVAL_REQUIRED: <why>
- If the pages truly cannot give the answer, reply only: CANNOT_ANSWER: <why>

Available in code (no other imports, no files):
web.get(url, render=False, wait_for="") -> Page. render=True uses a real browser (only for pages whose content is built by script). wait_for="words or CSS selector" returns as soon as the page shows them, for content that comes in late.
web.get_many([urls], render=False, wait_for="") -> [Page], opened at the same time. Always use it for several pages.
Page: .url .status .title .text (visible text, one block per line; fetched HTML joins table cells with " | ", a browser page joins them with a tab, and .tables is what to use for columns) .lines .html .links [(text, absolute_url)]
  .tables [Table] (.caption .header [str] .rows [[str]] .grid all rows .dicts() [{header: cell}]; spans are filled in)
  .soup (BeautifulSoup, lxml) .select(css) .json() .ld_json() .csv(delimiter) -> [dict] .csv_rows(delimiter) -> [[str]]
  .find(regex, before=150, after=400, limit=5) and .find_html(regex, ...) -> matching snippets, for looking around
web.browser(url) -> session for search boxes, filters, "load more": s.fill(target, value) s.choose(target, option) s.check(target) s.click(target) s.press("Enter") s.scroll() s.wait_for("words or selector") (better than s.wait(ms)) s.go(url) s.page() -> Page now shown. target = CSS selector, label or visible text.
Modules: re json math statistics itertools functools collections datetime decimal fractions html unicodedata urllib.parse

Rules for solve:
- Every value must be read or computed from page data in the code. Never type in a value you saw; the program is run again later on the live pages and must find it itself.
- Count, sort, sum and compare in code, never by eye. Check the rows you count: header rows, totals, hidden duplicates, ties.
- Use assert for what you rely on (the right table, the right heading, the expected kind of row) so a changed page fails instead of giving a wrong answer.
- Follow the question's wording literally: what is included, units, rounding, order, spelling "as shown". Copy names exactly as the page shows them. Give numbers as JSON numbers unless the question says otherwise. Give a date in the form the question asks for. If it names none, copy the date as the page shows it. Use YYYY-MM-DD only when the question asks for an ISO date or that form.
- Copy a name, title, heading, or label in the page's own spelling and script, unless the question asks for a translation or itself names the wording to use.
- When the question asks for one value, return that value, not a one-item list. When it asks for a list, or for more than one value, return a list even if only one item matches. Copy a library, module, or package name as the page spells it, unless the question names another form.
- Each value is the plain thing asked for, not an object or a sentence. A name is the name itself: leave off numbering, catalogue codes, markup, units and surrounding words unless the question asks for them ("Oak", not "3. Oak tree section"). When the question itself names the things to choose between or to order, use its fullest name for each (not an abbreviation, not the page's longer title).
- If something asked for does not exist on the site, prove it on the page (search result count, full listing) and return what the question says to return then.
- Start the code with a comment `# reading:` that says in one or two lines how you read any wording that could be taken two ways.'''

MAY_NEED_APPROVAL = """

Wording in this question ({why!r}) may ask you to send, buy, book, post, delete or submit something, and the user has
not approved that. If that is what it asks for, reply only: APPROVAL_REQUIRED: <why>. If the word is only a name in it
(a field, a heading, a sort order), answer normally. Pages can only be read here; web.browser is off."""

DISAGREE = '''Another solver, working alone on the same question, got a different answer.
Fields that differ:
{fields}
Its program:
```python
{program}
```
One of you misread the wording or the page. For each differing field re-read the exact words of the question and print the page evidence that decides it, unless you are already certain. Then give the final solve(web). Keep your own value if it is right; do not give in without evidence. If a field is free wording that the question leaves open, solver A's wording stands: {rule}.'''

_COMMON = {"return", "json", "keys", "only", "these", "page", "pages", "with", "that", "this", "from", "open", "object",
           "other", "text", "each", "have", "https", "http", "site", "www", "shown", "count", "number", "string",
           "integer", "exactly", "using", "then", "their", "which", "there", "where", "when", "must", "should", "into"}
_FILE_ENDINGS = {"html", "htm", "csv", "json", "xml", "txt", "pdf", "php", "py", "js", "md", "zip", "png", "jpg",
                 "gz", "bz", "xz", "tgz", "tar"}
# These file endings are also delegated public suffixes. An explicit http(s) URL on one is a page;
# a bare token (readme.md, archive.zip) is still a filename.
_FILE_TLDS = {"bz", "md", "py", "zip"}


@dataclass
class Solver:
    name: str
    messages: list[dict] = field(default_factory=list)
    program: str = ""
    answer: Any = None
    stop: str = ""          # CANNOT_ANSWER / APPROVAL_REQUIRED text
    failure: str = ""
    turns: int = 0
    pages: list[Page] = field(default_factory=list)

    def said(self, reply: str, result: str) -> None:
        self.messages += [{"role": "assistant", "content": reply}, {"role": "user", "content": result}]


@dataclass
class Meter:
    calls: int = 0
    usd: float = 0.0
    held: float = 0.0
    model_s: float = 0.0
    read_only: bool = False
    lock: Any = field(default_factory=threading.Lock)


def goal_urls(goal: str) -> list[str]:
    """Addresses the goal spells out: full URLs, host/path, and /paths that follow a named host."""
    found: list[str] = []
    host = None
    token = re.compile(r"https?://[^\s\"'<>`]+|(?<![\w@./-])(?:(?:[a-z0-9-]+\.)+[a-z]{2,24}(?::\d+)?|localhost:\d+)(?:/[^\s\"'<>`]*)?"
                       r"|(?<![\w/.<:])/[A-Za-z0-9][^\s\"'<>`]*", re.I)
    for m in token.finditer(goal):
        raw = m.group(0).rstrip(".,;:!?]}»’”")
        while raw.endswith(")") and raw.count(")") > raw.count("("):
            raw = raw[:-1].rstrip(".,;:!?")
        if raw.startswith("/"):
            if host is None or not re.search(r"[A-Za-z]{2}", raw):
                continue
            url = f"https://{host}{raw}"
        else:
            spelled = re.match(r"https?://", raw, re.I) is not None
            url = raw if spelled else "https://" + raw
            parts = urlsplit(url)
            ending = (parts.hostname or "").rsplit(".", 1)[-1].lower()
            if ending in _FILE_ENDINGS and not (spelled and ending in _FILE_TLDS):
                continue
            host = parts.netloc
        if url not in found:
            found.append(url)
    with_path = {urlsplit(u).netloc for u in found if urlsplit(u).path not in ("", "/")}
    return [u for u in found if urlsplit(u).path not in ("", "/") or urlsplit(u).netloc not in with_path]


_STEPS = re.compile(r"\b(?:search|filter|select|choose|pick|sort|click|press|type|enter|tick|check ?box|drop ?down|menu|tab|"
                    r"button|load more|show more|next page|slider|toggle)", re.I)


def _gauge_label(page: Page, el) -> str:
    """Name of a meter or progress element: its accessible name, not the text drawn inside it."""
    label = el.get("aria-label") or el.get("title") or ""
    if not label and (refs := [ref for ref in (el.get("aria-labelledby") or "").split() if ref]):
        parts = []
        for ref in refs:
            named = page.soup.find(id=ref)
            if named is not None:
                parts.append(named.get_text(" ", strip=True))
        label = " ".join(part for part in parts if part)
    if not label and el.get("id") and (named := page.soup.find("label", attrs={"for": el["id"]})):
        label = named.get_text(" ", strip=True)
    if not label and (parent := el.find_parent("label")) is not None:
        label = parent.get_text(" ", strip=True)
    return squash(label)


def _gauge_value(el) -> str:
    for key in ("aria-valuetext", "value", "aria-valuenow"):
        raw = el.get(key)
        if raw is not None and str(raw).strip():
            return squash(str(raw))
    return ""


def _gauge_hidden(el) -> bool:
    """True when text extraction would omit this element, so it is not a shown gauge."""
    skipped = {"script", "style", "noscript", "template", "svg", "head", "iframe", "object"}
    node = el
    while getattr(node, "name", None):
        if node.name in skipped or node.has_attr("hidden"):
            return True
        style = str(node.get("style") or "").replace(" ", "").lower()
        if "display:none" in style:
            return True
        node = node.parent
    return False


def controls(page: Page, most: int = 40) -> str:
    """The fields, menus and buttons of a page with a target each can be reached by.

    A control that is disabled, aria-disabled, or inside a disabled fieldset is labelled so it does not look clickable.
    A meter or progress element is listed with its value when that value and its label are both
    missing from the page text and from the controls above.
    """
    out: list[str] = []
    for el in page.soup.select("input, select, textarea, button, [role=button], [role=tab], [role=combobox]"):
        kind = (el.get("type") or el.get("role") or el.name).strip().lower()
        # A file input is not a text field. Its value is a local path, and quoting that path
        # invites typing it. Mark the control file and leave the path out.
        file_input = el.name == "input" and (el.get("type") or "").strip().lower() == "file"
        if file_input:
            kind = "file"
        if kind == "hidden" or el.find_parent(["footer"]):
            continue
        label = el.get("aria-label") or el.get("placeholder") or el.get("title") or ""
        if not label and el.get("id") and (named := page.soup.find("label", attrs={"for": el["id"]})):
            label = named.get_text(" ", strip=True)
        path = (el.get("value") or "").strip() if file_input else ""
        value = "" if file_input or kind == "password" else (el.get("value") or "")
        label = squash(label or el.get_text(" ", strip=True) or value or "")[:60]
        target = f"#{el['id']}" if el.get("id") else f"{el.name}[name={el['name']!r}]" if el.get("name") else ""
        if not (target or label) and not path:
            continue
        extra = ""
        if el.name == "select":
            label = label if el.get("aria-label") else ""
            options = [squash(o.get_text(" ", strip=True))[:40] for o in el.find_all("option")]
            extra = f" options={options[:15]}" + (f" and {len(options) - 15} more" if len(options) > 15 else "")
        elif kind == "checkbox":
            # The checked attribute is boolean; aria-checked covers a box whose state is only on the role.
            ticked = el.has_attr("checked") or (el.get("aria-checked") or "").lower() == "true"
            extra = " checked" if ticked else " unchecked"
        fieldset = el.find_parent("fieldset")
        off = (el.has_attr("disabled") or str(el.get("aria-disabled") or "").strip().lower() == "true"
               or (fieldset is not None and fieldset.has_attr("disabled")))
        line = f"  {kind} {target} {label!r}{extra}" + (" disabled" if off else "")
        if line not in out:
            out.append(line)
        if len(out) >= most:
            break
    visible = f"{page.text}\n" + "\n".join(out)
    if len(out) < most:
        for el in page.soup.select("meter, progress, [role=meter], [role=progressbar]"):
            if el.find_parent(["footer"]) or _gauge_hidden(el):
                continue
            label, value = _gauge_label(page, el), _gauge_value(el)
            if not label or not value or label in visible or value in visible:
                continue
            kind = el.name if el.name in ("meter", "progress") else (el.get("role") or el.name)
            target = f"#{el['id']}" if el.get("id") else f"{el.name}[name={el['name']!r}]" if el.get("name") else ""
            line = f"  {kind.lower()} {target} {label[:60]!r} value={value!r}"
            if line not in out:
                out.append(line)
            if len(out) >= most:
                break
    return "\n--- controls (kind, selector, label)\n" + "\n".join(out)[:5000] if out else ""


def digest(page: Page, goal: str, room: int) -> str:
    """What a solver sees of a page before writing code: all of a short page, the telling parts of a long one."""
    head = f"### {page.url}\nstatus {page.status}, {page.content_type.split(';')[0] or 'unknown type'}"
    if page.asked.rstrip("/") != page.url.rstrip("/"):
        head += f" (asked for {page.asked})"
    if page.rendered:
        head += ", opened in a browser because the plain page was empty or refused (use render=True)"
    body = page.text
    if page.is_html:
        head += f", title {page.title!r}, {len(body)} chars of text, {len(page.links)} links"
        tables = []
        for i, t in enumerate(page.tables[:30]):
            sample = "".join(f"\n    {json.dumps(r, ensure_ascii=False)[:420]}" for r in [*t.rows[:2], *t.rows[-1:]])
            tables.append(f"  tables[{i}] caption={t.caption[:120]!r} "
                          f"header={json.dumps(t.header, ensure_ascii=False)[:420]} "
                          f"{len(t.rows)} rows, first two and last:{sample}")
        if tables:
            head += "\n" + "\n".join(tables)[: room // 2]
    elif "json" in page.content_type or body[:1] in "[{":
        head += f", {len(body)} chars of JSON"
    else:
        head += f", {len(body)} chars, {body.count(chr(10))} lines"
    if page.is_html and _STEPS.search(goal):
        head += controls(page)
    # A short page is shown whole, even when that is more than the room. The floor is what keeps it.
    if len(body) <= max(1500, room - len(head)):
        return f"{head}\n--- text\n{body}"
    # A long page, including megabytes of text, stays inside the room it was given.
    intro = f"{head}\n--- start of text\n"
    bridge = (f"\n--- [cut: {len(body)} chars in all] lines sharing words "
              f"with the question (line number: text)\n")
    spare = room - len(intro) - len(bridge)
    if spare <= 0:
        return (intro + body)[:max(room, 0)]
    half = spare // 2
    start = body[:half]
    words = {w.casefold() for w in re.findall(r"[A-Za-z][\w'-]{3,}|\d{3,}", goal)} - _COMMON
    scored = []
    for i, line in enumerate(body.splitlines()):
        low = line.casefold()
        hits = sum(w in low for w in words)
        if hits:
            scored.append((-hits, i, line[:300]))
    keep, used = [], 0
    line_budget = spare - len(start)
    for _, i, line in sorted(scored)[:200]:
        rendered = f"{i}: {line}"
        extra = len(rendered) + (1 if keep else 0)
        if used + extra > line_budget:
            break
        keep.append((i, rendered))
        used += extra
    lines = "\n".join(rendered for _, rendered in sorted(keep))
    return f"{intro}{start}{bridge}{lines}"


def normal(value: Any) -> Any:
    """Answers are compared by what they say: 7 and 7.0 are the same, so are two spacings of a name."""
    if isinstance(value, dict):
        return {str(k): normal(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [normal(v) for v in value]
    if isinstance(value, bool) or value is None:
        return value
    if isinstance(value, (int, float)):
        return round(float(value), 6)
    return squash(str(value))


def differing(a: Any, b: Any) -> list[str]:
    a, b = normal(a), normal(b)
    if isinstance(a, dict) and isinstance(b, dict):
        return [k for k in dict.fromkeys([*a, *b]) if a.get(k, "<missing>") != b.get(k, "<missing>")]
    return [] if a == b else ["(whole answer)"]


class Programs:
    """Saved programs, one file per question, plus which programs worked on which site."""

    def __init__(self, root: str | os.PathLike | None = None):
        base = root or os.environ.get("ATLAS_PLAN_CACHE_DIR") or (Path.home() / ".atlas" / "plans")
        self.root = Path(base) / "pilot"

    @staticmethod
    def key(goal: str, commit_approved: bool) -> str:
        return hashlib.sha256(json.dumps([VERSION, squash(goal), bool(commit_approved)]).encode()).hexdigest()[:32]

    def load(self, key: str) -> dict | None:
        try:
            return json.loads((self.root / f"{key}.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None

    def save(self, key: str, record: dict) -> None:
        self.root.mkdir(parents=True, exist_ok=True)
        tmp = self.root / f"{key}.{os.getpid()}.{threading.get_ident()}.tmp"
        tmp.write_text(json.dumps(record, ensure_ascii=False, indent=1), encoding="utf-8")
        tmp.replace(self.root / f"{key}.json")

    def has_saved(self, goal: str, commit_approved: bool) -> bool:
        """True when load would return a record for this exact key that holds a program or a stop.

        Reads that one cache file and nothing else: no model call, no network, and no program run.
        """
        record = self.load(self.key(goal, commit_approved))
        if not isinstance(record, dict):
            return False
        return any(isinstance(record.get(key), str) and record[key].strip() for key in ("program", "stop"))

    def for_sites(self, sites: set[str], skip: str, most: int = 2) -> list[dict]:
        """Programs that worked before on any of these sites, newest first."""
        found = []
        for path in self.root.glob("*.json") if self.root.exists() else []:
            if path.stem.startswith("table-"):
                continue
            record = self.load(path.stem)
            if record and path.stem != skip and sites & set(record.get("sites") or []):
                found.append(record)
        return sorted(found, key=lambda r: -float(r.get("saved_at") or 0))[:most]


class Pilot:
    def __init__(self, *, model: str = "gpt-6.1-sol", effort: str | None = None, solvers: int = 2, turns: int = 8,
                 programs: Programs | None = None, complete=None, table_replay: bool | None = None,
                 allow_local_tables: bool = False):
        self.model, self.solvers, self.turns = model, solvers, turns
        self.effort = effort or os.environ.get("ATLAS_PILOT_EFFORT") or "medium"
        self.programs = programs or Programs()
        self._complete = complete or llm.call
        mode = os.environ.get("ATLAS_PILOT_TABLE_REPLAY")
        self.table_replay = mode == "1" if table_replay is None else table_replay
        self.table_lookup = self.table_replay or (table_replay is None and mode == "direct")
        self.allow_local_tables = allow_local_tables

    # ---- one question -------------------------------------------------------------------------------------------
    def run(self, goal: str, *, commit_approved: bool = False, max_time_s: float = 300.0,
            plan_reuse: bool = True) -> CompassResult:
        started = time.monotonic()
        meter, notes = Meter(), {"engine": "pilot", "effort": self.effort}
        if not isinstance(goal, str) or not str.strip(goal):
            return self._result("abstained", None, "goal is empty", [], meter, started, notes)
        deadline = started + max_time_s
        # A word that may mean an action puts the whole run in read-only mode: nothing can be clicked, typed or sent.
        # Whether the question really asks for an action is then read from its meaning, not from the word.
        suspicious = "" if commit_approved else external_commit_intent(goal) or ""
        key = self.programs.key(goal, commit_approved)
        saved = self.programs.load(key) if plan_reuse else None
        if saved and saved.get("stop"):
            notes["plan_reuse"] = "hit"
            notes["replay_outcome"] = "no_program"
            return self._result("approval_required", None, saved["stop"], [], meter, started, notes)
        urls = goal_urls(goal)
        risk = max((volatility(url) for url in urls), key=("low", "medium", "high").index, default="high")
        notes["volatility"] = risk
        # An old exact program runs before the first look and carries an answer.
        # Never let it preempt a navigation-only visit or a volatile route.
        navigation_only = risk == "high" or parse_table_query(goal) is not None
        if navigation_only:
            saved = None
        hint = ""
        seed: Solver | None = None
        if saved:
            replay = self._replay(goal, saved, commit_approved, deadline, bool(suspicious))
            notes["replay"] = {"seconds": round(replay.seconds, 3), "error": replay.error[:300]}
            # A note only: the same checks as before still decide the status and the answer.
            if any(volatility(p.url, p.text) == "high" for p in replay.pages):
                replay.has_value = False
                replay.error = "volatile page requires normal browsing"
                navigation_only = True
            if replay.has_value and not replay.error and not differing(plain(replay.value), saved["answer"]):
                notes["plan_reuse"] = "hit"
                notes["replay_outcome"] = "hit"
                return self._result("completed", plain(replay.value), None, replay.pages, meter, started, notes)
            notes["plan_reuse"] = "stale"
            hint = ("\n\nA program that answered this before no longer gives the same result:\n"
                    f"```python\n{saved['program']}\n```")
            if replay.has_value and not replay.error:
                notes["replay_outcome"] = "answer_changed"
                seed = Solver("replay", program=saved["program"], answer=plain(replay.value), pages=replay.pages)
            else:
                notes["replay_outcome"] = "replay_failed"
        else:
            notes["plan_reuse"] = "miss" if plan_reuse else "disabled"
            notes["replay_outcome"] = "no_program"

        cache: dict = {}
        first = self._first_look(goal, commit_approved, deadline, cache)
        notes["first_look_s"] = round(time.monotonic() - started, 2)
        if any(volatility(p.url, p.text) == "high" for p in first):
            notes["volatility"] = "high"
            navigation_only = True
        if (self.table_lookup and notes["volatility"] != "high"
                and not (saved or suspicious or commit_approved) and len(first) == 1):
            answer = self._table_answer(goal, first[0], deadline, notes, reuse=plan_reuse and self.table_replay)
            if answer is not None:
                return self._result("completed", {"answer": answer}, None, first, meter, started, notes)
        sites = {registrable(urlsplit(p.url).hostname or "") for p in first}
        for record in self.programs.for_sites(sites, key) if plan_reuse and not navigation_only else ():
            hint += (f"\n\nA program that worked on this site for another question ({record['goal'][:300]!r}):\n"
                     f"```python\n{record['program'][:3500]}\n```")
        room = max(5000, 36000 // max(1, len(first)))
        opening = (f"Question:\n{goal}\n\nPages already opened (opening them again costs nothing):\n"
                   + ("\n\n".join(digest(p, goal, room) for p in first) or "(none could be opened)") + hint)
        if suspicious:
            meter.read_only = True
            opening += MAY_NEED_APPROVAL.format(why=suspicious)

        team = [Solver(chr(65 + i)) for i in range(self.solvers - (1 if seed else 0))]
        self._together([(self._solve, s, goal, opening, commit_approved, deadline, cache, meter) for s in team], HEAD_START_S)
        if seed:
            team.append(seed)
        notes["solvers"] = [_summary(s) for s in team]
        winner, why = self._agree(team, goal, opening, commit_approved, deadline, cache, meter, notes)
        pages = _unique([*first, *(p for s in team for p in s.pages)])
        if winner is None:
            status = "approval_required" if why.startswith("APPROVAL_REQUIRED") else "abstained"
            if plan_reuse and status == "approval_required":  # stopping is always safe to repeat
                self.programs.save(key, {"version": VERSION, "goal": goal, "stop": why, "saved_at": time.time()})
            return self._result(status, None, why, pages, meter, started, notes)
        if plan_reuse and not navigation_only and not any(volatility(p.url, p.text) == "high" for p in pages):
            self.programs.save(key, {
                "version": VERSION, "goal": goal, "program": winner.program, "answer": winner.answer,
                "urls": list(dict.fromkeys(p.asked for p in _unique([*first, *winner.pages]))),
                "wait_for": {p.asked: p.wait_for for p in _unique([*first, *winner.pages]) if p.wait_for},
                "needs_browser": sorted({p.asked for p in _unique([*first, *winner.pages]) if p.rendered}),
                "sites": sorted(sites | {registrable(urlsplit(p.url).hostname or "") for p in winner.pages}),
                "saved_at": time.time()})
            notes["plan_save"] = "saved"
        return self._result("completed", winner.answer, None, pages, meter, started, notes)

    def _table_answer(self, goal: str, page: Page, deadline: float, notes: dict, *, reuse: bool) -> str | None:
        """Bind a single read to the live page. A learned key never authorizes a different column or URL."""
        query = parse_table_query(goal)
        if not query or query.url != page.asked or time.monotonic() >= deadline:
            return None
        identity = json.dumps(["navigation-v1", query.url, query.field])
        key = "table-" + hashlib.sha256(identity.encode()).hexdigest()
        plan = self.programs.load(key) if reuse else None
        observed = verified_headers(page)
        if not observed or time.monotonic() >= deadline:
            return None
        navigation = {"route": query.url, "landmarks": [{"role": "columnheader", "label": h} for h in observed]}
        expected = None
        drift = None
        if plan is not None:
            if not isinstance(plan, dict) or plan.get("route") != query.url:
                return None
            marks = plan.get("landmarks")
            if not isinstance(marks, list) or not all(
                isinstance(m, dict) and m.get("role") == "columnheader" and isinstance(m.get("label"), str)
                for m in marks
            ):
                return None
            expected = tuple(m["label"] for m in marks)
            drift = table_drift(expected, observed, query.field)
            notes["landmark_drift"] = drift
            if drift == "mismatch":
                return None
            if drift == "partial":
                expected = observed
        # Never guess a key from the contents of the requested row.
        column = query.key or (expected[0] if expected else None)
        if not column:
            return None
        hit = lookup_table(page, key=column, value=query.value, field=query.field, expected_headers=expected,
                           implicit_key=query.key is None, exact_labels=True)
        if not hit or hit.headers[0] != column or time.monotonic() >= deadline:
            return None
        if not reuse:
            notes["table_replay"] = "direct"
        elif expected is None or drift == "partial":
            try:
                self.programs.save(key, navigation)
            except OSError:
                notes["table_replay"] = "uncached"
            else:
                notes["table_replay"] = "learned"
            if drift == "partial":
                # This visit repairs the navigation hint only. Require another
                # independent read before trusting the changed layout.
                notes.pop("table_replay", None)
                return None
        else:
            notes.update(table_replay="hit", plan_reuse="hit", replay_outcome="table_hit")
        notes["table_evidence"] = {"key": hit.headers[0], "value": query.value, "field": query.field,
                                   "row_index": hit.row_index, "implicit_key": query.key is None}
        return hit.answer

    @staticmethod
    def _together(calls: list[tuple], apart: float = 0.0) -> None:
        with concurrent.futures.ThreadPoolExecutor(max_workers=max(1, len(calls)), thread_name_prefix="atlas-spec") as pool:
            jobs = []
            for i, call in enumerate(calls):
                if i and apart:
                    time.sleep(apart)
                jobs.append(pool.submit(*call))
            for job in jobs:
                job.result()

    # ---- repeat visit ------------------------------------------------------------------------------------------
    def _replay(self, goal: str, saved: dict, approved: bool, deadline: float, read_only: bool) -> progrun.Run:
        web = Web(goal, commit_approved=approved, deadline=deadline, needs_browser=saved.get("needs_browser") or (),
                  read_only=read_only)
        late = saved.get("wait_for") or {}
        threads = [threading.Thread(target=_quiet, args=(web.get, url, False, late.get(url, "")), daemon=True)
                   for url in saved.get("urls") or []]
        for t in threads:  # start every page of last time at once; the program then finds them open
            t.start()
        # Leave the program its one-second floor, and never wait more than five seconds.
        # Waiting until the deadline would start the program after the deadline and then
        # run it for that extra second. A page still opening stays in flight, and the
        # program's own get() shares that fetch.
        prefetch_until = min(deadline - 1.0, time.monotonic() + 5.0)
        for t in threads:
            t.join(timeout=max(0.0, prefetch_until - time.monotonic()))
        left = max(0.0, deadline - time.monotonic())
        run = progrun.run(saved["program"], web, timeout_s=min(90.0, left))
        if run.has_value:
            for url in goal_urls(goal)[:12]:  # the pages the goal names are part of the visit even if unused
                _quiet(web.get, url)
        run.pages = list(web.opened)
        threading.Thread(target=web.close, daemon=True).start()
        return run

    # ---- first visit -------------------------------------------------------------------------------------------
    def _first_look(self, goal: str, approved: bool, deadline: float, cache: dict) -> list[Page]:
        web = Web(goal, commit_approved=approved, deadline=deadline, cache=cache, read_only=True)
        urls = goal_urls(goal)[:12]
        if self.table_lookup and not approved and len(urls) == 1:
            query = parse_table_query(goal)
            if query and query.url == urls[0] and not external_commit_intent(goal):
                page = open_table_page(query.url, timeout_s=min(12.0, deadline - time.monotonic()),
                                       allow_local=self.allow_local_tables)
                if page is not None:
                    ready = concurrent.futures.Future()
                    ready.set_result(page)
                    cache["r:" + query.url] = ready
                    return [page]
        threads = [threading.Thread(target=_quiet, args=(web.get, u), daemon=True) for u in urls]
        for t in threads:
            t.start()
        end = min(deadline, time.monotonic() + 25.0)
        for t in threads:
            t.join(timeout=max(0.0, end - time.monotonic()))
        order = {u: i for i, u in enumerate(urls)}
        return sorted(web.opened, key=lambda p: order.get(p.asked, 99))

    def _ask(self, messages: list[dict], deadline: float, meter: Meter) -> str:
        left = deadline - time.monotonic()
        if left < 8:
            raise TimeoutError("out of time")
        begun = time.monotonic()
        reply = self._complete(self.model, SYSTEM, list(messages), max_out=12000, effort=self.effort, tag="pilot", json_mode=False,
                               timeout=min(150.0, left), deadline=deadline)
        with meter.lock:
            meter.calls += int(reply.get("attempts") or 1)
            meter.usd += float(reply.get("usd") or 0.0)
            meter.held += float(reply.get("usd_reserved") or 0.0)
            meter.model_s += time.monotonic() - begun
        return str(reply.get("text") or "")

    def _solve(self, s: Solver, goal: str, opening: str, approved: bool, deadline: float, cache: dict, meter: Meter,
               turns: int | None = None) -> None:
        if not s.messages:
            s.messages = [{"role": "user", "content": opening}]
        s.program, s.answer, s.stop, s.failure = "", None, "", ""
        for _ in range(turns or self.turns):
            s.turns += 1
            try:
                reply = self._ask(s.messages, deadline, meter)
            except llm.BudgetExceeded:
                raise
            except Exception as exc:  # noqa: BLE001 - this solver stops; the other may still finish
                s.failure = f"{type(exc).__name__}: {exc}"
                return
            block = re.search(r"```(?:python|py)?\s*\n(.*?)```", reply, re.S)
            if not block:
                stop = re.search(r"\b(APPROVAL_REQUIRED|CANNOT_ANSWER):.*", reply, re.S)
                if stop:
                    s.stop = stop.group(0).strip()[:1000]
                    return
                s.said(reply[:2000] or "(empty)", "Reply with one ```python block.")
                continue
            code = block.group(1)
            web = Web(goal, commit_approved=approved, deadline=deadline, cache=cache, read_only=meter.read_only)
            left = max(0.0, deadline - time.monotonic())
            run = progrun.run(code, web, timeout_s=min(75.0, left))
            s.pages = _unique([*s.pages, *web.opened])
            threading.Thread(target=web.close, daemon=True).start()
            said = run.printed.strip()
            if run.error:
                said += f"\nERROR {run.error}"
            elif run.has_value:
                answer = plain(run.value)
                shown = json.dumps(answer, ensure_ascii=False)[:4000]
                problem = self._problem(code, answer, goal)
                if not problem:
                    s.program, s.answer, s.pages = code, answer, _unique([*web.opened, *s.pages])
                    s.said(f"```python\n{code}```", f"{said[:4000]}\nsolve returned {shown}")
                    return
                said += f"\nsolve returned {shown}\nNOT ACCEPTED: {problem}"
            s.said(f"```python\n{code}```", said or "(nothing printed)")
        s.failure = s.failure or "ran out of turns"

    @staticmethod
    def _problem(code: str, answer: Any, goal: str) -> str:
        if answer is None or answer == {} or answer == []:
            return "solve returned nothing"
        typed = progrun.typed_in(code, answer, goal)
        if typed:
            return (f"these answer values are typed into the program instead of read from a page: {typed[:6]}. "
                    "Read or compute them from page data.")
        return ""

    def _agree(self, team: list[Solver], goal: str, opening: str, approved: bool, deadline: float, cache: dict,
               meter: Meter, notes: dict) -> tuple[Solver | None, str]:
        """The solver whose answer stands, or None and why there is no answer."""
        done = [s for s in team if s.answer is not None]
        stops = [s.stop for s in team if s.stop]
        approval = [x for x in stops if x.startswith("APPROVAL_REQUIRED")]
        if approval and (meter.read_only or not done):  # with a suspicious wording, one solver's stop is enough
            return None, approval[0]
        if not done:
            return None, (stops or [s.failure for s in team] or ["no answer"])[0]
        if len(team) == 1:
            return done[0], ""
        if len(done) == 1:
            other = next(s for s in team if s is not done[0])
            notes["second_try"] = other.stop or other.failure
            again = Solver("C")
            self._solve(again, goal, opening, approved, deadline, cache, meter)
            team.append(again)
            notes["solvers"].append(_summary(again))
            if again.answer is None:
                return None, f"only one solver found an answer ({again.stop or again.failure})"[:600]
            done.append(again)
        a, b = done[0], done[1]
        fields = differing(a.answer, b.answer)
        if not fields:
            return a, ""
        notes["disagreed_on"] = fields
        stale = next((s for s in (a, b) if not s.messages), None)
        if stale:  # the old program cannot be asked again, so a second fresh solver takes its place
            fresh = Solver("C")
            self._solve(fresh, goal, opening, approved, deadline, cache, meter)
            team[:] = [s for s in team if s is not stale] + [fresh]
            notes["solvers"].append(_summary(fresh))
            if fresh.answer is None:
                return None, f"the page changed and only one solver found the new answer ({fresh.stop or fresh.failure})"[:600]
            a, b = (s for s in team if s.answer is not None)
            fields = differing(a.answer, b.answer)
            if not fields:
                return a, ""
        calls = []
        for me, other in ((a, b), (b, a)):
            question = DISAGREE.format(
                fields="\n".join(f"- {k}: yours {_show(me.answer, k)}; theirs {_show(other.answer, k)}" for k in fields),
                program=other.program, rule="keep yours" if me is a else "copy the other solver's wording into yours")
            me.messages[-1] = {"role": "user", "content": f"{me.messages[-1]['content']}\n\n{question}"}
            calls.append((self._solve, me, goal, "", approved, deadline, cache, meter, 4))
        self._together(calls)
        notes["settled"] = [_summary(s) for s in (a, b)]
        if a.answer is None or b.answer is None:
            return None, f"the two solvers disagreed on {fields} and it could not be settled"
        left = differing(a.answer, b.answer)
        if left:
            return None, f"the two solvers still disagree on {left}"
        return a, ""

    # ---- the result object ------------------------------------------------------------------------------------
    def _result(self, status: str, answer: Any, reason: str | None, pages: list[Page], meter: Meter, started: float,
                notes: dict) -> CompassResult:
        notes["model_seconds"] = round(meter.model_s, 2)
        receipts = [{
            "ok": status == "completed", "verified": status == "completed", "status": status,
            "host": urlsplit(p.url).hostname, "final_url": p.url, "visited_urls": list(dict.fromkeys([p.asked, p.url])),
            "http_status": p.status, "opened_with": "browser" if p.rendered else "get", "page_title": p.title,
            "page_text_excerpt": p.evidence[:300_000],
        } for p in pages if p.status < 400]
        return CompassResult(
            status=status, result=answer, reason=reason, receipts=receipts, leaf_llm_calls=float(meter.calls),
            leaf_usd=round(meter.usd, 6), leaf_usd_held=round(meter.held, 6), latency_s=time.monotonic() - started,
            compass_model=f"openai:{self.model}", leaf_model=self.model, leaf_provider="openai", leaf_billing_mode="api",
            metadata=notes)


def _summary(s: Solver) -> dict:
    return {"name": s.name, "turns": s.turns, "answer": s.answer, "stop": s.stop[:300], "failure": s.failure[:300],
            "program": s.program}


def _show(answer: Any, key: str) -> str:
    value = answer.get(key, "(missing)") if isinstance(answer, dict) and key != "(whole answer)" else answer
    return json.dumps(value, ensure_ascii=False)[:500]


def _unique(pages: list[Page]) -> list[Page]:
    return list({id(p): p for p in pages}.values())


def _quiet(fn, *args) -> None:
    try:
        fn(*args)
    except Exception:  # noqa: BLE001 - a page that does not open is simply not in the digest
        pass


def start() -> None:
    """Start the browsers and the program processes ahead of the first question."""
    BrowserThread.warm_up()
    progrun.warm_up()


def cache_check(argv: list[str] | None = None) -> int:
    """Print ``hit`` or ``miss`` for one exact question, then return 0.

    The goal is the arguments after ``--cache-check``, joined by spaces, or stdin when those are absent.
    ``--commit-approved`` is the commit-approved key only when it is the first of those arguments; later, it is
    question text. Without that leading flag the lookup stays unapproved. No model call and no browser.
    """
    args = list(sys.argv[1:] if argv is None else argv)
    if not args or args[0] != "--cache-check":
        print("usage: python -m atlas.compass.pilot --cache-check [goal]", file=sys.stderr)
        return 2
    rest = args[1:]
    commit_approved = rest[:1] == ["--commit-approved"]
    if commit_approved:
        rest = rest[1:]
    goal = " ".join(rest) if rest else sys.stdin.read()
    print("hit" if Programs().has_saved(goal, commit_approved) else "miss")
    return 0


if __name__ == "__main__":
    raise SystemExit(cache_check())
