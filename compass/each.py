"""One task for many things: "the price of {product}" for each of twenty products.

The first one is done as any task is. The others go the way it saved, a few at a time. It only ever reads: nothing is sent,
bought or changed for a whole list at once."""
from __future__ import annotations

import re
import time
from collections import deque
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


def _has_saved_route(engine: "Compass", task: str, start_url: str) -> bool:
    """True when ``(task, start_url)`` already matches a deterministic, read-only saved route (no model call)."""
    from urllib.parse import urlsplit
    from atlas.compass.pageweb import squash
    from compass.act_runner import ActionRunner
    from compass.actions import site_of
    from compass.guards import only_reads
    from compass.sessions import split_login
    from compass.store import goal_key
    from compass.verify import check_safe_request

    try:
        url, clean_task, basic = split_login((start_url or "").strip(), squash(task))
        if basic:
            return False
        if not url:
            found = re.findall(r"https?://[^\s\"'<>`]+", clean_task)
            url = found[0].rstrip(".,)") if found else ""
        parsed = urlsplit(url)
        if parsed.scheme.lower() not in ("http", "https") or not parsed.netloc:
            return False
        if check_safe_request(clean_task, url, commit_approved=False):
            return False
        site = site_of(url)
        key = goal_key(clean_task, url, False)
        skill, _, how = ActionRunner(engine)._find_route(clean_task, url, site, key, None, 0.0, {}, allow_model=False)
        return skill is not None and how in ("exact", "template", "alias") and only_reads(skill)
    except Exception:  # noqa: BLE001 - malformed URLs or store lookups must fall through to per-item error handling
        return False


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

    def one(job: tuple[Any, dict[str, str], str, str], on_learned_page=None) -> CompassResult:
        thing, values, said, url = job
        left = end - time.monotonic()
        if left < 5:
            res = CompassResult(status="skipped", answer=None, source="skipped", reason="the time for the whole list was up")
        else:
            try:
                res = ActionRunner(engine, effort=effort).run(
                    said, url, commit_approved=False, fallback=False, learn=learn, max_time_s=min(each_s, left), fallback_runner=None,
                    session=session, given=values, saved_only=saved_only, on_learned_page=on_learned_page)
            except Exception as exc:  # noqa: BLE001 - one thing's trouble is not the others'
                res = CompassResult(status="error", answer=None, source="unsure", reason=f"{type(exc).__name__}: {exc}"[:300])
        res.metadata["thing"] = thing
        return res

    if saved_only or at_once == 1 or len(jobs) <= 1:
        if saved_only:
            with ThreadPoolExecutor(at_once) as pool:
                return list(pool.map(one, jobs))
        return [one(j) for j in jobs]

    covered = [i for i, (_, _, said, url) in enumerate(jobs) if _has_saved_route(engine, said, url)]
    uncovered = [i for i in range(len(jobs)) if i not in set(covered)]
    results: dict[int, CompassResult] = {}

    def time_left(tab):
        try:
            left = tab.web._left(each_s)
        except TimeoutError:
            return False
        return min(end - time.monotonic(), left) >= 5

    if not uncovered:
        # Start a full wave as before. A worker with a verified zero-step read can keep
        # its own live tab for queued siblings. Never hand a tab to another worker.
        pending = deque(covered)
        fresh = deque()

        def take(queue):
            try:
                return queue.popleft()
            except IndexError:
                return None

        def more(tab, skill_id):
            # Replay checks the document before extraction and again on success.
            while pending and time_left(tab):
                j = take(pending)
                if j is None:
                    break
                try:
                    thing, _, said, url = jobs[j]
                    res = ActionRunner(engine, effort=effort).read_sibling(tab, skill_id, said, url, learn=learn)
                    if res is None:
                        if not tab.batch_ready():
                            break
                        continue
                    res.metadata["thing"] = thing
                    results[j] = res
                finally:
                    if j not in results:
                        fresh.append(j)  # a miss should never be offered to another shared tab

        def worker():
            while True:
                i = take(fresh)
                if i is None:
                    i = take(pending)
                if i is None:
                    return
                results[i] = one(jobs[i], more)

        with ThreadPoolExecutor(at_once) as pool:
            if len(jobs) <= at_once or not jobs[0][3] or len({j[3] for j in jobs}) != 1:
                return list(pool.map(one, jobs))
            workers = [pool.submit(worker) for _ in range(at_once)]
            for f in workers:
                f.result()
        return [results[i] for i in range(len(jobs))]

    if not covered:
        def read_more(tab, skill_id):
            # Still inside the serial seed: finish pure reads before its tab closes. No tab goes to a worker.
            if not time_left(tab) or not tab.batch_ready():
                return
            tab.settle()
            for j in uncovered[seeded + 1:]:
                if not time_left(tab):
                    break
                thing, _, said, url = jobs[j]
                res = ActionRunner(engine, effort=effort).read_sibling(tab, skill_id, said, url)
                if res is not None:
                    res.metadata["thing"] = thing
                    results[j] = res
                elif not tab.batch_ready():
                    break

        seeded = 0
        for i in uncovered[:2]:  # until there is a route to go by; not every first thing can be found
            results[i] = one(jobs[i], read_more if i + 1 < len(jobs) and jobs[i][3] == jobs[i + 1][3] else None)
            seeded += 1
            if results[i].ok:
                break
        remaining = [i for i in uncovered[seeded:] if i not in results]
        with ThreadPoolExecutor(at_once) as pool:
            for i, res in zip(remaining, pool.map(one, [jobs[i] for i in remaining])):
                results[i] = res
        return [results[i] for i in range(len(jobs))]

    # Mixed batch: reserve one semaphore slot for the serial seed BEFORE submitting covered jobs
    # so saturated covered work can never starve seeding, while total concurrency stays <= at_once.
    import threading
    slots = threading.Semaphore(at_once)

    def bounded_one(job: tuple[Any, dict[str, str], str, str]) -> CompassResult:
        with slots:
            return one(job)

    slots.acquire()
    released = False
    try:
        with ThreadPoolExecutor(at_once) as pool:
            futs = {i: pool.submit(bounded_one, jobs[i]) for i in covered}
            seeded = 0
            try:
                for i in uncovered[:2]:
                    results[i] = one(jobs[i])
                    seeded += 1
                    if results[i].ok:
                        break
            finally:
                slots.release()
                released = True
            for i in uncovered[seeded:]:
                futs[i] = pool.submit(bounded_one, jobs[i])
            for i, fut in futs.items():
                results[i] = fut.result()
    finally:
        if not released:
            slots.release()
    return [results[i] for i in range(len(jobs))]
