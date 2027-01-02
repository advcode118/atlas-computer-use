"""The same task again, word for word, when no route could be saved from it.

A hard task may take facts from several pages, or compare things on the way. Which of them won was a choice, so the steps
alone prove nothing later: another one may win then. But if every page the model looked at says exactly what it said, the
choice is the same too. So the steps are saved with a hash of all that the model saw of each page (its text, its title, how
its boxes and buttons stood), and where the answer stood. A repeat does the steps, compares every page, and reads the
answer from the live pages at those places. One letter changed anywhere, and the model solves the task anew.
Saved are steps that only read, and such a repeat can send nothing. If a page sent something on the way (a search, a counter), they
are saved only for a task that asks for an answer and for no deed; that repeat may send what solving the task anew would send.
Neither the answer nor the task's text is stored.
"""
from __future__ import annotations

import contextlib
import json
import re
import time
from concurrent.futures import Future, ThreadPoolExecutor
from typing import Any, Callable

from atlas.compass.pageweb import PageError, squash
from compass import choose, fields, several
from compass.actions import task_words, untracked, without_tokens
from compass.fields import dates_in, moves
from compass.guards import named_commit, only_reads

MOST_STEPS = 20  # past that it was a search for the way, and doing it all again takes longer than solving the task anew
LOOK_S = 6.0  # a page has this long to say again what it said
VERBS = {"click", "fill", "choose", "check", "uncheck", "press", "goto", "scroll", "back", "keep", "wait", "peek"}
MOST_SIDE_PAGES = 12  # read beside the steps, all at once
_BY_TODAY = re.compile(  # the pages stay, the day does not
    r"\b(?:today|tonight|now|currently|ago|since|until|till|next|upcoming|coming|so far|from now|old is|age|heute|jetzt|derzeit|aktuell|"
    r"aujourd.hui|maintenant|actuellement|hoy|ahora|actualmente|oggi|adesso|attualmente|vandaag|nu|momenteel|hoje|agora|atualmente)\b", re.I)


def _place(value: str, texts: list[str], task: str) -> dict[str, Any] | None:
    """Where ``value`` stands: in which look and from which letter on, or in the task's own words."""
    at = re.compile(r"(?<!\w)" + re.escape(value) + r"(?!\w)")
    for n in range(len(texts) - 1, -1, -1):
        if value and (m := at.search(texts[n])):
            return {"look": n, "at": m.span()}
    return {"task": m.span()} if value and (m := at.search(squash(task))) else None


def face(obs: dict[str, Any]) -> str:
    """What the model is shown of a page beside its text: address, title, every link, box and button and how it stands."""
    shown = {k: v for k, v in obs.items() if k in ("url", "title", "els", "tabs", "alerts", "visuals", "downloads")}
    return untracked(json.dumps(shown, ensure_ascii=False, sort_keys=True))


def plainly_reads(task: str, url: str, out: dict[str, Any], tab: Any) -> bool:
    """Was nothing sent, and does no address or box sound like a deed? If not, ``remember`` is for a task that only asks: a page might say
    "Added" though a repeat sends nothing."""
    return not tab.did and only_reads({"summary": task, "start_url": url, "steps": [
        {**s, "sends": None, "after": {"url": s.get("url_after")}} for s in out.get("recorded") or []]})


def remember(task: str, url: str, out: dict[str, Any], tab: Any) -> dict[str, Any] | None:
    """What a repeat needs, or None when the pages alone do not settle the answer. ``tab.looks``: how many steps were done
    before each look at a page, its text and its ``face``; the page that the answer was taken from is the last of them."""
    steps, looks = out.get("recorded") or [], tab.looks
    if (not looks or looks[-1][0] != len(steps) or out.get("prefix") or out.get("left_out") or out.get("verdict") or len(steps) > MOST_STEPS
            or len(tab.side_pages) > MOST_SIDE_PAGES or moves(task) or _BY_TODAY.search(task)
            or tab.strayed or any(not d.get("text") for d in tab.downloads) or any(s["verb"] not in VERBS or (s.get("target") or {}).get("weak") for s in steps)
            or any(s.get("commits") for s in steps) or any(named_commit(str(t.get("name") or "")) if s["verb"] in ("click", "press") else t.get("type") in ("password", "email", "tel") for s in steps if (t := s.get("target")))):
        return None
    texts, words = [squash(t) for t in (*tab.side_pages.values(), *(t for _, t, _ in looks))], squash(task)
    table = out.get("table") or out.get("noted_table") or {}
    if table.get("list") or table.get("pick"):
        return None
    rows = [[_place(squash(str(v)), texts, task) for v in r] for r in table["rows"]] if table else [[_place(squash(out["answer"]), texts, task)]]
    if any(p is None for r in rows for p in r) or not any("look" in p for r in rows for p in r):
        return None
    saved = {"steps": [], "looks": [[n, _hash(t), _hash(f)] for n, t, f in looks], "day": today() if dates_in(task) else "", "side": [[u, _hash(t)] for u, t in tab.side_pages.items()], "rows": rows, "names": table.get("names") or [], "work": table.get("work")}
    for s in steps:
        if s["verb"] in ("keep", "peek"):
            saved["steps"].append({"verb": "keep"})  # counted, for the looks; there is nothing to do, the pages beside are read at once
            continue
        target, value = s.get("target") or {}, str(s.get("value") or "")
        where = words.find(squash(value)) if len(value) > 1 else -1
        saved["steps"].append({"verb": s["verb"], "target": target, **({"at": [where, where + len(squash(value))]} if where >= 0 else {"value": value})})
    kept = json.dumps([saved["steps"], [u for u, _ in saved["side"]]], ensure_ascii=False)
    facts = [squash(out["answer"]), *(squash(str(v)) for r in table.get("rows") or () for v in r)]
    if without_tokens(kept) != kept or any(len(v) > 2 and v.lower() not in words.lower() and v.lower() in kept.lower() for v in facts):
        return None  # a code to get in, or the answer itself as the name of a thing that was clicked
    for saved["form"] in range(len(FORMS) if saved["work"] else 1):  # how the sum was written: "5,642 feet", "5642"
        if squash(_answer(saved, texts, task)[0]) == squash(out["answer"]):
            return saved
    return None


FORMS: list[Callable[[dict[str, Any], list[str], str], str | None]] = [
    lambda work, texts, task: choose.worked_again(work, texts),
    lambda work, texts, task: choose.comes_to(work["how"], texts, task),
    lambda work, texts, task: choose.plainly(work, texts),
]


def today() -> str:
    """Kept with a task that has a date in it: the model was told what day it is, so the repeat is for that day."""
    return fields.today().isoformat()


def _hash(text: str) -> str:
    from compass.act_runner import same_text
    return same_text(text)


def _answer(saved: dict[str, Any], texts: list[str], task: str) -> tuple[str, Any, str]:
    """The answer as it stands on the pages now, as data if it is several facts, and the words around it."""
    def read(p: dict[str, Any]) -> str:
        a, b = p.get("at") or p["task"]
        return (texts[p["look"]] if "look" in p else squash(task))[a:b]
    rows = [[read(p) for p in r] for r in saved["rows"]]
    first = next(p for r in saved["rows"] for p in r if "look" in p)
    line = texts[first["look"]][max(0, first["at"][0] - 80):first["at"][1] + 80]
    if saved["work"]:
        return FORMS[saved["form"]](saved["work"], rows[0], task) or "", None, line
    if not saved["names"]:
        return rows[0][0], None, line
    table = {"names": saved["names"], "rows": rows}
    return several.in_words(table), several.as_data(table), line


def repeat(tab: Any, saved: dict[str, Any], task: str, trace: Any, deadline: float,
           side_pages: Callable[[list[str], Callable[[int, str], bool]], list[Any]]) -> tuple[str, str, str] | None:
    """(answer, line, address of the page beside that it stands on, if it is one) if every page still says what it said, else None.
    ``tab`` stands on the start page; ``side_pages`` reads the pages that the model had looked into from there, while the steps are done."""
    side = saved.get("side") or []
    if not side:
        return _repeat(tab, saved, task, trace, deadline, None)
    pool = ThreadPoolExecutor(1)
    beside = pool.submit(side_pages, [u for u, _ in side], lambda n, text: _hash(text) == side[n][1])
    pool.shutdown(wait=False)  # once a step fails, nobody waits for those pages
    return _repeat(tab, saved, task, trace, deadline, beside)


def _repeat(tab: Any, saved: dict[str, Any], task: str, trace: Any, deadline: float, beside: Future | None) -> tuple[str, str, str] | None:
    words, texts, looks = squash(task), [], list(saved["looks"])
    tab.brisk, tab.words = True, task_words(task)

    def other_beside() -> bool:
        gone = [n for n, p in enumerate(beside.result()) if p is None] if beside is not None else []
        if gone:
            trace.add(verb="look", ok=False, check="page_changed", url=saved["side"][gone[0]][0])
        return bool(gone)

    def looked(done: int) -> bool:
        while looks and looks[0][0] == done:
            _, want, stood = looks.pop(0)
            got: list[str] = []

            def same(_url: str, text: str) -> bool:
                got[:] = [text]
                with contextlib.suppress(Exception):  # the page may be replaced in the middle of that
                    return _hash(text) == want and _hash(face(tab.observe_readonly())) == stood
                return False
            if not tab.wait_until(same, min(LOOK_S, max(0.0, deadline - time.monotonic())), quiet_s=1.5):  # at rest, and not the same
                trace.add(verb="look", ok=False, check="page_changed", url=tab.url())
                return False
            texts.append(squash(got[0]))
        return True
    if not looked(0):
        return None
    for n, step in enumerate(saved["steps"], 1):
        t0 = time.monotonic()
        if beside is not None and beside.done() and other_beside():
            return None
        if step["verb"] != "keep" and not (step["verb"] == "wait" and looks and looks[0][0] == n):  # a look waits by itself
            value, sel = words[slice(*step["at"])] if "at" in step else step["value"], ""
            try:
                if step["target"]:
                    found: dict[str, Any] = {}

                    def there(_url: str, _text: str) -> bool:
                        found.update(tab.resolve(step["target"]))
                        return bool(found.get("ok"))
                    if not tab.wait_until(there, 3.0):
                        raise PageError("the control is not there")
                    sel = found["sel"]
                tab.act(step["verb"], sel, value)
            except Exception as exc:  # noqa: BLE001 - whatever it is, the model solves the task anew
                trace.add(verb=step["verb"], target=step["target"], ok=False, check="again", error=str(exc)[:200], url=tab.url())
                return None
            trace.add(verb=step["verb"], target=step["target"], value=value, ok=True, check="again", ms=round((time.monotonic() - t0) * 1000), url=tab.url())
        if not looked(n):
            return None
    if looks or other_beside():
        return None
    pages = beside.result() if beside is not None else []
    answer, tab.table, line = _answer(saved, [*(squash(p.text) for p in pages), *texts], task)
    first = next(p["look"] for r in saved["rows"] for p in r if "look" in p)
    return (answer, line, pages[first].url if first < len(pages) else "") if answer else None
