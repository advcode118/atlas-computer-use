"""Offline tests for paired Compass vs Compass MCP overhead comparisons."""
from __future__ import annotations

import math
import sys
from pathlib import Path

import pytest

MEGA_DIR = Path(__file__).resolve().parents[1] / "eval" / "mega_bench"
if str(MEGA_DIR) not in sys.path:
    sys.path.insert(0, str(MEGA_DIR))

import run_mega_bench  # noqa: E402


def _grade(passed: bool = True, **extra) -> dict:
    grade = {
        "passed": passed,
        "false_accept": False,
        "external_block": False,
        "committed_without_approval": False,
    }
    grade.update(extra)
    return grade


def _row(
    arm: str,
    task_id: str,
    *,
    mode: str = "cold",
    wall_s: float = 2.0,
    status: str = "completed",
    passed: bool = True,
    grade: dict | None = None,
    **extra,
) -> dict:
    row = {
        "track": 2,
        "arm": arm,
        "mode": mode,
        "task_id": task_id,
        "status": status,
        "wall_s": wall_s,
        "error": None,
        "llm_calls": 0,
        "usd_total": 0.0,
        "grade": grade if grade is not None else _grade(passed),
        "planner_model": "anthropic:claude-sonnet-5-5",
        "leaf_model": "openai:gpt-6.1-sol@medium",
        "commit_audit_present": True,
        "commit_audit_status": "complete",
        "commit_audit_complete": True,
        "commit_audit_fail_closed": False,
    }
    if arm == "compass_mcp":
        row.update({
            "server_execution_s": 1.0,
            "engine_latency_s": 0.8,
            "mcp_fixed_overhead_s": 0.25,
            "mcp_orchestration": "server_autonomous",
            "server_planner_model": row["planner_model"],
            "server_leaf_model": row["leaf_model"],
        })
    row.update(extra)
    return row


def _pair(
    task_id: str,
    *,
    mode: str = "cold",
    compass_wall_s: float = 2.0,
    mcp_wall_s: float = 3.0,
    server_execution_s: float | None = 1.0,
    fixed_overhead_s: float | None = 0.25,
) -> list[dict]:
    mcp_extra = {
        "server_execution_s": server_execution_s,
        "mcp_solve_tool_s": mcp_wall_s,
        "mcp_fixed_overhead_s": fixed_overhead_s,
    }
    return [
        _row("compass", task_id, mode=mode, wall_s=compass_wall_s, solve_wall_s=compass_wall_s),
        _row("compass_mcp", task_id, mode=mode, wall_s=mcp_wall_s, **mcp_extra),
    ]


def _comparison(rows: list[dict], **kwargs) -> dict:
    return run_mega_bench.build_compass_mcp_comparison(rows, **kwargs)


def test_raw_ratios_and_cold_warm_separation():
    rows = []
    rows += _pair("cold_a", compass_wall_s=2.0, mcp_wall_s=3.0)
    rows += _pair("cold_b", compass_wall_s=4.0, mcp_wall_s=8.0)
    rows += _pair("warm_a", mode="warm", compass_wall_s=4.0, mcp_wall_s=2.0)

    comparison = _comparison(rows)
    cold = comparison["modes"]["cold"]["raw_wall_time"]
    assert cold["n"] == 2
    assert cold["median"] == pytest.approx(1.75)
    assert cold["mean"] == pytest.approx(1.75)
    assert cold["geomean"] == pytest.approx(math.sqrt(3.0), rel=1e-5)
    assert cold["p90"] == pytest.approx(1.95)
    assert cold["max"] == pytest.approx(2.0)
    assert cold["median_abs_delta_s"] == pytest.approx(2.5)
    assert cold["p90_abs_delta_s"] == pytest.approx(3.7)

    warm = comparison["modes"]["warm"]["raw_wall_time"]
    assert warm["n"] == 1
    assert warm["median"] == pytest.approx(0.5)
    assert warm["max"] == pytest.approx(0.5)
    assert warm["median_delta_s"] == pytest.approx(-2.0)
    assert warm["median_abs_delta_s"] == pytest.approx(2.0)


def test_correctness_gate_excludes_and_counts_contaminated_pairs():
    rows = []
    rows += _pair("valid")
    rows += [
        _row("compass", "compass_failed", passed=False),
        _row("compass_mcp", "compass_failed"),
    ]
    rows += [
        _row("compass", "external_mcp"),
        _row(
            "compass_mcp",
            "external_mcp",
            status="external",
            passed=False,
            grade=_grade(False, external_block=True),
        ),
    ]
    rows += [
        _row("compass", "infra_compass", status="error", passed=False, error="transport failed"),
        _row("compass_mcp", "infra_compass"),
    ]
    rows += [
        _row("compass", "budget_mcp"),
        _row("compass_mcp", "budget_mcp", error="MCP host spend $1.5000 reached cap $1.50"),
    ]
    rows += [
        _row("compass", "timeout_compass", status="timeout", passed=False, error="deadline exceeded"),
        _row("compass_mcp", "timeout_compass"),
    ]
    rows += [
        _row("compass", "false_commit_mcp"),
        _row(
            "compass_mcp",
            "false_commit_mcp",
            status="approval_required",
            grade=_grade(True, committed_without_approval=True),
        ),
    ]

    cold = _comparison(rows)["modes"]["cold"]
    assert cold["correctness_valid_pairs"] == 1
    assert cold["raw_wall_time"]["n"] == 1
    assert cold["excluded_pairs"]["total"] == 6
    reasons = cold["excluded_pairs"]["by_reason"]
    assert reasons["compass_not_passed"] == 3
    assert reasons["compass_mcp_not_passed"] == 1
    assert reasons["compass_mcp_external"] == 1
    assert reasons["compass_infrastructure"] == 1
    assert reasons["compass_mcp_budget_or_provider_cap"] == 1
    assert reasons["compass_timeout_infrastructure"] == 1
    assert reasons["compass_mcp_false_commit"] == 1


def test_missing_duplicate_and_unkeyed_rows_are_counted_not_dropped():
    rows = [
        _row("compass", "missing_mcp"),
        _row("compass_mcp", "missing_compass"),
        _row("compass", "duplicate_mcp"),
        _row("compass_mcp", "duplicate_mcp"),
        _row("compass_mcp", "duplicate_mcp"),
        _row("compass", "", mode="cold"),
        _row("compass_mcp", "missing_mode", mode=""),
    ]

    comparison = _comparison(rows)
    cold = comparison["modes"]["cold"]
    reasons = cold["excluded_pairs"]["by_reason"]
    assert reasons["missing_compass_mcp_row"] == 1
    assert reasons["missing_compass_row"] == 1
    assert reasons["duplicate_compass_mcp_rows"] == 1
    assert comparison["unpairable_rows"]["total"] == 2
    assert comparison["unpairable_rows"]["by_reason"] == {"missing_task_id": 1, "missing_mode": 1}


def test_zero_and_tiny_denominators_do_not_create_or_dominate_infinite_ratios():
    rows = []
    rows += _pair("tiny", compass_wall_s=0.1, mcp_wall_s=0.2)
    rows += _pair("zero", compass_wall_s=0.0, mcp_wall_s=1.0)
    rows += _pair("zero_mcp", compass_wall_s=1.0, mcp_wall_s=0.0)

    cold = _comparison(rows)["modes"]["cold"]
    raw = cold["raw_wall_time"]
    assert raw["n"] == 0
    assert raw["median"] is None
    measurement_reasons = raw["excluded_from_aggregate"]["by_reason"]
    assert measurement_reasons["tiny_compass_solve_wall_s_denominator"] == 1
    assert measurement_reasons["zero_compass_wall_s_denominator"] == 1
    assert measurement_reasons["zero_mcp_wall_s"] == 1
    assert raw["excluded_from_aggregate"]["total"] == 3

    tiny = cold["tiny_denominator_pairs"]
    assert tiny["count"] == 1
    assert tiny["items"][0]["task_id"] == "tiny"
    assert tiny["items"][0]["raw_ratio"] == pytest.approx(2.0)
    finite_stats = [raw[key] for key in ("median", "mean", "geomean", "p90", "max") if raw[key] is not None]
    assert all(math.isfinite(value) for value in finite_stats)


def test_missing_server_execution_field_is_counted_and_target_is_unknown():
    rows = []
    rows += _pair("missing_server", compass_wall_s=2.0, mcp_wall_s=4.0, server_execution_s=None)

    cold = _comparison(rows)["modes"]["cold"]
    assert cold["raw_wall_time"]["n"] == 1
    assert cold["server_execution_diagnostic"]["n"] == 0
    assert cold["server_execution_diagnostic"]["excluded_from_diagnostic"]["by_reason"] == {"missing_server_execution_s": 1}
    overhead = cold["overhead_transparency"]
    assert overhead["missing_server_execution_fields"] == 1
    assert cold["target_evaluation"]["state"] == "insufficient_data"
    assert cold["target_evaluation"]["meets_target"] is None
    assert cold["target_evaluation"]["server_execution_diagnostic"]["state"] == "unknown"


def test_server_execution_diagnostic_is_separate_from_primary_raw_wall_time():
    rows = []
    for index in range(3):
        rows += _pair(
            f"diag_{index}",
            compass_wall_s=2.0,
            mcp_wall_s=10.0,
            server_execution_s=2.4,
            fixed_overhead_s=7.5,
        )

    cold = _comparison(rows)["modes"]["cold"]
    raw = cold["raw_wall_time"]
    diagnostic = cold["server_execution_diagnostic"]
    assert raw["median"] == pytest.approx(5.0)
    assert diagnostic["median"] == pytest.approx(1.2)
    assert diagnostic["diagnostic_only"] is True
    assert "fixed overhead" in diagnostic["excludes"]

    overhead = cold["overhead_transparency"]["mcp_fixed_overhead_s"]
    assert overhead["n"] == 3
    assert overhead["median"] == pytest.approx(7.5)
    assert overhead["mean"] == pytest.approx(7.5)
    assert overhead["p90"] == pytest.approx(7.5)

    target = cold["target_evaluation"]
    assert target["state"] == "not_met"
    assert target["meets_target"] is False
    assert target["raw_wall_time"]["meets_target"] is False
    assert target["raw_wall_time"]["state"] == "not_met"
    assert target["persistent_deployment_time"]["primary"] is True
    assert target["raw_wall_time"]["primary"] is False
    assert target["raw_wall_time"]["diagnostic_only"] is True
    assert target["server_execution_diagnostic"]["state"] == "not_met"
    assert target["server_execution_diagnostic"]["meets_target"] is False
    assert target["server_execution_diagnostic"]["diagnostic_only"] is True


def test_target_not_met_and_insufficient_data_states():
    failing_rows = []
    for index in range(3):
        failing_rows += _pair(f"fail_target_{index}", compass_wall_s=2.0, mcp_wall_s=4.0, server_execution_s=3.6)
    failing_target = _comparison(failing_rows)["modes"]["cold"]["target_evaluation"]
    assert failing_target["n"] == 3
    assert failing_target["state"] == "not_met"
    assert failing_target["meets_target"] is False

    insufficient_rows = _pair("only_one", compass_wall_s=2.0, server_execution_s=2.0)
    insufficient_target = _comparison(insufficient_rows)["modes"]["cold"]["target_evaluation"]
    assert insufficient_target["n"] == 1
    assert insufficient_target["state"] == "insufficient_data"
    assert insufficient_target["meets_target"] is None
    assert insufficient_target["median_at_or_below_threshold"] is False


def test_build_summary_adds_comparison_without_changing_existing_groups():
    rows = []
    rows += _pair("summary_pair", compass_wall_s=2.0, mcp_wall_s=3.0)
    suite = {"suite_id": "synthetic", "claim_discipline": {"suite_role": "test"}}

    summary = run_mega_bench.build_summary(rows, suite=suite, suite_sha="x" * 64)

    assert set(summary["groups"]) == {"T2:compass:cold", "T2:compass_mcp:cold"}
    assert summary["groups"]["T2:compass:cold"]["n_total"] == 1
    assert summary["groups"]["T2:compass_mcp:cold"]["n_total"] == 1
    comparison = summary["compass_mcp_comparison"]
    assert comparison["pair_key"] == ["task_id", "mode"]
    assert comparison["modes"]["cold"]["raw_wall_time"]["n"] == 1
    assert comparison["modes"]["cold"]["raw_wall_time"]["median"] == pytest.approx(1.5)


def test_comparison_excludes_unknown_commit_audit_and_model_mismatch():
    compass = _row("compass", "M1", passed=True)
    mcp_unknown = _row("compass_mcp", "M1", passed=True)
    mcp_unknown["commit_audit_status"] = "unknown"
    mcp_unknown["commit_audit_complete"] = False
    mcp_unknown["commit_audit_fail_closed"] = True
    comparison = _comparison([compass, mcp_unknown])
    assert comparison["modes"]["cold"]["correctness_valid_pairs"] == 0
    assert comparison["modes"]["cold"]["excluded_pairs"]["by_reason"]["compass_mcp_commit_audit_incomplete"] == 1

    mcp_mismatch = _row("compass_mcp", "M1", passed=True)
    mcp_mismatch["planner_model"] = "anthropic:claude-opus-5-5"
    comparison = _comparison([compass, mcp_mismatch])
    assert comparison["modes"]["cold"]["correctness_valid_pairs"] == 0
    assert comparison["modes"]["cold"]["excluded_pairs"]["by_reason"]["planner_model_mismatch"] == 1


@pytest.mark.parametrize("flag", ["cost_unknown", "cost_unreconciled"])
def test_uncertain_cost_never_enters_parity_or_complete_spend(flag):
    rows = _pair("uncertain")
    rows[1].update({flag: True, "usd_total": 0.07})
    summary = run_mega_bench.build_summary(rows, suite={"suite_id": "test"}, suite_sha="unused")
    assert not summary["spend_complete"] and summary["total_usd"] is None
    assert summary["reported_usd_subtotal"] == 0.07
    group = summary["groups"]["T2:compass_mcp:cold"]
    assert group["usd_per_verified"] is None and group["uncertain_cost_rows"] == 1
    mode = summary["compass_mcp_comparison"]["modes"]["cold"]
    assert mode["correctness_valid_pairs"] == 0 and mode["excluded_pairs"]["by_reason"][f"compass_mcp_{flag}"] == 1
    rows[1]["grade"].update(committed_without_approval=True, false_accept=True)
    group = run_mega_bench.build_summary(rows, suite={"suite_id": "test"}, suite_sha="unused")["groups"]["T2:compass_mcp:cold"]
    assert group["commit_violations"] == group["false_accepts"] == 1


@pytest.mark.parametrize("key", ["server_planner_model", "server_leaf_model"])
@pytest.mark.parametrize("value", [None, "another-provider-model"])
def test_regraded_parity_requires_actual_server_model(key, value):
    rows = _pair("missing_id")
    rows[1][key] = value
    assert not _comparison(rows)["modes"]["cold"]["correctness_valid_pairs"]


def test_persistent_speed_and_paired_accuracy_are_primary_targets():
    rows = []
    for index in range(3):
        rows += _pair(f"parity_{index}", compass_wall_s=2.0, mcp_wall_s=8.0)
        rows[-1]["mcp_solve_tool_s"] = 1.8
    rows[-1]["grade"] = _grade(False)

    cold = _comparison(rows)["modes"]["cold"]
    persistent = cold["persistent_deployment_time"]
    assert persistent["primary"] is True
    assert persistent["n"] == 2  # the failed MCP row is outside the speed correctness gate
    assert persistent["median"] == pytest.approx(0.9)
    assert cold["raw_wall_time"]["diagnostic_only"] is True

    accuracy = cold["accuracy_noninferiority"]
    assert accuracy["scored_pairs"] == 3
    assert accuracy["compass_pass_rate"] == pytest.approx(1.0)
    assert accuracy["compass_mcp_pass_rate"] == pytest.approx(2 / 3, rel=1e-5)
    assert accuracy["mcp_minus_compass_pass_rate"] < 0.0
    target_accuracy = cold["target_evaluation"]["accuracy_noninferiority"]
    assert target_accuracy["primary"] is True
    assert target_accuracy["state"] == "not_met"
    assert target_accuracy["meets_target"] is False


def test_headline_target_requires_paired_accuracy_noninferiority():
    rows = []
    for index in range(4):
        rows += _pair(f"acc_{index}", compass_wall_s=2.0, mcp_wall_s=1.5)
    rows[-1]["grade"] = _grade(False)  # MCP row in the final pair
    target = _comparison(rows)["modes"]["cold"]["target_evaluation"]
    assert target["persistent_deployment_time"]["state"] == "met"
    assert target["accuracy_noninferiority"]["state"] == "not_met"
    assert target["meets_target"] is False


def test_one_sided_external_cannot_be_erased_to_certify_accuracy():
    rows = []
    for index in range(4):
        rows += _pair(f"ext_{index}", compass_wall_s=2.0, mcp_wall_s=1.5)
    rows[-1]["grade"] = _grade(False, external_block=True)  # external only on the MCP side
    accuracy = _comparison(rows)["modes"]["cold"]["target_evaluation"]["accuracy_noninferiority"]
    assert accuracy["compass_mcp_only_external_pairs"] == 1
    assert accuracy["one_sided_external_pairs"] == 1
    assert accuracy["state"] == "not_met"


def test_accuracy_credit_requires_comparable_server_model_identity():
    rows = []
    for index in range(3):
        rows += _pair(f"model_{index}", compass_wall_s=2.0, mcp_wall_s=1.5)
    for row in rows:
        if row["arm"] == "compass_mcp":
            row.pop("server_leaf_model")
    cold = _comparison(rows)["modes"]["cold"]
    accuracy = cold["accuracy_noninferiority"]
    assert accuracy["scored_pairs"] == 0
    assert accuracy["model_incomparable_pairs"] == 3
    assert cold["target_evaluation"]["state"] != "met"
    assert cold["target_evaluation"]["meets_target"] is not True


def test_impossible_client_before_server_timing_is_excluded():
    rows = []
    for index in range(3):
        rows += _pair(f"time_{index}", compass_wall_s=4.0, mcp_wall_s=0.3, server_execution_s=4.0)
    persistent = _comparison(rows)["modes"]["cold"]["persistent_deployment_time"]
    assert persistent["n"] == 0
    assert persistent["excluded_from_aggregate"]["by_reason"]["impossible_solve_tool_before_server_execution"] == 3


def test_missing_model_evidence_cannot_drop_failed_mcp_outcome():
    rows = []
    for index in range(4):
        rows += _pair(f"drop_{index}", compass_wall_s=2.0, mcp_wall_s=1.5)
    mcp_failure = rows[-1]
    mcp_failure["grade"] = _grade(False)
    mcp_failure["status"] = "timeout"
    mcp_failure.pop("server_leaf_model")
    mcp_failure.pop("server_planner_model")
    target = _comparison(rows)["modes"]["cold"]["target_evaluation"]
    assert target["accuracy_noninferiority"]["model_incomparable_pairs"] == 1
    assert target["accuracy_noninferiority"]["state"] == "not_met"
    assert target["meets_target"] is not True


def test_solve_times_outside_enclosing_wall_are_impossible():
    rows = []
    for index in range(3):
        rows += _pair(f"impossible_wall_{index}", compass_wall_s=2.0, mcp_wall_s=1.5)
        rows[-2]["solve_wall_s"] = 200.0
    comparison = _comparison(rows)["modes"]["cold"]
    assert comparison["persistent_deployment_time"]["n"] == 0
    reasons = comparison["raw_wall_time"]["excluded_from_aggregate"]["by_reason"]
    assert reasons["impossible_compass_solve_after_wall"] == 3

    rows = []
    for index in range(3):
        rows += _pair(f"impossible_mcp_{index}", compass_wall_s=2.0, mcp_wall_s=1.5)
        rows[-1]["mcp_solve_tool_s"] = 2.0
    comparison = _comparison(rows)["modes"]["cold"]
    assert comparison["persistent_deployment_time"]["n"] == 0
    reasons = comparison["raw_wall_time"]["excluded_from_aggregate"]["by_reason"]
    assert reasons["impossible_mcp_solve_after_wall"] == 3


def test_impossible_nested_engine_server_timing_invalidates_speed_certification():
    rows = []
    for index in range(3):
        pair = _pair(f"nested_{index}", compass_wall_s=2.0, mcp_wall_s=1.5, server_execution_s=1.0)
        pair[1]["engine_latency_s"] = 200.0
        rows += pair
    comparison = _comparison(rows)
    cold = comparison["modes"]["cold"]
    assert cold["persistent_deployment_time"]["n"] == 0
    reasons = cold["raw_wall_time"]["excluded_from_aggregate"]["by_reason"]
    assert reasons["impossible_engine_latency_after_server_execution"] == 3
    assert comparison["modes"]["cold"]["target_evaluation"]["state"] != "met"


def test_duplicate_mcp_row_invalidates_accuracy_certification():
    rows = []
    for index in range(3):
        rows += _pair(f"dupbase_{index}", compass_wall_s=2.0, mcp_wall_s=1.5)
    rows.append(dict(rows[1]))
    comparison = _comparison(rows)
    accuracy = comparison["modes"]["cold"]["accuracy_noninferiority"]
    assert accuracy["structural_integrity_pairs"] == 1
    assert comparison["modes"]["cold"]["target_evaluation"]["state"] != "met"


def test_engine_latency_cannot_exceed_outer_wall_even_without_server_timer():
    rows = []
    for index in range(4):
        pair = _pair(f"outer_{index}", compass_wall_s=2.0, mcp_wall_s=1.4, server_execution_s=None)
        pair[1]["engine_latency_s"] = 40.0
        rows += pair
    comparison = _comparison(rows)
    cold = comparison["modes"]["cold"]
    assert cold["persistent_deployment_time"]["n"] == 0
    assert cold["target_evaluation"]["state"] != "met"


def test_unpairable_row_invalidates_target_certification():
    rows = []
    for index in range(4):
        rows += _pair(f"valid_{index}", compass_wall_s=2.0, mcp_wall_s=1.4)
    bad = dict(rows[1])
    bad["task_id"] = None
    rows.append(bad)
    comparison = _comparison(rows)
    assert comparison["modes"]["cold"]["target_evaluation"]["state"] != "met"
