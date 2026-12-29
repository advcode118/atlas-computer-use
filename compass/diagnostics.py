"""Structured failure taxonomy and stage-level latency diagnostics for Compass.

Purely observational: never alters verification, routing, or approval behavior.
Maps Compass outcomes, trace phases, and benchmark rows into:
  1. A consistent 11-category failure taxonomy:
     eligibility | discovery | navigation | rendering | extraction |
     verification | safety | budget | replay | infrastructure | fallback
  2. A consistent outcome policy class:
     verified | fallback | uncertain | unapproved | unsafe | invalid_run | error
  3. Stage-level latency breakdown in milliseconds (setup, route, open, discovery,
     rendering, execution, extraction, verification, learn, fallback, other, total),
     using one authoritative source per interval and keeping asynchronous background
     learning (`background_learn_ms`) separate from caller-visible latency.
"""
from __future__ import annotations

import math
import re
import statistics
from typing import Any, Mapping, Sequence

FAILURE_CATEGORIES = (
    "eligibility",
    "discovery",
    "navigation",
    "rendering",
    "extraction",
    "verification",
    "safety",
    "budget",
    "replay",
    "infrastructure",
    "fallback",
)

OUTCOME_CLASSES = (
    "verified",
    "fallback",
    "uncertain",
    "unapproved",
    "unsafe",
    "invalid_run",
    "error",
)

STAGE_KEYS = (
    "setup_ms",
    "route_ms",
    "open_ms",
    "discovery_ms",
    "rendering_ms",
    "execution_ms",
    "extraction_ms",
    "verification_ms",
    "learn_ms",
    "fallback_ms",
    "other_ms",
)

_SAFETY_RE = re.compile(
    r"approval_required|approval|commit|purchase|checkout|delete|personalised|personalized|signed_out|private|unsafe|refus",
    re.I,
)
_BUDGET_RE = re.compile(
    r"timeout|timed out|deadline|budget|cap reached|max_turns|max steps|exhausted",
    re.I,
)
_INFRA_RE = re.compile(
    r"invalid_run|session_lost|browser.*(?:closed|crashed|failed|missing)|authenticationerror|expired_secret_key|"
    r"model_error|external|403|429|50[0234]|captcha|human check|cloudflare|connection refused|about:blank|"
    r"permissionerror|winerror",
    re.I,
)
_RENDER_RE = re.compile(
    r"frozen|stabilis|stabiliz|still loading|waking|booting|render",
    re.I,
)
_NAV_RE = re.compile(
    r"off_route|no_change|open_failed|could not open|404|redirect|navigation|unreachable",
    re.I,
)
_DISCOVERY_RE = re.compile(
    r"target_missing|not found|no matching|candidate|could not find|locate",
    re.I,
)
_EXTRACT_RE = re.compile(
    r"answer_missing|empty answer|no value|extract|parse",
    re.I,
)
_VERIFY_RE = re.compile(
    r"target_ambiguous|ambiguous|value_mismatch|mismatch|misunderstanding|competing|verify|verif",
    re.I,
)
_ELIGIBILITY_RE = re.compile(
    r"unsupported|known_stuck|cannot sign in|use act\(\)|missing start url|not eligible",
    re.I,
)


def classify_outcome(
    *,
    status: str = "",
    source: str = "",
    reason: str = "",
    ok: bool | None = None,
) -> str:
    """Map raw Compass status/source into the unified policy outcome class."""
    st = (status or "").strip().lower()
    src = (source or "").strip().lower()
    rsn = (reason or "").strip().lower()

    if st == "invalid_run" or src == "invalid_run":
        return "invalid_run"
    if st in ("approval_required", "signed_out") or src == "approval_required":
        return "unapproved"
    if st == "unsafe" or "unsafe" in rsn or "disallowed" in rsn:
        return "unsafe"
    if st == "verified" or (ok is True and src != "browser_use_fallback" and st != "fallback"):
        return "verified"
    if st == "fallback" or src == "browser_use_fallback":
        return "fallback" if (ok is not False) else "uncertain"
    if st in ("error", "session_lost"):
        return "error"
    return "uncertain"


def classify_failure_category(
    *,
    status: str = "",
    source: str = "",
    reason: str = "",
    failure: str = "",
    failure_class: str = "",
    grade: str = "",
    used_fallback: bool = False,
    replay_failed: Any = None,
) -> tuple[str | None, str]:
    """Classify why a run failed or abstained into one of the 11 canonical categories.

    Returns ``(category, detail)``. Returns ``(None, "")`` when the run succeeded.
    """
    st = (status or "").strip().lower()
    src = (source or "").strip().lower()
    fail = (failure or "").strip().lower()
    fcls = (failure_class or "").strip().lower()
    grd = (grade or "").strip().lower()
    rsn = (reason or "").strip()

    if grd == "correct":
        return None, ""
    if not grd and st in ("verified", "fallback", "completed"):
        return None, ""

    # 1. Safety / approval boundaries always win (never misclassify safety refusal as uncertainty).
    if st in ("approval_required", "signed_out") or src == "approval_required" or fail == "approval" or fcls == "safety_stop":
        return "safety", fail or st or "approval_required"
    if _SAFETY_RE.search(rsn) and st != "verified":
        return "safety", fail or "safety_policy"

    # 2. Infrastructure failures (invalid_run, browser/session loss, external blocks, model API errors).
    if st in ("invalid_run", "session_lost") or src in ("invalid_run", "session_lost"):
        return "infrastructure", fail or st or src
    if fail in ("external", "model_error") or fcls == "external" or grd == "blocked_external":
        return "infrastructure", fail or fcls or grd
    if _INFRA_RE.search(rsn):
        return "infrastructure", fail or "infrastructure_error"

    # 3. Budget / timeout exhaustion.
    if fail in ("timeout", "budget_exceeded") or _BUDGET_RE.search(rsn):
        return "budget", fail or "budget_exhausted"

    # 4. Eligibility rejections (unsupported request, known_stuck, lookup-with-login).
    if fail == "known_stuck" or _ELIGIBILITY_RE.search(rsn):
        return "eligibility", fail or "unsupported_request"

    # 5. Replay failures (saved route / method no longer valid).
    if src == "replay_failed" or (replay_failed and st not in ("verified", "fallback")):
        why = replay_failed.get("why") if isinstance(replay_failed, Mapping) else ""
        return "replay", str(why or fail or "replay_failed")

    # 6. Verification failures (wrong answer, ambiguous target, mismatch).
    if grd == "wrong" or fcls == "misunderstanding" or fail in ("target_ambiguous", "value_mismatch"):
        return "verification", fail or fcls or "wrong_answer"
    if _VERIFY_RE.search(rsn):
        return "verification", fail or "verification_rejected"

    # 7. Rendering failures (frozen page, stabilization failure).
    if fail == "frozen" or _RENDER_RE.search(rsn):
        return "rendering", fail or "render_not_stabilized"

    # 8. Navigation failures (off_route, no_change, open_failed).
    if fail in ("off_route", "no_change", "open_failed") or _NAV_RE.search(rsn):
        return "navigation", fail or "navigation_failed"

    # 9. Extraction failures (answer_missing, empty extraction).
    if fail == "answer_missing" or _EXTRACT_RE.search(rsn):
        return "extraction", fail or "answer_missing"

    # 10. Discovery failures (target_missing, gave_up locating).
    if fail in ("target_missing", "gave_up") or _DISCOVERY_RE.search(rsn):
        return "discovery", fail or "target_not_located"

    # 11. Fallback failures (fallback ran and failed to recover).
    if used_fallback or src == "browser_use_fallback" or "fallback" in rsn.lower():
        return "fallback", fail or "fallback_failed"

    if fcls in ("first_step", "mid"):
        return "discovery", fail or fcls
    if fcls == "late":
        return "extraction", fail or fcls
    return "discovery", fail or st or "uncertain"


def _ms(val: Any) -> float:
    try:
        x = float(val or 0.0)
    except (TypeError, ValueError):
        return 0.0
    return round(max(0.0, x), 1)


def _pos_float(val: Any) -> float:
    try:
        x = float(val or 0.0)
    except (TypeError, ValueError):
        return 0.0
    return max(0.0, x)


def extract_stage_timings_ms(
    *,
    elapsed_s: float = 0.0,
    metadata: Mapping[str, Any] | None = None,
    trace: Mapping[str, Any] | None = None,
) -> dict[str, float]:
    """Build a consistent stage-level latency breakdown (in ms) using one authoritative source per interval.

    Asynchronous background learning (``metadata["learn_s"]`` when not recorded in synchronous
    ``trace.phases["learn"]``) is reported separately in ``background_learn_ms`` so it never
    distorts caller-visible ``other_ms``.
    """
    meta = metadata or {}
    tr = trace if trace is not None else (meta.get("trace") if isinstance(meta.get("trace"), Mapping) else {})
    phases = tr.get("phases") if isinstance(tr.get("phases"), Mapping) else {}

    total_ms = _ms(elapsed_s * 1000.0)
    if total_ms == 0.0 and "wall_ms" in meta:
        total_ms = _ms(meta.get("wall_ms"))

    setup_ms = _ms(meta.get("setup_ms", 0.0))
    route_ms = _ms(_pos_float(phases.get("route")) * 1000.0)

    # One authoritative source for open latency (prefer trace phase over scalar open_s).
    open_s = _pos_float(phases.get("open"))
    if open_s == 0.0:
        open_s = _pos_float(tr.get("open_s"))
    open_ms = _ms(open_s * 1000.0)

    # Discovery: prefer trace observe+model phases when present; otherwise lookup quick_s + cold_s.
    phase_discovery_s = _pos_float(phases.get("observe")) + _pos_float(phases.get("model"))
    meta_discovery_s = _pos_float(meta.get("quick_s")) + _pos_float(meta.get("cold_s"))
    discovery_ms = _ms((phase_discovery_s if phase_discovery_s > 0.0 else meta_discovery_s) * 1000.0)

    rendering_ms = _ms((_pos_float(phases.get("render")) + _pos_float(phases.get("settle"))) * 1000.0)

    # Execution: prefer trace act+replay phases when present; otherwise lookup replay timings.
    phase_exec_s = _pos_float(phases.get("act")) + _pos_float(phases.get("replay"))
    meta_exec_s = _pos_float(meta.get("exact_replay_s")) + _pos_float(meta.get("skill_replay_s"))
    execution_ms = _ms((phase_exec_s if phase_exec_s > 0.0 else meta_exec_s) * 1000.0)

    extraction_ms = _ms((_pos_float(phases.get("read")) + _pos_float(phases.get("extract"))) * 1000.0)
    verification_ms = _ms(_pos_float(phases.get("verify")) * 1000.0)

    # Synchronous in-request learning (`trace.phases["learn"]`) vs async post-answer background learning (`meta["learn_s"]`).
    sync_learn_s = _pos_float(phases.get("learn"))
    bg_learn_s = _pos_float(meta.get("learn_s")) if sync_learn_s == 0.0 else 0.0
    learn_ms = _ms(sync_learn_s * 1000.0)
    background_learn_ms = _ms(bg_learn_s * 1000.0)

    # One authoritative source for fallback latency (never sum trace.phases["fallback"] and meta["fallback_s"]).
    phase_fb_s = _pos_float(phases.get("fallback"))
    meta_fb_s = _pos_float(meta.get("fallback_s"))
    fallback_ms = _ms((phase_fb_s if phase_fb_s > 0.0 else meta_fb_s) * 1000.0)

    known_sum = (
        setup_ms + route_ms + open_ms + discovery_ms + rendering_ms
        + execution_ms + extraction_ms + verification_ms + learn_ms + fallback_ms
    )
    if total_ms == 0.0 and known_sum > 0.0:
        total_ms = round(known_sum, 1)
    other_ms = round(max(0.0, total_ms - known_sum), 1)

    out = {
        "total_ms": total_ms,
        "setup_ms": setup_ms,
        "route_ms": route_ms,
        "open_ms": open_ms,
        "discovery_ms": discovery_ms,
        "rendering_ms": rendering_ms,
        "execution_ms": execution_ms,
        "extraction_ms": extraction_ms,
        "verification_ms": verification_ms,
        "learn_ms": learn_ms,
        "fallback_ms": fallback_ms,
        "other_ms": other_ms,
    }
    if background_learn_ms > 0.0:
        out["background_learn_ms"] = background_learn_ms
    return out


def build_diagnostics(
    *,
    status: str = "",
    source: str = "",
    reason: str = "",
    elapsed_s: float = 0.0,
    metadata: Mapping[str, Any] | None = None,
    trace: Mapping[str, Any] | None = None,
    grade: str = "",
    ok: bool | None = None,
    existing_stage_timings_ms: Mapping[str, float] | None = None,
) -> dict[str, Any]:
    """Construct the structured ``diagnostics`` dictionary for a CompassResult or benchmark row."""
    meta = metadata or {}
    tr = trace if trace is not None else (meta.get("trace") if isinstance(meta.get("trace"), Mapping) else {})
    used_fallback = bool(meta.get("fallback_triggered")) or source == "browser_use_fallback" or status == "fallback"
    outcome = classify_outcome(status=status, source=source, reason=reason, ok=ok)
    category, detail = classify_failure_category(
        status=status,
        source=source,
        reason=reason,
        failure=str(tr.get("failure") or meta.get("failure") or ""),
        failure_class=str(meta.get("failure_class") or ""),
        grade=grade,
        used_fallback=used_fallback,
        replay_failed=meta.get("replay_failed"),
    )
    if existing_stage_timings_ms is not None:
        stages = dict(existing_stage_timings_ms)
    else:
        stages = extract_stage_timings_ms(elapsed_s=elapsed_s, metadata=meta, trace=tr)
    return {
        "outcome": outcome,
        "failure_category": category,
        "failure_detail": detail,
        "stage_timings_ms": stages,
    }


def regrade_diagnostics(
    existing: Mapping[str, Any] | None,
    *,
    grade: str,
    status: str = "",
    source: str = "",
    reason: str = "",
    metadata: Mapping[str, Any] | None = None,
    trace: Mapping[str, Any] | None = None,
    elapsed_s: float = 0.0,
) -> dict[str, Any]:
    """Update outcome/failure classification with an external grade while preserving measured stage timings."""
    timings = None
    if isinstance(existing, Mapping) and isinstance(existing.get("stage_timings_ms"), Mapping):
        timings = existing["stage_timings_ms"]
    return build_diagnostics(
        status=status,
        source=source,
        reason=reason,
        elapsed_s=elapsed_s,
        metadata=metadata,
        trace=trace,
        grade=grade,
        existing_stage_timings_ms=timings,
    )


def _pct(vals: Sequence[float], p: float) -> float:
    if not vals:
        return 0.0
    s = sorted(vals)
    idx = min(len(s) - 1, max(0, math.ceil(p * len(s)) - 1))
    return round(s[idx], 1)


def aggregate_diagnostics(rows: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    """Aggregate failure categories and stage-level latency stats across benchmark rows."""
    by_category: dict[str, int] = {}
    by_outcome: dict[str, int] = {}
    stage_samples: dict[str, list[float]] = {k: [] for k in ("total_ms", *STAGE_KEYS, "background_learn_ms")}

    for row in rows:
        diag = row.get("diagnostics") if isinstance(row.get("diagnostics"), Mapping) else None
        if diag is None:
            meta = dict(row)
            diag = build_diagnostics(
                status=str(row.get("status") or ""),
                source=str(row.get("source") or ""),
                reason=str(row.get("reason") or row.get("error") or ""),
                elapsed_s=float(row.get("s") or row.get("elapsed_s") or 0.0),
                metadata=meta,
                grade=str(row.get("grade") or ""),
            )
        oc = str(diag.get("outcome") or "uncertain")
        by_outcome[oc] = by_outcome.get(oc, 0) + 1
        cat = diag.get("failure_category")
        if cat:
            by_category[str(cat)] = by_category.get(str(cat), 0) + 1
        timings = diag.get("stage_timings_ms") if isinstance(diag.get("stage_timings_ms"), Mapping) else {}
        for k in stage_samples:
            if k in timings and timings[k] is not None:
                stage_samples[k].append(float(timings[k]))

    stage_summary: dict[str, dict[str, float]] = {}
    for k, vals in stage_samples.items():
        if vals and any(v > 0 for v in vals):
            stage_summary[k] = {
                "mean_ms": round(statistics.mean(vals), 1),
                "median_ms": round(statistics.median(vals), 1),
                "p90_ms": _pct(vals, 0.90),
            }

    return {
        "rows": len(rows),
        "outcomes": dict(sorted(by_outcome.items())),
        "failure_categories": dict(sorted(by_category.items())),
        "stage_latency_ms": stage_summary,
    }


def format_diagnostics_trace(diag: Mapping[str, Any]) -> str:
    """Format a single run's diagnostics as a readable latency & outcome breakdown."""
    timings = diag.get("stage_timings_ms") if isinstance(diag.get("stage_timings_ms"), Mapping) else {}
    total = float(timings.get("total_ms", 0.0))
    lines = [f"Total:                  {total:,.1f}ms"]
    active = [(k, float(timings.get(k, 0.0))) for k in STAGE_KEYS if float(timings.get(k, 0.0)) > 0.0]
    for idx, (k, val) in enumerate(active):
        branch = "└──" if idx == len(active) - 1 else "├──"
        label = k.removesuffix("_ms").replace("_", " ").capitalize()
        lines.append(f"{branch} {label:<18} {val:>8,.1f}ms")
    if float(timings.get("background_learn_ms", 0.0)) > 0.0:
        lines.append(f"Background learn:       {float(timings['background_learn_ms']):,.1f}ms (async, excluded from Total)")
    lines.append(f"Outcome: {diag.get('outcome') or 'unknown'}")
    if diag.get("failure_category"):
        detail = f" ({diag['failure_detail']})" if diag.get("failure_detail") else ""
        lines.append(f"Failure: {diag['failure_category']}{detail}")
    return "\n".join(lines)
