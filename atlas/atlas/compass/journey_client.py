"""Client-side read-only handoff. The caller owns the browser and its model budget."""
from __future__ import annotations

import asyncio
import hashlib
import math
import time
from collections import OrderedDict
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlsplit

from .capabilities import Capability, resolve_task, task_intent
from .connector import _blocked_url
from .safety import external_commit_intent
from .table_query import parse_table_query, parse_unanchored_table_query
from .volatility import volatility

Chooser = Callable[[list[dict], bool], Awaitable[str | tuple[str, str] | None]]


@dataclass
class _Cost:
    attempts: int = 0
    hits: int = 0
    misses: int = 0
    attempt_s: float = 0
    fallback_s: float = 0
    until: float = 0


class NavigationRouter:
    """Short-lived, single-caller cost history. Never cache an observation or an answer."""

    def __init__(self, urls: frozenset[str] = frozenset()):
        self.urls = urls
        self._costs: OrderedDict[bytes, _Cost] = OrderedDict()

    def key(self, task: str, start: str) -> bytes | None:
        # If the caller knows the approved catalog, group paraphrases but never
        # let an unavailable sibling suppress a healthy destination.
        bound = resolve_task(task, start, self.urls) if self.urls else None
        if self.urls and (start not in self.urls or bound is None):
            return None
        if isinstance(bound, Capability):
            identity = (bound.kind, bound.target)
        elif isinstance(bound, str):
            identity = ("heading", bound)
        else:
            identity = ("task", " ".join(task.split()))
        return hashlib.sha256(repr((start, identity)).encode()).digest()

    def bypass(self, key: bytes | None) -> bool:
        if key is None:
            return True
        cost = self._costs.get(key)
        if cost and cost.until <= time.monotonic():
            self._costs.pop(key)
            return False
        return bool(cost and self._over_budget(cost))

    @staticmethod
    def _over_budget(cost: _Cost) -> bool:
        if cost.misses >= 2:
            return True
        # Compare all Compass effort with the estimated browser time saved by
        # hits. Require multiple real fallback samples before using that estimate.
        failures = cost.attempts - cost.hits
        return (cost.attempts >= 4 and failures >= 2 and cost.fallback_s > 0
                and cost.attempt_s > cost.hits * cost.fallback_s / failures)

    def record(self, key: bytes, attempt_s: float, fallback_s: float | None) -> None:
        cost = self._costs.setdefault(key, _Cost())
        self._costs.move_to_end(key)
        if len(self._costs) > 128:
            self._costs.popitem(last=False)
        cost.attempts += 1
        cost.attempt_s += attempt_s
        if fallback_s is None:
            cost.hits += 1
            cost.misses = 0
        else:
            cost.misses += 1
            cost.fallback_s += fallback_s
        cost.until = time.monotonic() + (60 if self._over_budget(cost) else 300)


def _valid_native_answer(
    result: dict,
    *,
    start_url: str,
    expected_field: str,
    expected_key: str | None,
    expected_value: str,
    exact_url: bool,
    min_captured_at: float | None = None,
    max_captured_at: float | None = None,
) -> bool:
    if result.get("status") != "answer":
        return False
    answer = result.get("answer")
    if not isinstance(answer, str) or not answer.strip():
        return False
    if result.get("reused_answer") is not False or not isinstance(result.get("reused_method"), bool):
        return False
    ev = result.get("evidence")
    if not isinstance(ev, dict):
        return False
    ev_url = ev.get("url")
    if not isinstance(ev_url, str) or not ev_url or _blocked_url(ev_url):
        return False
    if exact_url:
        if ev_url != start_url:
            return False
    elif urlsplit(ev_url)[:2] != urlsplit(start_url)[:2]:
        return False
    headers = ev.get("headers")
    if not isinstance(headers, list) or len(headers) < 2 or not all(isinstance(h, str) and h.strip() for h in headers):
        return False
    if len({h.casefold() for h in headers}) != len(headers):
        return False
    table_idx = ev.get("table_index")
    row_idx = ev.get("row_index")
    if (isinstance(table_idx, bool) or not isinstance(table_idx, int) or table_idx < 0
            or isinstance(row_idx, bool) or not isinstance(row_idx, int) or row_idx < 0):
        return False
    captured_at = ev.get("captured_at")
    if (isinstance(captured_at, bool) or not isinstance(captured_at, (int, float))
            or not math.isfinite(captured_at) or captured_at <= 0):
        return False
    if min_captured_at is not None and captured_at < min_captured_at:
        return False
    if max_captured_at is not None and captured_at > max_captured_at:
        return False
    if ev.get("key_value") != expected_value or ev.get("field_column") != expected_field:
        return False
    key_col = ev.get("key_column")
    if not isinstance(key_col, str) or not key_col.strip():
        return False
    if expected_key is not None and key_col != expected_key:
        return False
    if key_col == expected_field or key_col not in headers or expected_field not in headers:
        return False
    return (
        ev.get("source") == "chromium-native-lookup"
        and ev.get("structure") == "html_table"
        and ev.get("ax_verified") is True
        and ev.get("visibility_verified") is True
        and ev.get("stability_verified") is True
        and ev.get("displayed") == answer
    )


class Compass:
    """Read-only task client over an already connected, authenticated MCP transport."""

    def __init__(self, client, *, choose: Chooser | None = None,
                 browse: Callable[[str, str], Awaitable[Any]] | None = None, timeout_s: float = 30,
                 router: NavigationRouter | None = None, native_lookup_opt_in: bool = False):
        self.client, self.choose, self.browse = client, choose, browse
        self.timeout_s = timeout_s
        self.router = router
        self.native_lookup_opt_in = bool(native_lookup_opt_in)

    async def run(self, task: str, start_url: str) -> Any:
        """Return a live observation (or opt-in verified lookup answer), or hand off to the caller's browser."""
        if not task.strip() or len(task) > 500 or external_commit_intent(task):
            return {"status": "unsure", "reason": "Expected a read-only navigation request."}

        # A page observation cannot answer a cell lookup. By default, leave the
        # answer and its verification to the caller unless explicitly opted in.
        # Recognize BOTH anchored and unanchored lookup intent before MCP dispatch so
        # a default client never triggers lookup or learning on an opted-in server.
        anchored = parse_table_query(task, allow_quoted_literals=True)
        if anchored is not None:
            if anchored.url != start_url or _blocked_url(start_url):
                return {"status": "unsure", "reason": "Expected the original read-only lookup URL."}
            if not self.native_lookup_opt_in:
                if self.browse is None:
                    return {"status": "unsure", "reason": "Lookup requires ordinary browsing.", "next": "Use normal browsing."}
                return await self.browse(task, start_url)
        unanchored = (
            parse_unanchored_table_query(task, allow_quoted_literals=True)
            if anchored is None and task_intent(task, start_url) is None
            else None
        )
        if unanchored is not None and not self.native_lookup_opt_in:
            if _blocked_url(start_url):
                return {"status": "unsure", "reason": "Expected a read-only lookup URL."}
            if self.browse is None:
                return {"status": "unsure", "reason": "Lookup requires ordinary browsing.", "next": "Use normal browsing."}
            return await self.browse(task, start_url)
        if self.native_lookup_opt_in and (anchored is not None or unanchored is not None):
            if _blocked_url(start_url) or volatility(start_url) == "high":
                return {"status": "unsure", "reason": "Expected a stable read-only start URL."}
            parsed = anchored or unanchored
            result = await _execute(
                self.client, "run", {"task": task, "start_url": start_url},
                self.choose, self.timeout_s,
                native_expected=(start_url, parsed.field, parsed.key, parsed.value, anchored is not None, time.time()),
            )
            if result is None:
                if self.browse is None:
                    return {"status": "unsure", "reason": "No verified lookup result.", "next": "Use normal browsing."}
                return await self.browse(task, start_url)
            return result

        key = self.router.key(task, start_url) if self.router and self.browse else None
        began = time.monotonic()
        if self.router and self.browse and (volatility(start_url) == "high" or self.router.bypass(key)):
            return await self.browse(task, start_url)
        result = await _execute(self.client, "run", {"task": task, "start_url": start_url},
                                self.choose, self.timeout_s)
        if result is None:
            if self.browse is None:
                return {"status": "unsure", "reason": "No complete observation.", "next": "Use normal browsing."}
            switch = time.monotonic()
            result = await self.browse(task, start_url)
            if key:
                self.router.record(key, switch - began, time.monotonic() - switch)
        elif key:
            self.router.record(key, time.monotonic() - began, None)
        return result


async def navigate_or_browse(
    client,
    start_url: str,
    heading: str,
    *,
    choose: Chooser,
    browse: Callable[[], Awaitable[Any]],
    script_first: bool = False,
    timeout_s: float = 30,
) -> Any:
    """Obtain a fresh observation or await the caller's ordinary browsing path.

    `choose` receives untrusted link choices and whether this is a rename. Return
    one offered ref, a (first, backup) pair on a two-way cold fork, or None.
    `browse` closes over the original task, never MCP
    text. Its own time limit, errors and accounting belong to the caller.
    """
    goal = {"start_url": start_url, "heading": heading}
    if script_first:
        goal["script_first"] = True
    observation = await _execute(client, "navigate_to", goal, choose, timeout_s)
    return observation if observation is not None else await browse()


async def _execute(
    client,
    tool,
    goal,
    choose,
    timeout_s,
    *,
    native_expected: tuple[str, str, str | None, str, bool, float] | None = None,
):
    async def call(name, **kwargs):
        response = await client.call_tool(name, kwargs)
        if response.is_error or not isinstance(response.structured_content, dict):
            return {}
        return response.structured_content

    async def attempt():
        if volatility(goal["start_url"]) == "high":
            return None
        result = await call(tool, **goal)
        repaired = False
        for _ in range(5):  # Four links plus one replacement for a dead end.
            if result.get("status") != "choose":
                break
            options = result["links"]
            rename = result.get("navigation") == "confirm_change"
            repair = rename or result.get("navigation") == "try_alternative"
            if repair and repaired:
                return None
            repaired |= repair
            offered = {item["ref"] for item in options}
            selection = await choose(options, rename) if choose else None
            refs = selection if isinstance(selection, tuple) else (selection,)
            if (len(refs) not in (1, 2) or not all(ref in offered for ref in refs)
                    or len(refs) == 2 and (repaired or len(offered) != 2 or refs[0] == refs[1])):
                await call("page_act", session_id=result["journey_id"], action="close")
                return None
            backup = {"backup_ref": refs[1]} if len(refs) == 2 else {}
            result = await call("follow_link", journey_id=result["journey_id"], ref=refs[0], **backup)
            if rename:
                if result.get("navigation") == "shared_repaired":
                    break  # The confirmed binding was re-walked without persisting it.
                if result.get("status") != "unsure" or result.get("navigation") != "relearned":
                    return None
                result = await call(tool, **goal)
                break
        if native_expected is not None:
            return result if _valid_native_answer(
                result,
                start_url=native_expected[0],
                expected_field=native_expected[1],
                expected_key=native_expected[2],
                expected_value=native_expected[3],
                exact_url=native_expected[4],
                min_captured_at=native_expected[5] - 5.0,
                max_captured_at=time.time() + 5.0,
            ) else None
        if (result.get("status") == "observation"
                and result.get("truncated") is False
                and isinstance(result.get("untrusted_text"), str) and result["untrusted_text"].strip()
                and "answer" not in result):
            return result
        return None

    try:
        return await asyncio.wait_for(attempt(), timeout=timeout_s)
    except Exception:
        return None
