"""Offline tests for benchmarks/integrity.py and paired runner validity gates ($0 spend)."""
from __future__ import annotations

import hashlib
import json
from pathlib import Path

import pytest

from benchmarks.actions_v1 import compare as actions_compare
from benchmarks.blind_v1.run_paired import build_report as blind_build_report
from benchmarks.integrity import (
    BLANK_HTML_SHA256S,
    EMPTY_BYTES_SHA256,
    PreflightError,
    classify_row_outcome,
    preflight_check,
    validate_compass_first_report,
    validate_paired_rows,
)


def _valid_pair_rows(n: int = 4) -> tuple[list[dict], list[dict]]:
    c_rows, b_rows = [], []
    for i in range(n):
        c_rows.append({
            "replicate": 0,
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
            "replicate": 0,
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


def test_valid_paired_run_allows_zero_call_compass_replays() -> None:
    c_rows, b_rows = _valid_pair_rows(4)
    v = validate_paired_rows(c_rows, b_rows, treatment_arm="compass", baseline_arm="browser_use")
    assert v["completed"] is True
    assert v["valid"] is True
    assert v["publishable"] is True
    assert v["matched_pairs"] == 4
    assert v["validity_reasons"] == []
    assert v["arms"]["compass"]["zero_call_rows"] == []
    assert v["arms"]["browser_use"]["zero_call_rows"] == []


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
    assert v["task_identity_check"]["only_in_compass"] == ["r0:task_2"]
    assert v["task_identity_check"]["only_in_browser_use"] == ["r0:completely_different_task"]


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
    assert classify_row_outcome(abstain_row) == "genuine_abstention"
    assert classify_row_outcome(ext_row) == "external_block"


def test_actions_compare_blocks_invalid_zero_call_baseline(tmp_path: Path) -> None:
    c_dir = tmp_path / "run_compass_01"
    b_dir = tmp_path / "run_bu_01"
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


def test_blind_build_report_gates_all_bars_on_validity() -> None:
    rows = []
    for arm in ("compass", "browser_use"):
        for idx in range(1, 3):
            phase = "learn" if idx == 1 else "sibling"
            rows.append({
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
    rep = blind_build_report(rows, manifest={"tasks.json": "abc"}, ledger_summary={})
    assert rep["completed"] is True
    assert rep["valid"] is False
    assert rep["publishable"] is False
    assert rep["bars"]["valid_run"] is False
    assert rep["all_bars_passed"] is False


def test_preflight_check_validates_manifest_ledger_and_api_key(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    tasks = tmp_path / "tasks.json"
    tasks.write_text('{"dev": []}', encoding="utf-8")
    good_sha = hashlib.sha256(tasks.read_bytes()).hexdigest()
    manifest = tmp_path / "MANIFEST.sha256"
    manifest.write_text(f"{good_sha} tasks.json\n", encoding="utf-8")
    ledger = tmp_path / "ledger.json"
    ledger.write_text(json.dumps({"running_total_usd": 1.0}), encoding="utf-8")
    outdir = tmp_path / "out"

    monkeypatch.setenv("OPENAI_API_KEY", "sk-test-preflight")
    res = preflight_check(
        tasks_path=tasks,
        manifest_sha256_path=manifest,
        outdir=outdir,
        ledger_path=ledger,
        cap_usd=5.0,
        require_api_key=True,
        require_browser=False,
        strict=True,
    )
    assert res.ok is True
    assert res.checks["manifest"]["ok"] is True
    assert res.checks["spend_ledger"]["ok"] is True

    # Tampered manifest must fail strict preflight.
    tasks.write_text('{"dev": [1]}', encoding="utf-8")
    with pytest.raises(PreflightError, match="manifest verification failed"):
        preflight_check(
            tasks_path=tasks,
            manifest_sha256_path=manifest,
            outdir=outdir,
            ledger_path=ledger,
            cap_usd=5.0,
            strict=True,
        )

    # Spend ledger at cap must fail strict preflight.
    ledger.write_text(json.dumps({"running_total_usd": 5.0}), encoding="utf-8")
    with pytest.raises(PreflightError, match="spend ledger"):
        preflight_check(ledger_path=ledger, cap_usd=5.0, strict=True)
