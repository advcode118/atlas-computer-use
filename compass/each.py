"""One task for many things: "the price of {product}" for each of twenty products.

The first one is done as any task is. The others go the way it saved, a few at a time. It only ever reads: nothing is sent,
bought or changed for a whole list at once."""
from __future__ import annotations

import re
import time
from concurrent.futures import ThreadPoolExecutor
from typing import TYPE_CHECKING, Any, Iterable
from urllib.parse import quote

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


def run(engine: "Compass", task: str, things: Iterable[Any], start_url: str = "", *, at_once: int = 3, saved_only: bool = False,
        total_s: float = 1800.0, session: str = "", **how: Any) -> list["CompassResult"]:
    """See ``Compass.act_each``."""
    from compass.act_runner import ActionRunner
    from compass.engine import CompassResult

    jobs, end = tasks_for(task, start_url, things), time.monotonic() + total_s
    at_once = 1 if session else max(1, min(at_once, AT_ONCE))  # a site may give each use of a sign-in a new key: one after the other
    each_s, effort, learn = how.pop("max_time_s", 180.0), how.pop("effort", "low"), how.pop("learn", True)
    if how:
        raise TypeError(f"act_each does not take {', '.join(sorted(how))}")

    def one(job: tuple[Any, dict[str, str], str, str]) -> CompassResult:
        thing, values, said, url = job
        left = end - time.monotonic()
        if left < 5:
            res = CompassResult(status="skipped", answer=None, source="skipped", reason="the time for the whole list was up")
        else:
            try:
                res = ActionRunner(engine, effort=effort).run(
                    said, url, commit_approved=False, fallback=False, learn=learn, max_time_s=min(each_s, left), fallback_runner=None,
                    session=session, given=values, saved_only=saved_only)
            except Exception as exc:  # noqa: BLE001 - one thing's trouble is not the others'
                res = CompassResult(status="error", answer=None, source="unsure", reason=f"{type(exc).__name__}: {exc}"[:300])
        res.metadata["thing"] = thing
        return res

    out: list[CompassResult] = []
    while len(out) < min(2, len(jobs)):  # until there is a route to go by; not every first thing can be found
        out.append(one(jobs[len(out)]))
        if out[-1].ok or saved_only and out[-1].source != "no_route":
            break
    if saved_only and out[-1].source == "no_route":
        rest = [CompassResult(status="unsure", answer=None, source="no_route", reason=out[-1].reason, metadata={"thing": j[0]}) for j in jobs[len(out):]]
        return out + rest
    with ThreadPoolExecutor(at_once) as pool:
        return out + list(pool.map(one, jobs[len(out):]))
