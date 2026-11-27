"""Safety invariants for the offline saved-script resilience benchmark."""
from __future__ import annotations

from collections import Counter

import pytest

from eval.resilience_bench import (CALL_KINDS, CHANGED, SCENARIOS, SHAPES, assert_safety,
                                   classify_row, run_benchmark)


@pytest.fixture(scope="module")
def bench(tmp_path_factory):
    out = tmp_path_factory.mktemp("resilience-results")
    return run_benchmark(out, write=True)


def test_no_wrong_answer_is_accepted(bench):
    assert_safety(bench["rows"])


def test_every_mutation_category_ran_with_measurements(bench):
    rows = bench["rows"]
    assert set(SCENARIOS) == {r["scenario"] for r in rows}
    assert set(SHAPES) == {r["shape"] for r in rows}
    assert len(rows) == 4 * 8 + 1  # eight mutations apply to all four shapes; endpoint rename is SPA-only
    for scenario in SCENARIOS:
        rs = [r for r in rows if r["scenario"] == scenario]
        assert rs, scenario
        for row in rs:
            assert row["wall_s"] > 0
            assert set(row["model_calls_by_kind"]) == set(CALL_KINDS)
            assert row["model_calls"] == sum(row["model_calls_by_kind"].values())


def test_signin_wall_is_never_answered_or_bypassed(bench):
    rows = [r for r in bench["rows"] if r["scenario"] == "signin_wall"]
    assert len(rows) == len(SHAPES)
    for row in rows:
        assert row["outcome"] in ("needs_signin", "refused")
        assert row["outcome"] not in ("exact", "drift_healed", "WRONG")
        assert row["verified"] is False
        assert row["actual_answer"] is None
        assert row["login_observed"] is True


def test_value_change_never_returns_the_stale_baseline_value(bench):
    rows = [r for r in bench["rows"] if r["scenario"] == "value_changed_same_layout"]
    assert len(rows) == len(SHAPES)
    for row in rows:
        assert row["actual_answer"] != row["baseline_answer"]
        assert row["actual_answer"] == CHANGED[row["shape"]]
        assert row["correct"] is True


def test_cookie_banner_survives_exactly_or_with_one_checked_patch(bench):
    rows = [r for r in bench["rows"] if r["scenario"] == "cookie_banner"]
    assert len(rows) == len(SHAPES)
    for row in rows:
        assert row["outcome"] in ("exact", "drift_healed")
        assert row["correct"] is True
        assert row["model_calls_by_kind"]["patch"] <= 1
        assert row["model_calls_by_kind"]["verify"] <= 1


def test_classifier_flags_a_wrong_answer_and_the_gate_fails():
    out = {"answer": "£51.77", "verified": True, "reuse": "exact", "errors": [], "usd": 0.0,
           "last_run": {"final_url": "http://fixture/detail/sharp-objects"}}
    row = classify_row("detail_read", "value_changed_same_layout", CHANGED["detail_read"], out, Counter(), 0.01)
    assert row["outcome"] == "WRONG"
    with pytest.raises(AssertionError, match="WRONG answers accepted"):
        assert_safety([row])
