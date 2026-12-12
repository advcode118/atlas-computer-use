"""Run many tasks at once without losing reuse.

Naive parallelism defeats the script library: five same-shape tasks for one site started together all miss the
library and all pay for a fresh write. So each site runs in two waves:

  wave 1  tasks that can already reuse (exact repeat in the task index, or the task fills a saved shape's example
          wording: template_fill) plus ONE leader per likely shape among the rest;
  wave 2  the other tasks of that site, released when all of the site's wave-1 tasks are done, so they find the
          leaders' scripts (exact or shape reuse) instead of writing their own.

"Likely shape" is a cheap code heuristic, no model call: the task text with quoted strings, numbers and
capitalised words (names, titles) after the first word blanked out (`skeleton`). Two tasks with the same skeleton
are probably the same question about different items. A rewording that changes the skeleton becomes its own
leader; the worst case is the same as running naively (an extra write), never a wrong answer.

At most `concurrency` tasks run at once and at most `per_site` on one site (politeness; also keeps one site's
waves short). Browser runs share runtime's worker pool: set ATLAS_WORKERS to about `concurrency`.

solve_batch(tasks, model, concurrency=4, per_site=2) -> results in input order, each with a "batch" entry
(wave, role, start/end seconds from the batch start).
"""
from __future__ import annotations

import contextlib
import re
import threading
import time
import uuid
from pathlib import Path

from . import contract, store
from .runtime import site_of

_QUOTED = re.compile(r"[\"'‘“][^\"'’”]{1,80}[\"'’”]")
_NUM = re.compile(r"[#$£€]?\d[\w.,:/%-]*")
_CAP = re.compile(r"(?<=\s)[A-Z][\w'&+.-]*")


def skeleton(text: str) -> str:
    """'What does the book "Sharp Objects" cost?' and 'What does the book "Tipping the Velvet" cost?' -> same."""
    s = _QUOTED.sub(" {} ", " ".join(text.split()))
    s = _NUM.sub(" {} ", s)
    s = _CAP.sub(" {} ", s)
    s = re.sub(r"\{\}(?:\s*\{\})+", "{}", " ".join(s.split()))
    return s.lower()


def reusable_now(task: dict, *, shapes: list[dict] | None = None) -> bool:
    """True when the task would reuse the library as it stands: an exact repeat, or a no-model template fill."""
    from .scriptgen import template_fill
    site = site_of(task)
    contract_key = contract.output_contract_key(task)
    ix = store.indexed_task(site, task["task"], contract_key=contract_key,
                            start_url=task.get("start_url") or "")
    if ix and Path(ix["path"]).exists():
        return True
    if shapes is None:
        shapes = [s for s in store.shapes_for(site) if Path(s["path"]).exists()]
    return bool(shapes) and template_fill(task["task"], shapes)[0] is not None


def plan_waves(tasks: list[dict], reusable=reusable_now) -> list[dict]:
    """Per task: {"site", "wave": 1|2, "role": "reuse"|"leader"|"follower", "skeleton"}."""
    plan, seen = [], set()
    for t in tasks:
        site, sk = site_of(t), skeleton(t["task"])
        if reusable(t):
            plan.append({"site": site, "wave": 1, "role": "reuse", "skeleton": sk})
        elif (site, sk) not in seen:
            seen.add((site, sk))
            plan.append({"site": site, "wave": 1, "role": "leader", "skeleton": sk})
        else:
            plan.append({"site": site, "wave": 2, "role": "follower", "skeleton": sk})
    return plan


def solve_batch(tasks: list[dict], model: str, concurrency: int = 4, per_site: int = 2, solve=None,
                reusable=reusable_now, batch_id: str | None = None, match_journal=None) -> list[dict]:
    """solve(task) -> result dict; default scriptgen.solve_script(task, model, reuse=True, legacy=False)."""
    if solve is None:
        from .scriptgen import solve_script

        def solve(t):
            return solve_script(t, model, reuse=True, legacy=False)
    batch_id = batch_id or uuid.uuid4().hex
    bm, prematch = _prematcher(tasks, model, batch_id, match_journal)  # (None, None) unless ATLAS_MATCH_BATCH=1

    plan = plan_waves(tasks, reusable)
    wave1_left: dict[str, int] = {}
    for p in plan:
        if p["wave"] == 1:
            wave1_left[p["site"]] = wave1_left.get(p["site"], 0) + 1
    running: dict[str, int] = {}
    started = [False] * len(tasks)
    results: list[dict | None] = [None] * len(tasks)
    cond = threading.Condition()
    t0 = time.perf_counter()
    # Leaders first (the slow writes start early), then ready reuses, then followers; input order within each.
    order = sorted(range(len(tasks)), key=lambda i: ({"leader": 0, "reuse": 1, "follower": 2}[plan[i]["role"]], i))

    def pick() -> int | None:
        for i in order:
            p = plan[i]
            if started[i] or running.get(p["site"], 0) >= per_site:
                continue
            if p["wave"] == 2 and wave1_left[p["site"]] > 0:
                continue
            return i
        return None

    def loop():
        while True:
            with cond:
                while True:
                    if all(started):
                        return
                    i = pick()
                    if i is not None:
                        break
                    cond.wait()
                p = plan[i]
                started[i] = True
                running[p["site"]] = running.get(p["site"], 0) + 1
            start = time.perf_counter() - t0
            try:
                if prematch:
                    prematch(plan, i)
                with _scope(bm):
                    r = solve(tasks[i])
            except Exception as e:  # noqa: BLE001 - one crashed task is recorded, the batch goes on
                r = {"answer": None, "verified": False, "errors": [f"{type(e).__name__}: {e}"], "llm_calls": 0,
                     "usd": 0.0}
            with cond:
                results[i] = {**r, "batch": {**p, "batch_id": batch_id, "index": i,
                                             "start_s": round(start, 3),
                                             "end_s": round(time.perf_counter() - t0, 3)}}
                running[p["site"]] -= 1
                if p["wave"] == 1:
                    wave1_left[p["site"]] -= 1
                cond.notify_all()

    threads = [threading.Thread(target=loop, daemon=True) for _ in range(max(1, min(concurrency, len(tasks))))]
    for th in threads:
        th.start()
    for th in threads:
        th.join()
    if bm:
        bm.settle(results)  # type: ignore[arg-type]
    return results  # type: ignore[return-value]


def _scope(bm):
    if bm is None:
        return contextlib.nullcontext()
    from .scriptgen import batch_matches
    return batch_matches(bm)


def _prematcher(tasks: list[dict], model: str, batch_id: str, match_journal=None):
    """ATLAS_MATCH_BATCH=1: one match call per (site, wave), made by the first task of that wave to start, so a
    wave-2 batch sees the shapes wave 1 just saved (a match made before wave 1 would say "no shape" and write)."""
    from .scriptgen import MATCH_BATCH_ON, BatchMatches, prematch
    if not MATCH_BATCH_ON():
        return None, None
    bm = BatchMatches(batch_id=batch_id, on_call=match_journal)
    locks: dict[tuple[str, int], threading.Lock] = {}
    done: set[tuple[str, int]] = set()
    guard = threading.Lock()

    def run(plan: list[dict], i: int) -> None:
        k = (plan[i]["site"], plan[i]["wave"])
        with guard:
            lock = locks.setdefault(k, threading.Lock())
        with lock:
            if k not in done:
                prematch([t for t, p in zip(tasks, plan) if (p["site"], p["wave"]) == k], model, bm, by=i,
                         by_task=tasks[i])
                done.add(k)
    return bm, run
