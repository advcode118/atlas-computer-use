"""One task for many things: "the price of {product}" for each of twenty products.

The first one is done as any task is. The others go the way it saved, a few at a time; those whose answers all stand on the
start page are read from it one after the other, without opening it again. It only ever reads: nothing is sent,
bought or changed for a whole list at once."""
from __future__ import annotations

import re
import time
from concurrent.futures import Future, ThreadPoolExecutor
from typing import TYPE_CHECKING, Any, Iterable
from urllib.parse import quote

from atlas.compass.pageweb import squash
from compass.actions import site_of

if TYPE_CHECKING:
    from compass.engine import Compass, CompassResult

MOST, AT_ONCE = 200, 5  # things in one call, browsers at the same time
_GAP = re.compile(r"\{([^\W\d]\w*)\}")


def tasks_for(task: str, start_url: str, things: Iterable[Any]) -> list[tuple[Any, dict[str, str], str, str]]:
    """Each thing once, in order, with its values, its task and its start address."""
    gaps = list(dict.fromkeys(_GAP.findall(task)))
    if not gaps:
        raise ValueError("write the task with the thing as a gap, e.g. \"the price of {product}\"")
    if extra := set(_GAP.findall(start_url)) - set(gaps):
        raise ValueError(f"the start address has a gap that the task does not have: {', '.join(sorted(extra))}")
    out, seen = [], set()
    for thing in things:
        values = {k: str(v).strip() for k, v in (thing.items() if isinstance(thing, dict) else [(gaps[0], thing)])}
        if set(values) != set(gaps) or not all(values.values()):
            raise ValueError(f"{thing!r}: give a value for each of {', '.join(gaps)}")
        key = tuple(values[g].casefold() for g in gaps)
        if key not in seen:
            seen.add(key)
            fill = lambda text, as_is=True: _GAP.sub(lambda m: values[m[1]] if as_is else quote(values[m[1]], safe=""), text)  # noqa: E731, B023
            said = "".join(fill(x, not x.startswith("http")) for x in re.split(r"(https?://[^\s\"'<>`]+)", task))  # in an address as addresses have it
            out.append((thing, values, said, fill(start_url, False)))
    if not out:
        raise ValueError("no things given")
    if len(out) > MOST:
        raise ValueError(f"at most {MOST} things in one call; this has {len(out)}")
    return out


def _saved_route(engine: "Compass", task: str, start_url: str) -> dict[str, Any] | None:
    """The saved route that does this task without a model call and only reads, if there is one."""
    from compass.act_runner import ActionRunner
    from compass.guards import only_reads
    from compass.sessions import split_login
    from compass.store import goal_key

    try:
        url, task, basic = split_login(start_url.strip(), squash(task))
        if basic or not url:
            return None
        skill, _, how = ActionRunner(engine)._find_route(task, url, site_of(url), goal_key(task, url, False), None, 0.0, {}, allow_model=False)
        return skill if skill is not None and how in ("exact", "template", "alias") and only_reads(skill) else None
    except Exception:  # noqa: BLE001 - a bad address is told where that one thing is done
        return None


def run(engine: "Compass", task: str, things: Iterable[Any], start_url: str = "", *, at_once: int = 3, saved_only: bool = False,
        total_s: float = 1800.0, session: str = "", **how: Any) -> list["CompassResult"]:
    """See ``Compass.act_each``."""
    from compass.act_runner import ActionRunner, SharedPage
    from compass.engine import CompassResult

    jobs, end = tasks_for(task, start_url, things), time.monotonic() + total_s
    at_once = 1 if session else max(1, min(at_once, AT_ONCE))  # a site may give each use of a sign-in a new key: one after the other
    each_s, effort, learn = how.pop("max_time_s", 180.0), how.pop("effort", "low"), how.pop("learn", True)
    if how:
        raise TypeError(f"act_each does not take {', '.join(sorted(how))}")
    results: dict[int, CompassResult] = {}
    running: list[Future] = []

    def one(i: int, page: SharedPage) -> CompassResult:
        thing, values, said, url = jobs[i]
        left = end - time.monotonic()
        if left < 5:
            res = CompassResult(status="skipped", answer=None, source="skipped", reason="the time for the whole list was up")
        else:
            try:
                res = ActionRunner(engine, effort=effort).run(
                    said, url, commit_approved=False, fallback=False, learn=learn, max_time_s=min(each_s, left), fallback_runner=None,
                    session=session, given=values, saved_only=saved_only, page=page)
            except Exception as exc:  # noqa: BLE001 - one thing's trouble is not the others'
                res = CompassResult(status="error", answer=None, source="unsure", reason=f"{type(exc).__name__}: {exc}"[:300])
        res.metadata["thing"] = thing
        results[i] = res
        return res

    def route(i: int) -> dict[str, Any] | None:
        return None if session else _saved_route(engine, *jobs[i][2:])

    def hand_out(todo: list[int], routes: dict[int, dict[str, Any] | None]) -> None:
        """Start these: the ones that only read the same start page as one piece of work, any other by itself."""
        pieces: dict[Any, list[int]] = {}
        for i in todo:
            pieces.setdefault(jobs[i][3] if routes[i] and not routes[i]["steps"] else i, []).append(i)
        running.extend(pool.submit(work, piece) for piece in pieces.values())

    def work(piece: list[int], page: SharedPage | None = None) -> None:
        page = page or SharedPage()
        try:
            for n, i in enumerate(piece, 1):
                if one(i, page).model_calls or page.tab is None:  # this one needed more than a look at that page: the rest go side by side
                    running.extend(pool.submit(work, piece[n + k::at_once]) for k in range(min(at_once, len(piece) - n)))
                    return
        finally:
            page.close()

    def find_the_way(todo: list[int]) -> None:
        """One after the other until there is a route to go by; not every first thing can be found."""
        page = SharedPage()
        try:
            while todo and len(todo) > len(first) - 2 and not one(todo.pop(0), page).ok:
                pass
            routes = {i: route(i) for i in todo}
            here = [i for i in todo if page.tab is not None and routes[i] and not routes[i]["steps"] and jobs[i][3] == page.tab.start_url]
            hand_out([i for i in todo if i not in here], routes)
            if here:
                work(here, page)
        finally:
            page.close()

    routes = {i: route(i) for i in range(len(jobs))}
    first = [i for i in routes if routes[i] is None and not saved_only]
    with ThreadPoolExecutor(at_once) as pool:
        if first:
            running.append(pool.submit(find_the_way, list(first)))  # before the others, so that it never waits for them
        hand_out([i for i in routes if i not in first], routes)
        for piece in running:  # it grows while they are done
            piece.result()
    return [results[i] for i in range(len(jobs))]
