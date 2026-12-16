"""The code pilot: solve a web task by writing a reusable parameterised site skill, then replay it on repeats,
reworded questions, and sibling targets.

First visit: the pages named in the goal are opened at once. Two solvers work at the same time without seeing each
other; each reads what was opened, opens more with code, and ends with a parameterised ``solve(web, params=PARAMS)``
skill that opens the live pages for ``params`` and computes the answer from them. The answer is given only when both
agree; a disagreement is settled by re-reading the goal and the pages, and if it cannot be settled there is no answer.

Later visit:
- Exact repeat: the saved program opens the live pages again with zero model calls.
- Reworded or sibling question on a known site: one cheap, strict-schema router call decides with high confidence
  whether an existing per-site skill fits, fills its parameters, and specifies any output format or key mapping.
  If confident and all live page/assertion/safety checks pass, it answers with no solver run; otherwise it falls back
  cleanly to the cold path. Never guess.
"""
from __future__ import annotations

import concurrent.futures
import json
import os
import re
import threading
import time
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import urlsplit

from .. import llm
from . import progrun
from .models import CompassResult
from .pageweb import BrowserThread, Page, Web, registrable, squash
from .progworker import plain
from .safety import external_commit_intent
from .skills import (
    ROUTE_SCHEMA,
    ROUTE_SYSTEM,
    SkillStore,
    build_route_prompt,
    extract_skill_meta,
    normalize_output,
    params_differ,
    parse_route_decision,
    validate_replay_result,
)

VERSION = 1
# The second solver starts this much later, so it reads the shared opening from the prompt cache at 1/25 of the price.
HEAD_START_S = 0.6
_WARM_LOCK = threading.Lock()
_WARMED = False

SYSTEM = '''You answer a question about web pages by writing a reusable, parameterised Python skill that opens the pages and computes the answer from them.

You get the question and a digest of the pages it names. Reply with exactly one ```python block, nothing else.
- If you still need to see something, write code that print()s it (open more pages, print the HTML or rows you need). You get the printed text back. Look at several things in one go; you have few turns.
- As soon as you can, define a reusable site skill:
  - Start with `# skill:` (one line describing what this reusable site lookup does) and `# reading:` (how you read any wording that could be taken two ways).
  - Put ONLY the question's variable target inputs (entity/item name, title, ID, year, date, rank, category, species, filter, or search term — usually 1 to 4 keys) into a top-level dict `PARAMS = {...}` and document each key briefly in `PARAM_HINTS = {...}`. Keep fixed site chrome (homepage URL, navigation tab names, section headings, fixed output key names) in code, NOT in `PARAMS`.
  - Define `def solve(web, params=PARAMS):` that opens every page the question tells you to open using `params` and returns the final answer as a dict with exactly the asked keys. Defining solve ends the task if it runs, so do not guess: if a detail that decides the answer is unseen, print it first. You may also print checks inside solve.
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
- Parameterise for sibling reuse: NEVER hardcode a target-specific URL slug or opaque numeric ID (like `/recipes/easy-pancakes` or `/player/wayne-gretzky-8447400/stats`) inside `solve(web, params=PARAMS)` unless that exact ID is itself a parameter in `PARAMS`. Never assume a sibling entity appears on the homepage or matches a naive URL slug: if a direct link or slug returns 404 or is not on the homepage, fall back in code to the site's search page/API or full index to resolve the target page from `params`, and `assert` the opened page matches `params` (heading/title/entity).
- Write resilient parsers for sibling pages: match prose measurements/facts flexibly (e.g. allow minor wording variation such as `at|was|reached` or optional units/punctuation while asserting a unique, unambiguous match), handle optional parameters gracefully when `None` (e.g. an optional subsection), and assert structural anchors (entity ID/title, table/field labels) rather than decorative header phrasing that can vary across sibling records.
- Every value must be read or computed from page data in the code (except echoing a searched term/year from `params` when an absent-item question explicitly asks for it). Never type in an answer value you saw; the program is run again later on live pages and for sibling targets.
- Count, sort, sum and compare in code, never by eye. Check the rows you count: header rows, totals, hidden duplicates, ties.
- Use assert for what you rely on (the right table, the right heading, the right entity from params, the expected kind of row) so a changed page or wrong target fails instead of giving a wrong answer.
- For interactive SPAs with cookie banners or filter panels, dismiss a blocking consent dialog if needed, or use the site's live search/filter URL parameters or JSON endpoint if it yields the exact same live filtered view (still opening every page the question names).
- Follow the question's wording literally: what is included, units, rounding, order, spelling "as shown". Copy dates, names, labels, and strings VERBATIM as shown on the page (e.g. "19 March 2024", not "2024-03-19"), unless the question explicitly asks for a different format (like YYYY-MM-DD or ISO). Give numbers as JSON numbers and ordered sequences/lists as JSON lists unless the question says otherwise.
- Each value is the plain thing asked for, not an object or a sentence. A name is the name itself: leave off numbering, catalogue codes, markup, units and surrounding words unless the question asks for them ("Oak", not "3. Oak tree section"). When the question itself names the things to choose between or to order, use its fullest name for each (not an abbreviation, not the page's longer title).
- If something asked for does not exist on the site, prove it on the page (search result count, full listing) and return what the question says to return then.'''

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


class Programs(SkillStore):
    """Saved programs and reusable per-site parameterised skills."""

    @staticmethod
    def key(goal: str, commit_approved: bool) -> str:  # type: ignore[override]
        return SkillStore.key(goal, commit_approved, VERSION)


def _ensure_warmed() -> None:
    """Lazily warm up shared browsers and worker spares once per process without blocking the caller."""
    global _WARMED
    if _WARMED:
        return
    with _WARM_LOCK:
        if _WARMED:
            return
        _WARMED = True
    progrun.warm_up()
    BrowserThread.warm_up()


class Pilot:
    def __init__(self, *, model: str = "gpt-6.1-sol", effort: str | None = None, solvers: int = 2, turns: int = 10,
                 programs: Programs | None = None, complete=None, route_effort: str | None = None):
        self.model, self.solvers, self.turns = model, solvers, turns
        self.effort = effort or os.environ.get("ATLAS_PILOT_EFFORT") or "medium"
        self.route_effort = route_effort or os.environ.get("ATLAS_PILOT_ROUTE_EFFORT") or "low"
        self.programs = programs or Programs()
        self._complete = complete or llm.call

    # ---- one question -------------------------------------------------------------------------------------------
    def run(self, goal: str, *, commit_approved: bool = False, max_time_s: float = 300.0) -> CompassResult:
        _ensure_warmed()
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
            notes["replay_kind"] = "exact_stop"
            return self._result("approval_required", None, saved["stop"], [], meter, started, notes)
        cache: dict = {}
        hint = ""
        fallback_pages: list[Page] = []
        seed: Solver | None = None
        if saved:
            # Resolve skill pointer if present so exact repeat uses the latest saved skill code + params.
            exec_rec = dict(saved)
            if saved.get("skill_id"):
                linked = self.programs.load_skill(saved["skill_id"])
                if linked and linked.get("program"):
                    exec_rec["program"] = linked["program"]
                    exec_rec.setdefault("wait_for", linked.get("wait_for") or {})
                    exec_rec.setdefault("needs_browser", linked.get("needs_browser") or [])
            saved_params = saved.get("params")
            replay = self._replay(
                goal, exec_rec, commit_approved, deadline, bool(suspicious),
                params=saved_params, prefetch_saved_urls=True, cache=cache,
            )
            notes["replay"] = {"seconds": round(replay.seconds, 3), "error": replay.error[:300]}
            if replay.has_value and not replay.error:
                norm_val = normalize_output(plain(replay.value), saved.get("key_map"), saved.get("format_rules"))
                live_pages = [p for p in replay.pages if p.status < 400]
                if live_pages and not differing(norm_val, saved["answer"]):
                    notes["plan_reuse"] = "hit"
                    notes["replay_kind"] = "exact"
                    return self._result("completed", norm_val, None, replay.pages, meter, started, notes)
                if live_pages:
                    seed = Solver("replay", program=exec_rec["program"], answer=norm_val, pages=replay.pages)
            notes["plan_reuse"] = "stale"
            hint = ("\n\nA program that answered this before no longer gives the same result:\n"
                    f"```python\n{exec_rec['program']}\n```")
        else:
            notes["plan_reuse"] = "miss"
            # Per-site parameterised skill router (only when not flagged as suspicious action intent).
            if not suspicious:
                skill_result, skill_hint, fb_pages = self._try_site_skill(
                    goal, key, commit_approved, deadline, cache, meter, started, notes
                )
                if skill_result is not None:
                    return skill_result
                if skill_hint:
                    hint += skill_hint
                if fb_pages:
                    fallback_pages = fb_pages

        first = _unique([*self._first_look(goal, commit_approved, deadline, cache), *fallback_pages])
        notes["first_look_s"] = round(time.monotonic() - started, 2)
        sites = {registrable(urlsplit(p.url).hostname or "") for p in first}
        if not hint:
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
            return self._result(status, None, why, pages, meter, started, notes)
        winner_pages = _unique([*first, *winner.pages])
        all_sites = sorted(sites | {registrable(urlsplit(p.url).hostname or "") for p in winner.pages}
                           | {registrable(urlsplit(u).hostname or "") for u in goal_urls(goal)})
        skill = extract_skill_meta(winner.program, goal, winner.answer, winner_pages, all_sites)
        self.programs.save_skill(skill)
        self.programs.save(key, {
            "version": VERSION, "goal": goal, "skill_id": skill["skill_id"], "params": skill["example_params"],
            "program": winner.program, "answer": winner.answer,
            "urls": list(dict.fromkeys(p.asked for p in winner_pages)),
            "wait_for": {p.asked: p.wait_for for p in winner_pages if p.wait_for},
            "needs_browser": sorted({p.asked for p in winner_pages if p.rendered}),
            "sites": all_sites,
            "saved_at": time.time()})
        notes["plan_save"] = "saved"
        notes["skill_id"] = skill["skill_id"]
        notes["skill_has_params"] = bool(skill["has_params"])
        return self._result("completed", winner.answer, None, pages, meter, started, notes)

    def _try_site_skill(
        self, goal: str, key: str, approved: bool, deadline: float, cache: dict, meter: Meter,
        started: float, notes: dict,
    ) -> tuple[CompassResult | None, str, list[Page]]:
        """Try to answer via one cheap router call + live replay of a saved per-site parameterised skill."""
        urls = goal_urls(goal)[:8]
        url_sites = {registrable(urlsplit(u).hostname or "") for u in urls}
        candidates = self.programs.candidates(goal, url_sites, most=5)
        if not candidates:
            return None, "", []

        # Prefetch goal URLs (plus candidate's shallow site-entry URLs when goal omits the URL) in parallel
        # with the router call so router + network latency overlap without fetching an old sibling's leaf URL.
        prefetch_urls = list(urls)
        if not prefetch_urls and candidates:
            for u in (candidates[0].get("urls") or [])[:3]:
                if u and u not in prefetch_urls and len([s for s in urlsplit(u).path.split("/") if s]) <= 1:
                    prefetch_urls.append(u)
            if not prefetch_urls:
                first_u = next((u for u in (candidates[0].get("urls") or []) if u), "")
                if first_u:
                    prefetch_urls.append(first_u)
        if prefetch_urls:
            top_browser = set(candidates[0].get("needs_browser") or ()) if candidates else set()
            top_wait = candidates[0].get("wait_for") or {} if candidates else {}
            prefetch_web = Web(
                goal, commit_approved=approved, deadline=deadline, cache=cache,
                needs_browser=top_browser, read_only=True,
            )
            for u in prefetch_urls[:6]:
                threading.Thread(target=_quiet, args=(prefetch_web.get, u, False, top_wait.get(u, "")), daemon=True).start()

        route_t0 = time.monotonic()
        raw = self._route(goal, candidates, deadline, meter)
        route_s = round(time.monotonic() - route_t0, 3)
        skill, filled_params, key_map, format_rules, reason = parse_route_decision(raw, candidates)
        notes["skill_route"] = {
            "candidates": len(candidates), "seconds": route_s,
            "matched_skill": skill["skill_id"] if skill else "",
            "reason": reason[:200],
        }
        if skill is None:
            return None, "", []

        is_sibling = params_differ(filled_params, skill.get("example_params"))
        if is_sibling and not skill.get("has_params"):
            notes["skill_route"]["rejected"] = "zero-param skill cannot replay sibling target"
            return None, "", []

        replay = self._replay(
            goal, skill, approved, deadline, read_only=False,
            params=filled_params if skill.get("has_params") else None,
            prefetch_saved_urls=not is_sibling, cache=cache,
        )
        notes["replay"] = {"seconds": round(replay.seconds, 3), "error": replay.error[:300]}
        live_replay_pages = [p for p in replay.pages if p.status < 400]
        if replay.needs_approval:
            notes["skill_route"]["rejected"] = "needs_approval"
            return None, "", []
        if not replay.has_value or replay.error:
            notes["skill_route"]["rejected"] = replay.error[:240] or "no return value"
            self.programs.mark_skill_failure(skill["skill_id"])
            return None, (
                f"\n\nA saved site skill ({skill['skill_id']}) failed when replayed for this question "
                f"with params={json.dumps(filled_params, ensure_ascii=False)}:\n"
                f"Error: {replay.error[:300]}\n"
                f"Write an improved parameterised skill that handles both the original target and this target:\n"
                f"```python\n{skill['program'][:3500]}\n```"
            ), live_replay_pages[:4]

        raw_val = plain(replay.value)
        answer = normalize_output(raw_val, key_map, format_rules)
        # Verified skills already passed typed_in on example_goal; include example_goal so comparison labels
        # like "Partial support" aren't falsely flagged when a reworded question phrases them differently.
        typed = progrun.typed_in(
            skill["program"], answer, goal + " " + str(skill.get("example_goal") or ""), params=filled_params
        )
        if typed:
            notes["skill_route"]["rejected"] = f"typed_in: {typed[:4]}"
            return None, "", live_replay_pages[:4]
        problem = validate_replay_result(skill, filled_params, answer, replay.pages, goal, key_map=key_map)
        if problem:
            notes["skill_route"]["rejected"] = problem[:240]
            self.programs.mark_skill_failure(skill["skill_id"])
            return None, (
                f"\n\nA saved site skill ({skill['skill_id']}) failed replay validation ({problem}) "
                f"with params={json.dumps(filled_params, ensure_ascii=False)}.\n"
                f"Write a cleaner parameterised skill that dynamically finds the target from params:\n"
                f"```python\n{skill['program'][:3500]}\n```"
            ), live_replay_pages[:4]

        # Replay passed every assertion, page check, grounding check, and entity-leak check!
        self.programs.save(key, {
            "version": VERSION, "goal": goal, "skill_id": skill["skill_id"],
            "params": filled_params if skill.get("has_params") else None,
            "key_map": key_map, "format_rules": format_rules,
            "program": skill["program"], "answer": answer,
            "urls": list(dict.fromkeys(p.asked for p in live_replay_pages)),
            "wait_for": {p.asked: p.wait_for for p in live_replay_pages if p.wait_for},
            "needs_browser": sorted({p.asked for p in live_replay_pages if p.rendered}),
            "sites": skill.get("sites") or [],
            "saved_at": time.time(),
        })
        notes["plan_reuse"] = "hit"
        notes["replay_kind"] = "skill_sibling" if is_sibling else "skill_reworded"
        notes["skill_id"] = skill["skill_id"]
        notes["filled_params"] = filled_params
        return self._result("completed", answer, None, replay.pages, meter, started, notes), "", []

    def _route(self, goal: str, candidates: list[dict[str, Any]], deadline: float, meter: Meter) -> dict[str, Any] | None:
        left = deadline - time.monotonic()
        if left < 10:
            return None
        prompt = build_route_prompt(goal, candidates)
        begun = time.monotonic()
        try:
            reply = self._complete(
                self.model, ROUTE_SYSTEM, [{"role": "user", "content": prompt}],
                max_out=450, effort=self.route_effort, tag="pilot_route",
                json_mode=True, json_schema=ROUTE_SCHEMA,
                timeout=min(25.0, left), deadline=deadline,
            )
        except llm.BudgetExceeded:
            raise
        except Exception:  # noqa: BLE001 - routing failure falls back cleanly to cold
            return None
        with meter.lock:
            meter.calls += int(reply.get("attempts") or 1)
            meter.usd += float(reply.get("usd") or 0.0)
            meter.held += float(reply.get("usd_reserved") or 0.0)
            meter.model_s += time.monotonic() - begun
        parsed = reply.get("json")
        if isinstance(parsed, dict):
            return parsed
        return llm.parse_json(str(reply.get("text") or ""))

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
    def _replay(
        self, goal: str, saved: dict, approved: bool, deadline: float, read_only: bool, *,
        params: dict[str, Any] | None = None, prefetch_saved_urls: bool = True, cache: dict | None = None,
    ) -> progrun.Run:
        web = Web(goal, commit_approved=approved, deadline=deadline, cache=cache,
                  needs_browser=saved.get("needs_browser") or (), read_only=read_only)
        late = saved.get("wait_for") or {}
        if prefetch_saved_urls:
            for url in saved.get("urls") or []:  # start every page of last time at once; the program then finds them open
                threading.Thread(target=_quiet, args=(web.get, url, False, late.get(url, "")), daemon=True).start()
        run = progrun.run(
            saved["program"], web, timeout_s=min(90.0, max(1.0, deadline - time.monotonic())), params=params,
        )
        if run.has_value and not run.error:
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
