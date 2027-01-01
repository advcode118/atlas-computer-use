"""The same task again, word for word, when no route could be saved from it.

A hard task may take facts from several pages, or compare things on the way. Which of them won was a choice, so the steps
alone prove nothing later: another one may win then. But if every page the model looked at says exactly what it said, the
choice is the same too. So the steps are saved with a hash of each page that was looked at, and where the answer stood.
A repeat does the steps, compares every page, and reads the answer from the live pages at those places. One letter
changed anywhere, and the model solves the task anew. Neither the answer nor the task's text is stored.
"""
from __future__ import annotations

import re
import time
from typing import Any

from atlas.compass.pageweb import PageError, squash
from compass import choose, several
from compass.fields import moves

MOST_STEPS = 15  # past that it was a search for the way, and doing it all again takes longer than solving the task anew
LOOK_S = 6.0  # a page has this long to say again what it said
VERBS = {"click", "fill", "choose", "check", "uncheck", "press", "goto", "scroll", "back", "keep"}
_BY_TODAY = re.compile(r"\b(?:today|tonight|now|ago|since|until|till|next|upcoming|coming|so far|from now|old is|age)\b", re.I)  # the pages stay, the day does not
_KEPT = ("role", "name", "near", "tag", "type", "cands", "within", "spot", "frame", "goes", "nth", "label")


def _place(value: str, texts: list[str], task: str) -> dict[str, Any] | None:
    """Where ``value`` stands: in which look and from which letter on, or in the task's own words."""
    at = re.compile(r"(?<!\w)" + re.escape(value) + r"(?!\w)")
    for n in range(len(texts) - 1, -1, -1):
        if value and (m := at.search(texts[n])):
            return {"look": n, "at": m.span()}
    return {"task": m.span()} if value and (m := at.search(squash(task))) else None


def remember(task: str, looks: list[tuple[int, str]], out: dict[str, Any], tab: Any) -> dict[str, Any] | None:
    """What a repeat needs, or None when the pages alone do not settle the answer. ``looks``: how many steps were done before each look at a page, and its text."""
    steps = out.get("recorded") or []
    if (not looks or out.get("prefix") or out.get("left_out") or out.get("verdict") or len(steps) > MOST_STEPS or moves(task) or _BY_TODAY.search(task)
            or tab.did or tab.downloads or tab.strayed or any(s["verb"] not in VERBS or s.get("commits") for s in steps)):
        return None
    texts, words = [squash(t) for _, t in looks], squash(task)
    table = out.get("table") or {}
    if table.get("list") or table.get("pick"):
        return None
    rows = [[_place(squash(str(v)), texts, task) for v in r] for r in table["rows"]] if table else [[_place(squash(out["answer"]), texts, task)]]
    if any(p is None for r in rows for p in r) or not any("look" in p for r in rows for p in r):
        return None
    saved = {"steps": [], "looks": [[n, _hash(t)] for n, t in looks], "rows": rows, "names": table.get("names") or [], "how": table.get("how") if table.get("work") else ""}
    for s in steps:
        if s["verb"] == "keep":
            saved["steps"].append({"verb": "keep"})  # counted, for the looks; there is nothing to do
            continue
        target, value = s.get("target") or {}, str(s.get("value") or "")
        if target.get("type") == "password":
            return None
        where = words.find(squash(value)) if len(value) > 1 else -1
        saved["steps"].append({"verb": s["verb"], "target": {k: v for k, v in target.items() if k in _KEPT and v}, **({"at": [where, where + len(squash(value))]} if where >= 0 else {"value": value})})
    return saved if _answer(saved, texts, task)[0] == squash(out["answer"]) else None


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
    if saved["how"]:
        return squash(choose.comes_to(saved["how"], rows[0], task)), None, line
    if not saved["names"]:
        return rows[0][0], None, line
    table = {"names": saved["names"], "rows": rows}
    return squash(several.in_words(table)), several.as_data(table), line


def repeat(tab: Any, saved: dict[str, Any], task: str, trace: Any, deadline: float) -> tuple[str, str] | None:
    """(answer, line) if every page still says what it said, else None. ``tab`` stands on the start page."""
    words, texts, looks = squash(task), [], list(saved["looks"])
    tab.brisk = True

    def looked(done: int) -> bool:
        while looks and looks[0][0] == done:
            want, got = looks.pop(0)[1], []

            def same(_url: str, text: str) -> bool:
                got[:] = [text]
                return _hash(text) == want
            if not tab.wait_until(same, min(LOOK_S, max(0.0, deadline - time.monotonic()))):
                trace.add(verb="look", ok=False, check="page_changed", url=tab.url())
                return False
            texts.append(squash(got[0]))
        return True
    if not looked(0):
        return None
    for n, step in enumerate(saved["steps"], 1):
        t0 = time.monotonic()
        if step["verb"] != "keep":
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
    if looks or tab.did:
        return None
    answer, tab.table, line = _answer(saved, texts, task)
    return (answer, line) if answer else None
