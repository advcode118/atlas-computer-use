"""Offline tests for benchmarks/integrity.py and paired runner validity gates ($0 spend)."""
from __future__ import annotations

import hashlib
import json
from pathlib import Path

import pytest

from benchmarks.actions_v1 import compare as actions_compare
from benchmarks.actions_v1 import run as actions_run
from benchmarks.blind_v1.run_paired import build_report as blind_build_report
from benchmarks.integrity import (
    BLANK_HTML_SHA256S,
    EMPTY_BYTES_SHA256,
    PreflightError,
    classify_row_outcome,
    nearest_rank_percentile,
    preflight_check,
    validate_compass_first_report,
    validate_paired_rows,
    validate_report_file,
)


def _valid_pair_rows(n: int = 4) -> tuple[list[dict], list[dict]]:
    c_rows, b_rows = [], []
    for i in range(n):
        c_rows.append({
            "replicate": 1,
            "id": f"task_{i}",
            "family": f"site_{i % 2}",
            "role": "learn" if i == 0 else "exact",
            "arm": "compass",
            "status": "verified",
            "source": "action_cold" if i == 0 else "action_replay",
            "reused": i > 0,
            "calls": 2 if i == 0 else 0,
            "steps_ok": 2,
            "s": 4.0 if i == 0 else 0.8,
            "usd": 0.01 if i == 0 else 0.0,
            "answer": f"ans_{i}",
            "expected": f"ans_{i}",
            "grade": "correct",
            "evidence_sha256": hashlib.sha256(f"<html>page {i}</html>".encode()).hexdigest(),
        })
        b_rows.append({
            "replicate": 1,
            "id": f"task_{i}",
            "family": f"site_{i % 2}",
            "role": "learn" if i == 0 else "exact",
            "arm": "browser_use",
            "status": "completed",
            "source": "browser_use",
            "reused": False,
            "calls": 5,
            "steps": 4,
            "final_url": f"https://example{i}.test/page",
            "s": 12.0,
            "usd": 0.02,
            "answer": f"ans_{i}",
            "expected": f"ans_{i}",
            "grade": "correct",
            "evidence_sha256": hashlib.sha256(f"<html>bu page {i}</html>".encode()).hexdigest(),
        })
    return c_rows, b_rows


def _clean_repro(label: str = "run") -> dict:
    return {
        "label": label,
        "git_commit": "0" * 40,
        "working_tree_dirty": False,
        "working_tree_fingerprint": "f" * 64,
        "workload_hash": "w" * 64,
        "grader_version": "g" * 64,
    }


def test_valid_paired_run_allows_zero_call_compass_replays() -> None:
    c_rows, b_rows = _valid_pair_rows(4)
    # Without reproducibility metadata: legacy run is valid, but NOT publishable.
    v_legacy = validate_paired_rows(c_rows, b_rows, treatment_arm="compass", baseline_arm="browser_use")
    assert v_legacy["completed"] is True
    assert v_legacy["valid"] is True
    assert v_legacy["publishable"] is False
    assert any("missing reproducibility metadata" in r for r in v_legacy["publishability_reasons"])

    # With clean reproducibility metadata: completed, valid, AND publishable.
    v = validate_paired_rows(
        c_rows, b_rows, treatment_arm="compass", baseline_arm="browser_use", reproducibility=_clean_repro()
    )
    assert v["completed"] is True
    assert v["valid"] is True
    assert v["publishable"] is True
    assert v["matched_pairs"] == 4
    assert v["eligible_pairs"] == 4
    assert v["validity_reasons"] == []
    assert v["arms"]["compass"]["zero_call_rows"] == []
    assert v["arms"]["browser_use"]["zero_call_rows"] == []


def test_empty_dicts_and_missing_call_telemetry_fail_closed() -> None:
    """Finding 2 regression: empty rows and missing baseline call counters must never pass."""
    v_empty = validate_paired_rows([{}], [{}])
    assert v_empty["completed"] is False
    assert v_empty["valid"] is False
    assert v_empty["publishable"] is False

    c_rows, b_rows = _valid_pair_rows(2)
    for r in b_rows:
        r.pop("calls")
    v_missing_calls = validate_paired_rows(c_rows, b_rows)
    assert v_missing_calls["valid"] is False
    assert v_missing_calls["publishable"] is False
    assert any("missing call telemetry" in msg for msg in v_missing_calls["validity_reasons"])


def test_dec15_zero_call_about_blank_identical_evidence_is_rejected() -> None:
    """Reproduces the exact December 15 paired benchmark defect where paired_complete was True."""
    blank_sha = hashlib.sha256(b"<html><head></head><body></body></html>").hexdigest()
    assert blank_sha in BLANK_HTML_SHA256S

    records = []
    for s in range(6):
        for p in ("cold", "warm_reworded", "warm_sibling"):
            task = f"Lookup field on site {s} ({p})"
            records.append({
                "site_id": f"pub_{s}",
                "domain": f"site{s}.example.org",
                "phase": p,
                "task": task,
                "start_url": f"https://site{s}.example.org/docs/",
                "arm": "browser_use",
                "status": "abstained",
                "answer": None,
                "correct": False,
                "wrong": False,
                "landed_url": "about:blank",
                "evidence_sha256": blank_sha,
                "model_calls": 0,
                "steps": 0,
                "wall_ms": 2600.0,
            })
            records.append({
                "site_id": f"pub_{s}",
                "domain": f"site{s}.example.org",
                "phase": p,
                "task": task,
                "start_url": f"https://site{s}.example.org/docs/",
                "arm": "compass_first",
                "status": "abstained",
                "answer": None,
                "correct": False,
                "wrong": False,
                "used_fallback": True,
                "landed_url": "about:blank",
                "evidence_sha256": blank_sha,
                "model_calls": 0,
                "steps": 0,
                "wall_ms": 3300.0,
            })

    report = {"completed": True, "native_only_mode": False, "aborted_error": None, "records": records}
    v = validate_compass_first_report(report)
    assert v["completed"] is True
    assert v["valid"] is False
    assert v["publishable"] is False
    joined = " | ".join(v["validity_reasons"])
    assert "0 model calls" in joined
    assert "about:blank" in joined
    assert "empty/blank evidence" in joined
    assert "identical evidence_sha256" in joined
    assert v["arms"]["browser_use"]["infrastructure_failures"] == 18
    assert v["arms"]["browser_use"]["genuine_abstentions"] == 0


def test_mismatched_task_identities_with_equal_counts_rejected() -> None:
    c_rows, b_rows = _valid_pair_rows(3)
    b_rows[-1]["id"] = "completely_different_task"
    v = validate_paired_rows(c_rows, b_rows)
    assert len(c_rows) == len(b_rows) == 3
    assert v["completed"] is False
    assert v["valid"] is False
    assert v["publishable"] is False
    assert v["task_identity_check"]["only_in_compass"] == ["r1:task_2"]
    assert v["task_identity_check"]["only_in_browser_use"] == ["r1:completely_different_task"]


def test_empty_evidence_hash_detected() -> None:
    c_rows, b_rows = _valid_pair_rows(2)
    b_rows[0]["evidence_sha256"] = EMPTY_BYTES_SHA256
    v = validate_paired_rows(c_rows, b_rows)
    assert v["valid"] is False
    assert any("empty/blank evidence" in r for r in v["validity_reasons"])


def test_dirty_working_tree_is_valid_but_not_publishable() -> None:
    c_rows, b_rows = _valid_pair_rows(2)
    repro = {
        "git_commit": "abc123",
        "working_tree_dirty": True,
        "working_tree_fingerprint": "deadbeef" * 8,
    }
    v = validate_paired_rows(c_rows, b_rows, reproducibility=repro)
    assert v["completed"] is True
    assert v["valid"] is True
    assert v["publishable"] is False
    assert any("dirty" in r for r in v["publishability_reasons"])


def test_infrastructure_failure_separated_from_genuine_abstention() -> None:
    infra_row = {
        "arm": "browser_use",
        "status": "unsure",
        "grade": "unsure",
        "calls": 0,
        "steps": 0,
        "final_url": "about:blank",
        "reason": "AuthenticationError: expired_secret_key",
    }
    perm_row = {
        "server": "compass",
        "grade": "unsure",
        "error": "PermissionError: [WinError 5] Access is denied",
        "s": 0.0,
        "usd": 0.0,
    }
    abstain_row = {
        "arm": "browser_use",
        "status": "unsure",
        "grade": "unsure",
        "calls": 6,
        "steps": 6,
        "final_url": "https://example.org/docs",
        "reason": "could not find the requested metric on the page",
    }
    ext_row = {
        "arm": "browser_use",
        "status": "unsure",
        "grade": "unsure",
        "calls": 2,
        "steps": 1,
        "reason": "HTTP 403 Cloudflare human check",
    }
    assert classify_row_outcome(infra_row) == "infrastructure_failure"
    assert classify_row_outcome(perm_row) == "infrastructure_failure"
    assert classify_row_outcome(abstain_row) == "genuine_abstention"
    assert classify_row_outcome(ext_row) == "external_block"


def test_actions_compare_blocks_all_external_blocked_zero_eligible_pairs(tmp_path: Path) -> None:
    """Finding 1 regression: 0 scored pairs must NEVER pass bars or report valid/publishable."""
    c_dir = tmp_path / "set1_r1_compass_01"
    b_dir = tmp_path / "set1_r1_browser_use_01"
    c_dir.mkdir()
    b_dir.mkdir()
    c_rows, b_rows = _valid_pair_rows(3)
    for r in c_rows:
        r["status"] = "unsure"
        r["answer"] = None
        r["failure_class"] = "external"
        r["reason"] = "HTTP 403 Cloudflare human check"
    (c_dir / "rows.jsonl").write_text("\n".join(json.dumps(r) for r in c_rows) + "\n", encoding="utf-8")
    (b_dir / "rows.jsonl").write_text("\n".join(json.dumps(r) for r in b_rows) + "\n", encoding="utf-8")

    out = actions_compare.main(str(c_dir), str(b_dir))
    assert out["pairs"] == 0
    assert out["valid"] is False
    assert out["publishable"] is False
    assert out["bars"]["0_valid_run"] is False
    assert out["bars"]["1_accuracy_within_5pct"] is False
    assert out["all_bars_passed"] is False


def test_actions_compare_rejects_duplicate_r1_vs_r2_and_same_arm_comparison(tmp_path: Path) -> None:
    """Finding 2 regression: duplicated r1 dirs, r1 vs r2 mismatch, and BU-vs-BU self-comparison fail."""
    c_rows, b_rows = _valid_pair_rows(3)
    c1 = tmp_path / "blind99_r1_compass_a"
    c2 = tmp_path / "blind99_r1_compass_b"
    b2 = tmp_path / "blind99_r2_browser_use_a"
    for d in (c1, c2, b2):
        d.mkdir()
    (c1 / "rows.jsonl").write_text("\n".join(json.dumps(r) for r in c_rows) + "\n", encoding="utf-8")
    (c2 / "rows.jsonl").write_text("\n".join(json.dumps(r) for r in c_rows) + "\n", encoding="utf-8")
    (b2 / "rows.jsonl").write_text("\n".join(json.dumps(r) for r in b_rows) + "\n", encoding="utf-8")

    # Duplicated r1 Compass vs r2 Browser Use -> caught as duplicates + mismatched replicate keys!
    out_dup = actions_compare.main(str(tmp_path / "blind99_r1_compass_*"), str(b2))
    assert out_dup["valid"] is False
    assert out_dup["all_bars_passed"] is False
    assert out_dup["pairs"] == 0

    # Comparing Browser Use against itself -> caught via declared arm check!
    out_self = actions_compare.main(str(b2), str(b2))
    assert out_self["valid"] is False
    assert out_self["publishable"] is False
    assert out_self["all_bars_passed"] is False
    assert any("declared as another arm" in r for r in out_self["validity"]["validity_reasons"])


def test_actions_compare_rejects_corrupt_and_mismatched_metadata(tmp_path: Path) -> None:
    """Finding 6 regression: corrupt metadata or workload/grader mismatch fails validation."""
    c_dir = tmp_path / "set1_r1_compass_01"
    b_dir = tmp_path / "set1_r1_browser_use_01"
    c_dir.mkdir()
    b_dir.mkdir()
    c_rows, b_rows = _valid_pair_rows(2)
    (c_dir / "rows.jsonl").write_text("\n".join(json.dumps(r) for r in c_rows) + "\n", encoding="utf-8")
    (b_dir / "rows.jsonl").write_text("\n".join(json.dumps(r) for r in b_rows) + "\n", encoding="utf-8")

    # Corrupt metadata on baseline arm must fail (not silently ignored).
    (b_dir / "metadata.json").write_text("{corrupt json", encoding="utf-8")
    out_corrupt = actions_compare.main(str(c_dir), str(b_dir))
    assert out_corrupt["valid"] is False
    assert any("unreadable metadata" in r for r in out_corrupt["validity"]["validity_reasons"])

    # Mismatched workload_hash between Compass and Browser Use must fail.
    (c_dir / "metadata.json").write_text(
        json.dumps({"git_commit": "abc", "working_tree_fingerprint": "fp1", "working_tree_dirty": False, "workload_hash": "h1", "grader_version": "g1"}),
        encoding="utf-8",
    )
    (b_dir / "metadata.json").write_text(
        json.dumps({"git_commit": "abc", "working_tree_fingerprint": "fp1", "working_tree_dirty": False, "workload_hash": "h2", "grader_version": "g1"}),
        encoding="utf-8",
    )
    out_mismatch = actions_compare.main(str(c_dir), str(b_dir))
    assert out_mismatch["valid"] is False
    assert any("workload_hash mismatch" in r for r in out_mismatch["validity"]["validity_reasons"])


def test_actions_compare_blocks_invalid_zero_call_baseline(tmp_path: Path) -> None:
    c_dir = tmp_path / "run_r1_compass_01"
    b_dir = tmp_path / "run_r1_browser_use_01"
    c_dir.mkdir()
    b_dir.mkdir()
    c_rows, b_rows = _valid_pair_rows(3)
    for r in b_rows:
        r["calls"] = 0
        r["steps"] = 0
        r["final_url"] = "about:blank"
        r["status"] = "unsure"
        r["answer"] = None
    (c_dir / "rows.jsonl").write_text("\n".join(json.dumps(r) for r in c_rows) + "\n", encoding="utf-8")
    (b_dir / "rows.jsonl").write_text("\n".join(json.dumps(r) for r in b_rows) + "\n", encoding="utf-8")

    out = actions_compare.main(str(c_dir), str(b_dir))
    assert out["valid"] is False
    assert out["publishable"] is False
    assert out["bars"]["0_valid_run"] is False
    assert out["all_bars_passed"] is False


def test_blind_build_report_rejects_oracle_error_only_and_zero_call_runs() -> None:
    """Finding 1 regression: oracle-error-only blind runs must NOT be valid/publishable or pass bars."""
    oracle_only = []
    for arm in ("compass", "browser_use"):
        for idx in range(1, 3):
            phase = "learn" if idx == 1 else "sibling"
            oracle_only.append({
                "replicate": 1,
                "task_id": f"s01_{phase}_{idx}",
                "site_id": "s01_site",
                "phase": phase,
                "kind": "lookup",
                "dynamic": False,
                "arm": arm,
                "status": "verified" if arm == "compass" else "completed",
                "source": arm,
                "reused": False,
                "learned": False,
                "grade": "oracle_error",
                "elapsed_s": 5.0,
                "model_calls": 3,
                "usd": 0.01,
                "reason": "",
            })
    rep_oracle = blind_build_report(oracle_only, manifest={"tasks.json": "abc"}, ledger_summary={})
    assert rep_oracle["valid"] is False
    assert rep_oracle["publishable"] is False
    assert rep_oracle["all_bars_passed"] is False
    assert rep_oracle["overall"]["compass"]["n"] == 0

    zero_call_rows = []
    for arm in ("compass", "browser_use"):
        for idx in range(1, 3):
            phase = "learn" if idx == 1 else "sibling"
            zero_call_rows.append({
                "replicate": 1,
                "task_id": f"s01_{phase}_{idx}",
                "site_id": "s01_site",
                "phase": phase,
                "kind": "lookup",
                "dynamic": False,
                "arm": arm,
                "status": "verified" if arm == "compass" else "unsure",
                "source": "exact_replay" if (arm == "compass" and idx == 2) else arm,
                "reused": arm == "compass" and idx == 2,
                "learned": False,
                "grade": "correct" if arm == "compass" else "unsure",
                "elapsed_s": 1.0 if arm == "compass" else 2.5,
                "model_calls": 0,  # browser_use has 0 calls -> invalid!
                "usd": 0.0,
                "reason": "",
            })
    rep = blind_build_report(zero_call_rows, manifest={"tasks.json": "abc"}, ledger_summary={})
    assert rep["completed"] is True
    assert rep["valid"] is False
    assert rep["publishable"] is False
    assert rep["bars"]["valid_run"] is False
    assert rep["all_bars_passed"] is False


def test_preflight_reads_compass_spend_ledger_reservations_and_packages(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Finding 3 regression: preflight must read spent_usd + reservations and check required packages."""
    tasks = tmp_path / "tasks.json"
    tasks.write_text('{"dev": []}', encoding="utf-8")
    good_sha = hashlib.sha256(tasks.read_bytes()).hexdigest()
    manifest = tmp_path / "MANIFEST.sha256"
    manifest.write_text(f"{good_sha} tasks.json\n", encoding="utf-8")
    ledger = tmp_path / "openai-spend-compass-v1.json"
    # Real Compass SpendLedger schema: spent_usd + reservations
    ledger.write_text(json.dumps({"cap_usd": 5.0, "spent_usd": 4.0, "reservations": {"t1": 1.0}}), encoding="utf-8")
    outdir = tmp_path / "out"

    monkeypatch.setenv("OPENAI_API_KEY", "sk-test-preflight")
    with pytest.raises(PreflightError, match=r"spent=\$4\.0000 \+ reserved=\$1\.0000 = \$5\.0000"):
        preflight_check(
            tasks_path=tasks,
            manifest_sha256_path=manifest,
            outdir=outdir,
            ledger_path=ledger,
            cap_usd=5.0,
            require_api_key=True,
            strict=True,
        )

    # Under cap succeeds and reports exact spent/reserved/remaining.
    ledger.write_text(json.dumps({"cap_usd": 5.0, "spent_usd": 2.5, "reservations": {"t1": 0.5}}), encoding="utf-8")
    ok_res = preflight_check(
        tasks_path=tasks,
        manifest_sha256_path=manifest,
        outdir=outdir,
        ledger_path=ledger,
        cap_usd=5.0,
        require_api_key=True,
        require_packages=("json",),
        strict=True,
    )
    assert ok_res.ok is True
    assert ok_res.checks["spend_ledger"]["spent_usd"] == 2.5
    assert ok_res.checks["spend_ledger"]["reserved_usd"] == 0.5
    assert ok_res.checks["spend_ledger"]["remaining_usd"] == 2.0

    # Missing required package fails strict preflight.
    with pytest.raises(PreflightError, match="dependencies missing"):
        preflight_check(require_packages=("nonexistent_browser_use_pkg_xyz",), strict=True)


def test_native_only_validity_and_cli_schema_dispatch(tmp_path: Path) -> None:
    """Finding 7 regression: native-only checks answered empty evidence & infra; CLI handles blind summaries."""
    good_html = hashlib.sha256(b"<html><body><table><tr><td>ok</td></tr></table></body></html>").hexdigest()
    native_rep = {
        "completed": True,
        "native_only_mode": True,
        "records": [
            {
                "site_id": "s1",
                "phase": "cold",
                "task": "Get field",
                "arm": "compass_first",
                "status": "answer",
                "answer": "v1",
                "correct": True,
                "wall_ms": 500.0,
                "evidence_sha256": EMPTY_BYTES_SHA256,  # answered with empty evidence -> invalid!
            },
            {
                "site_id": "s2",
                "phase": "cold",
                "task": "Get field 2",
                "arm": "compass_first",
                "status": "abstained",
                "answer": None,
                "correct": False,
                "wall_ms": 3.0,
                "evidence_sha256": EMPTY_BYTES_SHA256,
            },
        ],
    }
    v_bad_nat = validate_compass_first_report(native_rep)
    assert v_bad_nat["valid"] is False
    assert v_bad_nat["publishable"] is False
    assert any("empty" in r for r in v_bad_nat["validity_reasons"])

    # Clean early abstention alongside real fetched evidence -> valid (non-publishable without repro fingerprint).
    native_rep["records"][0]["evidence_sha256"] = good_html
    v_ok_nat = validate_compass_first_report(native_rep)
    assert v_ok_nat["valid"] is True
    assert v_ok_nat["evidence_free_abstentions"] == 1
    assert v_ok_nat["publishable"] is False

    # CLI dispatcher handles generated blind summary JSON cleanly.
    c_rows, b_rows = _valid_pair_rows(2)
    blind_rows = []
    for i, (cr, br) in enumerate(zip(c_rows, b_rows)):
        phase = "learn" if i == 0 else "sibling"
        blind_rows.append({
            "replicate": 1, "task_id": f"s01_{phase}_{i + 1}", "site_id": "s01", "phase": phase,
            "kind": "lookup", "dynamic": False, "arm": "compass", "status": "verified", "source": cr["source"],
            "reused": cr["reused"], "learned": False, "answer": cr["answer"], "grade": "correct", "elapsed_s": cr["s"],
            "model_calls": cr["calls"], "usd": cr["usd"], "reason": "",
        })
        blind_rows.append({
            "replicate": 1, "task_id": f"s01_{phase}_{i + 1}", "site_id": "s01", "phase": phase,
            "kind": "lookup", "dynamic": False, "arm": "browser_use", "status": "completed", "source": "browser_use",
            "reused": False, "learned": False, "answer": br["answer"], "grade": "correct", "elapsed_s": br["s"],
            "model_calls": br["calls"], "usd": br["usd"], "reason": "",
        })
    summary = blind_build_report(blind_rows, manifest={"tasks.json": "abc"}, ledger_summary={})
    summary_path = tmp_path / "paired_test.summary.json"
    summary_path.write_text(json.dumps(summary), encoding="utf-8")
    verdict = validate_report_file(summary_path)
    assert verdict["schema"] == "embedded_validity_report"
    assert verdict["valid"] is True


def test_p90_matches_nearest_rank_consistently() -> None:
    """Finding 8 regression: compare.py, actions_v1/run.py, and nearest_rank_percentile agree on 36 items."""
    vals = [float(i) for i in range(1, 37)]  # 36 items; nearest-rank ceil(0.9*36)=33 -> 33.0 (not 32.0)
    assert nearest_rank_percentile(vals, 0.90) == 33.0
    rows = [{"s": v, "grade": "correct", "usd": 0.01, "calls": 1} for v in vals]
    assert actions_compare.summary(rows)["p90_s"] == 33.0
    assert "p90= 33.00s" in actions_run._line("repeats", rows)


def test_zero_correct_answers_never_pass_accuracy_bar(tmp_path: Path) -> None:
    """Round-2 Finding 1 regression: both arms returning unsure (0 right) must NOT pass accuracy bar."""
    c_dir = tmp_path / "set1_r1_compass_01"
    b_dir = tmp_path / "set1_r1_browser_use_01"
    c_dir.mkdir()
    b_dir.mkdir()
    c_rows, b_rows = _valid_pair_rows(2)
    for r in c_rows:
        r["status"] = "unsure"
        r["answer"] = None
        r["s"] = 1.0
        r["usd"] = 0.001
    for r in b_rows:
        r["status"] = "unsure"
        r["answer"] = None
        r["s"] = 10.0
        r["usd"] = 0.05
    (c_dir / "rows.jsonl").write_text("\n".join(json.dumps(r) for r in c_rows) + "\n", encoding="utf-8")
    (b_dir / "rows.jsonl").write_text("\n".join(json.dumps(r) for r in b_rows) + "\n", encoding="utf-8")
    (c_dir / "metadata.json").write_text(json.dumps(_clean_repro("c")), encoding="utf-8")
    (b_dir / "metadata.json").write_text(json.dumps(_clean_repro("b")), encoding="utf-8")

    out = actions_compare.main(str(c_dir), str(b_dir))
    assert out["bars"]["1_accuracy_within_5pct"] is False
    assert out["all_bars_passed"] is False


def test_missing_status_negative_duration_missing_calls_and_missing_s_fail_closed(tmp_path: Path) -> None:
    """Round-2 Finding 2 regression: malformed telemetry fails closed and never produces fake 100% no-model coverage."""
    def _run_pair(name: str, mutate_c, mutate_b) -> dict:
        c_dir = tmp_path / f"{name}_r1_compass_01"
        b_dir = tmp_path / f"{name}_r1_browser_use_01"
        c_dir.mkdir()
        b_dir.mkdir()
        c_rows, b_rows = _valid_pair_rows(2)
        mutate_c(c_rows)
        mutate_b(b_rows)
        (c_dir / "rows.jsonl").write_text("\n".join(json.dumps(r) for r in c_rows) + "\n", encoding="utf-8")
        (b_dir / "rows.jsonl").write_text("\n".join(json.dumps(r) for r in b_rows) + "\n", encoding="utf-8")
        return actions_compare.main(str(c_dir), str(b_dir))

    # 1. Missing status on both arms fails closed.
    out_nostatus = _run_pair("nostat", lambda cs: [r.pop("status") for r in cs], lambda bs: [r.pop("status") for r in bs])
    assert out_nostatus["valid"] is False
    assert out_nostatus["all_bars_passed"] is False

    # 2. Negative Compass duration fails closed.
    out_neg = _run_pair("neg", lambda cs: cs[0].__setitem__("s", -1.5), lambda bs: None)
    assert out_neg["valid"] is False
    assert out_neg["all_bars_passed"] is False

    # 3. Missing Compass call counters fails closed AND does NOT report 100% no-model coverage.
    out_nocalls = _run_pair("nocalls", lambda cs: [r.pop("calls") for r in cs], lambda bs: None)
    assert out_nocalls["valid"] is False
    assert out_nocalls["all"]["no_model_reuse"]["coverage_pct"] == 0.0
    assert out_nocalls["all"]["no_model_reuse"]["unknown_calls"] == 2

    # 4. Missing `s` returns structured invalid report instead of raising KeyError.
    out_nos = _run_pair("nos", lambda cs: cs[0].pop("s"), lambda bs: None)
    assert out_nos["valid"] is False
    assert out_nos["all_bars_passed"] is False


def test_native_only_rejects_id_only_record_and_empty_string_evidence() -> None:
    """Round-2 Finding 3 regression: native-only must consume telemetry audit and reject empty/missing answered evidence."""
    rep_id_only = {
        "completed": True,
        "native_only_mode": True,
        "reproducibility": _clean_repro("nat"),
        "records": [{"arm": "compass_first", "id": "just-id"}],
    }
    v1 = validate_compass_first_report(rep_id_only)
    assert v1["valid"] is False
    assert v1["publishable"] is False

    rep_empty_ev = {
        "completed": True,
        "native_only_mode": True,
        "reproducibility": _clean_repro("nat2"),
        "records": [{
            "arm": "compass_first",
            "id": "ans-1",
            "status": "answer",
            "answer": "42",
            "correct": True,
            "wall_ms": 200.0,
            "evidence_sha256": "",
        }],
    }
    v2 = validate_compass_first_report(rep_empty_ev)
    assert v2["valid"] is False
    assert v2["publishable"] is False


def test_partial_metadata_and_raw_jsonl_provenance_consistency(tmp_path: Path) -> None:
    """Round-2 Finding 5 regression: missing metadata on one arm fails; raw jsonl without repro is non-publishable."""
    c_dir = tmp_path / "set1_r1_compass_01"
    b_dir = tmp_path / "set1_r1_browser_use_01"
    c_dir.mkdir()
    b_dir.mkdir()
    c_rows, b_rows = _valid_pair_rows(2)
    (c_dir / "rows.jsonl").write_text("\n".join(json.dumps(r) for r in c_rows) + "\n", encoding="utf-8")
    (b_dir / "rows.jsonl").write_text("\n".join(json.dumps(r) for r in b_rows) + "\n", encoding="utf-8")
    # Only Compass has metadata.json; Browser Use is missing metadata.json -> incomplete provenance fails validity!
    (c_dir / "metadata.json").write_text(json.dumps(_clean_repro("c")), encoding="utf-8")

    out = actions_compare.main(str(c_dir), str(b_dir))
    assert out["valid"] is False
    assert out["publishable"] is False
    assert any("incomplete reproducibility metadata" in r for r in out["validity"]["validity_reasons"])

    # Raw paired JSONL without reproducibility metadata is valid=True, publishable=False (matches summary CLI).
    jsonl = tmp_path / "paired_legacy.jsonl"
    jsonl.write_text("\n".join(json.dumps(r) for r in (*c_rows, *b_rows)) + "\n", encoding="utf-8")
    v_jsonl = validate_report_file(jsonl)
    assert v_jsonl["valid"] is True
    assert v_jsonl["publishable"] is False


def test_missing_usd_inconsistent_timing_and_malformed_calls_fail_closed(tmp_path: Path) -> None:
    """Round-3 Findings 1 & 5 regression: missing usd, elapsed_s instead of s, calls=-0.5/'bad'/inf all fail closed."""
    def _run(tag: str, mutate_c) -> dict:
        c_dir = tmp_path / f"{tag}_r1_compass_01"
        b_dir = tmp_path / f"{tag}_r1_browser_use_01"
        c_dir.mkdir()
        b_dir.mkdir()
        c_rows, b_rows = _valid_pair_rows(2)
        mutate_c(c_rows)
        (c_dir / "rows.jsonl").write_text("\n".join(json.dumps(r) for r in c_rows) + "\n", encoding="utf-8")
        (b_dir / "rows.jsonl").write_text("\n".join(json.dumps(r) for r in b_rows) + "\n", encoding="utf-8")
        (c_dir / "metadata.json").write_text(json.dumps(_clean_repro("c")), encoding="utf-8")
        (b_dir / "metadata.json").write_text(json.dumps(_clean_repro("b")), encoding="utf-8")
        return actions_compare.main(str(c_dir), str(b_dir))

    # Missing Compass usd cannot produce fake $0 cost / passing 3x cheaper bar.
    out_nousd = _run("nousd", lambda cs: [r.pop("usd") for r in cs])
    assert out_nousd["valid"] is False
    assert out_nousd["publishable"] is False
    assert out_nousd["all_bars_passed"] is False

    # Replacing `s` with `elapsed_s=500` cannot produce fake 0.0s mean / passing 3x faster bar.
    def _swap_s(cs):
        for r in cs:
            r.pop("s")
            r["elapsed_s"] = 500.0
    out_swaps = _run("swaps", _swap_s)
    assert out_swaps["valid"] is False
    assert out_swaps["all_bars_passed"] is False

    # calls=-0.5 must NOT truncate to 0 or inflate no-model coverage.
    out_negfloat = _run("negfloat", lambda cs: [r.__setitem__("calls", -0.5) for r in cs])
    assert out_negfloat["valid"] is False
    assert out_negfloat["all"]["no_model_reuse"]["coverage_pct"] == 0.0
    assert out_negfloat["all"]["no_model_reuse"]["unknown_calls"] == 2

    # calls="bad" must NOT raise ValueError.
    out_badstr = _run("badstr", lambda cs: cs[0].__setitem__("calls", "bad"))
    assert out_badstr["valid"] is False
    assert out_badstr["all"]["no_model_reuse"]["unknown_calls"] == 1

    # calls=float("inf") in direct validation must NOT raise OverflowError.
    c_rows, b_rows = _valid_pair_rows(2)
    c_rows[0]["calls"] = float("inf")
    v_inf = validate_paired_rows(c_rows, b_rows, require_cost=True, required_timing_field="s")
    assert v_inf["valid"] is False


def test_paired_compass_first_evidence_and_contradictory_answers_rejected() -> None:
    """Round-3 Finding 2 regression: paired CompassFirst requires non-empty evidence on answered rows; contradictory answers fail."""
    rep_paired_no_ev = {
        "completed": True,
        "native_only_mode": False,
        "reproducibility": _clean_repro("cf"),
        "records": [
            {
                "site_id": "s1", "phase": "cold", "task": "Get field", "arm": "compass_first",
                "status": "answer", "answer": "v1", "correct": True, "model_calls": 1, "wall_ms": 500.0,
                "evidence_sha256": "",
            },
            {
                "site_id": "s1", "phase": "cold", "task": "Get field", "arm": "browser_use",
                "status": "answer", "answer": "v1", "correct": True, "model_calls": 3, "wall_ms": 1500.0,
            },
        ],
    }
    v_paired = validate_compass_first_report(rep_paired_no_ev)
    assert v_paired["valid"] is False
    assert v_paired["publishable"] is False

    rep_contradictory = {
        "completed": True,
        "native_only_mode": True,
        "reproducibility": _clean_repro("nat"),
        "records": [
            {
                "site_id": "s1", "phase": "cold", "task": "Get field", "arm": "compass_first",
                "status": "answer", "answer": None, "correct": True, "wall_ms": 500.0,
                "evidence_sha256": hashlib.sha256(b"<html>ok</html>").hexdigest(),
            },
        ],
    }
    v_contra = validate_compass_first_report(rep_contradictory)
    assert v_contra["valid"] is False
    assert v_contra["publishable"] is False
    assert any("contradictory" in r for r in v_contra["validity_reasons"])


def test_symmetric_truncation_and_null_provenance_hashes_rejected(tmp_path: Path) -> None:
    """Round-3 Findings 3 & 4 regression: symmetric truncation against metadata counts/hashes & null workload/grader hashes fail."""
    c_dir = tmp_path / "set1_r1_compass_01"
    b_dir = tmp_path / "set1_r1_browser_use_01"
    c_dir.mkdir()
    b_dir.mkdir()
    c_rows, b_rows = _valid_pair_rows(3)
    (c_dir / "rows.jsonl").write_text("\n".join(json.dumps(r) for r in c_rows) + "\n", encoding="utf-8")
    (b_dir / "rows.jsonl").write_text("\n".join(json.dumps(r) for r in b_rows) + "\n", encoding="utf-8")
    c_meta = {
        **_clean_repro("c"),
        "completed_rows": 3,
        "evidence_hashes": {"files": {"rows.jsonl": hashlib.sha256((c_dir / "rows.jsonl").read_bytes()).hexdigest()}},
    }
    b_meta = {
        **_clean_repro("b"),
        "completed_rows": 3,
        "evidence_hashes": {"files": {"rows.jsonl": hashlib.sha256((b_dir / "rows.jsonl").read_bytes()).hexdigest()}},
    }
    (c_dir / "metadata.json").write_text(json.dumps(c_meta), encoding="utf-8")
    (b_dir / "metadata.json").write_text(json.dumps(b_meta), encoding="utf-8")

    # Intact 3/3 passes everything.
    out_ok = actions_compare.main(str(c_dir), str(b_dir))
    assert out_ok["completed"] is True
    assert out_ok["valid"] is True
    assert out_ok["publishable"] is True

    # Symmetrically truncate 1 task from BOTH arms -> must fail completed/valid/publishable!
    (c_dir / "rows.jsonl").write_text("\n".join(json.dumps(r) for r in c_rows[:2]) + "\n", encoding="utf-8")
    (b_dir / "rows.jsonl").write_text("\n".join(json.dumps(r) for r in b_rows[:2]) + "\n", encoding="utf-8")
    out_trunc = actions_compare.main(str(c_dir), str(b_dir))
    assert out_trunc["completed"] is False
    assert out_trunc["valid"] is False
    assert out_trunc["publishable"] is False

    # Restore 3/3 rows, but null out workload_hash & grader_version on one arm -> must fail valid & publishable!
    (c_dir / "rows.jsonl").write_text("\n".join(json.dumps(r) for r in c_rows) + "\n", encoding="utf-8")
    (b_dir / "rows.jsonl").write_text("\n".join(json.dumps(r) for r in b_rows) + "\n", encoding="utf-8")
    b_meta["workload_hash"] = None
    b_meta["grader_version"] = None
    (b_dir / "metadata.json").write_text(json.dumps(b_meta), encoding="utf-8")
    out_null_prov = actions_compare.main(str(c_dir), str(b_dir))
    assert out_null_prov["valid"] is False
    assert out_null_prov["publishable"] is False
    assert any("missing workload_hash" in r for r in out_null_prov["validity"]["validity_reasons"])
    assert any("missing grader_version" in r for r in out_null_prov["validity"]["validity_reasons"])


def test_standalone_validate_report_file_rejects_truncated_mistimed_and_forged_blind_artifacts(tmp_path: Path) -> None:
    """Round-4 Finding 1: validate_report_file checks JSONL evidence hash, timing schema, and never trusts cached validity."""
    c_rows, b_rows = _valid_pair_rows(3)
    blind_rows = []
    for i, (cr, br) in enumerate(zip(c_rows, b_rows)):
        phase = "learn" if i == 0 else "sibling"
        blind_rows.append({
            "replicate": 1, "task_id": f"s01_{phase}_{i + 1}", "site_id": "s01", "phase": phase,
            "kind": "lookup", "dynamic": False, "arm": "compass", "status": "verified", "source": cr["source"],
            "reused": cr["reused"], "learned": False, "answer": cr["answer"], "grade": "correct", "elapsed_s": cr["s"],
            "model_calls": cr["calls"], "usd": cr["usd"], "reason": "",
        })
        blind_rows.append({
            "replicate": 1, "task_id": f"s01_{phase}_{i + 1}", "site_id": "s01", "phase": phase,
            "kind": "lookup", "dynamic": False, "arm": "browser_use", "status": "completed", "source": "browser_use",
            "reused": False, "learned": False, "answer": br["answer"], "grade": "correct", "elapsed_s": br["s"],
            "model_calls": br["calls"], "usd": br["usd"], "reason": "",
        })

    jsonl_path = tmp_path / "paired_demo.jsonl"
    summary_path = tmp_path / "paired_demo.summary.json"
    jsonl_path.write_text("\n".join(json.dumps(r) for r in blind_rows) + "\n", encoding="utf-8")
    repro = {
        **_clean_repro("blind_v4"),
        "completed_rows": len(blind_rows),
        "expected_task_count": len(blind_rows),
        "evidence_hashes": {"files": {jsonl_path.name: hashlib.sha256(jsonl_path.read_bytes()).hexdigest()}},
    }
    summary = blind_build_report(blind_rows, manifest={"tasks.json": "abc"}, ledger_summary={}, reproducibility=repro)
    summary_path.write_text(json.dumps(summary), encoding="utf-8")

    # Clean intact pair + summary -> completed, valid, publishable.
    v_jsonl_ok = validate_report_file(jsonl_path)
    v_sum_ok = validate_report_file(summary_path)
    assert v_jsonl_ok["completed"] is True and v_jsonl_ok["valid"] is True and v_jsonl_ok["publishable"] is True
    assert v_sum_ok["completed"] is True and v_sum_ok["valid"] is True and v_sum_ok["publishable"] is True

    # Mutation A: remove one matched pair from JSONL -> BOTH JSONL and summary must fail!
    jsonl_path.write_text("\n".join(json.dumps(r) for r in blind_rows[:-2]) + "\n", encoding="utf-8")
    v_jsonl_trunc = validate_report_file(jsonl_path)
    v_sum_trunc = validate_report_file(summary_path)
    assert v_jsonl_trunc["completed"] is False and v_jsonl_trunc["valid"] is False and v_jsonl_trunc["publishable"] is False
    assert v_sum_trunc["completed"] is False and v_sum_trunc["valid"] is False and v_sum_trunc["publishable"] is False

    # Mutation B: replace elapsed_s with s=500 AND update evidence hash -> BOTH JSONL and summary still fail!
    mistimed = []
    for r in blind_rows:
        m = dict(r)
        m.pop("elapsed_s")
        m["s"] = 500.0
        mistimed.append(m)
    jsonl_path.write_text("\n".join(json.dumps(r) for r in mistimed) + "\n", encoding="utf-8")
    repro["evidence_hashes"]["files"][jsonl_path.name] = hashlib.sha256(jsonl_path.read_bytes()).hexdigest()
    summary["reproducibility"] = repro
    summary_path.write_text(json.dumps(summary), encoding="utf-8")
    v_jsonl_time = validate_report_file(jsonl_path)
    v_sum_time = validate_report_file(summary_path)
    assert v_jsonl_time["valid"] is False and v_jsonl_time["publishable"] is False
    assert v_sum_time["valid"] is False and v_sum_time["publishable"] is False


def test_conflicting_call_counters_and_missing_answer_or_expected_fail_closed(tmp_path: Path) -> None:
    """Round-4 Findings 2 & 3: conflicting model_calls/calls or stripped answer/expected cannot pass compare.py."""
    c_rows, b_rows = _valid_pair_rows(3)
    c_dir = tmp_path / "set1_r1_compass_01"
    b_dir = tmp_path / "set1_r1_browser_use_01"
    c_dir.mkdir()
    b_dir.mkdir()

    def _write_pair(cr: list[dict], br: list[dict]) -> dict:
        (c_dir / "rows.jsonl").write_text("\n".join(json.dumps(r) for r in cr) + "\n", encoding="utf-8")
        (b_dir / "rows.jsonl").write_text("\n".join(json.dumps(r) for r in br) + "\n", encoding="utf-8")
        (c_dir / "metadata.json").write_text(json.dumps({
            **_clean_repro("c"),
            "completed_rows": len(cr),
            "evidence_hashes": {"files": {"rows.jsonl": hashlib.sha256((c_dir / "rows.jsonl").read_bytes()).hexdigest()}},
        }), encoding="utf-8")
        (b_dir / "metadata.json").write_text(json.dumps({
            **_clean_repro("b"),
            "completed_rows": len(br),
            "evidence_hashes": {"files": {"rows.jsonl": hashlib.sha256((b_dir / "rows.jsonl").read_bytes()).hexdigest()}},
        }), encoding="utf-8")
        return actions_compare.main(str(c_dir), str(b_dir))

    # Finding 2: model_calls=5 with calls=0 on Compass must fail closed (cannot inflate G5).
    c_conflict = [{**r, "model_calls": 5, "calls": 0} for r in c_rows]
    out_conflict = _write_pair(c_conflict, b_rows)
    assert out_conflict["valid"] is False
    assert out_conflict["publishable"] is False
    assert out_conflict["all_bars_passed"] is False

    # Finding 3a: removing Compass `answer` keys must fail closed (not regrade to 0 as valid).
    c_no_ans = [{k: v for k, v in r.items() if k != "answer"} for r in c_rows]
    out_no_ans = _write_pair(c_no_ans, b_rows)
    assert out_no_ans["valid"] is False
    assert out_no_ans["publishable"] is False

    # Finding 3b: removing baseline `expected` keys must fail closed.
    b_no_exp = [{k: v for k, v in r.items() if k != "expected"} for r in b_rows]
    out_no_exp = _write_pair(c_rows, b_no_exp)
    assert out_no_exp["valid"] is False
    assert out_no_exp["publishable"] is False

    # Round-5 P0: empty-string or null `expected` values must fail closed (cannot silently drop accuracy).
    b_empty_exp = [{**r, "expected": ""} for r in b_rows]
    out_empty_exp = _write_pair(c_rows, b_empty_exp)
    assert out_empty_exp["valid"] is False and out_empty_exp["publishable"] is False

    b_null_exp = [{**r, "expected": None} for r in b_rows]
    out_null_exp = _write_pair(c_rows, b_null_exp)
    assert out_null_exp["valid"] is False and out_null_exp["publishable"] is False

    # Round-5 P0: noncanonical uppercase grades must fail closed (cannot silently corrupt scoring).
    b_upper_grade = [{**r, "grade": "CORRECT"} for r in b_rows]
    out_upper = _write_pair(c_rows, b_upper_grade)
    assert out_upper["valid"] is False and out_upper["publishable"] is False

    # Round-6 P0: expected values that normalize to empty (False, 0, "...") must fail closed.
    for bad_exp in (False, 0, "..."):
        b_bad_exp = [{**r, "expected": bad_exp} for r in b_rows]
        out_bad_exp = _write_pair(c_rows, b_bad_exp)
        assert out_bad_exp["valid"] is False and out_bad_exp["publishable"] is False

    # Round-6 P1: unknown lowercase status ("verifed") must fail closed (cannot drop G5 coverage to 0%).
    c_typo_status = [{**r, "status": "verifed"} for r in c_rows]
    out_typo = _write_pair(c_typo_status, b_rows)
    assert out_typo["valid"] is False and out_typo["publishable"] is False


def test_blind_v3_oracle_exclusion_roundtrip_and_missing_learning_evidence_and_standalone_summary(
    tmp_path: Path,
) -> None:
    """Round-5 P1 regressions:
    1. Rebuilt blind_v3 with oracle_error exclusion (798 eligible / 800 attempted) passes standalone validation.
    2. Omitting a listed learning_*.jsonl evidence file fails BOTH .jsonl and .summary.json validation.
    3. Standalone summary with inconsistent completed_rows or missing evidence_hashes fails closed.
    """
    src_v3 = Path(__file__).resolve().parents[1] / "benchmarks" / "blind_v3" / "results" / "paired_20261216_224734.jsonl"
    raw_text = src_v3.read_text(encoding="utf-8")
    v3_rows = [json.loads(line) for line in raw_text.splitlines() if line.strip()]
    assert len(v3_rows) == 800

    jsonl_path = tmp_path / "paired_v3.jsonl"
    learning_path = tmp_path / "learning_v3.jsonl"
    summary_path = tmp_path / "paired_v3.summary.json"
    jsonl_path.write_text(raw_text, encoding="utf-8")
    learning_path.write_text('{"task": "t1", "learn_s": 1.2}\n', encoding="utf-8")

    repro = {
        **_clean_repro("blind_v3"),
        "completed_rows": len(v3_rows),
        "expected_task_count": len(v3_rows),
        "evidence_hashes": {
            "files": {
                jsonl_path.name: hashlib.sha256(jsonl_path.read_bytes()).hexdigest(),
                learning_path.name: hashlib.sha256(learning_path.read_bytes()).hexdigest(),
            }
        },
    }
    summary = blind_build_report(v3_rows, manifest={"tasks.json": "abc"}, ledger_summary={}, reproducibility=repro)
    assert summary["overall"]["compass"]["n"] == 399
    assert summary["overall"]["compass"]["total_attempted"] == 400
    assert summary["overall"]["compass"]["blocked_external"] == 1
    summary_path.write_text(json.dumps(summary), encoding="utf-8")

    # 1. Intact blind_v3 pair + learning evidence passes standalone validation on BOTH files!
    vj_ok = validate_report_file(jsonl_path)
    vs_ok = validate_report_file(summary_path)
    assert vj_ok["completed"] is True and vj_ok["valid"] is True and vj_ok["publishable"] is True
    assert vs_ok["completed"] is True and vs_ok["valid"] is True and vs_ok["publishable"] is True

    # 2. Removing the listed learning_*.jsonl file fails BOTH .jsonl and .summary.json!
    learning_path.unlink()
    vj_miss = validate_report_file(jsonl_path)
    vs_miss = validate_report_file(summary_path)
    assert vj_miss["valid"] is False and vj_miss["publishable"] is False
    assert vs_miss["valid"] is False and vs_miss["publishable"] is False

    # 2b. Round-6 P1: setting listed learning file SHA-256 to None or "" must fail BOTH .jsonl and .summary.json!
    learning_path.write_text('{"task": "t1", "learn_s": 999.0}\n', encoding="utf-8")
    for bad_digest in (None, ""):
        tampered_sum = json.loads(json.dumps(summary))
        tampered_sum["reproducibility"]["evidence_hashes"]["files"][learning_path.name] = bad_digest
        summary_path.write_text(json.dumps(tampered_sum), encoding="utf-8")
        vj_bad_sha = validate_report_file(jsonl_path)
        vs_bad_sha = validate_report_file(summary_path)
        assert vj_bad_sha["valid"] is False and vj_bad_sha["publishable"] is False
        assert vs_bad_sha["valid"] is False and vs_bad_sha["publishable"] is False

    # 3. Standalone summary (no companion JSONL) with inconsistent completed_rows, impossible n > total_attempted,
    #    or missing evidence_hashes fails!
    standalone = tmp_path / "only.summary.json"
    bad_summary = json.loads(json.dumps(summary))
    bad_summary["reproducibility"].pop("evidence_hashes", None)
    bad_summary["reproducibility"]["completed_rows"] = 999
    standalone.write_text(json.dumps(bad_summary), encoding="utf-8")
    v_standalone_bad = validate_report_file(standalone)
    assert v_standalone_bad["completed"] is False
    assert v_standalone_bad["valid"] is False
    assert v_standalone_bad["publishable"] is False

    # Impossible standalone counts: n=401 > total_attempted=400 must fail completed/valid/publishable!
    imp_summary = json.loads(json.dumps(summary))
    imp_summary["reproducibility"].pop("evidence_hashes", None)
    imp_summary["overall"]["compass"]["n"] = 401
    imp_summary["overall"]["browser_use"]["n"] = 401
    standalone.write_text(json.dumps(imp_summary), encoding="utf-8")
    v_standalone_imp = validate_report_file(standalone)
    assert v_standalone_imp["completed"] is False
    assert v_standalone_imp["valid"] is False
    assert v_standalone_imp["publishable"] is False

    # Standalone summary with matching completed_rows but NO evidence_hashes is still NOT publishable.
    bad_summary["reproducibility"]["completed_rows"] = 800
    standalone.write_text(json.dumps(bad_summary), encoding="utf-8")
    v_standalone_noev = validate_report_file(standalone)
    assert v_standalone_noev["publishable"] is False
    assert any("evidence_hashes" in r for r in v_standalone_noev["publishability_reasons"])

    # Round-7 P1a: Companion summary with intact JSONL + impossible n=401 > total_attempted=400 fails BOTH entry points!
    learning_path.write_text('{"task": "t1", "learn_s": 1.2}\n', encoding="utf-8")
    repro["evidence_hashes"]["files"][learning_path.name] = hashlib.sha256(learning_path.read_bytes()).hexdigest()
    comp_imp = json.loads(json.dumps(summary))
    comp_imp["reproducibility"] = repro
    comp_imp["overall"]["compass"]["n"] = 401
    comp_imp["overall"]["browser_use"]["n"] = 401
    summary_path.write_text(json.dumps(comp_imp), encoding="utf-8")
    vj_comp_imp = validate_report_file(jsonl_path)
    vs_comp_imp = validate_report_file(summary_path)
    assert vj_comp_imp["completed"] is False and vj_comp_imp["valid"] is False and vj_comp_imp["publishable"] is False
    assert vs_comp_imp["completed"] is False and vs_comp_imp["valid"] is False and vs_comp_imp["publishable"] is False

    # Round-8 P1a: Companion summary contradicting JSONL outcomes (399/0 instead of 397/2) OR n=400, blocked=0
    # fails BOTH .jsonl and .summary.json entry points!
    comp_fake_ok = json.loads(json.dumps(summary))
    comp_fake_ok["reproducibility"] = repro
    comp_fake_ok["overall"]["compass"]["correct"] = 399
    comp_fake_ok["overall"]["compass"]["wrong"] = 0
    summary_path.write_text(json.dumps(comp_fake_ok), encoding="utf-8")
    vj_fake = validate_report_file(jsonl_path)
    vs_fake = validate_report_file(summary_path)
    assert vj_fake["valid"] is False and vj_fake["publishable"] is False
    assert vs_fake["valid"] is False and vs_fake["publishable"] is False

    comp_fake_elig = json.loads(json.dumps(summary))
    comp_fake_elig["reproducibility"] = repro
    for arm_k in ("compass", "browser_use"):
        comp_fake_elig["overall"][arm_k]["n"] = 400
        comp_fake_elig["overall"][arm_k]["blocked_external"] = 0
        comp_fake_elig["overall"][arm_k]["correct"] = 398
        comp_fake_elig["overall"][arm_k]["wrong"] = 2
    summary_path.write_text(json.dumps(comp_fake_elig), encoding="utf-8")
    vj_elig = validate_report_file(jsonl_path)
    vs_elig = validate_report_file(summary_path)
    assert vj_elig["valid"] is False and vj_elig["publishable"] is False
    assert vs_elig["valid"] is False and vs_elig["publishable"] is False

    # Round-9 P2: changing overall.added_wrong from 0 to 1 while arms are unchanged fails BOTH entry points!
    comp_fake_aw = json.loads(json.dumps(summary))
    comp_fake_aw["reproducibility"] = repro
    comp_fake_aw["overall"]["added_wrong"] = 1
    summary_path.write_text(json.dumps(comp_fake_aw), encoding="utf-8")
    vj_aw = validate_report_file(jsonl_path)
    vs_aw = validate_report_file(summary_path)
    assert vj_aw["valid"] is False and vj_aw["publishable"] is False
    assert vs_aw["valid"] is False and vs_aw["publishable"] is False

    # Round-9 P1: setting reason="human check" on one wrong blind_v3 row uses the SAME eligibility predicate across
    # report generation, validation, and reconciliation (overall.n == eligible_pairs == 398)!
    hc_rows = json.loads(json.dumps(v3_rows))
    for r in hc_rows:
        if r.get("grade") == "wrong":
            r["reason"] = "human check"
            break
    hc_dir = tmp_path / "hc_case"
    hc_dir.mkdir()
    hc_jsonl = hc_dir / "paired_hc.jsonl"
    hc_sum_path = hc_dir / "paired_hc.summary.json"
    hc_jsonl.write_text("\n".join(json.dumps(r) for r in hc_rows) + "\n", encoding="utf-8")
    hc_repro = {
        **_clean_repro("blind_v3_hc"),
        "completed_rows": len(hc_rows),
        "expected_task_count": len(hc_rows),
        "evidence_hashes": {"files": {hc_jsonl.name: hashlib.sha256(hc_jsonl.read_bytes()).hexdigest()}},
    }
    hc_summary = blind_build_report(hc_rows, manifest={"tasks.json": "abc"}, ledger_summary={}, reproducibility=hc_repro)
    assert hc_summary["validity"]["eligible_pairs"] == 398
    assert hc_summary["overall"]["compass"]["n"] == 398
    assert hc_summary["overall"]["browser_use"]["n"] == 398
    hc_sum_path.write_text(json.dumps(hc_summary), encoding="utf-8")
    vj_hc = validate_report_file(hc_jsonl)
    vs_hc = validate_report_file(hc_sum_path)
    assert vj_hc["completed"] is True and vj_hc["valid"] is True and vj_hc["publishable"] is True
    assert vs_hc["completed"] is True and vs_hc["valid"] is True and vs_hc["publishable"] is True
    # And tampering overall.n back to 399 against eligible_pairs=398 fails BOTH entry points!
    hc_summary["overall"]["compass"]["n"] = 399
    hc_summary["overall"]["compass"]["blocked_external"] = 1
    hc_summary["overall"]["browser_use"]["n"] = 399
    hc_summary["overall"]["browser_use"]["blocked_external"] = 1
    hc_sum_path.write_text(json.dumps(hc_summary), encoding="utf-8")
    assert validate_report_file(hc_jsonl)["valid"] is False
    assert validate_report_file(hc_sum_path)["valid"] is False

    # Round-10 P2: tampering validity.eligible_pairs (398 vs overall.n=399) fails BOTH entry points!
    comp_fake_ep = json.loads(json.dumps(summary))
    comp_fake_ep["reproducibility"] = repro
    comp_fake_ep["validity"]["eligible_pairs"] = 398
    summary_path.write_text(json.dumps(comp_fake_ep), encoding="utf-8")
    assert validate_report_file(jsonl_path)["valid"] is False
    assert validate_report_file(summary_path)["valid"] is False

    # Round-10 P1: changing one wrong Compass row's replicate from 1 to "1" uses canonical row_task_key
    # consistently across build_report and file validators (eligible_pairs == overall.n == 399, added_wrong == 0)!
    str_rep_rows = json.loads(json.dumps(v3_rows))
    for r in str_rep_rows:
        if r.get("arm") == "compass" and r.get("grade") == "wrong":
            r["replicate"] = "1"
            break
    sr_dir = tmp_path / "str_rep_case"
    sr_dir.mkdir()
    sr_jsonl = sr_dir / "paired_sr.jsonl"
    sr_sum_path = sr_dir / "paired_sr.summary.json"
    sr_jsonl.write_text("\n".join(json.dumps(r) for r in str_rep_rows) + "\n", encoding="utf-8")
    sr_repro = {
        **_clean_repro("blind_v3_sr"),
        "completed_rows": len(str_rep_rows),
        "expected_task_count": len(str_rep_rows),
        "evidence_hashes": {"files": {sr_jsonl.name: hashlib.sha256(sr_jsonl.read_bytes()).hexdigest()}},
    }
    sr_summary = blind_build_report(str_rep_rows, manifest={"tasks.json": "abc"}, ledger_summary={}, reproducibility=sr_repro)
    assert sr_summary["validity"]["eligible_pairs"] == 399
    assert sr_summary["overall"]["compass"]["n"] == 399
    assert sr_summary["overall"]["browser_use"]["n"] == 399
    assert sr_summary["overall"]["added_wrong"] == 0
    sr_sum_path.write_text(json.dumps(sr_summary), encoding="utf-8")
    assert validate_report_file(sr_jsonl)["publishable"] is True
    assert validate_report_file(sr_sum_path)["publishable"] is True

    # Round-11 P1: replacing one expected task ID across both arms (keeping count & updating hash) ->
    # build_report marks completed=False, valid=False, publishable=False, and BOTH .summary.json AND .jsonl
    # preserve those negative flags!
    expected_keys = [f"r{r['replicate']}:{r['task_id']}" for r in v3_rows if r["arm"] == "compass"]
    swapped_rows = json.loads(json.dumps(v3_rows))
    orig_tid = swapped_rows[0]["task_id"]
    orig_rep = swapped_rows[0]["replicate"]
    for r in swapped_rows:
        if r["task_id"] == orig_tid and r["replicate"] == orig_rep:
            r["task_id"] = "substituted_task_999"
    sw_dir = tmp_path / "swap_id_case"
    sw_dir.mkdir()
    sw_jsonl = sw_dir / "paired_sw.jsonl"
    sw_sum_path = sw_dir / "paired_sw.summary.json"
    sw_jsonl.write_text("\n".join(json.dumps(r) for r in swapped_rows) + "\n", encoding="utf-8")
    sw_repro = {
        **_clean_repro("blind_v3_sw"),
        "completed_rows": len(swapped_rows),
        "expected_task_count": len(swapped_rows),
        "evidence_hashes": {"files": {sw_jsonl.name: hashlib.sha256(sw_jsonl.read_bytes()).hexdigest()}},
    }
    sw_summary = blind_build_report(
        swapped_rows,
        manifest={"tasks.json": "abc"},
        ledger_summary={},
        reproducibility=sw_repro,
        expected_task_keys=expected_keys,
    )
    assert sw_summary["completed"] is False and sw_summary["valid"] is False and sw_summary["publishable"] is False
    sw_sum_path.write_text(json.dumps(sw_summary), encoding="utf-8")
    vj_sw = validate_report_file(sw_jsonl)
    vs_sw = validate_report_file(sw_sum_path)
    assert vj_sw["completed"] is False and vj_sw["valid"] is False and vj_sw["publishable"] is False
    assert vs_sw["completed"] is False and vs_sw["valid"] is False and vs_sw["publishable"] is False

    # Round-11 P2: removing `overall` and `bars` from a companion summary while tampering `validity.eligible_pairs=398`
    # against 399 raw eligible pairs still fails BOTH .jsonl and .summary.json!
    stripped_sum = json.loads(json.dumps(summary))
    stripped_sum["reproducibility"] = repro
    stripped_sum.pop("overall", None)
    stripped_sum.pop("bars", None)
    stripped_sum["validity"]["eligible_pairs"] = 398
    summary_path.write_text(json.dumps(stripped_sum), encoding="utf-8")
    assert validate_report_file(jsonl_path)["valid"] is False
    assert validate_report_file(summary_path)["valid"] is False

    # Round-7 P1b: Standalone summary (with valid learning evidence) where unsure is removed + correct=401,
    # or overall={}, must fail closed!
    standalone_dir = tmp_path / "standalone_case"
    standalone_dir.mkdir()
    standalone_learn = standalone_dir / "learning_v3.jsonl"
    standalone_learn.write_text('{"task": "t1", "learn_s": 1.2}\n', encoding="utf-8")
    sa_repro = {
        **_clean_repro("blind_v3"),
        "completed_rows": 800,
        "expected_task_count": 800,
        "evidence_hashes": {
            "files": {standalone_learn.name: hashlib.sha256(standalone_learn.read_bytes()).hexdigest()}
        },
    }
    sa_missing_unsure = json.loads(json.dumps(summary))
    sa_missing_unsure["reproducibility"] = sa_repro
    sa_missing_unsure["overall"]["compass"].pop("unsure", None)
    sa_missing_unsure["overall"]["compass"]["correct"] = 401
    sa_path = standalone_dir / "only_valid_learn.summary.json"
    sa_path.write_text(json.dumps(sa_missing_unsure), encoding="utf-8")
    v_sa_mu = validate_report_file(sa_path)
    assert v_sa_mu["valid"] is False and v_sa_mu["publishable"] is False

    sa_empty_overall = json.loads(json.dumps(summary))
    sa_empty_overall["reproducibility"] = sa_repro
    sa_empty_overall["overall"] = {}
    sa_path.write_text(json.dumps(sa_empty_overall), encoding="utf-8")
    v_sa_empty = validate_report_file(sa_path)
    assert v_sa_empty["completed"] is False and v_sa_empty["valid"] is False and v_sa_empty["publishable"] is False


def test_runner_generated_traces_and_logs_evidence_hashes_verify_cleanly(tmp_path: Path) -> None:
    """Round-7 P0 regression: runner-generated traces/ and logs/ evidence hashes pass intact and fail when tampered."""
    from benchmarks.reproducibility import hash_evidence_files

    c_rows, b_rows = _valid_pair_rows(2)
    c_dir = tmp_path / "set1_r1_compass_01"
    b_dir = tmp_path / "set1_r1_browser_use_01"
    (c_dir / "traces").mkdir(parents=True)
    (b_dir / "logs").mkdir(parents=True)

    (c_dir / "rows.jsonl").write_text("\n".join(json.dumps(r) for r in c_rows) + "\n", encoding="utf-8")
    (b_dir / "rows.jsonl").write_text("\n".join(json.dumps(r) for r in b_rows) + "\n", encoding="utf-8")
    trace_file = c_dir / "traces" / "run_001.json"
    log_file = b_dir / "logs" / "task_0.json"
    trace_file.write_text('{"steps": ["click"]}\n', encoding="utf-8")
    log_file.write_text('[{"turn": 1}]\n', encoding="utf-8")

    # 1. New producer format (base_dir=outdir -> "traces/run_001.json", "logs/task_0.json", "rows.jsonl").
    c_ev_new = hash_evidence_files(c_dir / "traces", extra_files=[c_dir / "rows.jsonl"], base_dir=c_dir)
    b_ev_new = hash_evidence_files(b_dir / "logs", extra_files=[b_dir / "rows.jsonl"], base_dir=b_dir)
    assert "traces/run_001.json" in c_ev_new["files"]
    assert "logs/task_0.json" in b_ev_new["files"]
    (c_dir / "metadata.json").write_text(json.dumps({
        **_clean_repro("c"), "completed_rows": 2, "expected_task_count": 2, "evidence_hashes": c_ev_new,
    }), encoding="utf-8")
    (b_dir / "metadata.json").write_text(json.dumps({
        **_clean_repro("b"), "completed_rows": 2, "expected_task_count": 2, "evidence_hashes": b_ev_new,
    }), encoding="utf-8")
    out_new = actions_compare.main(str(c_dir), str(b_dir))
    assert out_new["completed"] is True and out_new["valid"] is True and out_new["publishable"] is True

    # 2. Legacy producer format (base_dir omitted -> "run_001.json", "task_0.json", "rows.jsonl") also verifies cleanly!
    c_ev_old = hash_evidence_files(c_dir / "traces", extra_files=[c_dir / "rows.jsonl"])
    b_ev_old = hash_evidence_files(b_dir / "logs", extra_files=[b_dir / "rows.jsonl"])
    (c_dir / "metadata.json").write_text(json.dumps({
        **_clean_repro("c"), "completed_rows": 2, "expected_task_count": 2, "evidence_hashes": c_ev_old,
    }), encoding="utf-8")
    (b_dir / "metadata.json").write_text(json.dumps({
        **_clean_repro("b"), "completed_rows": 2, "expected_task_count": 2, "evidence_hashes": b_ev_old,
    }), encoding="utf-8")
    out_old = actions_compare.main(str(c_dir), str(b_dir))
    assert out_old["completed"] is True and out_old["valid"] is True and out_old["publishable"] is True

    # 3. Tampering with a hashed trace file fails closed!
    trace_file.write_text('{"steps": ["tampered"]}\n', encoding="utf-8")
    out_tampered = actions_compare.main(str(c_dir), str(b_dir))
    assert out_tampered["completed"] is False and out_tampered["valid"] is False and out_tampered["publishable"] is False

    # 4. Round-8 P1b: Relocating an explicit path `traces/run_001.json` into `logs/traces/run_001.json` must FAIL!
    trace_file.write_text('{"steps": ["click"]}\n', encoding="utf-8")
    (c_dir / "metadata.json").write_text(json.dumps({
        **_clean_repro("c"), "completed_rows": 2, "expected_task_count": 2, "evidence_hashes": c_ev_new,
    }), encoding="utf-8")
    (b_dir / "metadata.json").write_text(json.dumps({
        **_clean_repro("b"), "completed_rows": 2, "expected_task_count": 2, "evidence_hashes": b_ev_new,
    }), encoding="utf-8")
    relocated = c_dir / "logs" / "traces" / "run_001.json"
    relocated.parent.mkdir(parents=True)
    relocated.write_text(trace_file.read_text(encoding="utf-8"), encoding="utf-8")
    trace_file.unlink()
    out_reloc = actions_compare.main(str(c_dir), str(b_dir))
    assert out_reloc["completed"] is False and out_reloc["valid"] is False and out_reloc["publishable"] is False

