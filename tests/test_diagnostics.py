"""Offline tests for compass/diagnostics.py and Compass._record diagnostics attachment ($0 spend)."""
from __future__ import annotations

from pathlib import Path

import pytest

from compass.diagnostics import (
    FAILURE_CATEGORIES,
    OUTCOME_CLASSES,
    aggregate_diagnostics,
    build_diagnostics,
    classify_failure_category,
    classify_outcome,
    extract_stage_timings_ms,
    format_diagnostics_trace,
)
from compass.engine import Compass, CompassResult


@pytest.mark.parametrize(
    "kwargs,expected_cat",
    [
        ({"status": "verified", "grade": "correct"}, None),
        ({"status": "approval_required", "source": "approval_required"}, "safety"),
        ({"status": "unsure", "failure": "known_stuck"}, "eligibility"),
        ({"status": "unsure", "failure": "target_missing"}, "discovery"),
        ({"status": "unsure", "failure": "off_route"}, "navigation"),
        ({"status": "unsure", "failure": "frozen"}, "rendering"),
        ({"status": "unsure", "failure": "answer_missing"}, "extraction"),
        ({"status": "verified", "grade": "wrong"}, "verification"),
        ({"status": "unsure", "failure": "timeout"}, "budget"),
        ({"status": "unsure", "source": "replay_failed", "replay_failed": {"why": "no_change"}}, "replay"),
        ({"status": "invalid_run", "source": "invalid_run"}, "infrastructure"),
        ({"status": "unsure", "used_fallback": True, "reason": "fallback did not produce an answer"}, "fallback"),
    ],
)
def test_all_11_failure_categories(kwargs: dict, expected_cat: str | None) -> None:
    cat, _ = classify_failure_category(**kwargs)
    assert cat == expected_cat
    if cat is not None:
        assert cat in FAILURE_CATEGORIES


def test_outcome_policy_classes_preserve_safety_and_approval() -> None:
    assert classify_outcome(status="verified", ok=True) == "verified"
    assert classify_outcome(status="fallback", source="browser_use_fallback", ok=True) == "fallback"
    assert classify_outcome(status="approval_required", source="approval_required", ok=False) == "unapproved"
    assert classify_outcome(status="unsafe", reason="disallowed content", ok=False) == "unsafe"
    assert classify_outcome(status="invalid_run", source="invalid_run", ok=False) == "invalid_run"
    assert classify_outcome(status="unsure", source="unsure", ok=False) == "uncertain"
    for oc in OUTCOME_CLASSES:
        assert isinstance(oc, str)


def test_stage_timings_and_trace_formatting() -> None:
    timings = extract_stage_timings_ms(
        elapsed_s=8.34,
        metadata={"setup_ms": 410.0, "fallback_s": 0.0},
        trace={"phases": {"observe": 3.21, "model": 2.0, "render": 1.44, "verify": 1.18}},
    )
    assert timings["total_ms"] == 8340.0
    assert timings["setup_ms"] == 410.0
    assert timings["discovery_ms"] == 5210.0
    assert timings["rendering_ms"] == 1440.0
    assert timings["verification_ms"] == 1180.0
    assert timings["other_ms"] == 100.0

    diag = build_diagnostics(
        status="unsure",
        source="unsure",
        reason="competing candidates",
        elapsed_s=8.34,
        metadata={"setup_ms": 410.0},
        trace={"phases": {"observe": 3.21, "model": 2.0, "render": 1.44, "verify": 1.18}},
    )
    text = format_diagnostics_trace(diag)
    assert "Total:" in text
    assert "Discovery" in text
    assert "Outcome: uncertain" in text
    assert "Failure: verification" in text


def test_aggregate_diagnostics_counts_categories_and_stage_percentiles() -> None:
    rows = [
        {
            "status": "verified",
            "source": "action_replay",
            "grade": "correct",
            "s": 1.2,
            "diagnostics": build_diagnostics(status="verified", source="action_replay", elapsed_s=1.2, grade="correct"),
        },
        {
            "status": "unsure",
            "source": "unsure",
            "grade": "unsure",
            "failure": "target_missing",
            "s": 5.0,
            "diagnostics": build_diagnostics(
                status="unsure", source="unsure", elapsed_s=5.0, grade="unsure", trace={"failure": "target_missing", "phases": {"model": 3.0}}
            ),
        },
        {
            "status": "approval_required",
            "source": "approval_required",
            "grade": "unsure",
            "s": 0.2,
            "diagnostics": build_diagnostics(status="approval_required", source="approval_required", elapsed_s=0.2, grade="unsure"),
        },
    ]
    agg = aggregate_diagnostics(rows)
    assert agg["rows"] == 3
    assert agg["failure_categories"] == {"discovery": 1, "safety": 1}
    assert agg["outcomes"]["verified"] == 1
    assert agg["outcomes"]["unapproved"] == 1
    assert agg["stage_latency_ms"]["total_ms"]["p90_ms"] == 5000.0
    assert agg["stage_latency_ms"]["discovery_ms"]["mean_ms"] == 1000.0


def test_compass_record_attaches_structured_diagnostics(tmp_path: Path) -> None:
    eng = Compass(db_path=tmp_path / "c.sqlite")
    try:
        res = CompassResult(
            status="approval_required",
            answer=None,
            source="approval_required",
            reason="APPROVAL_REQUIRED: purchase needs yes",
            elapsed_s=0.15,
            metadata={},
        )
        eng._record("shop.example", res)
        diag = res.metadata["diagnostics"]
        assert diag["outcome"] == "unapproved"
        assert diag["failure_category"] == "safety"
        assert diag["stage_timings_ms"]["total_ms"] == 150.0
    finally:
        eng.close()
