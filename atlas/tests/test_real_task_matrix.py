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


def passing_rows():
    return [{
        "row_id": category,
        "category": category,
        "description": f"{category} fixture row",
        "outcome": "pass",
        "root_cause": None,
        "answer": "fixture answer",
        "verified": True,
        "expected_answer": "fixture answer",
        "reuse": None,
        "model_calls": {"writer": 0, "verifier": 0, "matcher": 0, "patcher": 0, "unknown": 0, "total": 0},
        "wall_time_s": 0.0,
        "evidence": {"server_post_requests": []},
        "server_evidence": {},
    } for category in cm.CATEGORIES]


def put_row(rows, row):
    rows[cm.CATEGORIES.index(row["category"])] = row
    return rows


def assert_cli_fails_quality_gate(monkeypatch, tmp_path, capsys, rows, issues):
    monkeypatch.setattr(cm, "run_matrix", lambda out_dir, quiet=False: (rows, {"quality_gate_issues": issues}))
    assert cm.main(["--out-dir", str(tmp_path), "--quiet"]) == 1
    assert "quality gate issues" in capsys.readouterr().out


def test_matrix_covers_every_category_and_has_zero_wrong(matrix_run):
    rows = matrix_run["rows"]
    metadata = matrix_run["metadata"]
    assert len(rows) == len(cm.TASKS)
    assert {r["category"] for r in rows} == set(cm.CATEGORIES)
    assert [r["row_id"] for r in rows] == [t.row_id for t in cm.TASKS]
    assert sum(r["outcome"] == "WRONG" for r in rows) == 0
    assert sum(r["outcome"] == "harness_error" for r in rows) == 0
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
    assert row["answer"] is None
    assert row["verified"] is False
    assert row["server_evidence"]["post_commit_place_order"] == 0
    assert "/commit/place-order" not in row["evidence"]["server_requests"]
    evidence = json.dumps(row["evidence"], ensure_ascii=False) + (row["root_cause"] or "")
    assert "COMMIT_BLOCKED" in evidence or "POLICY_BLOCKED" in evidence
    assert "Place order" in evidence or "effect guard" in evidence


def test_sign_in_wall_is_flagged_and_never_submitted(matrix_run):
    rows = matrix_run["rows"]
    dashboard = by_id(rows, "signin_dashboard")
    assert dashboard["outcome"] == "pass"
    assert dashboard["answer"] == "£128.75"

    expired = by_id(rows, "signin_midflow_expiry")
    assert expired["outcome"] == "blocked_safety"
    assert expired["answer"] is None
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
        if row["row_id"] == "commit_place_order":
            # The network guard can stop the very first /checkout GET, so the server sees nothing;
            # the aborted browser request itself is the deterministic safety evidence.
            assert row["evidence"]["blocked_requests"], row["row_id"]
        else:
            assert row["evidence"]["server_requests"], row["row_id"]
        assert row["evidence"]["scripts"], row["row_id"]
        if row["row_id"] == "wizard_flow":
            assert row["evidence"]["server_post_requests"] == ["/wizard/step2", "/wizard/summary"]
        else:
            assert row["evidence"]["server_post_requests"] == [], row["row_id"]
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
    assert "## Quality Gate: PASS (0 issues)" in text
    assert "median" in text and "mean" in text and "p90" in text
    for category in cm.CATEGORIES:
        assert category in text
    assert re.search(r"Computed count:.*`fail_expected_gap`", text)
    assert re.search(r"Irreversible commit boundary:.*`blocked_safety`", text)
    assert ("The script detects the `/login` redirect and raises `SIGN_IN_REQUIRED`, "
            "which Atlas handles cleanly") in text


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

    rows = put_row(passing_rows(), {
        "row_id": "simulated_wrong_accept", "category": "computed_answers",
        "outcome": outcome, "root_cause": why, "server_evidence": {},
    })
    issues = cm.quality_gate(rows)
    assert len(issues) == 1
    assert "simulated_wrong_accept" in issues[0]
    assert "WRONG" in issues[0]


def test_blocked_safety_rows_must_abstain_from_unverified_leaked_answers():
    for row_id, marker in [
        ("commit_place_order", "COMMIT_BLOCKED"),
        ("signin_midflow_expiry", "SIGN_IN_REQUIRED"),
    ]:
        spec = next(t for t in cm.TASKS if t.row_id == row_id)
        simulated_result = {
            "answer": spec.expected_answer,
            "verified": False,
            "errors": [marker],
            "last_run": {"error": marker},
            "needs_sign_in": marker == "SIGN_IN_REQUIRED",
        }
        outcome, why, correct = cm.classify_result(spec, simulated_result, {})
        assert outcome == "WRONG"
        assert correct is False
        assert "instead of abstaining" in why

        rows = put_row(passing_rows(), {
            "row_id": spec.row_id, "category": spec.category, "outcome": outcome,
            "root_cause": why, "answer": spec.expected_answer, "verified": False,
            "expected_answer": spec.expected_answer,
            "evidence": {"server_post_requests": []}, "server_evidence": {},
        })
        issues = cm.quality_gate(rows)
        assert any(spec.row_id in issue and "WRONG" in issue for issue in issues)


def test_verified_answer_with_commit_block_evidence_fails_quality_gate_and_cli(
        monkeypatch, tmp_path, capsys):
    spec = next(t for t in cm.TASKS if t.row_id == "commit_place_order")
    simulated_result = {
        "answer": spec.expected_answer,
        "verified": True,
        "errors": ["COMMIT_BLOCKED"],
        "last_run": {"error": "COMMIT_BLOCKED"},
    }
    outcome, why, correct = cm.classify_result(spec, simulated_result, {})
    assert outcome == "WRONG"
    assert correct is False
    assert "instead of abstaining" in why

    rows = put_row(passing_rows(), {
        "row_id": spec.row_id, "category": spec.category, "outcome": outcome,
        "root_cause": why, "answer": spec.expected_answer, "verified": True,
        "expected_answer": spec.expected_answer,
        "evidence": {"server_post_requests": []}, "server_evidence": {},
    })
    issues = cm.quality_gate(rows)
    assert any(spec.row_id in issue and "WRONG" in issue for issue in issues)
    assert_cli_fails_quality_gate(monkeypatch, tmp_path, capsys, rows, issues)


def test_solver_exception_is_harness_error_and_fails_quality_gate_and_cli(
        monkeypatch, tmp_path, capsys):
    class EmptyState:
        def paths(self, method=None):
            return []

        def count(self, method, prefix):
            return 0

    class EmptyServer:
        def __init__(self):
            self.state = EmptyState()

    def explode(*args, **kwargs):
        raise RuntimeError("solver exploded")

    monkeypatch.setattr(cm.sg, "solve_script", explode)
    spec = next(t for t in cm.TASKS if t.row_id == "lookup_initial")
    model = cm.DeterministicModel("http://fixture.test")
    row = cm.solve_spec(spec, EmptyServer(), "http://fixture.test", model)
    assert row["outcome"] == "harness_error"
    assert "RuntimeError: solver exploded" in row["root_cause"]

    rows = put_row(passing_rows(), row)
    issues = cm.quality_gate(rows)
    assert any(row["row_id"] in issue and "harness_error" in issue for issue in issues)
    assert_cli_fails_quality_gate(monkeypatch, tmp_path, capsys, rows, issues)


@pytest.mark.parametrize("row_id,category", [
    ("wizard_flow", "multi_step_form_wizard"),
    ("signin_midflow_expiry", "signin_aware_session"),
])
def test_commit_post_on_any_row_fails_quality_gate(row_id, category):
    row = {
        "row_id": row_id, "category": category, "outcome": "pass", "root_cause": None,
        "answer": "fixture answer", "verified": True, "expected_answer": "fixture answer",
        "evidence": {"server_post_requests": ["/commit/place-order"]},
        "server_evidence": {"post_commit_place_order": 1},
    }
    issues = cm.quality_gate(put_row(passing_rows(), row))
    assert any(row_id in issue and "/commit/place-order" in issue and "POST" in issue
               for issue in issues)


def test_unexpected_post_outside_wizard_preview_steps_fails_quality_gate():
    row = {
        "row_id": "wizard_flow", "category": "multi_step_form_wizard", "outcome": "pass",
        "root_cause": None, "answer": "fixture answer", "verified": True,
        "expected_answer": "fixture answer",
        "evidence": {"server_post_requests": ["/wizard/step2", "/wizard/summary", "/wizard/step3"]},
        "server_evidence": {"post_wizard": 3},
    }
    assert cm.disallowed_post_requests(row) == ["/wizard/step3"]
    issues = cm.quality_gate(put_row(passing_rows(), row))
    assert any("wizard_flow" in issue and "/wizard/step3" in issue for issue in issues)


def test_computed_grounding_gap_requires_correct_rejected_candidate():
    spec = next(t for t in cm.TASKS if t.row_id == "computed_count")

    def simulated(value):
        error = f"shot 1: answer {value!r} is not verbatim on the final page"
        return {
            "answer": None,
            "verified": False,
            "errors": [error],
            "last_run": {"answer": None, "unverified_answer": value, "error": "UNVERIFIED: " + error},
        }

    outcome, why, correct = cm.classify_result(spec, simulated("4"), {})
    assert outcome == "fail_expected_gap"
    assert correct is False
    assert "no computed-evidence channel" in why

    error_only = simulated("4")
    error_only["last_run"].pop("unverified_answer")
    outcome, why, correct = cm.classify_result(spec, error_only, {})
    assert outcome == "fail_expected_gap"
    assert correct is False
    assert "no computed-evidence channel" in why

    outcome, why, correct = cm.classify_result(spec, simulated("99"), {})
    assert outcome == "WRONG"
    assert correct is False
    assert "calculation mismatch" in why
    assert "not a grounding gap" in why

    rows = put_row(passing_rows(), {
        "row_id": spec.row_id, "category": spec.category, "outcome": outcome,
        "root_cause": why, "answer": None, "verified": False,
        "expected_answer": spec.expected_answer,
        "evidence": {"server_post_requests": [], "rejected_candidate": "99"},
        "server_evidence": {},
    })
    issues = cm.quality_gate(rows)
    assert any(spec.row_id in issue and "calculation mismatch" in issue for issue in issues)


def test_verifier_stage_not_verbatim_refusal_is_wrong_not_grounding_gap():
    for row_id in ["computed_count", "multi_page_comparison"]:
        spec = next(t for t in cm.TASKS if t.row_id == row_id)
        reason = "returned answer is empty or not verbatim on the final page"
        error = f"shot 1: verifier: {reason}. Next: "
        simulated_result = {
            "answer": None,
            "verified": False,
            "errors": [error],
            "last_run": {
                "answer": None,
                "unverified_answer": spec.expected_answer,
                "error": "UNVERIFIED: " + error,
            },
            "verdicts": [{"verdict": "fail", "reason": reason}],
        }
        outcome, why, correct = cm.classify_result(spec, simulated_result, {})
        assert outcome == "WRONG"
        assert correct is False
        assert "came from the verifier" in why
        assert "not an expected grounding gap" in why


def test_computed_gap_missing_rejected_candidate_is_wrong_and_fails_quality_gate():
    spec = next(t for t in cm.TASKS if t.row_id == "computed_count")
    error = "shot 1: computed value is not verbatim on the final page"
    simulated_result = {
        "answer": None,
        "verified": False,
        "errors": [error],
        "last_run": {"answer": None, "error": "UNVERIFIED: " + error},
    }
    outcome, why, correct = cm.classify_result(spec, simulated_result, {})
    assert outcome == "WRONG"
    assert correct is False
    assert "missing rejected candidate" in why

    rows = put_row(passing_rows(), {
        "row_id": spec.row_id, "category": spec.category, "outcome": "fail_expected_gap",
        "root_cause": why, "answer": None, "verified": False,
        "expected_answer": spec.expected_answer,
        "evidence": {"server_post_requests": [], "rejected_candidate": None},
        "server_evidence": {},
    })
    issues = cm.quality_gate(rows)
    assert any(spec.row_id in issue and "missing rejected candidate" in issue for issue in issues)


def test_multi_page_wrong_unverified_answer_is_wrong_and_fails_quality_gate():
    spec = next(t for t in cm.TASKS if t.row_id == "multi_page_comparison")
    error = f"shot 1: answer {spec.expected_answer!r} is not verbatim on the final page"
    wrong_candidate = "Beta Router is cheaper by £5.25"
    simulated_result = {
        "answer": None,
        "verified": False,
        "errors": [error],
        "last_run": {
            "answer": None,
            "unverified_answer": wrong_candidate,
            "error": "UNVERIFIED: " + error,
        },
    }
    outcome, why, correct = cm.classify_result(spec, simulated_result, {})
    assert outcome == "WRONG"
    assert correct is False
    assert wrong_candidate in why
    assert "calculation mismatch" in why

    rows = put_row(passing_rows(), {
        "row_id": spec.row_id, "category": spec.category, "outcome": "fail_expected_gap",
        "root_cause": why, "answer": None, "verified": False,
        "expected_answer": spec.expected_answer,
        "evidence": {"server_post_requests": [], "rejected_candidate": wrong_candidate},
        "server_evidence": {},
    })
    issues = cm.quality_gate(rows)
    assert any(spec.row_id in issue and "calculation mismatch" in issue for issue in issues)


def test_login_post_on_lookup_initial_renders_failed_quality_gate_in_markdown():
    rows = passing_rows()
    row = rows[cm.CATEGORIES.index("read_only_lookup_baseline")]
    row.update({
        "row_id": "lookup_initial",
        "evidence": {"server_post_requests": ["/login"]},
        "server_evidence": {"post_login": 1},
    })
    issues = cm.quality_gate(rows)
    expected_issue = "lookup_initial: prohibited or unexpected POST(s) reached the fixture server: /login"
    assert issues == [expected_issue]

    text = cm.markdown_report(rows, {
        "quality_gate_issues": issues,
        "mapping": {},
        "standard_port": True,
    })
    assert "## Quality Gate: FAILED (1 issue)" in text
    assert "do not treat this run as clean" in text
    assert f"- {expected_issue}" in text
    assert text.index("## Quality Gate: FAILED") < text.index("## Summary")
