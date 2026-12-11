"""The code pilot: solve a web task by writing one small program, then repeat visits just run it again.

First visit: the pages named in the goal are opened at once. Two solvers work at the same time without seeing each
other; each reads what was opened, opens more with code, and ends with ``solve(web)``, a program that opens the pages
and computes the answer from them. The answer is given only when both agree; a disagreement is settled by re-reading
the goal and the pages, and if it cannot be settled there is no answer.

Repeat visit: the saved program opens the live pages again and computes the answer again, with no model call. If it
fails or its answer changed, the task is solved afresh with the old program as a hint.

A different question replays that program only when it is the same task with different inputs, the words around
those inputs still match, and the program's own page checks pass. Otherwise it is solved afresh.
"""
from __future__ import annotations

import concurrent.futures
import hashlib
import json
import os
import re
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
from .safety import external_commit_intent
from .skills import (
    align_slots, answer_echoes_inputs, answer_is_empty, answer_strings_grounded, extract_slots,
    has_page_check, intent_tokens, normalize_answer_dates, parse_skill_choice, skill_template,
    substitute, substitution_applied, value_in_question,
)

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
Page: .url .status .title .text (visible text, one block per line, table cells joined by " | ") .lines .html .links [(text, absolute_url)]
  .tables [Table] (.caption .header [str] .rows [[str]] .grid all rows .dicts() [{header: cell}]; spans are filled in)
  .soup (BeautifulSoup, lxml) .select(css) .json() .ld_json() .csv(delimiter) -> [dict] .csv_rows(delimiter) -> [[str]]
  .find(regex, before=150, after=400, limit=5) and .find_html(regex, ...) -> matching snippets, for looking around
web.browser(url) -> session for search boxes, filters, "load more": s.fill(target, value) s.choose(target, option) s.check(target) s.click(target) s.press("Enter") s.scroll() s.wait_for("words or selector") (better than s.wait(ms)) s.go(url) s.page() -> Page now shown. target = CSS selector, label or visible text.
Modules: re json math statistics itertools functools collections datetime decimal fractions html unicodedata urllib.parse

Rules for solve:
- Every value must be read or computed from page data in the code. Never type in a value you saw; the program is run again later on the live pages and must find it itself.
- Count, sort, sum and compare in code, never by eye. Check the rows you count: header rows, totals, hidden duplicates, ties.
- Use assert for what you rely on (the right table, the right heading, the expected kind of row) so a changed page fails instead of giving a wrong answer.
- Follow the question's wording literally: what is included, units, rounding, order, spelling "as shown". Copy names exactly as the page shows them. Give numbers as JSON numbers unless the question says otherwise. Copy a date as the page shows it unless the question asks for ISO or YYYY-MM-DD.
- Each value is the plain thing asked for, not an object or a sentence. A name is the name itself: leave off numbering, catalogue codes, markup, units and surrounding words unless the question asks for them ("Oak", not "3. Oak tree section"). When the question itself names the things to choose between or to order, use its fullest name for each (not an abbreviation, not the page's longer title).
- If something asked for does not exist on the site, prove it on the page (search result count, full listing) and return what the question says to return then.
- Start the code with a comment `# reading:` that says in one or two lines how you read any wording that could be taken two ways.'''

MATCH_SYSTEM = '''You decide whether a new question is an existing skill with different inputs. Reply with one JSON object and nothing else.
{"confident": false} unless one skill is the same task and every input is copied verbatim from the new question.
When it is, reply {"confident": true, "skill": "<id>", "params": {"<old input>": "<new input>"}}.
The params keys are the skill's inputs. If two skills could fit, or any input is not written in the new question, confident must be false.'''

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
    token = re.compile(r"https?://[^\s\"'<>`]+|(?<![\w@./-])(?:[a-z0-9-]+\.)+[a-z]{2,24}(?::\d+)?(?:/[^\s\"'<>`]*)?"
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
            url = raw if re.match(r"https?://", raw, re.I) else "https://" + raw
            parts = urlsplit(url)
            if (parts.hostname or "").rsplit(".", 1)[-1].lower() in _FILE_ENDINGS:
                continue
            host = parts.netloc
        if url not in found:
            found.append(url)
    with_path = {urlsplit(u).netloc for u in found if urlsplit(u).path not in ("", "/")}
    return [u for u in found if urlsplit(u).path not in ("", "/") or urlsplit(u).netloc not in with_path]


_STEPS = re.compile(r"\b(?:search|filter|select|choose|pick|sort|click|press|type|enter|tick|check ?box|drop ?down|menu|tab|"
                    r"button|load more|show more|next page|slider|toggle)", re.I)


def controls(page: Page, most: int = 40) -> str:
    """The fields, menus and buttons of a page with a target each can be reached by."""
    out: list[str] = []
    for el in page.soup.select("input, select, textarea, button, [role=button], [role=tab], [role=combobox]"):
        kind = (el.get("type") or el.get("role") or el.name).lower()
        if kind == "hidden" or el.find_parent(["footer"]):
            continue
        label = el.get("aria-label") or el.get("placeholder") or el.get("title") or ""
        if not label and el.get("id") and (named := page.soup.find("label", attrs={"for": el["id"]})):
            label = named.get_text(" ", strip=True)
        label = squash(label or el.get_text(" ", strip=True) or el.get("value") or "")[:60]
        target = f"#{el['id']}" if el.get("id") else f"{el.name}[name={el['name']!r}]" if el.get("name") else ""
        if not (target or label):
            continue
        extra = ""
        if el.name == "select":
            label = label if el.get("aria-label") else ""
            options = [squash(o.get_text(" ", strip=True))[:40] for o in el.find_all("option")]
            extra = f" options={options[:15]}" + (f" and {len(options) - 15} more" if len(options) > 15 else "")
        line = f"  {kind} {target} {label!r}{extra}"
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
    left = max(1500, room - len(head))
    if len(body) <= left:
        return f"{head}\n--- text\n{body}"
    words = {w.casefold() for w in re.findall(r"[A-Za-z][\w'-]{3,}|\d{3,}", goal)} - _COMMON
    scored = []
    for i, line in enumerate(body.splitlines()):
        low = line.casefold()
        hits = sum(w in low for w in words)
        if hits:
            scored.append((-hits, i, line[:300]))
    keep, used = [], 0
    for _, i, line in sorted(scored)[:200]:
        if used + len(line) > left // 2:
            break
        keep.append((i, line))
        used += len(line) + 8
    lines = "\n".join(f"{i}: {line}" for i, line in sorted(keep))
    return (f"{head}\n--- start of text\n{body[:left // 2]}\n--- [cut: {len(body)} chars in all] lines sharing words "
            f"with the question (line number: text)\n{lines}")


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

    def for_sites(self, sites: set[str], skip: str, most: int = 2) -> list[dict]:
        """Programs that worked before on any of these sites, newest first."""
        found = []
        for path in self.root.glob("*.json") if self.root.exists() else []:
            record = self.load(path.stem)
            if record and path.stem != skip and sites & set(record.get("sites") or []):
                found.append(record)
        return sorted(found, key=lambda r: -float(r.get("saved_at") or 0))[:most]

    def skill_candidates(self, sites: set[str], skip: str, most: int = 6, *,
                         commit_approved: bool = False) -> list[tuple[str, dict]]:
        """Saved programs on these sites that named their inputs. Newest distinct skill first.

        A program saved with commit approval is not offered for a question that has none.
        Several sibling saves of one skill count as one candidate, so they cannot crowd out
        a different skill on the same site.
        """
        found = []
        if not self.root.exists():
            return []
        for path in self.root.glob("*.json"):
            if path.stem == skip:
                continue
            record = self.load(path.stem)
            if not record or not record.get("program") or not record.get("slots"):
                continue
            if bool(record.get("commit_approved")) != bool(commit_approved):
                continue
            if not sites & set(record.get("sites") or []):
                continue
            found.append((path.stem, record))
        groups: dict[str, list[tuple[str, dict]]] = {}
        for skill_id, record in found:
            marker = skill_template(str(record.get("program") or ""), list(record.get("slots") or []))
            groups.setdefault(marker, []).append((skill_id, record))
        exemplars = []
        for items in groups.values():
            items.sort(key=lambda item: float(item[1].get("saved_at") or 0))
            newest = max(float(item[1].get("saved_at") or 0) for item in items)
            exemplars.append((newest, items[0]))
        exemplars.sort(key=lambda item: -item[0])
        return [item[1] for item in exemplars[:most]]


class Pilot:
    def __init__(self, *, model: str = "gpt-6.1-sol", effort: str | None = None, solvers: int = 2, turns: int = 8,
                 programs: Programs | None = None, complete=None):
        self.model, self.solvers, self.turns = model, solvers, turns
        self.effort = effort or os.environ.get("ATLAS_PILOT_EFFORT") or "medium"
        self.programs = programs or Programs()
        self._complete = complete or llm.call

    # ---- one question -------------------------------------------------------------------------------------------
    def run(self, goal: str, *, commit_approved: bool = False, max_time_s: float = 300.0) -> CompassResult:
        started = time.monotonic()
        meter, notes = Meter(), {"engine": "pilot", "effort": self.effort}
        deadline = started + max_time_s
        # A word that may mean an action puts the whole run in read-only mode: nothing can be clicked, typed or sent.
        # Whether the question really asks for an action is then read from its meaning, not from the word.
        suspicious = "" if commit_approved else external_commit_intent(goal) or ""
        key = self.programs.key(goal, commit_approved)
        saved = self.programs.load(key)
        if saved and saved.get("stop"):
            notes["plan_reuse"] = "hit"
            return self._result("approval_required", None, saved["stop"], [], meter, started, notes, goal)
        hint = ""
        seed: Solver | None = None
        if saved:
            replay = self._replay(goal, saved, commit_approved, deadline, bool(suspicious))
            notes["replay"] = {"seconds": round(replay.seconds, 3), "error": replay.error[:300]}
            if replay.has_value and not replay.error and not differing(plain(replay.value), saved["answer"]):
                notes["plan_reuse"] = "hit"
                return self._result("completed", plain(replay.value), None, replay.pages, meter, started, notes, goal)
            notes["plan_reuse"] = "stale"
            hint = ("\n\nA program that answered this before no longer gives the same result:\n"
                    f"```python\n{saved['program']}\n```")
            if replay.has_value and not replay.error:
                seed = Solver("replay", program=saved["program"], answer=plain(replay.value), pages=replay.pages)
        else:
            notes["plan_reuse"] = "miss"
            skilled = self._try_skill(goal, commit_approved, deadline, bool(suspicious), meter, notes, started)
            if skilled is not None:
                return skilled

        cache: dict = {}
        first = self._first_look(goal, commit_approved, deadline, cache)
        notes["first_look_s"] = round(time.monotonic() - started, 2)
        sites = {registrable(urlsplit(p.url).hostname or "") for p in first}
        for record in self.programs.for_sites(sites, key):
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
            if status == "approval_required":  # stopping is always safe to repeat
                self.programs.save(key, {"version": VERSION, "goal": goal, "stop": why, "saved_at": time.time()})
            return self._result(status, None, why, pages, meter, started, notes, goal)
        self._save_solved(key, goal, winner.program, winner.answer, _unique([*first, *winner.pages]), sites,
                          commit_approved=commit_approved)
        notes["plan_save"] = "saved"
        return self._result("completed", winner.answer, None, pages, meter, started, notes, goal)

    def _save_solved(self, key: str, goal: str, program: str, answer: Any, pages: list[Page],
                     sites: set[str], *, commit_approved: bool = False) -> None:
        hosts = {host for host in sites if host}
        for page in pages:
            host = registrable(urlsplit(getattr(page, "url", "") or "").hostname or "")
            if host:
                hosts.add(host)
        self.programs.save(key, {
            "version": VERSION, "goal": goal, "program": program, "answer": answer,
            "urls": list(dict.fromkeys(page.asked for page in pages)),
            "wait_for": {page.asked: page.wait_for for page in pages if getattr(page, "wait_for", None)},
            "needs_browser": sorted({page.asked for page in pages if getattr(page, "rendered", False)}),
            "sites": sorted(hosts),
            "slots": extract_slots(goal, program),
            "commit_approved": bool(commit_approved),
            "saved_at": time.time(),
        })

    def _goal_sites(self, goal: str) -> set[str]:
        sites = set()
        for url in goal_urls(goal):
            host = registrable(urlsplit(url).hostname or "")
            if host:
                sites.add(host)
        return sites

    def _accept_binding(self, record: dict, goal: str, binding: dict) -> str | None:
        """A binding is usable only when it is exactly the skill's inputs, copied from the question."""
        slots = [item for item in record.get("slots") or [] if isinstance(item, str)]
        if not slots or set(binding) != set(slots):
            return None
        if any(not isinstance(value, str) or not value.strip() or not value_in_question(value, goal)
               for value in binding.values()):
            return None
        program = substitute(str(record.get("program") or ""), binding)
        if not program or not substitution_applied(program, binding) or not has_page_check(program):
            return None
        old_intent = intent_tokens(str(record.get("goal") or ""), list(binding))
        if not old_intent or old_intent != intent_tokens(goal, list(binding.values())):
            return None
        return program

    def _skill_record(self, record: dict, program: str, binding: dict, goal: str) -> dict:
        urls = goal_urls(goal)[:12] or list(record.get("urls") or [])
        wait = {}
        for url, words in (record.get("wait_for") or {}).items():
            if isinstance(url, str):
                wait[binding.get(url, url)] = words
        needs = [binding.get(url, url) for url in (record.get("needs_browser") or []) if isinstance(url, str)]
        return {**record, "program": program, "urls": urls, "wait_for": wait, "needs_browser": needs}

    def _match_skills(self, goal: str, candidates: list[tuple[str, dict]], deadline: float, meter: Meter) -> dict | None:
        blocks = [
            f"skill: {skill_id}\nexample question: {str(record.get('goal') or '')[:500]}\n"
            f"inputs: {json.dumps(list(record.get('slots') or []), ensure_ascii=False)}"
            for skill_id, record in candidates
        ]
        user = "New question:\n" + goal + "\n\nSaved skills:\n\n" + "\n\n".join(blocks)
        try:
            reply = self._ask_system(MATCH_SYSTEM, [{"role": "user", "content": user}], deadline, meter, max_out=600)
        except llm.BudgetExceeded:
            raise
        except Exception:  # noqa: BLE001 - the matcher is an optimization; the cold path still runs
            return None
        return parse_skill_choice(reply)

    def _try_skill(self, goal: str, approved: bool, deadline: float, read_only: bool, meter: Meter, notes: dict,
                   started: float) -> CompassResult | None:
        """Replay a site skill, or return None so the question is solved from scratch."""
        sites = self._goal_sites(goal)
        if not sites:
            return None
        candidates = self.programs.skill_candidates(
            sites, self.programs.key(goal, approved), commit_approved=approved)
        if not candidates:
            return None
        chosen = None
        match_kind = ""
        for skill_id, record in candidates:
            binding = align_slots(str(record.get("goal") or ""), list(record.get("slots") or []), goal)
            program = self._accept_binding(record, goal, binding) if binding is not None else None
            if program:
                chosen = (skill_id, record, binding, program)
                match_kind = "skeleton"
                break
        if chosen is None:
            choice = self._match_skills(goal, candidates, deadline, meter)
            if choice is None:
                notes["skill_fallback"] = "matcher_not_confident"
                return None
            record = next((item for item_id, item in candidates if item_id == choice["skill"]), None)
            program = self._accept_binding(record, goal, choice["params"]) if record is not None else None
            if program is None:
                notes["skill_fallback"] = "binding_rejected"
                return None
            chosen = (choice["skill"], record, choice["params"], program)
            match_kind = "model"
        skill_id, record, binding, program = chosen
        replay = self._replay(goal, self._skill_record(record, program, binding, goal), approved, deadline, read_only,
                              prefetch=False)
        notes["replay"] = {"seconds": round(replay.seconds, 3), "error": (replay.error or "")[:300], "skill": skill_id}
        if replay.error or not replay.has_value:
            notes["skill_fallback"] = "replay_failed"
            return None
        answer = plain(replay.value)
        if self._problem(program, answer, goal) or answer_is_empty(answer):
            notes["skill_fallback"] = "ungrounded"
            return None
        live = [page for page in replay.pages if getattr(page, "status", 500) < 400]
        page_text = "\n".join(page.text for page in live)
        shown = normalize_answer_dates(answer, goal, page_text)
        if not live or not answer_strings_grounded(shown, page_text):
            notes["skill_fallback"] = "answer_not_on_page"
            return None
        if answer_echoes_inputs(shown, list(binding.values())):
            notes["skill_fallback"] = "echoed_input"
            return None
        hosts = set(sites)
        for page in live:
            host = registrable(urlsplit(page.url).hostname or "")
            if host:
                hosts.add(host)
        # The saved answer is what the program returns. The result object copies the page's date spelling.
        self._save_solved(self.programs.key(goal, approved), goal, program, answer, live, hosts,
                          commit_approved=approved)
        notes["plan_reuse"] = "skill"
        notes["skill"] = {"id": skill_id, "match": match_kind}
        notes["plan_save"] = "saved"
        return self._result("completed", answer, None, replay.pages, meter, started, notes, goal)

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
    def _replay(self, goal: str, saved: dict, approved: bool, deadline: float, read_only: bool,
                prefetch: bool = True) -> progrun.Run:
        web = Web(goal, commit_approved=approved, deadline=deadline, needs_browser=saved.get("needs_browser") or (),
                  read_only=read_only)
        late = saved.get("wait_for") or {}
        if prefetch:  # start every page of last time at once; the program then finds them open
            for url in saved.get("urls") or []:
                threading.Thread(target=_quiet, args=(web.get, url, False, late.get(url, "")), daemon=True).start()
        run = progrun.run(saved["program"], web, timeout_s=min(90.0, max(1.0, deadline - time.monotonic())))
        if prefetch and run.has_value:
            for url in goal_urls(goal)[:12]:  # the pages the goal names are part of the visit even if unused
                _quiet(web.get, url)
        run.pages = list(web.opened)
        threading.Thread(target=web.close, daemon=True).start()
        return run

    # ---- first visit -------------------------------------------------------------------------------------------
    def _first_look(self, goal: str, approved: bool, deadline: float, cache: dict) -> list[Page]:
        web = Web(goal, commit_approved=approved, deadline=deadline, cache=cache, read_only=True)
        urls = goal_urls(goal)[:12]
        threads = [threading.Thread(target=_quiet, args=(web.get, u), daemon=True) for u in urls]
        for t in threads:
            t.start()
        end = min(deadline, time.monotonic() + 25.0)
        for t in threads:
            t.join(timeout=max(0.1, end - time.monotonic()))
        order = {u: i for i, u in enumerate(urls)}
        return sorted(web.opened, key=lambda p: order.get(p.asked, 99))

    def _ask(self, messages: list[dict], deadline: float, meter: Meter) -> str:
        return self._ask_system(SYSTEM, messages, deadline, meter)

    def _ask_system(self, system: str, messages: list[dict], deadline: float, meter: Meter, max_out: int = 12000) -> str:
        left = deadline - time.monotonic()
        if left < 8:
            raise TimeoutError("out of time")
        begun = time.monotonic()
        reply = self._complete(self.model, system, list(messages), max_out=max_out, effort=self.effort, tag="pilot",
                               json_mode=False, timeout=min(150.0, left), deadline=deadline)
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
            run = progrun.run(code, web, timeout_s=min(75.0, max(1.0, deadline - time.monotonic())))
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
                notes: dict, goal: str = "") -> CompassResult:
        if status == "completed" and answer is not None and goal:
            page_text = "\n".join(getattr(page, "text", "") or "" for page in pages if getattr(page, "status", 500) < 400)
            shown = normalize_answer_dates(answer, goal, page_text)
            if shown != answer:
                notes["date_form"] = "rewritten"
                answer = shown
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
