"""Reusable offline shadow-mode comparison harness for Compass.

The module has two independent interfaces:

* ``ShadowHarness`` invokes a caller-supplied normal-agent callable and a
  caller-supplied Compass callable concurrently for one opaque case.  It records
  sanitized status, agreement, abstention, latency and cost metadata, invokes a
  caller-supplied independent judge for judgeable disagreements, and returns the
  normal result object unchanged.  Compass failures are recorded, never raised
  into the normal path. Use ``await harness.invoke(...)`` on a persistent event
  loop and ``await harness.flush()`` before exporting records or stopping it.
  Use ``evaluate`` for offline callers that need both outcomes immediately.
* ``python tools/compass_shadow.py compare --normal normal.jsonl --compass
  compass.jsonl`` compares paired local JSONL rows without invoking either
  agent.  Rows use ``case_id`` plus ``status`` and/or an answer field
  (``answer``, ``final_answer``, ``result``, ``output`` or ``response``).
  Optional fields are
  ``task`` (kept in memory only), ``cost_usd``/``usd``, ``cost_status``,
  ``tokens`` and ``latency_s``.  An optional independent judge can be loaded
  with ``--judge module:function``.

No task text or raw answer is written to records unless the caller explicitly
opts in.  Missing costs remain JSON ``null``/Python ``None``; they are never
coerced to zero.
"""

from __future__ import annotations

import argparse
import asyncio
import importlib
import inspect
import json
import math
import re
import statistics
import sys
import time
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from contextvars import copy_context
from copy import deepcopy
from dataclasses import dataclass
from decimal import Decimal
from fractions import Fraction
from functools import partial
from pathlib import Path
from typing import Any, Callable, Iterable, Mapping, Sequence

SCHEMA_VERSION = "compass-shadow/v1"
COMPARE_SCHEMA_VERSION = "compass-shadow-compare/v1"

ANSWERED = "answered"
ABSTAINED = "abstained"
ERROR = "error"

AGREEMENT = "agreement"
DISAGREEMENT = "disagreement"
BOTH_ABSTAINED = "both_abstained"
NORMAL_ABSTAINED = "normal_abstained"
COMPASS_ABSTAINED = "compass_abstained"
BOTH_ERRORS = "both_errors"
NORMAL_ERROR = "normal_error"
COMPASS_ERROR = "compass_error"
MISSING_NORMAL = "missing_normal"
MISSING_COMPASS = "missing_compass"
INVALID_NORMAL = "invalid_normal"
INVALID_COMPASS = "invalid_compass"
INVALID_BOTH = "invalid_both"
INVALID_PAIR = "invalid_pair"

JUDGEABLE_RELATIONSHIPS = {DISAGREEMENT, NORMAL_ABSTAINED, COMPASS_ABSTAINED}
VALID_WHO_WAS_RIGHT = {"normal", "compass", "both", "neither", "unknown"}

_CASE_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}$")
_MISSING = object()
# Timed-out synchronous calls can keep running. Never let them occupy the
# normal agent's executor, even when the event loop has only one worker.
_SHADOW_POOL = ThreadPoolExecutor(max_workers=4, thread_name_prefix="compass-shadow")

_ANSWER_FIELDS = ("answer", "final_answer", "result", "output", "response")
_COST_FIELDS = ("cost_usd", "total_cost_usd", "total_usd", "usd")
_LATENCY_FIELDS = ("latency_s", "wall_latency_s", "elapsed_s")
_TOKEN_FIELDS = ("tokens", "total_tokens")

_STATUS_ALIASES = {
    "answer": ANSWERED,
    "answered": ANSWERED,
    "ok": ANSWERED,
    "success": ANSWERED,
    "succeeded": ANSWERED,
    "complete": ANSWERED,
    "completed": ANSWERED,
    "pass": ANSWERED,
    "passed": ANSWERED,
    "abstain": ABSTAINED,
    "unsure": ABSTAINED,
    "abstained": ABSTAINED,
    "not_found": ABSTAINED,
    "not-found": ABSTAINED,
    "blocked": ABSTAINED,
    "no_answer": ABSTAINED,
    "no-answer": ABSTAINED,
    "insufficient_evidence": ABSTAINED,
    "unknown": ABSTAINED,
    "error": ERROR,
    "errored": ERROR,
    "fail": ERROR,
    "failed": ERROR,
    "failure": ERROR,
    "timeout": ERROR,
    "timed_out": ERROR,
    "budget_blocked": ERROR,
    "cancelled": ERROR,
    "canceled": ERROR,
    "exception": ERROR,
}


class ShadowInputError(ValueError):
    """Raised when caller-supplied shadow harness input is invalid."""


class PairwiseInputError(ValueError):
    """Raised when paired JSONL input cannot be read at all."""


@dataclass(frozen=True)
class AgentObservation:
    """Normalized in-memory view of one agent result.

    ``answer`` is retained in memory for comparison and judging only.  It is not
    copied into sanitized records unless ``include_answers=True`` is explicitly
    passed to ``ShadowHarness``.
    """

    status: str
    answer: Any = None
    cost_usd: float | None = None
    cost_status: str = "unknown"
    tokens: int | None = None
    reported_latency_s: float | None = None
    error_type: str | None = None

    def __post_init__(self) -> None:
        status = canonical_status(self.status)
        if status is None:
            raise ShadowInputError(f"unrecognized agent status: {self.status!r}")
        if status == ANSWERED and (self.answer is None or isinstance(self.answer, str) and not self.answer.strip()):
            raise ShadowInputError("missing_answer")
        object.__setattr__(self, "status", status)
        cost_status = str(self.cost_status).strip().lower()
        if self.cost_usd is not None and cost_status == "unknown":
            cost_status = "known"
        if cost_status not in {"known", "partial", "unknown"}:
            raise ShadowInputError(f"unrecognized cost status: {self.cost_status!r}")
        if self.cost_usd is None and cost_status in {"known", "partial"}:
            raise ShadowInputError(f"cost status {cost_status!r} requires a numeric cost")
        if self.cost_usd is not None:
            cost = _finite_nonnegative_float(self.cost_usd, "cost_usd")
            object.__setattr__(self, "cost_usd", cost)
        if self.tokens is not None:
            if isinstance(self.tokens, bool) or not isinstance(self.tokens, int) or self.tokens < 0:
                raise ShadowInputError("tokens must be a nonnegative integer or None")
        if self.reported_latency_s is not None:
            latency = _finite_nonnegative_float(self.reported_latency_s, "reported_latency_s")
            object.__setattr__(self, "reported_latency_s", latency)
        object.__setattr__(self, "cost_status", cost_status)


@dataclass(frozen=True)
class JudgeInput:
    """In-memory input passed as the single positional argument to a judge callable."""

    case_id: str
    task: Any
    relationship: str
    normal_status: str
    compass_status: str
    normal_answer: Any = None
    compass_answer: Any = None


@dataclass(frozen=True)
class ShadowEvaluation:
    """Complete in-memory outcome for one shadowed case."""

    case_id: str
    record: dict[str, Any]
    normal_result: Any = None
    compass_result: Any = None
    normal_exception: Exception | None = None
    compass_exception: Exception | None = None


@dataclass(frozen=True)
class _InvocationOutcome:
    raw: Any
    exception: Exception | None
    observation: AgentObservation
    latency_s: float


@dataclass(frozen=True)
class _StoredRow:
    line_number: int
    case_id: str | None
    observation: AgentObservation | None
    invalid_code: str | None = None
    duplicate: bool = False
    task: Any = _MISSING

    @property
    def usable(self) -> bool:
        return self.case_id is not None and self.observation is not None and not self.duplicate


def _finite_nonnegative_float(value: Any, name: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float, Decimal, Fraction)):
        raise ShadowInputError(f"{name} must be numeric or None")
    out = float(value)
    if not math.isfinite(out) or out < 0:
        raise ShadowInputError(f"{name} must be finite and nonnegative")
    return out


def canonical_status(value: Any) -> str | None:
    if value is None:
        return None
    return _STATUS_ALIASES.get(str(value).strip().lower())


def validate_case_id(case_id: Any) -> str:
    if not isinstance(case_id, str) or not _CASE_ID_RE.fullmatch(case_id):
        raise ShadowInputError(
            "case_id must be an opaque 1-128 character token containing only "
            "ASCII letters, digits, '_', '.', ':' or '-', and starting with a letter or digit"
        )
    return case_id


def _field(obj: Any, name: str, default: Any = None) -> Any:
    if isinstance(obj, Mapping):
        return obj.get(name, default)
    return getattr(obj, name, default)


def _first_field(obj: Any, names: Sequence[str]) -> tuple[Any, bool]:
    if isinstance(obj, Mapping):
        for name in names:
            if name in obj:
                return obj[name], True
        return None, False
    for name in names:
        if hasattr(obj, name):
            return getattr(obj, name), True
    return None, False


def _numeric_or_none(value: Any, name: str) -> float | None:
    if value is None:
        return None
    return _finite_nonnegative_float(value, name)


def _int_or_none(value: Any, name: str) -> int | None:
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise ShadowInputError(f"{name} must be a nonnegative integer or None")
    return value


def _usage_tokens(source: Any) -> int | None:
    direct, present = _first_field(source, _TOKEN_FIELDS)
    if present:
        return _int_or_none(direct, "tokens")
    usage = _field(source, "usage")
    if usage is not None:
        total = _field(usage, "total_tokens")
        if total is not None:
            return _int_or_none(total, "usage.total_tokens")
        prompt = _field(usage, "prompt_tokens", _field(usage, "input_tokens"))
        completion = _field(usage, "completion_tokens", _field(usage, "output_tokens"))
        if prompt is not None and completion is not None:
            return _int_or_none(prompt, "usage prompt tokens") + _int_or_none(completion, "usage completion tokens")
    return None


def _unknown_cost_calls(source: Any) -> float:
    unknown_calls = _field(source, "usd_unknown_calls", 0)
    if unknown_calls is None:
        unknown_calls = 0
    if (
        isinstance(unknown_calls, bool)
        or not isinstance(unknown_calls, (int, float))
        or not math.isfinite(float(unknown_calls))
        or unknown_calls < 0
        or not float(unknown_calls).is_integer()
    ):
        raise ShadowInputError("usd_unknown_calls must be a nonnegative integer")
    return float(unknown_calls)


def _cost_from_source(source: Any) -> tuple[float | None, str]:
    unknown_calls = _unknown_cost_calls(source)
    cost_usd: float | None = None
    cost_status = "unknown"
    direct, present = _first_field(source, _COST_FIELDS)
    if present:
        cost_usd = _numeric_or_none(direct, "cost_usd")
        if cost_usd is not None:
            cost_status = "partial" if unknown_calls else "known"
    else:
        planner = _field(source, "planner_usd")
        leaf = _field(source, "leaf_usd")
        if planner is not None or leaf is not None:
            planner_cost = _numeric_or_none(planner, "planner_usd")
            leaf_cost = _numeric_or_none(leaf, "leaf_usd")
            if planner_cost is None or leaf_cost is None:
                cost_usd = planner_cost if planner_cost is not None else leaf_cost
                cost_status = "partial"
            else:
                cost_usd = planner_cost + leaf_cost
                cost_status = "partial" if unknown_calls else "known"

    declared = _field(source, "cost_status")
    if declared is not None:
        if not isinstance(declared, str) or declared.strip().lower() not in {"known", "partial", "unknown"}:
            raise ShadowInputError("invalid_cost_status")
        declared_status = declared.strip().lower()
        if declared_status in {"known", "partial"} and cost_usd is None:
            raise ShadowInputError(f"{declared_status}_cost_missing_value")
        if declared_status == "unknown" and cost_usd is not None:
            raise ShadowInputError("unknown_cost_has_value")
        if cost_status != "partial":
            cost_status = declared_status
    return cost_usd, cost_status


def interpret_agent_result(result: Any) -> AgentObservation:
    """Interpret a common agent-result shape without copying it into a record.

    Custom adapters are preferable for production agents.  This generic adapter
    understands mappings and dataclass/object shapes with ``status``, an answer
    field, common cost fields, token usage and reported latency.  A scalar or a
    mapping without status/answer metadata is treated as the answer itself.
    """

    if isinstance(result, AgentObservation):
        return result

    status_value = _field(result, "status", _MISSING)
    answer, answer_present = _first_field(result, _ANSWER_FIELDS)
    has_result_metadata = status_value is not _MISSING or answer_present

    if isinstance(result, (str, bytes, int, float, bool, type(None))):
        return AgentObservation(status=ANSWERED, answer=result)
    if not has_result_metadata and isinstance(result, Mapping):
        return AgentObservation(status=ANSWERED, answer=dict(result))
    if not has_result_metadata and not isinstance(result, Mapping):
        scalar_like = not any(hasattr(result, name) for name in ("usd", "planner_usd", "latency_s", "cost_usd"))
        if scalar_like:
            return AgentObservation(status=ANSWERED, answer=result)

    if status_value is _MISSING or status_value is None:
        status = ANSWERED
    else:
        status = canonical_status(status_value)
        if status is None:
            status = ERROR

    if not answer_present:
        answer = None

    cost_usd, cost_status = _cost_from_source(result)
    tokens = _usage_tokens(result)
    latency, latency_present = _first_field(result, _LATENCY_FIELDS)
    reported_latency = _numeric_or_none(latency, "latency_s") if latency_present else None
    return AgentObservation(
        status=status,
        answer=answer,
        cost_usd=cost_usd,
        cost_status=cost_status,
        tokens=tokens,
        reported_latency_s=reported_latency,
    )


def _coerce_adapter_output(value: Any) -> AgentObservation:
    if isinstance(value, AgentObservation):
        return value
    if isinstance(value, Mapping):
        return interpret_agent_result(value)
    raise ShadowInputError("result adapter must return AgentObservation or a mapping")


def _canonical_answer(value: Any) -> Any:
    if isinstance(value, str):
        return str, " ".join(value.split())
    if isinstance(value, Mapping):
        return dict, {(type(key), key): _canonical_answer(child) for key, child in value.items()}
    if isinstance(value, (list, tuple)):
        return type(value), tuple(_canonical_answer(child) for child in value)
    if isinstance(value, (set, frozenset)):
        return type(value), tuple(sorted((_canonical_answer(child) for child in value), key=repr))
    return type(value), value


def default_answer_equivalence(normal_answer: Any, compass_answer: Any) -> bool:
    """Normalize whitespace, but preserve case-sensitive units and value types."""

    return _canonical_answer(normal_answer) == _canonical_answer(compass_answer)


async def relationship_for(
    normal: AgentObservation,
    compass: AgentObservation,
    answer_equivalence: Callable[[Any, Any], bool] = default_answer_equivalence,
    *,
    timeout_s: float = 30.0,
) -> tuple[str, bool | None]:
    """Return the pair relationship and answer equality (``None`` unless both answered)."""

    if normal.status == ERROR and compass.status == ERROR:
        return BOTH_ERRORS, None
    if normal.status == ERROR:
        return NORMAL_ERROR, None
    if compass.status == ERROR:
        return COMPASS_ERROR, None
    if normal.status == ABSTAINED and compass.status == ABSTAINED:
        return BOTH_ABSTAINED, None
    if normal.status == ABSTAINED:
        return NORMAL_ABSTAINED, None
    if compass.status == ABSTAINED:
        return COMPASS_ABSTAINED, None
    try:
        async with asyncio.timeout(timeout_s):
            equivalent = await _invoke_shadow(partial(answer_equivalence, normal.answer), compass.answer)
    except Exception:
        return INVALID_PAIR, None
    if not isinstance(equivalent, bool):
        return INVALID_PAIR, None
    return (AGREEMENT if equivalent else DISAGREEMENT), equivalent


def _is_async_callable(func: Callable[[Any], Any]) -> bool:
    call = getattr(func, "__call__", None)
    return inspect.iscoroutinefunction(func) or inspect.iscoroutinefunction(call)


async def _invoke_callable(func: Callable[[Any], Any], argument: Any, *, shadow: bool = False) -> Any:
    if _is_async_callable(func):
        result = func(argument)
    elif shadow:
        result = await asyncio.get_running_loop().run_in_executor(_SHADOW_POOL, copy_context().run, func, argument)
    else:
        result = await asyncio.to_thread(func, argument)
    if inspect.isawaitable(result):
        return await result
    return result


async def _invoke_shadow(func: Callable[[Any], Any], argument: Any) -> Any:
    # Isolate self-cancellation from cancellation of the caller or timeout scope.
    callback = asyncio.create_task(_invoke_callable(func, argument, shadow=True))
    try:
        return await callback
    except asyncio.CancelledError as exc:
        if asyncio.current_task().cancelling():
            raise
        raise ShadowCallbackCancelled("shadow callback cancelled") from exc


class ShadowCallbackCancelled(Exception):
    """A callback cancelled itself, not the enclosing comparison."""


def _failure(exc: Exception, started: float) -> _InvocationOutcome:
    observation = AgentObservation(status=ERROR, error_type=type(exc).__name__)
    return _InvocationOutcome(None, exc, observation, time.perf_counter() - started)


def _json_safe(value: Any, depth: int = 0) -> Any:
    if depth > 20:
        return repr(value)
    if value is None or isinstance(value, (str, int, float, bool)):
        return value
    if isinstance(value, Mapping):
        return {str(key): _json_safe(child, depth + 1) for key, child in value.items()}
    if isinstance(value, (list, tuple)):
        return [_json_safe(child, depth + 1) for child in value]
    if isinstance(value, (set, frozenset)):
        return [_json_safe(child, depth + 1) for child in sorted(value, key=repr)]
    return repr(value)


def _safe_len(value: Any) -> int | None:
    try:
        length = len(value)
    except Exception:
        return None
    return length if isinstance(length, int) and length >= 0 else None


def _public_observation(
    observation: AgentObservation,
    measured_latency_s: float,
    *,
    include_answer: bool,
    include_error_details: bool,
    error: Exception | None = None,
) -> dict[str, Any]:
    out: dict[str, Any] = {
        "status": observation.status,
        "latency_s": round(measured_latency_s, 6),
        "cost_usd": observation.cost_usd,
        "cost_status": observation.cost_status,
        "tokens": observation.tokens,
        "reported_latency_s": observation.reported_latency_s,
        "error_type": observation.error_type,
        "answer_type": type(observation.answer).__name__ if observation.status == ANSWERED else None,
        "answer_length": _safe_len(observation.answer) if observation.status == ANSWERED else None,
    }
    if include_answer and observation.status == ANSWERED:
        out["answer"] = _json_safe(observation.answer)
    if include_error_details and error is not None:
        out["error_detail"] = str(error)
    return out


def _extract_judge_verdict(value: Any) -> str | None:
    verdict = value
    if isinstance(value, Mapping):
        verdict = value.get("who_was_right", value.get("verdict", value.get("winner")))
    elif not isinstance(value, str):
        verdict = getattr(value, "who_was_right", getattr(value, "verdict", value))
    if not isinstance(verdict, str):
        return None
    normalized = verdict.strip().lower().replace("-", "_")
    aliases = {
        "normal_agent": "normal",
        "baseline": "normal",
        "production": "normal",
        "shadow": "compass",
        "compass_agent": "compass",
    }
    normalized = aliases.get(normalized, normalized)
    return normalized if normalized in VALID_WHO_WAS_RIGHT else None


async def _judge_disagreement(
    judge: Callable[[JudgeInput], Any] | None,
    judge_input: JudgeInput,
) -> dict[str, Any]:
    if judge is None:
        return {
            "status": "missing",
            "who_was_right": "unknown",
            "latency_s": None,
            "error_type": None,
        }
    started = time.perf_counter()
    try:
        raw = await _invoke_shadow(judge, judge_input)
        verdict = _extract_judge_verdict(raw)
        latency = round(time.perf_counter() - started, 6)
        if verdict is None:
            return {
                "status": "invalid",
                "who_was_right": "unknown",
                "latency_s": latency,
                "error_type": "InvalidJudgeVerdict",
            }
        return {
            "status": "ok",
            "who_was_right": verdict,
            "latency_s": latency,
            "error_type": None,
        }
    except Exception as exc:
        return {
            "status": "error",
            "who_was_right": "unknown",
            "latency_s": round(time.perf_counter() - started, 6),
            "error_type": type(exc).__name__,
        }


def _not_applicable_judgement() -> dict[str, Any]:
    return {
        "status": "not_applicable",
        "who_was_right": "unknown",
        "latency_s": None,
        "error_type": None,
    }


class ShadowHarness:
    """Concurrently evaluate a normal agent and Compass while preserving normal behavior.

    Both agent callables receive the task payload as their single positional
    argument.  They may be synchronous or asynchronous.  Optional adapters must
    convert their raw result to ``AgentObservation`` (or a compatible mapping).
    The optional judge receives one ``JudgeInput`` and returns one of
    ``normal``, ``compass``, ``both``, ``neither`` or ``unknown`` (a mapping with
    ``who_was_right`` is also accepted).

    ``evaluate`` waits for the pair. ``invoke`` returns the normal object or
    re-raises its exception without awaiting Compass or the judge. Call ``flush``
    after the last invocation. Compass, comparison and judging have separate timeouts.
    Synchronous workers must enforce their own I/O deadlines: asyncio cannot
    forcibly stop a running thread. Supply lightweight, copyable task data.
    """

    def __init__(
        self,
        normal_agent: Callable[[Any], Any],
        compass_agent: Callable[[Any], Any],
        *,
        judge: Callable[[JudgeInput], Any] | None = None,
        normal_adapter: Callable[[Any], Any] | None = None,
        compass_adapter: Callable[[Any], Any] | None = None,
        answer_equivalence: Callable[[Any, Any], bool] = default_answer_equivalence,
        include_answers: bool = False,
        include_error_details: bool = False,
        timeout_s: float = 30.0,
    ) -> None:
        for name, value in (
            ("normal_agent", normal_agent),
            ("compass_agent", compass_agent),
            ("answer_equivalence", answer_equivalence),
        ):
            if not callable(value):
                raise ShadowInputError(f"{name} must be callable")
        for name, value in (("judge", judge), ("normal_adapter", normal_adapter), ("compass_adapter", compass_adapter)):
            if value is not None and not callable(value):
                raise ShadowInputError(f"{name} must be callable when provided")
        self.normal_agent = normal_agent
        self.compass_agent = compass_agent
        self.judge = judge
        self.normal_adapter = normal_adapter
        self.compass_adapter = compass_adapter
        self.answer_equivalence = answer_equivalence
        self.include_answers = bool(include_answers)
        self.include_error_details = bool(include_error_details)
        self.timeout_s = _finite_nonnegative_float(timeout_s, "timeout_s")
        if not self.timeout_s:
            raise ShadowInputError("timeout_s must be positive")
        self.records: list[dict[str, Any]] = []
        self._pending: set[asyncio.Task] = set()

    async def _observe(self, raw, snapshot, adapter, latency) -> _InvocationOutcome:
        try:
            if adapter is None:
                interpreted = interpret_agent_result(snapshot)
            else:
                async with asyncio.timeout(self.timeout_s):
                    interpreted = _coerce_adapter_output(await _invoke_shadow(adapter, snapshot))
        except Exception as exc:
            # Bad telemetry does not turn a successful normal call into an exception.
            interpreted = AgentObservation(status=ERROR, error_type=type(exc).__name__)
        return _InvocationOutcome(raw, None, interpreted, latency)

    async def _shadow(self, task: Any) -> _InvocationOutcome:
        started = time.perf_counter()
        try:
            async with asyncio.timeout(self.timeout_s):
                raw = await _invoke_shadow(self.compass_agent, deepcopy(task))
            return await self._observe(raw, raw, self.compass_adapter, time.perf_counter() - started)
        except Exception as exc:
            return _failure(exc, started)

    async def _start(self, case_id: str, task: Any, *, background: bool) -> Any:
        case_id = validate_case_id(case_id)
        started = time.perf_counter()
        try:
            snapshot = deepcopy(task)
        except Exception as exc:
            snapshot = None
            shadow = asyncio.get_running_loop().create_future()
            shadow.set_result(_failure(exc, started))
        else:
            shadow = asyncio.create_task(self._shadow(snapshot))

        raw = None
        normal = asyncio.get_running_loop().create_future()
        try:
            raw = await _invoke_callable(self.normal_agent, task)
        except asyncio.CancelledError:
            shadow.cancel()
            raise
        except Exception as exc:
            normal.set_result(_failure(exc, started))
        else:
            latency = time.perf_counter() - started
            try:
                result_snapshot = deepcopy(raw)
            except Exception as exc:
                observation = AgentObservation(ERROR, error_type=type(exc).__name__)
                normal.set_result(_InvocationOutcome(raw, None, observation, latency))
            else:
                normal = asyncio.create_task(self._observe(raw, result_snapshot, self.normal_adapter, latency))
        comparison = self._finish(case_id, snapshot, normal, shadow, started)
        if not background:
            return await comparison
        pending = asyncio.create_task(comparison)
        self._pending.add(pending)
        pending.add_done_callback(self._pending.discard)
        if normal.done() and normal.result().exception is not None:
            raise normal.result().exception
        return raw

    async def _finish(self, case_id, task, normal, shadow, started) -> ShadowEvaluation:
        normal_outcome, compass_outcome = await asyncio.gather(normal, shadow)
        agent_wall_latency = time.perf_counter() - started

        relationship, answers_agree = await relationship_for(
            normal_outcome.observation, compass_outcome.observation, self.answer_equivalence,
            timeout_s=self.timeout_s,
        )
        behavior_agrees: bool | None
        if relationship in {AGREEMENT, BOTH_ABSTAINED}:
            behavior_agrees = True
        elif relationship in JUDGEABLE_RELATIONSHIPS:
            behavior_agrees = False
        else:
            behavior_agrees = None

        if relationship in JUDGEABLE_RELATIONSHIPS:
            judge_input = JudgeInput(
                case_id=case_id,
                task=task,
                relationship=relationship,
                normal_status=normal_outcome.observation.status,
                compass_status=compass_outcome.observation.status,
                normal_answer=normal_outcome.observation.answer,
                compass_answer=compass_outcome.observation.answer,
            )
            judge_started = time.perf_counter()
            try:
                async with asyncio.timeout(self.timeout_s):
                    judgement = await _judge_disagreement(self.judge, judge_input)
            except TimeoutError:
                judgement = {"status": "error", "who_was_right": "unknown", "error_type": "TimeoutError",
                             "latency_s": round(time.perf_counter() - judge_started, 6)}
        else:
            judgement = _not_applicable_judgement()
        total_latency = time.perf_counter() - started

        record = {
            "schema": SCHEMA_VERSION,
            "case_id": case_id,
            "relationship": relationship,
            "answers_agree": answers_agree,
            "behavior_agrees": behavior_agrees,
            "wall_latency_s": round(agent_wall_latency, 6),
            "total_latency_s": round(total_latency, 6),
            "normal": _public_observation(
                normal_outcome.observation,
                normal_outcome.latency_s,
                include_answer=self.include_answers,
                include_error_details=self.include_error_details,
                error=normal_outcome.exception,
            ),
            "compass": _public_observation(
                compass_outcome.observation,
                compass_outcome.latency_s,
                include_answer=self.include_answers,
                include_error_details=self.include_error_details,
                error=compass_outcome.exception,
            ),
            "judge": judgement,
        }
        self.records.append(record)
        return ShadowEvaluation(
            case_id=case_id,
            record=record,
            normal_result=normal_outcome.raw if normal_outcome.exception is None else None,
            compass_result=compass_outcome.raw if compass_outcome.exception is None else None,
            normal_exception=normal_outcome.exception,
            compass_exception=compass_outcome.exception,
        )

    async def evaluate(self, case_id: str, task: Any = None) -> ShadowEvaluation:
        return await self._start(case_id, task, background=False)

    async def evaluate_batch(self, cases: Iterable[Any]) -> list[ShadowEvaluation]:
        """Evaluate cases sequentially; each case internally runs both agents concurrently.

        Items may be ``(case_id, task)`` pairs or mappings with ``case_id`` and
        optional ``task``/``payload`` fields.
        """

        evaluations: list[ShadowEvaluation] = []
        for item in cases:
            if isinstance(item, Mapping):
                case_id = item.get("case_id")
                task = item.get("task", item.get("payload"))
            elif isinstance(item, (tuple, list)) and len(item) == 2:
                case_id, task = item
            else:
                raise ShadowInputError("batch cases must be (case_id, task) pairs or mappings")
            evaluations.append(await self.evaluate(case_id, task))
        return evaluations

    async def invoke(self, case_id: str, task: Any = None) -> Any:
        """Deliver the normal result without waiting for shadow work."""
        return await self._start(case_id, task, background=True)

    async def flush(self) -> None:
        """Drain comparisons for all invocations returned so far on this loop."""
        if self._pending:
            await asyncio.gather(*(asyncio.shield(job) for job in tuple(self._pending)))


def write_records_jsonl(records: Iterable[Mapping[str, Any]], path: str | Path) -> None:
    """Write already-sanitized harness records to a local JSONL file."""

    destination = Path(path)
    with destination.open("w", encoding="utf-8", newline="\n") as handle:
        for record in records:
            handle.write(json.dumps(record, ensure_ascii=False, separators=(",", ":")) + "\n")


def _invalid_row(line_number: int, code: str, case_id: str | None = None) -> _StoredRow:
    return _StoredRow(line_number=line_number, case_id=case_id, observation=None, invalid_code=code)


def _stored_observation(row: Mapping[str, Any]) -> AgentObservation:
    status_value = row.get("status", _MISSING)
    answer, answer_present = _first_field(row, _ANSWER_FIELDS)
    if status_value is _MISSING:
        if not answer_present:
            raise ShadowInputError("missing_status_and_answer")
        status = ANSWERED
    else:
        status = canonical_status(status_value)
        if status is None:
            raise ShadowInputError("invalid_status")
    if status == ANSWERED and not answer_present:
        raise ShadowInputError("answered_row_missing_answer")
    cost_usd, cost_status = _cost_from_source(row)
    tokens = _usage_tokens(row)
    latency, latency_present = _first_field(row, _LATENCY_FIELDS)
    reported_latency = _numeric_or_none(latency, "latency_s") if latency_present else None
    error_type = row.get("error_type")
    if error_type is not None and not isinstance(error_type, str):
        raise ShadowInputError("invalid_error_type")
    return AgentObservation(
        status=status,
        answer=answer if answer_present else None,
        cost_usd=cost_usd,
        cost_status=cost_status,
        tokens=tokens,
        reported_latency_s=reported_latency,
    )


def read_jsonl_observations(path: str | Path, *, case_id_field: str = "case_id") -> list[_StoredRow]:
    """Read strict paired-comparison rows from a local JSONL file.

    Invalid rows are returned with machine-readable invalid codes rather than
    being silently dropped.  This function does not reject duplicates; pairing
    marks every row sharing a duplicate case ID as rejected.
    """

    source = Path(path)
    try:
        # Only physical record boundaries split JSONL. U+2028 is valid string data.
        with source.open(encoding="utf-8") as handle:
            lines = handle.readlines()
    except OSError as exc:
        raise PairwiseInputError(f"cannot read {source}: {exc}") from exc

    rows: list[_StoredRow] = []
    for line_number, line in enumerate(lines, start=1):
        if not line.strip():
            rows.append(_invalid_row(line_number, "blank_line"))
            continue
        try:
            parsed = json.loads(line)
        except json.JSONDecodeError:
            rows.append(_invalid_row(line_number, "invalid_json"))
            continue
        if not isinstance(parsed, Mapping):
            rows.append(_invalid_row(line_number, "row_not_object"))
            continue
        raw_case_id = parsed.get(case_id_field)
        try:
            case_id = validate_case_id(raw_case_id)
        except ShadowInputError:
            code = "missing_case_id" if raw_case_id is None else "invalid_case_id"
            rows.append(_invalid_row(line_number, code))
            continue
        try:
            observation = _stored_observation(parsed)
        except (ShadowInputError, TypeError, ValueError) as exc:
            message = str(exc)
            code = message if re.fullmatch(r"[a-z][a-z0-9_]{1,80}", message) else "invalid_observation"
            rows.append(_invalid_row(line_number, code, case_id=case_id))
            continue
        rows.append(
            _StoredRow(
                line_number=line_number,
                case_id=case_id,
                observation=observation,
                task=parsed.get("task", _MISSING),
            )
        )
    return rows


def _index_rows(rows: list[_StoredRow]) -> tuple[dict[str, _StoredRow], int, int]:
    case_counts = Counter(row.case_id for row in rows if row.case_id is not None)
    duplicate_ids = {case_id for case_id, count in case_counts.items() if count > 1}
    indexed: dict[str, _StoredRow] = {}
    updated_rows: list[_StoredRow] = []
    duplicate_rows = 0
    for row in rows:
        if row.case_id not in duplicate_ids:
            updated_rows.append(row)
            if row.case_id is not None:
                indexed[row.case_id] = row
            continue
        duplicate_rows += 1
        replacement = _StoredRow(
            line_number=row.line_number,
            case_id=row.case_id,
            observation=row.observation,
            invalid_code="duplicate_case_id",
            duplicate=True,
            task=row.task,
        )
        updated_rows.append(replacement)
        indexed.setdefault(row.case_id, replacement)
    rows[:] = updated_rows
    return indexed, len(duplicate_ids), duplicate_rows


def _side_file_summary(rows: list[_StoredRow]) -> dict[str, Any]:
    valid_rows = sum(1 for row in rows if row.observation is not None and not row.duplicate)
    invalid_rows = sum(1 for row in rows if row.observation is None)
    duplicate_rows = sum(1 for row in rows if row.duplicate)
    unique_ids = len({row.case_id for row in rows if row.case_id is not None})
    rejected_rows = [
        {
            "line_number": row.line_number,
            "case_id": row.case_id,
            "reason": row.invalid_code or "duplicate_case_id",
        }
        for row in rows
        if row.observation is None or row.duplicate
    ]
    return {
        "rows_total": len(rows),
        "rows_valid": valid_rows,
        "rows_invalid": invalid_rows,
        "duplicate_rows": duplicate_rows,
        "unique_case_ids": unique_ids,
        "rejected_rows": rejected_rows,
    }


def _fraction(numerator: int, denominator: int) -> dict[str, Any]:
    return {
        "numerator": numerator,
        "denominator": denominator,
        "ratio": (numerator / denominator) if denominator else None,
    }


def _nearest_rank_p90(values: list[float]) -> float | None:
    if not values:
        return None
    ordered = sorted(values)
    index = max(0, math.ceil(0.9 * len(ordered)) - 1)
    return ordered[index]


def _latency_summary(rows: list[_StoredRow]) -> dict[str, Any]:
    valid = [row for row in rows if row.observation is not None and not row.duplicate]
    values = [row.observation.reported_latency_s for row in valid if row.observation and row.observation.reported_latency_s is not None]
    return {
        "input_rows_total": len(rows),
        "rows_in_denominator": len(valid),
        "rows_with_latency": len(values),
        "rows_missing_latency": len(valid) - len(values),
        "mean": statistics.fmean(values) if values else None,
        "median": statistics.median(values) if values else None,
        "p90": _nearest_rank_p90(values),
    }


def _cost_summary(rows: list[_StoredRow]) -> dict[str, Any]:
    valid = [row for row in rows if row.observation is not None and not row.duplicate]
    known = [row.observation for row in valid if row.observation and row.observation.cost_status == "known"]
    partial = [row.observation for row in valid if row.observation and row.observation.cost_status == "partial"]
    unknown_count = len(valid) - len(known) - len(partial)
    all_known = len(valid) == len(known)
    numeric_costs = [obs.cost_usd for obs in known + partial if obs.cost_usd is not None]
    return {
        "input_rows_total": len(rows),
        "rows_in_denominator": len(valid),
        "rows_known": len(known),
        "rows_partial": len(partial),
        "rows_unknown": unknown_count,
        "known_and_partial_sum_usd": sum(numeric_costs) if numeric_costs else None,
        "partial_sum_is_lower_bound": bool(partial),
        "total_usd": sum(obs.cost_usd or 0.0 for obs in known) if all_known and valid else None,
        "total_is_unknown": (not all_known) if valid else None,
    }


def _pair_side_public(observation: AgentObservation | None) -> dict[str, Any] | None:
    if observation is None:
        return None
    return {
        "status": observation.status,
        "latency_s": observation.reported_latency_s,
        "cost_usd": observation.cost_usd,
        "cost_status": observation.cost_status,
        "tokens": observation.tokens,
        "error_type": observation.error_type,
        "answer_type": type(observation.answer).__name__ if observation.status == ANSWERED else None,
        "answer_length": _safe_len(observation.answer) if observation.status == ANSWERED else None,
    }


def _tasks_equivalent(left: Any, right: Any) -> bool:
    # Python considers True == 1, including inside nested lists and dicts.
    return json.dumps(left, sort_keys=True) == json.dumps(right, sort_keys=True)


def _ordered_union(left: Mapping[str, Any], right: Mapping[str, Any]) -> list[str]:
    out: list[str] = []
    seen: set[str] = set()
    for mapping in (left, right):
        for key in mapping:
            if key not in seen:
                seen.add(key)
                out.append(key)
    return out


async def compare_jsonl(
    normal_path: str | Path,
    compass_path: str | Path,
    *,
    judge: Callable[[JudgeInput], Any] | None = None,
    case_id_field: str = "case_id",
    answer_equivalence: Callable[[Any, Any], bool] = default_answer_equivalence,
) -> dict[str, Any]:
    """Compare paired local normal/Compass JSONL rows without invoking agents.

    Missing counterparts, duplicate case IDs and invalid rows are rejected as
    comparison pairs but remain visible in every total and rate denominator.
    Raw input answers are used only in memory for equality/judgement and are not
    copied to the returned report.
    """

    if not callable(answer_equivalence):
        raise ShadowInputError("answer_equivalence must be callable")
    if judge is not None and not callable(judge):
        raise ShadowInputError("judge must be callable when provided")

    normal_rows = read_jsonl_observations(normal_path, case_id_field=case_id_field)
    compass_rows = read_jsonl_observations(compass_path, case_id_field=case_id_field)
    normal_by_case, normal_duplicate_cases, normal_duplicate_rows = _index_rows(normal_rows)
    compass_by_case, compass_duplicate_cases, compass_duplicate_rows = _index_rows(compass_rows)

    pair_details: list[dict[str, Any]] = []
    outcome_counts: Counter[str] = Counter()
    judge_verdicts: Counter[str] = Counter({key: 0 for key in sorted(VALID_WHO_WAS_RIGHT)})
    judge_statuses: Counter[str] = Counter()
    valid_pairs = 0
    missing_pairs = 0
    invalid_pairs = 0

    for case_id in _ordered_union(normal_by_case, compass_by_case):
        normal_row = normal_by_case.get(case_id)
        compass_row = compass_by_case.get(case_id)
        normal_missing = normal_row is None
        compass_missing = compass_row is None
        normal_invalid = normal_row is not None and not normal_row.usable
        compass_invalid = compass_row is not None and not compass_row.usable
        normal_has_task = normal_row is not None and normal_row.task is not _MISSING
        compass_has_task = compass_row is not None and compass_row.task is not _MISSING
        task_mismatch = bool(
            normal_has_task
            and compass_has_task
            and not _tasks_equivalent(normal_row.task, compass_row.task)
        )
        pair_task = normal_row.task if normal_has_task else (compass_row.task if compass_has_task else None)

        judgement = _not_applicable_judgement()
        answers_agree = None
        behavior_agrees = None
        if normal_missing or compass_missing:
            relationship = MISSING_NORMAL if normal_missing else MISSING_COMPASS
            missing_pairs += 1
        elif normal_invalid or compass_invalid:
            if normal_invalid and compass_invalid:
                relationship = INVALID_BOTH
            elif normal_invalid:
                relationship = INVALID_NORMAL
            else:
                relationship = INVALID_COMPASS
            invalid_pairs += 1
        elif task_mismatch:
            relationship = INVALID_PAIR
            invalid_pairs += 1
        else:
            assert normal_row is not None and compass_row is not None
            assert normal_row.observation is not None and compass_row.observation is not None
            relationship, answers_agree = await relationship_for(
                normal_row.observation,
                compass_row.observation,
                answer_equivalence,
            )
            if relationship == INVALID_PAIR:
                invalid_pairs += 1
            else:
                valid_pairs += 1
            if relationship in {AGREEMENT, BOTH_ABSTAINED}:
                behavior_agrees = True
            elif relationship in JUDGEABLE_RELATIONSHIPS:
                behavior_agrees = False
            if relationship in JUDGEABLE_RELATIONSHIPS:
                judgement = await _judge_disagreement(
                    judge,
                    JudgeInput(
                        case_id=case_id,
                        task=pair_task,
                        relationship=relationship,
                        normal_status=normal_row.observation.status,
                        compass_status=compass_row.observation.status,
                        normal_answer=normal_row.observation.answer,
                        compass_answer=compass_row.observation.answer,
                    ),
                )

        pair_error = "task_mismatch" if task_mismatch else None
        if relationship == INVALID_PAIR and not task_mismatch:
            pair_error = "comparison_failed"
        outcome_counts[relationship] += 1
        judge_statuses[judgement["status"]] += 1
        verdict = judgement.get("who_was_right")
        if judgement["status"] != "not_applicable" and isinstance(verdict, str) and verdict in VALID_WHO_WAS_RIGHT:
            judge_verdicts[verdict] += 1
        pair_details.append(
            {
                "case_id": case_id,
                "relationship": relationship,
                "answers_agree": answers_agree,
                "behavior_agrees": behavior_agrees,
                "normal": _pair_side_public(normal_row.observation if normal_row and normal_row.usable else None),
                "compass": _pair_side_public(compass_row.observation if compass_row and compass_row.usable else None),
                "rejected": {
                    "normal": bool(normal_missing or normal_invalid),
                    "compass": bool(compass_missing or compass_invalid),
                    "pair": pair_error is not None,
                    "reason": {
                        "pair": pair_error,
                        "normal": "missing" if normal_missing else (normal_row.invalid_code if normal_invalid and normal_row else None),
                        "compass": "missing" if compass_missing else (compass_row.invalid_code if compass_invalid and compass_row else None),
                    },
                },
                "judge": judgement,
            }
        )

    total_pairs = len(pair_details)
    agreement_count = outcome_counts[AGREEMENT]
    disagreement_count = sum(outcome_counts[key] for key in JUDGEABLE_RELATIONSHIPS)
    error_pair_count = outcome_counts[BOTH_ERRORS] + outcome_counts[NORMAL_ERROR] + outcome_counts[COMPASS_ERROR]
    abstention_pair_count = (
        outcome_counts[BOTH_ABSTAINED] + outcome_counts[NORMAL_ABSTAINED] + outcome_counts[COMPASS_ABSTAINED]
    )
    rejected_pairs = missing_pairs + invalid_pairs
    comparable_pairs = valid_pairs - error_pair_count
    unpaired_invalid_normal = sum(1 for row in normal_rows if row.case_id is None)
    unpaired_invalid_compass = sum(1 for row in compass_rows if row.case_id is None)

    outcomes = {
        key: outcome_counts[key]
        for key in (
            AGREEMENT,
            DISAGREEMENT,
            BOTH_ABSTAINED,
            NORMAL_ABSTAINED,
            COMPASS_ABSTAINED,
            BOTH_ERRORS,
            NORMAL_ERROR,
            COMPASS_ERROR,
            MISSING_NORMAL,
            MISSING_COMPASS,
            INVALID_NORMAL,
            INVALID_COMPASS,
            INVALID_BOTH,
            INVALID_PAIR,
        )
    }
    return {
        "schema": COMPARE_SCHEMA_VERSION,
        "inputs": {
            "normal": {
                **_side_file_summary(normal_rows),
                "duplicate_case_ids": normal_duplicate_cases,
                "rows_in_duplicate_case_ids": normal_duplicate_rows,
                "invalid_rows_without_pairable_case_id": unpaired_invalid_normal,
            },
            "compass": {
                **_side_file_summary(compass_rows),
                "duplicate_case_ids": compass_duplicate_cases,
                "rows_in_duplicate_case_ids": compass_duplicate_rows,
                "invalid_rows_without_pairable_case_id": unpaired_invalid_compass,
            },
        },
        "pairs": {
            "total": total_pairs,
            "valid": valid_pairs,
            "comparable": comparable_pairs,
            "rejected": rejected_pairs,
            "missing": missing_pairs,
            "invalid": invalid_pairs,
        },
        "outcomes": outcomes,
        "rates": {
            "agreement_among_valid_pairs": _fraction(agreement_count, valid_pairs),
            "agreement_among_comparable_pairs": _fraction(agreement_count, comparable_pairs),
            "agreement_among_all_pairs": _fraction(agreement_count, total_pairs),
            "disagreement_among_valid_pairs": _fraction(disagreement_count, valid_pairs),
            "disagreement_among_comparable_pairs": _fraction(disagreement_count, comparable_pairs),
            "disagreement_among_all_pairs": _fraction(disagreement_count, total_pairs),
            "abstention_pairs_among_valid_pairs": _fraction(abstention_pair_count, valid_pairs),
            "error_pairs_among_valid_pairs": _fraction(error_pair_count, valid_pairs),
            "rejected_pairs_among_all_pairs": _fraction(rejected_pairs, total_pairs),
        },
        "judge": {
            "applicable_disagreements": disagreement_count,
            "statuses": {key: judge_statuses[key] for key in ("ok", "missing", "error", "invalid", "not_applicable")},
            "who_was_right": {key: judge_verdicts[key] for key in ("normal", "compass", "both", "neither", "unknown")},
        },
        "latency_s": {
            "normal": _latency_summary(normal_rows),
            "compass": _latency_summary(compass_rows),
        },
        "cost_usd": {
            "normal": _cost_summary(normal_rows),
            "compass": _cost_summary(compass_rows),
        },
        "pair_details": pair_details,
    }


def load_judge(spec: str) -> Callable[[JudgeInput], Any]:
    """Load ``module:function`` (or a dotted function attribute) as a judge callable."""

    module_name, separator, attribute = spec.partition(":")
    if not separator or not module_name or not attribute:
        raise ShadowInputError("judge must use the form module:function")
    try:
        obj: Any = importlib.import_module(module_name)
        for part in attribute.split("."):
            obj = getattr(obj, part)
    except (ImportError, AttributeError) as exc:
        raise ShadowInputError(f"cannot load judge {spec!r}: {exc}") from exc
    if not callable(obj):
        raise ShadowInputError(f"judge {spec!r} is not callable")
    return obj


def build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    subparsers = parser.add_subparsers(dest="command", required=True)
    compare = subparsers.add_parser("compare", help="compare paired local JSONL records without agents")
    compare.add_argument("--normal", type=Path, required=True, help="normal-agent JSONL path")
    compare.add_argument("--compass", type=Path, required=True, help="Compass JSONL path")
    compare.add_argument("--output", type=Path, help="write sanitized comparison JSON here instead of stdout")
    compare.add_argument("--case-id-field", default="case_id", help="opaque case ID field in both files")
    compare.add_argument("--judge", help="optional independent judge as module:function")
    compare.add_argument(
        "--strict",
        action="store_true",
        help="exit 2 when any row or pair is missing, duplicated or invalid",
    )
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_arg_parser()
    args = parser.parse_args(argv)
    if args.command != "compare":
        parser.error("a command is required")
    try:
        judge = load_judge(args.judge) if args.judge else None
        report = asyncio.run(
            compare_jsonl(
                args.normal,
                args.compass,
                judge=judge,
                case_id_field=args.case_id_field,
            )
        )
    except (PairwiseInputError, ShadowInputError) as exc:
        print(f"compass-shadow compare: {exc}", file=sys.stderr)
        return 2

    text = json.dumps(report, ensure_ascii=False, indent=2) + "\n"
    if args.output:
        try:
            args.output.write_text(text, encoding="utf-8")
        except OSError as exc:
            print(f"compass-shadow compare: cannot write {args.output}: {exc}", file=sys.stderr)
            return 2
    else:
        print(text, end="")

    if args.strict:
        rejected = int(report["pairs"]["rejected"])
        invalid_rows = int(report["inputs"]["normal"]["rows_invalid"]) + int(report["inputs"]["compass"]["rows_invalid"])
        if rejected or invalid_rows:
            return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
