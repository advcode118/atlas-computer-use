"""Do a reading task again and again, and say when its answer changes. A repeat follows the saved steps, so it costs nothing
as long as the site stays the same."""
from __future__ import annotations

import re
import time
from collections.abc import Callable, Iterator
from dataclasses import replace
from typing import TYPE_CHECKING, Any

from atlas.compass.pageweb import squash

if TYPE_CHECKING:
    from compass.engine import Compass, CompassResult

LEAST_S = 60.0  # between two looks at a site
AGAIN_S = 45.0  # before the second look at a changed answer: a page that was half loaded or out of order is past it by then
FAILS = 3  # looks in a row without a sure answer, and it stops
_UNITS = {"": 60, "s": 1, "sec": 1, "second": 1, "m": 60, "min": 60, "minute": 60, "h": 3600, "hr": 3600, "hour": 3600, "d": 86400, "day": 86400, "w": 604800, "week": 604800}
_MONEY = re.compile(r"[$\u00a3\u20ac\u00a5]")


def seconds(text: str) -> float:
    """"90s", "30m", "2h", "1d" or "1 week"; a bare number is minutes."""
    m = re.fullmatch(r"\s*(\d+(?:\.\d+)?)\s*([a-z]*)\s*", text.lower())
    unit = m and (_UNITS.get(m[2]) or len(m[2]) > 2 and _UNITS.get(m[2].removesuffix("s")))
    if not unit:
        raise ValueError(f"{text!r} is not a time such as 30m, 2h, 1d or 1w")
    return float(m[1]) * unit


def _said(r: CompassResult) -> str:
    """The answer without what is only another way to write it: "\u00a35.00" and "\u00a35", "1,000" and "1000"."""
    s = squash(str(r.answer)).casefold().translate({0x2018: "'", 0x2019: "'", 0x201c: '"', 0x201d: '"'})
    return re.sub(r"(?<![\d.])(\d+)\.00(?![\d.])", r"\1", re.sub(r"(?<=\d),(?=\d{3}(?!\d))", "", s)).rstrip(" .;,")


def _alike(now: str, was: str) -> bool:
    """Can one answer follow the other? A page that says "Loading...", "N/A" or "\u00a30.00" where a price stood may just be out of order."""
    had = _MONEY.search(was)
    return not (re.search(r"\d", was) and not re.search(r"\d", now) or had and not _MONEY.search(now) or had and re.search(r"[1-9]", was) and not re.search(r"[1-9]", now))


def watch(eng: Compass, task: str, start_url: str = "", *, every_s: float = 1800.0, times: int | None = None, most_usd: float = 0.25,
          session: str = "", sleep: Callable[[float], Any] = time.sleep) -> Iterator[CompassResult]:
    """The first answer, then each one that differs from the one before. It never sends a form and never commits to anything. A plain
    link that the task goes through is opened again on every look.

    A changed answer is looked at a second time, ``AGAIN_S`` later, before it is given. ``metadata["was"]`` is the answer before it.
    It ends after ``times`` looks, or with a result that is not ok (its ``reason`` says why): after three looks in a row without a
    sure answer (one that no longer has the number or the currency it had is not sure), or once the looks have cost ``most_usd``. The
    look under way is finished first, so it can cost a little more. A look costs nothing while the saved steps work, and model calls
    when they do not."""
    if not LEAST_S <= every_s < float("inf"):
        raise ValueError(f"every_s: at least {LEAST_S:.0f} seconds between two looks")
    if not 0 <= most_usd < float("inf"):
        raise ValueError("most_usd: 0 or more")
    last: CompassResult | None = None
    usd, fails, looks = 0.0, 0, 0
    spent = lambda: usd > 0 and usd >= most_usd  # noqa: E731

    def look() -> CompassResult:
        nonlocal usd
        try:
            r = eng.act(task, start_url, session=session, fallback=False)
        except Exception as exc:  # noqa: BLE001 - one look that broke is a look without an answer; the first one says what is wrong
            if last is None:
                raise
            return replace(last, status="error", answer=None, usd=0.0, model_calls=0, reason=str(exc)[:300] or type(exc).__name__, metadata={})
        usd += r.usd
        if r.ok and last is not None and not _alike(_said(r), _said(last)):
            return replace(r, status="unsure", reason=f"the page now says {str(r.answer)[:80]!r} where it said {str(last.answer)[:80]!r}")
        return r

    while times is None or looks < times:
        if looks:
            sleep(every_s)
        looks += 1
        r = look()
        if r.ok and last is not None and _said(r) != _said(last):
            if spent():
                r = replace(r, status="unsure")  # seen once only
            else:
                sleep(AGAIN_S)
                r = look()  # what it says now is what counts: it is back to what it was, or it differs from it at both looks
        fails = 0 if r.ok else fails + 1
        if r.ok and (last is None or _said(r) != _said(last)):
            last = r = replace(r, metadata={**r.metadata, "was": last.answer if last else None})
            yield r
        if r.status in ("approval_required", "signed_out", "wrong_account") or (r.status == "error" and last is None):  # nobody is here to answer
            yield r
            return
        if fails >= FAILS or spent():
            why = f"the looks have cost ${usd:.2f}" if spent() else f"no sure answer in {fails} looks in a row ({r.reason or 'no reason given'})"
            yield replace(r, status="unsure", reason=f"stopped: {why}")
            return
