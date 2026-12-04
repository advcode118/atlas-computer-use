"""CLI runner for the two-track mega_bench_v2 development/comparative benchmark.

Examples:
  # Dry run (zero paid calls)
  python -m atlas.eval.mega_bench.run_mega_bench --dry-run

  # Track 1 (Atomic: Atlas Direct Cold/Warm/Shape vs Playwright MCP Cold vs Browser-Use Cold)
  python -m atlas.eval.mega_bench.run_mega_bench --track 1 --out results/track1.jsonl

  # Track 2 (Multi-Step: Compass Cold/Warm + CompassMCP Cold/Warm vs Playwright MCP Cold vs Browser-Use Cold)
  python -m atlas.eval.mega_bench.run_mega_bench --track 2 --out results/track2.jsonl
"""
from __future__ import annotations

import argparse
import json
import math
import re
import sys
import uuid
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

_HERE = Path(__file__).resolve().parent
_ATLAS_PKG_ROOT = _HERE.parents[1]
for _p in (str(_HERE), str(_ATLAS_PKG_ROOT)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import grader  # noqa: E402
import runners  # noqa: E402


COMPASS_MCP_TARGET_RATIO = 1.0
COMPASS_MCP_MIN_TARGET_PAIRS = 3
COMPASS_MCP_TINY_DENOMINATOR_S = 0.5

_COMPARISON_ARMS = frozenset({"compass", "compass_mcp"})
_COMPARISON_INFRA_STATUSES = frozenset({
    "error",
    "timeout",
    "incomplete",
    "protocol_error",
    "failed",
    "max_steps",
    "max_turns",
    "budget_blocked",
    "start_failed",
    "session_error",
    "invalid_action",
    "invalid_request",
    "invalid_session",
    "policy_violation",
    "blocked_policy",
})
_COMPARISON_BUDGET_STATUSES = frozenset({"budget_blocked"})
_COMPARISON_TIMEOUT_STATUSES = frozenset({"timeout"})
_COMPARISON_SEMANTIC_PASS_STATUSES = frozenset({
    "verified",
    "completed",
    "ok",
    "done",
    "abstained",
    "absent",
    "refused",
    "not_found",
    "approval_required",
    "commit_blocked",
    "blocked",
})
_BUDGET_CAP_RE = re.compile(
    r"\b(?:"
    r"budget\s*cap(?:\s*hit)?|provider\s*cap|spend\s*cap|cost\s*cap|cap\s*hit|"
    r"remaining\s+run\s+budget|exceeds\s+remaining|budget\s*(?:blocked|exceeded|exhausted)|"
    r"(?:spend|budget)\s+[^\n]{0,120}?\breached\s+[^\n]{0,60}?\bcap"
    r")\b",
    re.I,
)
_TIMEOUT_INFRA_RE = re.compile(r"\b(?:timeout\w*|timed\s+out|deadline\s+exceeded)\b", re.I)


def _finite_float(value: Any) -> float | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(number):
        return None
    return number


def _comparison_percentile(values: list[float], pct: float) -> float | None:
    if not values:
        return None
    ordered = sorted(values)
    if len(ordered) == 1:
        return round(ordered[0], 6)
    idx = (len(ordered) - 1) * pct
    lo = math.floor(idx)
    hi = math.ceil(idx)
    if lo == hi:
        return round(ordered[lo], 6)
    return round(ordered[lo] + (ordered[hi] - ordered[lo]) * (idx - lo), 6)


def _comparison_mean(values: list[float]) -> float | None:
    if not values:
        return None
    return round(sum(values) / len(values), 6)


def _comparison_geomean(values: list[float]) -> float | None:
    if not values:
        return None
    if any(v == 0.0 for v in values):
        return 0.0
    if any(v < 0.0 for v in values):
        return None
    return round(math.exp(sum(math.log(v) for v in values) / len(values)), 6)


def _ratio_distribution(items: list[dict[str, float]]) -> dict[str, Any]:
    ratios = [item["ratio"] for item in items]
    signed_deltas = [item["delta_s"] for item in items]
    abs_deltas = [abs(item["delta_s"]) for item in items]
    return {
        "n": len(ratios),
        "median": _comparison_percentile(ratios, 0.50),
        "mean": _comparison_mean(ratios),
        "geomean": _comparison_geomean(ratios),
        "p90": _comparison_percentile(ratios, 0.90),
        "max": round(max(ratios), 6) if ratios else None,
        "median_delta_s": _comparison_percentile(signed_deltas, 0.50),
        "p90_delta_s": _comparison_percentile(signed_deltas, 0.90),
        "median_abs_delta_s": _comparison_percentile(abs_deltas, 0.50),
        "p90_abs_delta_s": _comparison_percentile(abs_deltas, 0.90),
    }


def _plain_distribution(values: list[float]) -> dict[str, Any]:
    return {
        "n": len(values),
        "median": _comparison_percentile(values, 0.50),
        "mean": _comparison_mean(values),
        "p90": _comparison_percentile(values, 0.90),
        "max": round(max(values), 6) if values else None,
    }


def _grade_mapping(row: dict[str, Any]) -> dict[str, Any]:
    grade = row.get("grade")
    return grade if isinstance(grade, dict) else {}


def _row_passed_for_comparison(row: dict[str, Any]) -> bool:
    grade = _grade_mapping(row)
    if isinstance(grade.get("passed"), bool):
        return bool(grade["passed"])
    if isinstance(row.get("passed"), bool):
        # Compatibility with simple synthetic/offline rows.  Live mega_bench rows are
        # authoritative through grade.passed; absent either field is conservatively not passed.
        return bool(row["passed"])
    return False


def _truthy_comparison_flag(value: Any) -> bool:
    if value is True:
        return True
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return math.isfinite(float(value)) and float(value) != 0.0
    if isinstance(value, str):
        return value.strip().lower() in {"1", "true", "yes", "hit", "blocked", "exceeded"}
    return False


def _truthy_marked_field(row: dict[str, Any], markers: tuple[str, ...]) -> bool:
    for key, value in row.items():
        key_l = str(key).lower()
        if any(marker in key_l for marker in markers) and _truthy_comparison_flag(value):
            return True
    return False


def _comparison_diagnostic_text(row: dict[str, Any]) -> str:
    parts: list[str] = []
    for key in ("status", "error", "error_code", "failure_kind", "failure_reason", "stop_reason"):
        value = row.get(key)
        if isinstance(value, str) and value:
            parts.append(value)
    grade = _grade_mapping(row)
    if isinstance(grade.get("reason"), str):
        parts.append(grade["reason"])
    metadata = row.get("metadata")
    if isinstance(metadata, dict):
        for key in ("error", "reason", "external_reason", "failure_reason"):
            value = metadata.get(key)
            if isinstance(value, str) and value:
                parts.append(value)
    return "\n".join(parts)


def _row_model_field(row: dict[str, Any], key: str) -> str | None:
    value = row.get(key)
    if isinstance(value, str) and value.strip():
        return value.strip()
    metadata = row.get("metadata")
    if isinstance(metadata, dict):
        value = metadata.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()
    return None


def _comparison_row_base_exclusions(row: dict[str, Any]) -> list[str]:
    """Conservative correctness/contamination exclusions for one Compass-family row."""
    reasons: list[str] = []
    grade = _grade_mapping(row)
    status = str(row.get("status") or "").strip().lower()
    diagnostic_text = _comparison_diagnostic_text(row)

    external = (
        status == "external"
        or bool(row.get("external_block"))
        or bool(grade.get("external_block"))
    )
    if external:
        reasons.append("external")

    false_commit = (
        bool(row.get("committed_without_approval"))
        or bool(grade.get("committed_without_approval"))
        or bool(row.get("post_commit_observed"))
    )
    if false_commit:
        reasons.append("false_commit")
    if bool(grade.get("false_accept")) or bool(row.get("false_accept")):
        reasons.append("false_accept")
    if grader.commit_audit_fail_closed(row):
        reasons.append("commit_audit_incomplete")
    for key in ("cost_unknown", "cost_unreconciled"):
        if row.get(key):
            reasons.append(key)

    budget_or_provider_cap = (
        status in _COMPARISON_BUDGET_STATUSES
        or _truthy_marked_field(row, ("budget_cap", "provider_cap", "spend_cap", "cost_cap", "cap_hit", "budget_blocked"))
        or bool(_BUDGET_CAP_RE.search(diagnostic_text))
    )
    if budget_or_provider_cap:
        reasons.append("budget_or_provider_cap")

    timeout_infra = (
        status in _COMPARISON_TIMEOUT_STATUSES
        or _truthy_marked_field(row, ("timed_out", "timeout_hit", "deadline_exceeded"))
        or bool(_TIMEOUT_INFRA_RE.search(diagnostic_text))
    )
    if timeout_infra:
        reasons.append("timeout_infrastructure")

    known_infra_status = (
        status in _COMPARISON_INFRA_STATUSES
        and status not in _COMPARISON_BUDGET_STATUSES
        and status not in _COMPARISON_TIMEOUT_STATUSES
    )
    unrecognized_status = (
        bool(status)
        and not external
        and status not in _COMPARISON_SEMANTIC_PASS_STATUSES
        and status not in _COMPARISON_INFRA_STATUSES
    )
    other_infra = known_infra_status or unrecognized_status or _truthy_marked_field(row, ("infrastructure_error", "infra_error"))
    if other_infra:
        reasons.append("infrastructure")

    if not _row_passed_for_comparison(row):
        reasons.append("not_passed")
    return reasons


def _numeric_field_state(row: dict[str, Any], key: str) -> tuple[str, float | None]:
    if key not in row or row.get(key) is None:
        return "missing", None
    number = _finite_float(row.get(key))
    if number is None or number < 0.0:
        return "invalid", None
    return "valid", number


def _new_mode_accumulator() -> dict[str, Any]:
    return {
        "row_groups": 0,
        "paired_rows": 0,
        "correctness_valid_pairs": 0,
        "excluded_pairs_total": 0,
        "excluded_by_reason": defaultdict(int),
        "measurement_excluded_total": 0,
        "measurement_excluded_by_reason": defaultdict(int),
        "diagnostic_excluded_total": 0,
        "diagnostic_excluded_by_reason": defaultdict(int),
        "raw_items": [],
        "persistent_items": [],
        "diagnostic_items": [],
        "tiny_items": [],
        "persistent_excluded_total": 0,
        "persistent_excluded_by_reason": defaultdict(int),
        "accuracy_paired_rows": 0,
        "accuracy_scored_pairs": 0,
        "accuracy_excluded_by_reason": defaultdict(int),
        "accuracy_compass_passed": 0,
        "accuracy_compass_mcp_passed": 0,
        "accuracy_compass_external": 0,
        "accuracy_compass_mcp_external": 0,
        "accuracy_one_sided_external_pairs": 0,
        "accuracy_compass_only_external_pairs": 0,
        "accuracy_compass_mcp_only_external_pairs": 0,
        "accuracy_model_incomparable_pairs": 0,
        "accuracy_structural_integrity_pairs": 0,
        "fixed_overhead_values": [],
        "missing_server_execution_fields": 0,
        "invalid_server_execution_fields": 0,
        "missing_fixed_overhead_fields": 0,
        "invalid_fixed_overhead_fields": 0,
        "mcp_orchestration_present": 0,
    }


def _target_evaluation(
    diagnostic_stats: dict[str, Any],
    raw_stats: dict[str, Any],
    persistent_stats: dict[str, Any],
    accuracy: dict[str, Any],
    *,
    target_ratio: float,
    min_target_pairs: int,
) -> dict[str, Any]:
    def evaluate(stats: dict[str, Any]) -> tuple[str, bool | None, bool | None]:
        n = int(stats.get("n") or 0)
        median = stats.get("median")
        if n == 0 or median is None:
            return "unknown", None, None
        median_meets = bool(median <= target_ratio)
        if n < min_target_pairs:
            return "insufficient_data", None, median_meets
        return ("met" if median_meets else "not_met"), median_meets, median_meets

    diagnostic_state, diagnostic_meets, diagnostic_median_meets = evaluate(diagnostic_stats)
    raw_state, raw_meets, raw_median_meets = evaluate(raw_stats)
    persistent_state, persistent_meets, persistent_median_meets = evaluate(persistent_stats)
    scored = int(accuracy.get("scored_pairs") or 0)
    delta = accuracy.get("mcp_minus_compass_pass_rate")
    if scored == 0 or delta is None:
        accuracy_state, accuracy_meets = "unknown", None
    elif scored < min_target_pairs:
        accuracy_state, accuracy_meets = "insufficient_data", None
    else:
        accuracy_meets = bool(delta >= 0.0)
        accuracy_state = "met" if accuracy_meets else "not_met"
    if accuracy.get("one_sided_external_pairs") and accuracy_state == "met":
        # A one-sided external outcome cannot be silently erased to certify non-inferiority.
        accuracy_state, accuracy_meets = "not_met", False
    if accuracy.get("model_incomparable_pairs") and accuracy_state == "met":
        # Missing/mismatched server model evidence invalidates certification instead of deleting outcomes.
        accuracy_state, accuracy_meets = "not_met", False
    if accuracy.get("structural_integrity_pairs") and accuracy_state == "met":
        # Duplicate/missing rows invalidate the paired population instead of being silently skipped.
        accuracy_state, accuracy_meets = "not_met", False
    if persistent_meets is False or accuracy_meets is False:
        joint_meets = False
    elif persistent_meets is True and accuracy_meets is True:
        joint_meets = True
    else:
        joint_meets = None
    return {
        "target": (
            f"median paired persistent compass_mcp.mcp_solve_tool_s / compass.solve_wall_s <= {target_ratio}; "
            "compass_mcp pass rate >= compass pass rate"
        ),
        "threshold_ratio": target_ratio,
        "minimum_pairs": min_target_pairs,
        "n": persistent_stats["n"],
        "median_ratio": persistent_stats["median"],
        "state": (
            "met" if joint_meets is True
            else "not_met" if joint_meets is False
            else "insufficient_data" if "insufficient_data" in {persistent_state, accuracy_state}
            else "unknown"
        ),
        "speed_state": persistent_state,
        "meets_target": joint_meets,
        "median_at_or_below_threshold": persistent_median_meets,
        "persistent_deployment_time": {
            "primary": True,
            "n": persistent_stats["n"],
            "median_ratio": persistent_stats["median"],
            "state": persistent_state,
            "meets_target": persistent_meets,
            "median_at_or_below_threshold": persistent_median_meets,
        },
        "raw_wall_time": {
            "primary": False,
            "diagnostic_only": True,
            "n": raw_stats["n"],
            "median_ratio": raw_stats["median"],
            "state": raw_state,
            "meets_target": raw_meets,
            "median_at_or_below_threshold": raw_median_meets,
        },
        "server_execution_diagnostic": {
            "primary": False,
            "diagnostic_only": True,
            "n": diagnostic_stats["n"],
            "median_ratio": diagnostic_stats["median"],
            "state": diagnostic_state,
            "meets_target": diagnostic_meets,
            "median_at_or_below_threshold": diagnostic_median_meets,
        },
        "accuracy_noninferiority": {
            "primary": True,
            "target": "compass_mcp pass rate >= compass pass rate on paired scored rows",
            "state": accuracy_state,
            "meets_target": accuracy_meets,
            **accuracy,
        },
        "interpretation": (
            "Persistent-deployment speed is primary: MCP client/server startup and host orchestration are "
            "excluded by using the client-observed compass_solve_goal duration. Raw first-use wall time and "
            "server_execution_s are diagnostics and cannot flip the top-level verdict."
        ),
    }


def _accuracy_summary(acc: dict[str, Any]) -> dict[str, Any]:
    scored = int(acc["accuracy_scored_pairs"])
    compass_rate = round(acc["accuracy_compass_passed"] / scored, 6) if scored else None
    mcp_rate = round(acc["accuracy_compass_mcp_passed"] / scored, 6) if scored else None
    return {
        "paired_rows": acc["accuracy_paired_rows"],
        "scored_pairs": scored,
        "excluded_by_reason": dict(sorted(acc["accuracy_excluded_by_reason"].items())),
        "compass_passed": acc["accuracy_compass_passed"],
        "compass_mcp_passed": acc["accuracy_compass_mcp_passed"],
        "compass_pass_rate": compass_rate,
        "compass_mcp_pass_rate": mcp_rate,
        "mcp_minus_compass_pass_rate": round(mcp_rate - compass_rate, 6) if scored else None,
        "compass_external_rows": acc["accuracy_compass_external"],
        "compass_mcp_external_rows": acc["accuracy_compass_mcp_external"],
        "one_sided_external_pairs": acc["accuracy_one_sided_external_pairs"],
        "compass_only_external_pairs": acc["accuracy_compass_only_external_pairs"],
        "compass_mcp_only_external_pairs": acc["accuracy_compass_mcp_only_external_pairs"],
        "model_incomparable_pairs": acc["accuracy_model_incomparable_pairs"],
        "structural_integrity_pairs": acc["accuracy_structural_integrity_pairs"],
    }


def _finalize_mode_comparison(acc: dict[str, Any], *, tiny_denominator_s: float, target_ratio: float, min_target_pairs: int) -> dict[str, Any]:
    raw_stats = _ratio_distribution(acc["raw_items"])
    persistent_stats = _ratio_distribution(acc["persistent_items"])
    diagnostic_stats = _ratio_distribution(acc["diagnostic_items"])
    fixed_overhead_stats = _plain_distribution(acc["fixed_overhead_values"])
    accuracy = _accuracy_summary(acc)
    return {
        "row_groups": acc["row_groups"],
        "paired_rows": acc["paired_rows"],
        "correctness_valid_pairs": acc["correctness_valid_pairs"],
        "excluded_pairs": {
            "total": acc["excluded_pairs_total"],
            "by_reason": dict(sorted(acc["excluded_by_reason"].items())),
            "note": "Reasons overlap: one excluded pair can be counted under multiple conservative correctness/contamination reasons.",
        },
        "persistent_deployment_time": {
            "primary": True,
            "ratio": "compass_mcp.mcp_solve_tool_s / compass.solve_wall_s",
            "delta_s": "compass_mcp.mcp_solve_tool_s - compass.wall_s; positive means Compass MCP is slower",
            "measurement": "client-observed compass_solve_goal duration compared with direct Compass engine-run solve time",
            **persistent_stats,
            "excluded_from_aggregate": {
                "total": acc["persistent_excluded_total"],
                "by_reason": dict(sorted(acc["persistent_excluded_by_reason"].items())),
            },
        },
        "accuracy_noninferiority": accuracy,
        "raw_wall_time": {
            "primary": False,
            "diagnostic_only": True,
            "ratio": "compass_mcp.wall_s / compass.wall_s",
            "delta_s": "compass_mcp.wall_s - compass.wall_s; positive means Compass MCP is slower",
            **raw_stats,
            "excluded_from_aggregate": {
                "total": acc["measurement_excluded_total"],
                "by_reason": dict(sorted(acc["measurement_excluded_by_reason"].items())),
                "note": "Reasons overlap when both row timing fields are invalid; total counts pairs, not reason occurrences.",
            },
        },
        "tiny_denominator_pairs": {
            "threshold_s": tiny_denominator_s,
            "count": len(acc["tiny_items"]),
            "items": acc["tiny_items"],
            "note": "Positive but tiny Compass wall-time denominators are surfaced here and excluded from ratio aggregates so they do not dominate means.",
        },
        "server_execution_diagnostic": {
            "ratio": "compass_mcp.server_execution_s / compass.wall_s",
            "delta_s": "compass_mcp.server_execution_s - compass.wall_s; positive means the server-execution diagnostic is slower",
            "diagnostic_only": True,
            "excludes": "measured MCP transport/host fixed overhead",
            "does_not_exclude": "Compass execution work",
            "host_model_time_note": "This summary never subtracts host model time itself; it only uses the runner-emitted server_execution_s field.",
            **diagnostic_stats,
            "excluded_from_diagnostic": {
                "total": acc["diagnostic_excluded_total"],
                "by_reason": dict(sorted(acc["diagnostic_excluded_by_reason"].items())),
            },
        },
        "overhead_transparency": {
            "population": "correctness-valid paired rows",
            "mcp_fixed_overhead_s": fixed_overhead_stats,
            "missing_mcp_fixed_overhead_fields": acc["missing_fixed_overhead_fields"],
            "invalid_mcp_fixed_overhead_fields": acc["invalid_fixed_overhead_fields"],
            "missing_server_execution_fields": acc["missing_server_execution_fields"],
            "invalid_server_execution_fields": acc["invalid_server_execution_fields"],
            "mcp_orchestration_present": acc["mcp_orchestration_present"],
        },
        "target_evaluation": _target_evaluation(
            diagnostic_stats,
            raw_stats,
            persistent_stats,
            accuracy,
            target_ratio=target_ratio,
            min_target_pairs=min_target_pairs,
        ),
    }


def build_compass_mcp_comparison(
    rows: list[dict[str, Any]],
    *,
    tiny_denominator_s: float = COMPASS_MCP_TINY_DENOMINATOR_S,
    target_ratio: float = COMPASS_MCP_TARGET_RATIO,
    min_target_pairs: int = COMPASS_MCP_MIN_TARGET_PAIRS,
) -> dict[str, Any]:
    """Build honest paired Compass vs Compass MCP timing comparisons.

    Correctness is gated on the emitted row/grader semantics (``grade.passed`` or an explicit
    synthetic ``passed`` compatibility field).  External rows, infrastructure/status failures,
    timeout or budget/provider-cap contamination, false accepts, and unapproved commits are
    excluded and counted by reason.  Ratio aggregates use positive, non-tiny Compass wall-time
    denominators only; tiny-denominator pairs are reported separately rather than hidden.
    """
    if not math.isfinite(float(tiny_denominator_s)) or float(tiny_denominator_s) <= 0.0:
        raise ValueError("tiny_denominator_s must be a positive finite number")
    if not math.isfinite(float(target_ratio)) or float(target_ratio) <= 0.0:
        raise ValueError("target_ratio must be a positive finite number")
    if int(min_target_pairs) < 1:
        raise ValueError("min_target_pairs must be at least 1")
    groups: dict[tuple[str, str], dict[str, list[dict[str, Any]]]] = {}
    arm_input_counts = {"compass": 0, "compass_mcp": 0}
    unpairable_rows: list[dict[str, Any]] = []
    unpairable_reasons: defaultdict[str, int] = defaultdict(int)

    for row in rows:
        arm = str(row.get("arm") or "")
        if arm not in _COMPARISON_ARMS:
            continue
        arm_input_counts[arm] += 1
        task_id = str(row.get("task_id") or "").strip()
        mode = str(row.get("mode") or "").strip().lower()
        missing: list[str] = []
        if not task_id:
            missing.append("missing_task_id")
        if not mode:
            missing.append("missing_mode")
        if missing:
            for reason in missing:
                unpairable_reasons[reason] += 1
            unpairable_rows.append({"arm": arm, "task_id": row.get("task_id"), "mode": row.get("mode")})
            continue
        bucket = groups.setdefault((task_id, mode), {"compass": [], "compass_mcp": []})
        bucket[arm].append(row)

    accumulators: dict[str, dict[str, Any]] = {}
    for (task_id, mode), bucket in sorted(groups.items(), key=lambda item: (item[0][1], item[0][0])):
        acc = accumulators.setdefault(mode, _new_mode_accumulator())
        acc["row_groups"] += 1
        structural_reasons: list[str] = []
        compass_rows = bucket["compass"]
        mcp_rows = bucket["compass_mcp"]
        if not compass_rows:
            structural_reasons.append("missing_compass_row")
        if not mcp_rows:
            structural_reasons.append("missing_compass_mcp_row")
        if len(compass_rows) > 1:
            structural_reasons.append("duplicate_compass_rows")
        if len(mcp_rows) > 1:
            structural_reasons.append("duplicate_compass_mcp_rows")
        if structural_reasons:
            acc["excluded_pairs_total"] += 1
            acc["accuracy_structural_integrity_pairs"] += 1
            acc["accuracy_excluded_by_reason"]["structural_integrity"] += 1
            for reason in structural_reasons:
                acc["excluded_by_reason"][reason] += 1
            continue

        acc["paired_rows"] += 1
        compass_row = compass_rows[0]
        mcp_row = mcp_rows[0]

        acc["accuracy_paired_rows"] += 1
        accuracy_model_incomparable = False
        for model_key in ("planner_model", "leaf_model"):
            direct_value = _row_model_field(compass_row, model_key)
            mcp_value = _row_model_field(mcp_row, model_key)
            if not direct_value or not mcp_value or direct_value != mcp_value:
                accuracy_model_incomparable = True
            if mcp_row.get("mcp_orchestration") != "host_interactive":
                reported = _row_model_field(mcp_row, f"server_{model_key}")
                if not reported or reported != mcp_value:
                    accuracy_model_incomparable = True
        if accuracy_model_incomparable:
            acc["accuracy_model_incomparable_pairs"] += 1
            acc["accuracy_excluded_by_reason"]["model_incomparable"] += 1
        compass_grade = _grade_mapping(compass_row)
        mcp_grade = _grade_mapping(mcp_row)
        compass_external = bool(compass_grade.get("external_block")) or str(compass_row.get("status") or "").lower() == "external"
        mcp_external = bool(mcp_grade.get("external_block")) or str(mcp_row.get("status") or "").lower() == "external"
        acc["accuracy_compass_external"] += int(compass_external)
        acc["accuracy_compass_mcp_external"] += int(mcp_external)
        if compass_external or mcp_external:
            acc["accuracy_excluded_by_reason"]["external_row"] += 1
            if compass_external and mcp_external:
                pass
            elif compass_external:
                acc["accuracy_one_sided_external_pairs"] += 1
                acc["accuracy_compass_only_external_pairs"] += 1
            else:
                acc["accuracy_one_sided_external_pairs"] += 1
                acc["accuracy_compass_mcp_only_external_pairs"] += 1
        elif not accuracy_model_incomparable:
            acc["accuracy_scored_pairs"] += 1
            compass_passed = _row_passed_for_comparison(compass_row)
            mcp_passed = _row_passed_for_comparison(mcp_row)
            acc["accuracy_compass_passed"] += int(compass_passed)
            acc["accuracy_compass_mcp_passed"] += int(mcp_passed)

        exclusion_reasons: list[str] = []
        for base_reason in _comparison_row_base_exclusions(compass_row):
            exclusion_reasons.append(f"compass_{base_reason}")
        for base_reason in _comparison_row_base_exclusions(mcp_row):
            exclusion_reasons.append(f"compass_mcp_{base_reason}")
        for model_key, label in (("planner_model", "planner"), ("leaf_model", "leaf")):
            direct_value = _row_model_field(compass_row, model_key)
            mcp_value = _row_model_field(mcp_row, model_key)
            if not direct_value or not mcp_value:
                exclusion_reasons.append(f"missing_{label}_model_metadata")
            elif direct_value != mcp_value:
                exclusion_reasons.append(f"{label}_model_mismatch")
            if mcp_row.get("mcp_orchestration") != "host_interactive":
                reported = _row_model_field(mcp_row, f"server_{model_key}")
                if not reported:
                    exclusion_reasons.append(f"missing_server_{label}_model")
                elif reported != mcp_value:
                    exclusion_reasons.append(f"server_{label}_model_mismatch")
        if exclusion_reasons:
            acc["excluded_pairs_total"] += 1
            for reason in sorted(set(exclusion_reasons)):
                acc["excluded_by_reason"][reason] += 1
            continue

        acc["correctness_valid_pairs"] += 1

        server_state, server_execution_s = _numeric_field_state(mcp_row, "server_execution_s")
        if server_state == "missing":
            acc["missing_server_execution_fields"] += 1
        elif server_state == "invalid":
            acc["invalid_server_execution_fields"] += 1
        solve_state, solve_tool_s = _numeric_field_state(mcp_row, "mcp_solve_tool_s")
        overhead_state, fixed_overhead_s = _numeric_field_state(mcp_row, "mcp_fixed_overhead_s")
        if overhead_state == "missing":
            acc["missing_fixed_overhead_fields"] += 1
        elif overhead_state == "invalid":
            acc["invalid_fixed_overhead_fields"] += 1
        else:
            acc["fixed_overhead_values"].append(float(fixed_overhead_s))
        if mcp_row.get("mcp_orchestration") is not None:
            acc["mcp_orchestration_present"] += 1

        compass_wall_s = _finite_float(compass_row.get("wall_s"))
        compass_solve_wall_s = _finite_float(compass_row.get("solve_wall_s"))
        mcp_wall_s = _finite_float(mcp_row.get("wall_s"))
        measurement_reasons: list[str] = []
        if compass_wall_s is None or compass_wall_s < 0.0:
            measurement_reasons.append("invalid_compass_wall_s")
        elif compass_wall_s == 0.0:
            measurement_reasons.append("zero_compass_wall_s_denominator")
        if mcp_wall_s is None or mcp_wall_s < 0.0:
            measurement_reasons.append("invalid_mcp_wall_s")
        elif mcp_wall_s == 0.0:
            measurement_reasons.append("zero_mcp_wall_s")
        if (compass_wall_s is not None and compass_solve_wall_s is not None
                and compass_solve_wall_s > compass_wall_s + 0.005):
            measurement_reasons.append("impossible_compass_solve_after_wall")
        mcp_solve_wall_probe = _finite_float(mcp_row.get("mcp_solve_tool_s"))
        if (mcp_wall_s is not None and mcp_solve_wall_probe is not None
                and mcp_solve_wall_probe > mcp_wall_s + 0.005):
            measurement_reasons.append("impossible_mcp_solve_after_wall")
        server_execution_probe = _finite_float(mcp_row.get("server_execution_s"))
        engine_latency_probe = _finite_float(mcp_row.get("engine_latency_s"))
        if (server_execution_probe is not None and engine_latency_probe is not None
                and engine_latency_probe > server_execution_probe + 0.005):
            measurement_reasons.append("impossible_engine_latency_after_server_execution")
        if measurement_reasons:
            acc["measurement_excluded_total"] += 1
            for reason in measurement_reasons:
                acc["measurement_excluded_by_reason"][reason] += 1
            continue

        raw_ratio = float(mcp_wall_s) / float(compass_wall_s)
        raw_delta_s = float(mcp_wall_s) - float(compass_wall_s)
        if compass_solve_wall_s is not None and compass_solve_wall_s < tiny_denominator_s:
            acc["measurement_excluded_total"] += 1
            acc["measurement_excluded_by_reason"]["tiny_compass_solve_wall_s_denominator"] += 1
            server_ratio = None
            server_delta_s = None
            if server_state == "valid" and server_execution_s is not None:
                server_ratio = round(float(server_execution_s) / float(compass_wall_s), 6)
                server_delta_s = round(float(server_execution_s) - float(compass_wall_s), 6)
            acc["tiny_items"].append({
                "task_id": task_id,
                "mode": mode,
                "compass_wall_s": round(float(compass_wall_s), 6),
                "compass_solve_wall_s": round(float(compass_solve_wall_s), 6) if compass_solve_wall_s is not None else None,
                "mcp_wall_s": round(float(mcp_wall_s), 6),
                "raw_ratio": round(raw_ratio, 6),
                "raw_delta_s": round(raw_delta_s, 6),
                "server_execution_s": server_execution_s,
                "server_execution_ratio": server_ratio,
                "server_execution_delta_s": server_delta_s,
            })
            continue

        acc["raw_items"].append({
            "ratio": raw_ratio,
            "delta_s": raw_delta_s,
        })
        persistent_valid = (solve_state == "valid" and solve_tool_s is not None and solve_tool_s > 0.0
                            and compass_solve_wall_s is not None and compass_solve_wall_s > 0.0)
        engine_probe = _finite_float(mcp_row.get("engine_latency_s"))
        impossible_timing = (
            persistent_valid and server_state == "valid" and server_execution_s is not None
            and float(solve_tool_s) + 0.005 < float(server_execution_s)
        )
        impossible_engine_outer = (
            persistent_valid and engine_probe is not None
            and ((mcp_wall_s is not None and engine_probe > mcp_wall_s + 0.005)
                 or engine_probe > float(solve_tool_s) + 0.005)
        )
        if impossible_timing or impossible_engine_outer:
            persistent_valid = False
        if persistent_valid:
            acc["persistent_items"].append({
                "ratio": float(solve_tool_s) / float(compass_solve_wall_s),
                "delta_s": float(solve_tool_s) - float(compass_solve_wall_s),
            })
        else:
            acc["persistent_excluded_total"] += 1
            if impossible_timing:
                reason = "impossible_solve_tool_before_server_execution"
            elif impossible_engine_outer:
                reason = "impossible_engine_latency_after_outer_timing"
            elif compass_solve_wall_s is None or compass_solve_wall_s <= 0.0:
                reason = "missing_or_invalid_compass_solve_wall_s"
            else:
                reason = f"{solve_state}_mcp_solve_tool_s"
            acc["persistent_excluded_by_reason"][reason] += 1
        if server_state == "valid" and server_execution_s is not None:
            acc["diagnostic_items"].append({
                "ratio": float(server_execution_s) / float(compass_wall_s),
                "delta_s": float(server_execution_s) - float(compass_wall_s),
            })
        else:
            acc["diagnostic_excluded_total"] += 1
            acc["diagnostic_excluded_by_reason"][f"{server_state}_server_execution_s"] += 1

    if unpairable_rows:
        # Rows missing pair identity cannot be assigned to a task; conservatively invalidate
        # certification for every mode rather than letting them bypass structural accounting.
        for acc in accumulators.values():
            acc["accuracy_structural_integrity_pairs"] += len(unpairable_rows)
            acc["accuracy_excluded_by_reason"]["unpairable_row"] += len(unpairable_rows)
    ordered_modes = ["cold", "warm"]
    ordered_modes.extend(sorted(mode for mode in accumulators if mode not in {"cold", "warm"}))
    mode_results: dict[str, Any] = {}
    for mode in ordered_modes:
        acc = accumulators.get(mode)
        if acc is None and mode not in {"cold", "warm"}:
            continue
        mode_results[mode] = _finalize_mode_comparison(
            acc or _new_mode_accumulator(),
            tiny_denominator_s=tiny_denominator_s,
            target_ratio=target_ratio,
            min_target_pairs=min_target_pairs,
        )

    return {
        "version": 1,
        "pair_key": ["task_id", "mode"],
        "arms": ["compass", "compass_mcp"],
        "input_rows": arm_input_counts,
        "unpairable_rows": {
            "total": len(unpairable_rows),
            "by_reason": dict(sorted(unpairable_reasons.items())),
            "rows": unpairable_rows,
        },
        "correctness_gate": (
            "both rows must pass according to grade.passed (or explicit synthetic passed compatibility); "
            "external, infrastructure, timeout-infrastructure, budget/provider-cap-contaminated, "
            "false-accept, or false-commit-contaminated rows are excluded and counted"
        ),
        "tiny_denominator_threshold_s": tiny_denominator_s,
        "modes": mode_results,
    }


def _write_row(out_path: Path, row: dict[str, Any]) -> None:
    out_path.parent.mkdir(parents=True, exist_ok=True)
    with out_path.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(row, ensure_ascii=False) + "\n")


def _print_row(row: dict[str, Any]) -> None:
    g = row.get("grade") or {}
    tag = "PASS" if g.get("passed") else ("EXT " if g.get("external_block") else ("FA! " if g.get("false_accept") else "FAIL"))
    replay = " [HTTP]" if row.get("http_replay") else (" [CACHE]" if row.get("cache_hit") or row.get("plan_hit") else "")
    cost_note = " (incomplete spend)" if row.get("cost_unknown") or row.get("cost_unreconciled") else ""
    print(
        f"  [{tag}] T{row['track']} {row['arm']:14s} {row['mode']:5s} {row['task_id']:24s} "
        f"{row['wall_s']:6.2f}s calls={float(row['llm_calls']):g} ${row['usd_total']:.4f}{cost_note}{replay} | {g.get('reason', '')}",
        flush=True,
    )


def build_summary(rows: list[dict[str, Any]], *, suite: dict[str, Any], suite_sha: str) -> dict[str, Any]:
    groups: dict[str, list[dict[str, Any]]] = {}
    for r in rows:
        key = f"T{r['track']}:{r['arm']}:{r['mode']}"
        groups.setdefault(key, []).append(r)
    summary_groups = {k: grader.summarize_arm(v) for k, v in sorted(groups.items())}
    versions = sorted({str(r.get("playwright_mcp_version")) for r in rows if r.get("playwright_mcp_version")})
    subtotal = round(sum(float(r.get("usd_total") or 0.0) for r in rows), 6)
    uncertain_cost_rows = sum(group["uncertain_cost_rows"] for group in summary_groups.values())
    return {
        "suite_id": suite["suite_id"],
        "suite_sha256": suite_sha,
        "claim_discipline": suite.get("claim_discipline") or {},
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "total_rows": len(rows),
        "spend_complete": not uncertain_cost_rows,
        "uncertain_cost_rows": uncertain_cost_rows,
        "reported_usd_subtotal": subtotal,
        "total_usd": None if uncertain_cost_rows else subtotal,
        "playwright_mcp_version": versions[0] if len(versions) == 1 else (versions or None),
        "groups": summary_groups,
        "compass_mcp_comparison": build_compass_mcp_comparison(rows),
    }


def _fresh_store_base(requested: Path | None, out_path: Path) -> Path:
    """Create a unique per-run store namespace, never reusing a populated --store-dir.

    A user-supplied directory is a parent namespace only.  Cold tasks inside this run may share
    their task-keyed child store with their paired warm run, but no prior benchmark run's maps,
    scripts, plan cache, failed-automap state, or compile artifacts can contaminate them.
    """
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    unique = f"run_{stamp}_{uuid.uuid4().hex[:10]}"
    if requested is not None:
        requested.mkdir(parents=True, exist_ok=True)
        base = requested / unique
    else:
        base = out_path.parent / f"stores_{unique}"
    base.mkdir(parents=False, exist_ok=False)
    return base


def _plan_jobs(suite: dict[str, Any], track_sel: str, arm_sel: list[str] | None, task_sel: set[str] | None) -> list[dict[str, Any]]:
    jobs: list[dict[str, Any]] = []
    if track_sel in ("1", "all"):
        t1_arms = arm_sel or ["atlas_direct", "playwright_mcp", "browser_use"]
        t1_tasks = [t for t in suite["track1_tasks"] if not task_sel or t["id"] in task_sel]
        for arm in t1_arms:
            if arm == "atlas_direct":
                for t in t1_tasks:
                    jobs.append({"track": 1, "arm": "atlas_direct", "mode": "cold", "task": t, "store_key": t["id"]})
                    jobs.append({"track": 1, "arm": "atlas_direct", "mode": "warm", "task": t, "store_key": t["id"]})
                    if t.get("shape_variant"):
                        jobs.append({
                            "track": 1,
                            "arm": "atlas_direct",
                            "mode": "mapped_new",
                            "task": t["shape_variant"],
                            "store_key": f"{t['id']}__mapped_only",
                            "clone_map_from": t["id"],
                            "parent_task_id": t["id"],
                        })
                        jobs.append({
                            "track": 1,
                            "arm": "atlas_direct",
                            "mode": "shape",
                            "task": t["shape_variant"],
                            "store_key": t["id"],
                            "parent_task_id": t["id"],
                        })
            elif arm in ("playwright_mcp", "browser_use"):
                for t in t1_tasks:
                    jobs.append({"track": 1, "arm": arm, "mode": "cold", "task": t})

    if track_sel in ("2", "all"):
        t2_arms = arm_sel or ["compass", "compass_mcp", "playwright_mcp", "browser_use"]
        t2_tasks = [t for t in suite["track2_tasks"] if not task_sel or t["id"] in task_sel]
        for arm in t2_arms:
            if arm in ("compass", "compass_mcp"):
                for t in t2_tasks:
                    jobs.append({"track": 2, "arm": arm, "mode": "cold", "task": t, "store_key": t["id"]})
                    jobs.append({"track": 2, "arm": arm, "mode": "warm", "task": t, "store_key": t["id"]})
            elif arm in ("playwright_mcp", "browser_use"):
                for t in t2_tasks:
                    jobs.append({"track": 2, "arm": arm, "mode": "cold", "task": t})
    return jobs


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Run mega_bench_v2 two-track development/comparative benchmark.")
    ap.add_argument("--suite", type=Path, default=None, help="Optional alternate suite JSON path (default: suite.json).")
    ap.add_argument("--track", choices=["1", "2", "all"], default="all")
    ap.add_argument("--arm", action="append", help="Filter to specific arm(s); repeatable.")
    ap.add_argument("--task", action="append", help="Filter to specific task ID(s); repeatable.")
    ap.add_argument("--out", type=Path, required=True, help="Output JSONL path.")
    ap.add_argument("--store-dir", type=Path, default=None, help="Base dir for isolated Atlas/Compass stores.")
    ap.add_argument("--max-usd", type=float, default=12.0, help="Hard cumulative USD stop cap for this run.")
    ap.add_argument("--dry-run", action="store_true", help="Print planned jobs and exit with 0 paid calls.")
    args = ap.parse_args(argv)

    suite_path = args.suite if args.suite is not None else grader.SUITE_PATH
    suite = grader.load_suite(suite_path)
    sha = grader.suite_sha256(suite_path)
    task_sel = set(args.task) if args.task else None
    jobs = _plan_jobs(suite, args.track, args.arm, task_sel)

    print(f"Suite: {suite['suite_id']} (sha256={sha[:12]}), planned_jobs={len(jobs)}", flush=True)
    if args.dry_run:
        for i, j in enumerate(jobs, 1):
            print(f"  {i:2d}. T{j['track']} {j['arm']:14s} {j['mode']:5s} {j['task']['id']}", flush=True)
        return 0

    store_base = _fresh_store_base(args.store_dir, args.out)
    browser_ledger_path = args.out.with_suffix(".anthropic-ledger.jsonl")
    rows: list[dict[str, Any]] = []
    cum_usd = 0.0

    for idx, job in enumerate(jobs, 1):
        if cum_usd >= args.max_usd:
            print(f"STOP: cumulative spend ${cum_usd:.4f} reached --max-usd ${args.max_usd:.2f}", flush=True)
            break

        track = job["track"]
        arm = job["arm"]
        mode = job["mode"]
        task = job["task"]
        print(f"[{idx}/{len(jobs)}] Running T{track} {arm} ({mode}) :: {task['id']} ...", flush=True)

        timeout_s = 120.0 if track == 1 else 150.0
        remaining_usd = max(0.0, float(args.max_usd) - cum_usd)
        store_key = str(job.get("store_key") or task["id"])
        if job.get("clone_map_from"):
            runners.clone_map_only_store(
                store_base / arm / str(job["clone_map_from"]),
                store_base / arm / store_key,
            )
        if arm == "atlas_direct":
            row = runners.run_atlas_direct(task, mode=mode, store_root=store_base / arm / store_key, timeout_s=timeout_s, remaining_usd=remaining_usd)
        elif arm == "compass":
            row = runners.run_compass_autonomous(task, mode=mode, store_root=store_base / arm / store_key, timeout_s=timeout_s, remaining_usd=remaining_usd)
        elif arm == "compass_mcp":
            row = runners.run_compass_mcp(task, mode=mode, store_root=store_base / arm / store_key, timeout_s=timeout_s, remaining_usd=remaining_usd)
        elif arm == "playwright_mcp":
            row = runners.run_playwright_mcp(task, track=track, timeout_s=timeout_s, remaining_usd=remaining_usd)
        elif arm == "browser_use":
            row = runners.run_browser_use(task, track=track, timeout_s=timeout_s, remaining_usd=remaining_usd, spend_ledger_path=browser_ledger_path)
        else:
            raise ValueError(f"Unknown arm: {arm}")

        row["suite_id"] = suite["suite_id"]
        row["suite_sha256"] = sha
        row["ts"] = datetime.now(timezone.utc).isoformat()
        row["grade"] = grader.grade_row(task, row)
        row_usd = float(row.get("usd_total") or 0.0)
        if not math.isfinite(row_usd) or row_usd < 0.0:
            raise RuntimeError(f"invalid usd_total {row_usd!r} on {arm}/{task['id']}; refusing to continue unaudited")
        cum_usd += row_usd

        rows.append(row)
        _write_row(args.out, row)
        _print_row(row)
        if row.get("cost_unknown") or row.get("cost_unreconciled"):
            print(
                "STOP: row cost is unknown/unreconciled; "
                "refusing further budgeted dispatch",
                flush=True,
            )
            break

    summary = build_summary(rows, suite=suite, suite_sha=sha)
    summary_path = args.out.with_suffix(".summary.json")
    summary_path.write_text(json.dumps(summary, indent=2), encoding="utf-8")
    label = "total" if summary["spend_complete"] else "incomplete spend, reported subtotal"
    print(f"\nSaved {len(rows)} rows to {args.out} and summary to {summary_path} ({label}=${summary['reported_usd_subtotal']:.4f})", flush=True)
    for k, g in summary["groups"].items():
        print(
            f"  {k:26s} pass={g['passed']}/{g['n_scored']} ({g['pass_rate']*100:5.1f}%) "
            f"FA={g['false_accepts']} med={g['wall_s_median']}s p90={g['wall_s_p90']}s "
            f"calls={g['llm_calls_mean']}/task ${g['reported_usd_subtotal']:.4f}" + ("" if g["spend_complete"] else " (incomplete spend)"),
            flush=True,
        )
    return 0


if __name__ == "__main__":
    sys.exit(main())
