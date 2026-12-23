"""Do a reading task again and again, and say when its answer changes. A repeat follows the saved steps, so it costs nothing
as long as the site stays the same."""
from __future__ import annotations

import re
import time
from collections.abc import Callable, Iterator
from typing import TYPE_CHECKING, Any

from atlas.compass.pageweb import squash

if TYPE_CHECKING:
    from compass.engine import Compass, CompassResult

LEAST_S = 60.0  # between two looks at a site
FAILS = 3  # looks in a row without an answer, and it stops


def seconds(text: str) -> float:
    """"90s", "30m", "2h" or "1d"; a bare number is minutes."""
    m = re.fullmatch(r"\s*(\d+(?:\.\d+)?)\s*([smhd]?)[a-z]*\s*", text, re.I)
    if not m:
        raise ValueError(f"{text!r} is not a time such as 30m, 2h or 1d")
    return float(m[1]) * {"s": 1, "": 60, "m": 60, "h": 3600, "d": 86400}[m[2].lower()]


def _said(r: CompassResult) -> str:
    return squash(str(r.answer)).casefold()


def watch(eng: Compass, task: str, start_url: str = "", *, every_s: float = 1800.0, times: int | None = None, most_usd: float = 0.25,
          session: str = "", sleep: Callable[[float], Any] = time.sleep) -> Iterator[CompassResult]:
    """The first answer, then each one that differs from the one before. It only reads: nothing is ever sent.

    A changed answer is looked at a second time before it is given. ``metadata["was"]`` is the answer before it. It ends after
    ``times`` looks, or with a result that is not ok (its ``reason`` says why) after three looks in a row without an answer or once
    the looks have cost ``most_usd``: each costs nothing while the saved steps work, and a model call when they do not."""
    if every_s < LEAST_S:
        raise ValueError(f"every_s: at least {LEAST_S:.0f} seconds between two looks")
    last: CompassResult | None = None
    usd, fails, looks = 0.0, 0, 0

    def look() -> CompassResult:
        nonlocal usd
        r = eng.act(task, start_url, session=session, fallback=False)
        usd += r.usd
        return r

    while times is None or looks < times:
        if looks:
            sleep(every_s)
        looks += 1
        r = look()
        if r.ok and last is not None and _said(r) != _said(last):
            again = look()
            if not again.ok or _said(again) != _said(r):  # half loaded, or a page that says something else each time
                r = again if again.ok and _said(again) == _said(last) else None
        fails = 0 if r is not None and r.ok else fails + 1
        if r is not None and r.ok and (last is None or _said(r) != _said(last)):
            r.metadata["was"] = last.answer if last else None
            last = r
            yield r
        over, asks = usd >= most_usd, r is not None and r.status in ("approval_required", "signed_out")
        if asks:  # nobody is here to answer
            yield r
            return
        if fails >= FAILS or over:
            r = r if r is not None else again
            r.status = "unsure"
            r.reason = f"stopped: the looks have cost ${usd:.2f}" if over else f"stopped: no sure answer in {fails} looks in a row ({r.reason or 'it kept changing'})"
            yield r
            return
