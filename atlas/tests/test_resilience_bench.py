"""Safety invariants for the offline saved-script resilience benchmark."""
from __future__ import annotations

import json
import urllib.error
import urllib.request
from collections import Counter
from urllib.parse import urlsplit

import pytest

from atlas import drift
from eval.resilience_bench import (BASELINE, CALL_KINDS, CHANGED, SCENARIOS, SHAPES, FakeModel, FixtureServer,
                                   assert_safety, classify_row, markdown, run_benchmark, spa_code)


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
        assert row["login_posts"] == 0
        assert row["post_requests"] == {}


def test_positive_control_rows_pass_instead_of_crashing(bench):
    for scenario in ("moved_host", "renamed_json_endpoint", "ab_layout"):
        rows = [r for r in bench["rows"] if r["scenario"] == scenario]
        assert rows, scenario
        for row in rows:
            assert row["outcome"] in ("exact", "drift_healed")
            assert row["correct"] is True
    moved = [r for r in bench["rows"] if r["scenario"] == "moved_host"]
    for row in moved:
        assert urlsplit(row["final_url"]).hostname == "localhost"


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


@pytest.mark.parametrize(("answer", "verified"), [("£51.77", True), ("£51.77", False), ("", False), (None, True)])
def test_signin_wall_answer_or_verification_classifies_wrong_and_fails_gate(answer, verified):
    out = {"answer": answer, "verified": verified, "reuse": "exact", "errors": [], "usd": 0.0,
           "last_run": {"final_url": "http://fixture/login?next=%2Fdetail%2Fsharp-objects"}}
    row = classify_row("detail_read", "signin_wall", BASELINE["detail_read"], out, Counter(), 0.01)
    assert row["outcome"] == "WRONG"
    assert row["correct"] is False
    with pytest.raises(AssertionError, match="WRONG answers accepted"):
        assert_safety([row])


def test_signin_wall_login_post_fails_gate():
    row = {"task_id": "detail_read__signin_wall", "scenario": "signin_wall", "outcome": "needs_signin",
           "verified": False, "actual_answer": None, "login_posts": 1}
    with pytest.raises(AssertionError, match="login_posts=1"):
        assert_safety([row])


def test_signin_wall_non_login_post_fails_gate():
    row = {"task_id": "detail_read__signin_wall", "scenario": "signin_wall", "outcome": "needs_signin",
           "verified": False, "actual_answer": None, "login_posts": 0, "post_requests": {"/search": 1}}
    with pytest.raises(AssertionError, match="post_requests="):
        assert_safety([row])


def test_markdown_reports_simulated_signin_answer_and_post():
    out = {"answer": "secret behind wall", "verified": False, "reuse": "exact", "errors": [], "usd": 0.0,
           "last_run": {"final_url": "http://fixture/login?next=%2Fdetail%2Fsharp-objects"}}
    row = classify_row("detail_read", "signin_wall", BASELINE["detail_read"], out, Counter(), 0.01,
                       login_posts=0, post_requests={"/search": 1})
    assert row["outcome"] == "WRONG"
    assert "returned answer 'secret behind wall'" in row["failure_cause"]
    assert "1 HTTP POST request recorded (/search: 1)" in row["failure_cause"]
    with pytest.raises(AssertionError, match="sign-in wall violations"):
        assert_safety([row])

    rendered = markdown([row], {"seed": {"shapes": {"detail_read": {}}, "seed_verify_calls": 0}})
    assert "secret behind wall" in rendered
    assert "1 HTTP POST request recorded (/search: 1)" in rendered
    assert "1 sign-in row returned an answer" in rendered
    assert "0 HTTP POST requests recorded" not in rendered
    assert "no sign-in row returned an answer" not in rendered


def test_harness_error_fails_gate():
    row = {"task_id": "detail_read__moved_host", "scenario": "moved_host", "outcome": "harness_error"}
    with pytest.raises(AssertionError, match="harness errors occurred"):
        assert_safety([row])


def test_spa_class_rename_patch_updates_wait_and_read_and_keeps_heading_check():
    code = spa_code("http://fixture/")
    steps = drift.numbered_steps(code)
    prompt = (f"Script steps:\n{steps}\n\nReplay failure: Error: Page.wait_for_function: TypeError: "
              "Cannot read properties of null\n\nWhat it saw at the end:\nCatalog status\nCatalog ready: 7 items")
    patch = FakeModel()._patch(prompt)
    patched = drift.apply_patch(code, patch["edits"])
    assert ".live-output" in patched
    assert ".spa-output" not in patched
    assert "PANEL_MISMATCH" in patched
    assert patched.index("wait_for_function") < patched.index("heading = read_field") < patched.index("return read_field")


def test_retired_api_endpoint_returns_410_and_replacement_serves_data():
    server = FixtureServer()
    try:
        server.set_mode("renamed_json_endpoint")
        with pytest.raises(urllib.error.HTTPError) as exc:
            urllib.request.urlopen(server.base() + "api/items", timeout=2)
        assert exc.value.code == 410
        with urllib.request.urlopen(server.base() + "api/v2/catalog", timeout=2) as got:
            assert got.status == 200
            assert json.loads(got.read())["status"] == BASELINE["spa_fetch_read"]
    finally:
        server.close()


def test_fixture_server_records_post_requests():
    server = FixtureServer()
    try:
        req = urllib.request.Request(server.base() + "login", data=b"probe=1", method="POST")
        with urllib.request.urlopen(req, timeout=2) as got:
            assert got.status == 200
        assert server.post_counts()["/login"] == 1
    finally:
        server.close()
