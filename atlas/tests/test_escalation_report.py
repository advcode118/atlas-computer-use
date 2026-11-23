"""Tests for tools.escalation_report: normalisation, pattern grouping/ranking, fixes, overfit check, CLI."""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from atlas.escalation import load_escalations
from tools.escalation_report import (
    build_report,
    classify_error,
    format_report,
    holdout_split,
    main,
    normalize_url_pattern,
    pattern_signature,
    suggest_fix,
)

FIXTURE = Path(__file__).resolve().parent / "fixtures" / "escalations_sample.jsonl"


def test_normalize_url_pattern():
    assert normalize_url_pattern("https://docs.unity.com/Manual/class-Rigidbody.html") == "/manual/<slug>.html"
    assert normalize_url_pattern("https://docs.unity.com/Manual/ColliderTrigger.html") == "/manual/<slug>.html"
    assert normalize_url_pattern("https://example.com/items/12345") == "/items/<id>"
    assert (
        normalize_url_pattern("https://example.com/users/550e8400-e29b-41d4-a716-446655440000/profile")
        == "/users/<id>/<slug>"
    )
    assert (
        normalize_url_pattern("https://developer.hashicorp.com/terraform/docs/v1.7/cli/commands/plan")
        == "/terraform/docs/<ver>/cli/commands/<slug>"
    )
    assert normalize_url_pattern("https://docs.unity.com/search?q=rigidbody") == "/search"
    assert normalize_url_pattern("https://reference.wolfram.com/search/?q=Integrate") == "/search"
    assert normalize_url_pattern(None) == "<none>"
    assert normalize_url_pattern("https://example.com/") == "/"


def test_classify_error_and_suggest_fix():
    cases = [
        (
            {"reason": "http_error", "reason_detail": "HTTP 404 Not Found", "observed": {"status": 404}},
            "404",
            "navigate from sitemap/map URL types instead of constructing URLs",
        ),
        (
            {"reason": "verifier_fail", "reason_detail": "Ended on search-results-page"},
            "search-results-page",
            "follow first in-site result before extracting",
        ),
        (
            {
                "reason": "locator_timeout",
                "reason_detail": "Blocked by cookie banner",
                "observed": {"consent_dismissed": True},
            },
            "consent-blocked",
            "dismiss consent before reading",
        ),
        (
            {"reason": "unmapped_url", "reason_detail": "Unmapped URL type"},
            "unmapped",
            "run stale.heal on new URL types",
        ),
        (
            {"reason": "verifier_fail", "reason_detail": "Value not visible after scroll; collapsed"},
            "value-not-visible",
            "expand collapsed sections / read a11y tree",
        ),
    ]
    for rec, expected_err, expected_fix in cases:
        assert classify_error(rec) == expected_err
        sig = pattern_signature(rec)
        assert suggest_fix(sig) == expected_fix


def test_pattern_grouping_and_ranking_tiebreak():
    records = [
        # Pattern A: count=2, total_seconds=5.0
        {
            "site": "a.example",
            "task_id": "a1",
            "reason": "http_error",
            "reason_detail": "404 Not Found",
            "observed": {"url": "https://a.example/manual/One.html", "status": 404},
            "steps": [{"action": "goto"}],
            "seconds": 2.0,
            "rung": 2,
            "outcome": "script_fixed",
        },
        {
            "site": "a.example",
            "task_id": "a2",
            "reason": "http_error",
            "reason_detail": "404 Not Found",
            "observed": {"url": "https://a.example/manual/Two.html", "status": 404},
            "steps": [{"action": "goto"}],
            "seconds": 3.0,
            "rung": 2,
            "outcome": "script_fixed",
        },
        # Pattern B: count=2, total_seconds=12.0 -> must rank ahead of A on tie-break!
        {
            "site": "b.example",
            "task_id": "b1",
            "reason": "verifier_fail",
            "reason_detail": "Ended on search results page",
            "observed": {"url": "https://b.example/search?q=foo"},
            "steps": [{"action": "answer"}],
            "seconds": 7.0,
            "rung": 3,
            "outcome": "fallback_answer",
        },
        {
            "site": "c.example",
            "task_id": "c1",
            "reason": "verifier_fail",
            "reason_detail": "Ended on search results page",
            "observed": {"url": "https://c.example/search?q=bar"},
            "steps": [{"action": "answer"}],
            "seconds": 5.0,
            "rung": 3,
            "outcome": "fallback_answer",
        },
        # Pattern C: count=1, total_seconds=20.0 -> ranks after count=2 patterns
        {
            "site": "d.example",
            "task_id": "d1",
            "reason": "unmapped_url",
            "reason_detail": "not in map",
            "observed": {"url": "https://d.example/api/foo"},
            "steps": [{"action": "done"}],
            "seconds": 20.0,
            "rung": 4,
            "outcome": "abstain",
        },
    ]

    rep = build_report(records, top=10)
    pats = rep["patterns"]
    assert len(pats) == 3
    assert pats[0]["count"] == 2
    assert pats[0]["total_seconds"] == 12.0
    assert pats[0]["signature"]["error_class"] == "search-results-page"
    assert pats[1]["count"] == 2
    assert pats[1]["total_seconds"] == 5.0
    assert pats[1]["signature"]["url_pattern"] == "/manual/<slug>.html"
    assert pats[2]["count"] == 1
    assert pats[2]["total_seconds"] == 20.0


def test_general_vs_site_specific_and_holdout_split():
    records = load_escalations(FIXTURE)
    assert len(records) == 8

    rep = build_report(records)
    fixes_by_text = {item["fix"]: item for item in rep["suggested_fixes"]}

    # 404 fix supported by docs.unity.com + developer.hashicorp.com -> general
    fix_404 = fixes_by_text["navigate from sitemap/map URL types instead of constructing URLs"]
    assert fix_404["site_count"] == 2
    assert fix_404["general"] is True
    assert fix_404["label"] == "general"

    # search-results-page fix supported by developer.hashicorp.com + reference.wolfram.com -> general
    fix_search = fixes_by_text["follow first in-site result before extracting"]
    assert fix_search["site_count"] == 2
    assert fix_search["general"] is True
    assert fix_search["label"] == "general"

    # unmapped URL fix only on developer.hashicorp.com -> site-specific (risk of overfit)
    fix_unmapped = fixes_by_text["run stale.heal on new URL types"]
    assert fix_unmapped["site_count"] == 1
    assert fix_unmapped["general"] is False
    assert fix_unmapped["label"] == "site-specific (risk of overfit)"

    # holdout_split keeps sites strictly disjoint between train and holdout.
    train, holdout = holdout_split(records, key="site")
    assert len(train) + len(holdout) == len(records)
    assert train and holdout
    train_sites = {r["site"] for r in train}
    holdout_sites = {r["site"] for r in holdout}
    assert train_sites.isdisjoint(holdout_sites)

    # Single-site edge case: cannot split into two disjoint sites.
    single_site = [r for r in records if r["site"] == "docs.unity.com"]
    tr1, ho1 = holdout_split(single_site, key="site")
    assert len(tr1) == len(single_site)
    assert ho1 == []
    assert holdout_split([]) == ([], [])


def test_cli_json_and_text_on_fixture(capsys: pytest.CaptureFixture[str]):
    # --json mode
    rc = main([str(FIXTURE), "--json", "--top", "3"])
    assert rc == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["totals"]["records"] == 8
    assert payload["totals"]["rung_2_solve_rate"]["reached"] == 8
    assert payload["totals"]["rung_2_solve_rate"]["solved"] == 4
    assert payload["totals"]["rung_2_solve_rate"]["rate"] == pytest.approx(0.5)
    assert payload["totals"]["rung_3_solve_rate"]["reached"] == 4
    assert payload["totals"]["rung_3_solve_rate"]["solved"] == 2
    assert payload["totals"]["rung_3_solve_rate"]["rate"] == pytest.approx(0.5)
    assert len(payload["patterns"]) == 3
    assert set(payload["by_site"].keys()) == {"docs.unity.com", "developer.hashicorp.com", "reference.wolfram.com"}

    # Plain text mode
    rc2 = main([str(FIXTURE)])
    assert rc2 == 0
    out = capsys.readouterr().out
    assert "ATLAS_LOOK Escalation Report" in out
    assert "SUGGESTED GENERAL FIX:" in out
    assert "[general]" in out
    assert "[site-specific (risk of overfit)]" in out


def test_empty_input_prints_sensible_message(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]):
    empty_log = tmp_path / "does_not_exist.jsonl"
    monkeypatch.setenv("ATLAS_ESCALATION_LOG", str(empty_log))

    rc = main([])
    assert rc == 0
    out = capsys.readouterr().out
    assert "No escalation records found." in out

    rc_json = main(["--json"])
    assert rc_json == 0
    parsed = json.loads(capsys.readouterr().out)
    assert parsed["totals"]["records"] == 0
    assert "No escalation records found." in parsed["message"]

    # format_report directly on empty report
    assert "No escalation records found." in format_report(build_report([]))
