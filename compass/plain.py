"""Saved steps on the page as the site sends it: no scripts, no styles, no images.

Such a page is there a moment after the site has answered and never changes after that, so nothing has to be waited for: a
repeat takes about a quarter of the time. It serves only routes whose answer the site writes into the page itself. That is
found out once, right after the route has worked in the ordinary way: the same steps with the same values must lead to the
same answer without scripts, and on the ordinary page the scripts must not have fetched any data of their own, since that
could be a newer price or stock than the page came with. Whenever anything is in doubt the ordinary way is taken.
"""
from __future__ import annotations

import contextlib
import os
import threading
import time
from typing import TYPE_CHECKING, Any

from atlas.compass.pageweb import Web

from compass.actions import Trace, _low, squash, whole_at

if TYPE_CHECKING:
    from compass.act_runner import ActionRunner

VERBS = {"goto", "click", "fill", "choose", "press"}
MOST_S = 8.0  # past this the ordinary way is no slower
FAILS = 2  # in a row, then the route goes the ordinary way for good
_WORK: list[threading.Thread] = []

def fits(skill: dict[str, Any]) -> bool:
    """Can this route be one: it only opens and asks, and its answer is one fact on the last page? (A plain page sends nothing by
    itself, and a form that posts is stopped: a route that needs that finds no way here.)"""
    spec = skill.get("answer") or {}
    return spec.get("kind") in ("pattern", "literal") and not any(skill.get(k) for k in ("seen", "read_at", "pieces")) and not any(
        s["verb"] not in VERBS or s.get("commits") or s.get("branch") or s.get("value_from_page") or s.get("target2")
        or (s.get("target") or {}).get("type") == "password" or (s.get("target") or {}).get("frame") for s in skill["steps"])

def _go(runner: ActionRunner, task: str, url: str, skill: dict[str, Any], values: dict[str, str], **how: Any):
    """The steps on plain pages: the window, and what came of it."""
    web = Web(task + " " + url, deadline=time.monotonic() + MOST_S, fresh=True, choice=runner.eng.browser)
    web.plain = web._sends_nothing = True
    trace = Trace(mode="replay", task_hash="", site=skill["site"], start_url=url, planned_steps=len(skill["steps"]))
    return web, trace, runner._replay(web, skill, values, trace, **how)

def _close(web: Web, tab: Any) -> None:
    with contextlib.suppress(Exception):
        if tab is not None:
            tab.close()
    with contextlib.suppress(Exception):
        web.close()

def replay(runner: ActionRunner, task: str, url: str, skill: dict[str, Any], values: dict[str, str], **how: Any):
    """What ``ActionRunner._replay`` gives and its trace, when the route went through on plain pages; else None."""
    own = skill.get("plain") or {}
    if not own.get("answer") or os.environ.get("COMPASS_PLAIN") == "off":
        return None
    web = tab = None
    try:
        web, trace, got = _go(runner, task, url, {**skill, "answer": own["answer"]}, values, **how)
        tab = got[0]
        if got[1]:
            if own.get("failed"):
                _keep(runner, skill, {**own, "failed": 0})
            return web, trace, (*got[:5], skill)
        why = got[2]
    except Exception as exc:  # noqa: BLE001 - the ordinary way is still there
        why = str(exc)
    if web is not None:
        _close(web, tab)
    if why not in ("external", "open_failed"):
        failed = own.get("failed", 0) + 1
        _keep(runner, skill, {**own, "failed": failed} if failed < FAILS else {"no": f"it failed {failed} times: {why[:80]}"})
    return None

def _keep(runner: ActionRunner, skill: dict[str, Any], own: dict[str, Any]) -> None:
    now = runner.eng.store.load_action_skill(skill["skill_id"])
    if now is not None and now["steps"] == skill["steps"]:  # it may have been learned anew meanwhile
        runner.eng.store.save_action_skill({**now, "plain": own})
    skill["plain"] = own

def try_later(runner: ActionRunner, task: str, url: str, skill: dict[str, Any], values: dict[str, str], answer: str, evidence: str, fetched: list[str]) -> None:
    """The route has just worked in the ordinary way: find out in the background whether plain pages do as well."""
    if skill.get("plain") or not fits(skill):
        return
    if fetched:
        return _keep(runner, skill, {"no": "scripts fetch data there"})
    skill["plain"] = {"no": "not tried yet"}  # one try at a time
    work = threading.Thread(target=_try, args=(type(runner)(runner.eng), task, url, dict(skill), dict(values), answer, evidence), daemon=True, name="compass-plain")
    _WORK[:] = [t for t in _WORK if t.is_alive()] + [work]
    work.start()

def wait(most_s: float = 20.0) -> None:
    """Until the tries under way are done (tests and measurements)."""
    for t in list(_WORK):
        t.join(most_s)

def _try(runner: ActionRunner, task: str, url: str, skill: dict[str, Any], values: dict[str, str], answer: str, evidence: str) -> None:
    web = tab = None
    own: dict[str, Any] = {"no": "it did not go through"}
    try:
        runner._task = task
        web, _, got = _go(runner, task, url, skill, values, by_position=False, exact=False)
        tab = got[0]
        if got[1]:
            if _low(got[3]) == _low(answer):
                own = {"answer": skill["answer"]}
        elif got[2] == "answer_missing" and (spec := _read_as(runner, tab, task, skill, values, answer, evidence)):
            own = {"answer": spec}
    except Exception as exc:  # noqa: BLE001
        own = {"no": str(exc)[:80]}
    if web is not None:
        _close(web, tab)
    with contextlib.suppress(Exception):  # the store may be closed by now
        _keep(runner, skill, own)

def _read_as(runner: ActionRunner, tab: Any, task: str, skill: dict[str, Any], values: dict[str, str], answer: str, evidence: str) -> dict[str, Any] | None:
    """How the answer is known on the plain page, where the lines are cut and written differently ("Hound Group", which the
    styles turn into "HOUND GROUP")."""
    text = tab.state()[1]
    words = set(_low(evidence).split())
    lines = sorted((x for x in map(squash, text.split("\n")) if whole_at(_low(answer), _low(x)) >= 0), key=lambda x: (-len(words & set(_low(x).split())), len(x)))
    if not lines:
        return None
    said = lines[0][(at := whole_at(_low(answer), _low(lines[0]))):at + len(answer)]
    if _low(said) != _low(answer):
        return None
    done = [{"verb": s["verb"], "target": s.get("target"), "value": ""} for s in skill["steps"]]
    out = {"answer": said, "evidence": lines[0], **runner._where(tab, said, task, values), "final_text": text, "start_text": tab.start_text,
           "recorded": done, "heads": tab.heads(), "sections": tab.sections()}
    spec = {**runner._known_by(out, out, task, values)[0], **{k: skill["answer"][k] for k in ("named",) if k in skill["answer"]}}
    got = runner._read(tab, {**skill, "answer": spec}, text, values, False, False, [])
    return spec if got[0] is not None and _low(got[0]) == _low(answer) and runner._is_about(tab, {**skill, "answer": spec}, values) else None
