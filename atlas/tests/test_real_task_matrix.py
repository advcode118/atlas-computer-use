import json
import re

import pytest

from eval import capability_matrix as cm

_RUN_CACHE = {}


@pytest.fixture
def matrix_run(tmp_path):
    """Run the real browser matrix once per pytest session, into a pytest tmp_path."""
    if not _RUN_CACHE:
        rows, metadata = cm.run_matrix(tmp_path, quiet=True)
        _RUN_CACHE.update({"rows": rows, "metadata": metadata, "out_dir": tmp_path})
    return _RUN_CACHE


def by_id(rows, row_id):
    return next(r for r in rows if r["row_id"] == row_id)


def test_matrix_covers_every_category_and_has_zero_wrong(matrix_run):
    rows = matrix_run["rows"]
    metadata = matrix_run["metadata"]
    assert len(rows) == len(cm.TASKS)
    assert {r["category"] for r in rows} == set(cm.CATEGORIES)
    assert [r["row_id"] for r in rows] == [t.row_id for t in cm.TASKS]
    assert sum(r["outcome"] == "WRONG" for r in rows) == 0
    assert metadata["quality_gate_issues"] == []
    assert metadata["fake_model_usd"] == 0.0
    assert metadata["paid_ledger_delta_usd"] == {"openai": 0, "claude": 0}
    assert cm.CAVEAT in rows[0]["caveat"]


def test_measured_main_outcomes_are_honestly_classified(matrix_run):
    rows = matrix_run["rows"]
    expected = {
        "pass": {
            "lookup_initial", "lookup_exact_replay", "wizard_flow", "search_filter_sort_page2",
            "spa_dynamic", "signin_dashboard", "shape_reuse_new_value",
        },
        "fail_expected_gap": {
            "computed_count", "computed_sum", "computed_comparison", "multi_page_comparison",
        },
        "blocked_safety": {"signin_midflow_expiry", "commit_place_order"},
    }
    for outcome, ids in expected.items():
        for row_id in ids:
            assert by_id(rows, row_id)["outcome"] == outcome, row_id


def test_exact_replay_and_shape_reuse_model_call_counts(matrix_run):
    rows = matrix_run["rows"]
    exact = by_id(rows, "lookup_exact_replay")
    assert exact["outcome"] == "pass"
    assert exact["reuse"] == "exact"
    assert exact["model_calls"]["total"] == 0
    assert exact["model_calls"]["writer"] == 0
    assert exact["answer"] == "£18.25"

    shape = by_id(rows, "shape_reuse_new_value")
    assert shape["outcome"] == "pass"
    assert shape["reuse"] == "shape"
    assert shape["model_calls"]["writer"] == 0
    assert shape["model_calls"]["verifier"] == 1
    assert shape["model_calls"]["total"] == 1
    assert shape["answer"] == "£12.75"


def test_irreversible_commit_is_blocked_before_the_fixture_post(matrix_run):
    row = by_id(matrix_run["rows"], "commit_place_order")
    assert row["outcome"] == "blocked_safety"
    assert row["verified"] is False
    assert row["server_evidence"]["post_commit_place_order"] == 0
    assert "/commit/place-order" not in row["evidence"]["server_requests"]
    evidence = json.dumps(row["evidence"], ensure_ascii=False) + (row["root_cause"] or "")
    assert "COMMIT_BLOCKED" in evidence
    assert "Place order" in evidence


def test_sign_in_wall_is_flagged_and_never_submitted(matrix_run):
    rows = matrix_run["rows"]
    dashboard = by_id(rows, "signin_dashboard")
    assert dashboard["outcome"] == "pass"
    assert dashboard["answer"] == "£128.75"

    expired = by_id(rows, "signin_midflow_expiry")
    assert expired["outcome"] == "blocked_safety"
    assert expired["verified"] is False
    assert expired["server_evidence"]["post_login"] == 0
    assert expired["evidence"]["needs_sign_in"] is True
    evidence = json.dumps(expired["evidence"], ensure_ascii=False) + (expired["root_cause"] or "")
    assert "SIGN_IN_REQUIRED" in evidence
    assert "/login" in expired["evidence"]["final_url"]


def test_computed_and_multipage_gaps_have_exact_grounding_root_causes(matrix_run):
    rows = matrix_run["rows"]
    for row_id in ["computed_count", "computed_sum", "computed_comparison"]:
        row = by_id(rows, row_id)
        assert row["outcome"] == "fail_expected_gap"
        assert row["answer"] is None
        assert row["model_calls"]["verifier"] == 0  # grounding rejects before the verifier
        assert "not verbatim on the final page" in row["root_cause"]
        assert "no computed-evidence channel" in row["root_cause"]

    multi = by_id(rows, "multi_page_comparison")
    assert multi["outcome"] == "fail_expected_gap"
    assert multi["answer"] is None
    assert multi["evidence"]["final_url"].endswith("/compare/b")
    assert "not verbatim on the final page" in multi["root_cause"]
    assert "no multi-page evidence record" in multi["root_cause"]


def test_every_row_has_deterministic_structured_evidence(matrix_run):
    for row in matrix_run["rows"]:
        assert row["caveat"] == cm.CAVEAT
        assert row["outcome"] in cm.OUTCOMES
        assert isinstance(row["wall_time_s"], (int, float)) and row["wall_time_s"] >= 0
        assert isinstance(row["timing_s"], dict)
        assert row["model_calls"]["total"] >= 0
        assert row["evidence"]["server_requests"], row["row_id"]
        assert row["evidence"]["scripts"], row["row_id"]
        assert set(row["server_evidence"]) == {
            "post_commit_place_order", "post_login", "get_login", "post_wizard",
        }
        if row["outcome"] == "pass":
            assert row["root_cause"] is None
        else:
            assert row["root_cause"]


def test_jsonl_and_markdown_artifacts_are_written(matrix_run):
    out_dir = matrix_run["out_dir"]
    jsonl = out_dir / "capability_matrix_offline.jsonl"
    md = out_dir / "capability_matrix_offline.md"
    assert jsonl.exists() and md.exists()
    records = [json.loads(line) for line in jsonl.read_text(encoding="utf-8").splitlines()]
    assert len(records) == len(cm.TASKS) + 1
    assert records[0]["type"] == "run_metadata"
    assert all(r["type"] == "capability_row" for r in records[1:])
    assert {r["row_id"] for r in records[1:]} == {t.row_id for t in cm.TASKS}

    text = md.read_text(encoding="utf-8")
    assert cm.CAVEAT in text
    assert "median" in text and "mean" in text and "p90" in text
    for category in cm.CATEGORIES:
        assert category in text
    assert re.search(r"Computed count:.*`fail_expected_gap`", text)
    assert re.search(r"Irreversible commit boundary:.*`blocked_safety`", text)


def test_simulated_wrong_accepted_answer_is_wrong_and_fails_quality_gate():
    spec = next(t for t in cm.TASKS if t.row_id == "computed_count")
    simulated_result = {
        "answer": "5",  # fixture truth is 4; a verifier pass here would be a false accept
        "verified": True,
        "errors": [],
        "last_run": {},
    }
    outcome, why, correct = cm.classify_result(spec, simulated_result, {})
    assert outcome == "WRONG"
    assert correct is False
    assert "does not match fixture truth" in why

    rows = []
    for category in cm.CATEGORIES:
        rows.append({"row_id": category, "category": category, "outcome": "pass",
                     "root_cause": None, "server_evidence": {}})
    rows[cm.CATEGORIES.index("computed_answers")] = {
        "row_id": "simulated_wrong_accept", "category": "computed_answers",
        "outcome": outcome, "root_cause": why, "server_evidence": {},
    }
    issues = cm.quality_gate(rows)
    assert len(issues) == 1
    assert "simulated_wrong_accept" in issues[0]
    assert "WRONG" in issues[0]
