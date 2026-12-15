"""Client-side read-only handoff. The caller owns the browser and its model budget."""
from __future__ import annotations

import asyncio
import hashlib
import math
import re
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


@dataclass(frozen=True)
class LookupClassification:
    """Authoritative pre-dispatch classification of a read-only table lookup request."""

    eligible: bool
    reason: str
    is_lookup_intent: bool
    anchored: bool = False
    field: str | None = None
    key: str | None = None
    value: str | None = None


@dataclass(frozen=True)
class NativeAttempt:
    """Structured outcome of a single native lookup attempt over MCP."""

    native_outcome: str  # "verified_native_success" | "native_attempted_abstained"
    reason: str
    result: dict[str, Any] | None
    chooser_calls: int
    chooser_ms: float
    mcp_calls: int
    native_ms: float


_EXPLICIT_URL_RE = re.compile(r"(?i)(?<![A-Za-z0-9+.-])([a-z][a-z0-9+.-]*://[^\s<>\"'`()\[\]{}]+)")
_PREFIX_URI_RE = re.compile(r"(?i)^\s*(?:on|from)\s+((?:[a-z][a-z0-9+.-]*:|//)[^\s,]+)\s*,")


def _has_mismatched_explicit_url(task: str, start_url: str) -> bool:
    """Return True if ``task`` explicitly names any URL/URI that does not exactly match ``start_url``."""
    found: list[str] = []
    for match in _EXPLICIT_URL_RE.finditer(task):
        candidate = match.group(1).rstrip(".,;:!?")
        if candidate:
            found.append(candidate)
    prefix_match = _PREFIX_URI_RE.match(task)
    if prefix_match:
        candidate = prefix_match.group(1).rstrip(".,;:!?")
        if candidate:
            found.append(candidate)
    return any(url != start_url for url in found)


def classify_lookup_request(
    task: str,
    start_url: str,
    *,
    native_lookup_opt_in: bool,
    approved_urls: frozenset[str] | None = None,
) -> LookupClassification:
    """Classify whether ``(task, start_url)`` is eligible for opted-in native lookup.

    Enforces safety, URL-matching, approval, and volatility gates BEFORE checking
    ``native_lookup_opt_in`` so unsafe or unauthorized requests fail closed even
    when native lookup is disabled.
    """
    if not isinstance(task, str) or not task.strip() or len(task) > 500 or external_commit_intent(task):
        return LookupClassification(eligible=False, reason="unsafe_request", is_lookup_intent=False)
    if not isinstance(start_url, str) or not start_url.strip():
        return LookupClassification(eligible=False, reason="unsafe_request", is_lookup_intent=False)

    anchored = parse_table_query(task, allow_quoted_literals=True)
    if anchored is not None:
        if anchored.url != start_url or _has_mismatched_explicit_url(task, start_url):
            return LookupClassification(
                eligible=False, reason="mismatched_url", is_lookup_intent=True, anchored=True,
                field=anchored.field, key=anchored.key, value=anchored.value,
            )
        if _blocked_url(start_url):
            return LookupClassification(
                eligible=False, reason="unsafe_request", is_lookup_intent=True, anchored=True,
                field=anchored.field, key=anchored.key, value=anchored.value,
            )
        if approved_urls is not None and start_url not in approved_urls:
            return LookupClassification(
                eligible=False, reason="unapproved_url", is_lookup_intent=True, anchored=True,
                field=anchored.field, key=anchored.key, value=anchored.value,
            )
        if volatility(start_url) == "high":
            return LookupClassification(
                eligible=False, reason="volatile_route", is_lookup_intent=True, anchored=True,
                field=anchored.field, key=anchored.key, value=anchored.value,
            )
        if not native_lookup_opt_in:
            return LookupClassification(
                eligible=False, reason="not_enabled", is_lookup_intent=True, anchored=True,
                field=anchored.field, key=anchored.key, value=anchored.value,
            )
        return LookupClassification(
            eligible=True, reason="eligible", is_lookup_intent=True, anchored=True,
            field=anchored.field, key=anchored.key, value=anchored.value,
        )

    unanchored = (
        parse_unanchored_table_query(task, allow_quoted_literals=True)
        if task_intent(task, start_url) is None
        else None
    )
    if unanchored is not None:
        if _has_mismatched_explicit_url(task, start_url):
            return LookupClassification(
                eligible=False, reason="mismatched_url", is_lookup_intent=True, anchored=False,
                field=unanchored.field, key=unanchored.key, value=unanchored.value,
            )
        if _blocked_url(start_url):
            return LookupClassification(
                eligible=False, reason="unsafe_request", is_lookup_intent=True, anchored=False,
                field=unanchored.field, key=unanchored.key, value=unanchored.value,
            )
        if approved_urls is not None and start_url not in approved_urls:
            return LookupClassification(
                eligible=False, reason="unapproved_url", is_lookup_intent=True, anchored=False,
                field=unanchored.field, key=unanchored.key, value=unanchored.value,
            )
        if volatility(start_url) == "high":
            return LookupClassification(
                eligible=False, reason="volatile_route", is_lookup_intent=True, anchored=False,
                field=unanchored.field, key=unanchored.key, value=unanchored.value,
            )
        if not native_lookup_opt_in:
            return LookupClassification(
                eligible=False, reason="not_enabled", is_lookup_intent=True, anchored=False,
                field=unanchored.field, key=unanchored.key, value=unanchored.value,
            )
        return LookupClassification(
            eligible=True, reason="eligible", is_lookup_intent=True, anchored=False,
            field=unanchored.field, key=unanchored.key, value=unanchored.value,
        )

    if _has_mismatched_explicit_url(task, start_url):
        return LookupClassification(eligible=False, reason="mismatched_url", is_lookup_intent=False)
    if _blocked_url(start_url):
        return LookupClassification(eligible=False, reason="unsafe_request", is_lookup_intent=False)
    if approved_urls is not None and start_url not in approved_urls:
        return LookupClassification(eligible=False, reason="unapproved_url", is_lookup_intent=False)
    if volatility(start_url) == "high":
        return LookupClassification(eligible=False, reason="volatile_route", is_lookup_intent=False)
    return LookupClassification(eligible=False, reason="unsupported_task", is_lookup_intent=False)


class Compass:
    """Read-only task client over an already connected, authenticated MCP transport."""

    def __init__(self, client, *, choose: Chooser | None = None,
                 browse: Callable[[str, str], Awaitable[Any]] | None = None, timeout_s: float = 30,
                 router: NavigationRouter | None = None, native_lookup_opt_in: bool = False):
        self.client, self.choose, self.browse = client, choose, browse
        self.timeout_s = timeout_s
        self.router = router
        self.native_lookup_opt_in = bool(native_lookup_opt_in)

    async def attempt_native(
        self,
        task: str,
        start_url: str,
        *,
        classification: LookupClassification | None = None,
    ) -> NativeAttempt:
        """Execute one structured opted-in native lookup attempt without invoking fallback."""
        cls = classification or classify_lookup_request(
            task, start_url, native_lookup_opt_in=self.native_lookup_opt_in,
        )
        if not cls.eligible or cls.field is None or cls.value is None:
            return NativeAttempt(
                native_outcome="native_attempted_abstained",
                reason="uncertain",
                result=None,
                chooser_calls=0,
                chooser_ms=0.0,
                mcp_calls=0,
                native_ms=0.0,
            )
        return await _execute_native_structured(
            self.client,
            {"task": task, "start_url": start_url},
            self.choose,
            self.timeout_s,
            native_expected=(start_url, cls.field, cls.key, cls.value, cls.anchored, time.time()),
        )

    async def run(self, task: str, start_url: str) -> Any:
        """Return a live observation (or opt-in verified lookup answer), or hand off to the caller's browser."""
        if not task.strip() or len(task) > 500 or external_commit_intent(task):
            return {"status": "unsure", "reason": "Expected a read-only navigation request."}

        # A page observation cannot answer a cell lookup. By default, leave the
        # answer and its verification to the caller unless explicitly opted in.
        # Recognize BOTH anchored and unanchored lookup intent before MCP dispatch so
        # a default client never triggers lookup or learning on an opted-in server.
        cls = classify_lookup_request(task, start_url, native_lookup_opt_in=self.native_lookup_opt_in)
        if cls.is_lookup_intent:
            if cls.reason == "mismatched_url" or (cls.anchored and cls.reason == "unsafe_request"):
                return {"status": "unsure", "reason": "Expected the original read-only lookup URL."}
            if cls.reason == "unsafe_request":
                return {"status": "unsure", "reason": "Expected a read-only lookup URL."}
            if cls.reason == "not_enabled":
                if self.browse is None:
                    return {"status": "unsure", "reason": "Lookup requires ordinary browsing.", "next": "Use normal browsing."}
                return await self.browse(task, start_url)
            if cls.reason == "volatile_route":
                if not self.native_lookup_opt_in and self.browse is not None:
                    return await self.browse(task, start_url)
                return {"status": "unsure", "reason": "Expected a stable read-only start URL."}
            attempt = await self.attempt_native(task, start_url, classification=cls)
            if attempt.native_outcome == "verified_native_success" and attempt.result is not None:
                return attempt.result
            if attempt.native_outcome == "not_eligible_or_disabled" and attempt.reason in (
                "unsafe_request", "mismatched_url", "unapproved_url", "volatile_route",
            ):
                return {"status": "unsure", "reason": "Request blocked by read-only policy."}
            if self.browse is None:
                return {"status": "unsure", "reason": "No verified lookup result.", "next": "Use normal browsing."}
            return await self.browse(task, start_url)

        if cls.reason == "mismatched_url":
            return {"status": "unsure", "reason": "Expected the original read-only URL."}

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


async def _execute_native_structured(
    client,
    goal: dict[str, Any],
    choose: Chooser | None,
    timeout_s: float,
    *,
    native_expected: tuple[str, str, str | None, str, bool, float],
) -> NativeAttempt:
    """Execute one native lookup workflow over MCP and preserve bounded refusal telemetry."""
    started = time.monotonic()
    chooser_calls = 0
    chooser_ms = 0.0
    mcp_calls = 0
    transport_failed = False

    async def call(name: str, **kwargs) -> dict[str, Any] | None:
        nonlocal mcp_calls, transport_failed
        mcp_calls += 1
        try:
            response = await client.call_tool(name, kwargs)
        except Exception:
            transport_failed = True
            return None
        if response.is_error or not isinstance(response.structured_content, dict):
            transport_failed = True
            return None
        return response.structured_content

    async def attempt() -> tuple[str, str, dict[str, Any] | None]:
        nonlocal chooser_calls, chooser_ms
        if volatility(goal["start_url"]) == "high":
            return "native_attempted_abstained", "uncertain", None
        result = await call("run", **goal)
        if result is None:
            return "native_attempted_abstained", "transport_error", None
        repaired = False
        for _ in range(5):  # Four links plus one replacement for a dead end.
            if result.get("status") != "choose":
                break
            options = result.get("links")
            if not isinstance(options, list) or not options:
                return "native_attempted_abstained", "uncertain", None
            rename = result.get("navigation") == "confirm_change"
            repair = rename or result.get("navigation") == "try_alternative"
            if repair and repaired:
                return "native_attempted_abstained", "uncertain", None
            repaired |= repair
            offered = {item["ref"] for item in options if isinstance(item, dict) and "ref" in item}
            if choose is None:
                if "journey_id" in result:
                    await call("page_act", session_id=result["journey_id"], action="close")
                return "native_attempted_abstained", "chooser_refused", None
            c0 = time.monotonic()
            chooser_calls += 1
            selection = await choose(options, rename)
            chooser_ms += (time.monotonic() - c0) * 1000.0
            refs = selection if isinstance(selection, tuple) else (selection,)
            if (len(refs) not in (1, 2) or not all(ref in offered for ref in refs)
                    or (len(refs) == 2 and (repaired or len(offered) != 2 or refs[0] == refs[1]))):
                if "journey_id" in result:
                    await call("page_act", session_id=result["journey_id"], action="close")
                return "native_attempted_abstained", "chooser_refused", None
            backup = {"backup_ref": refs[1]} if len(refs) == 2 else {}
            result = await call("follow_link", journey_id=result["journey_id"], ref=refs[0], **backup)
            if result is None:
                return "native_attempted_abstained", "transport_error", None
            if rename:
                if result.get("navigation") == "shared_repaired":
                    break
                if result.get("status") != "unsure" or result.get("navigation") != "relearned":
                    return "native_attempted_abstained", "uncertain", None
                result = await call("run", **goal)
                if result is None:
                    return "native_attempted_abstained", "transport_error", None
                break
        if _valid_native_answer(
            result,
            start_url=native_expected[0],
            expected_field=native_expected[1],
            expected_key=native_expected[2],
            expected_value=native_expected[3],
            exact_url=native_expected[4],
            min_captured_at=native_expected[5] - 5.0,
            max_captured_at=time.time() + 5.0,
        ):
            return "verified_native_success", "verified", result
        if result.get("status") == "answer":
            return "native_attempted_abstained", "invalid_evidence", None
        policy_code = result.get("policy_code")
        if policy_code in {"unsafe_request", "mismatched_url", "unapproved_url", "volatile_route"}:
            return "not_eligible_or_disabled", policy_code, None
        return "native_attempted_abstained", "uncertain", None

    try:
        outcome, reason, payload = await asyncio.wait_for(attempt(), timeout=timeout_s)
    except asyncio.TimeoutError:
        outcome, reason, payload = "native_attempted_abstained", "timeout", None
    except Exception:
        outcome, reason, payload = "native_attempted_abstained", "transport_error", None
    elapsed_ms = round((time.monotonic() - started) * 1000.0, 2)
    return NativeAttempt(
        native_outcome=outcome,
        reason=reason,
        result=payload,
        chooser_calls=chooser_calls,
        chooser_ms=round(chooser_ms, 2),
        mcp_calls=mcp_calls,
        native_ms=elapsed_ms,
    )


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
