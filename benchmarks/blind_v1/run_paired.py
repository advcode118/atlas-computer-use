"""Paired blind benchmark runner: Compass v1 vs unmodified Browser Use (1.0.12).

Protocol:
- Verifies benchmarks/blind_v1/MANIFEST.sha256 before running (fail-closed if modified).
- Runs 20 fresh public read-only sites x (5 learn + 5 sibling/reworded) = 200 tasks.
- Paired, identical conditions vs unmodified Browser Use, counterbalanced arm order, run twice
  (Replicate 1 and Replicate 2 each starting from a fresh empty Compass SQLite DB).
- Grades both arms identically with the independent live oracle (oracle.py) fetched at run time.
- Reports correct / wrong / unsure, mean and p90 wall time per verified correct completion
  INCLUDING failed attempts, fallback, and learning time, model calls and cost, sibling reuse rate;
  cold separate from learned.
"""
from __future__ import annotations

import argparse
import concurrent.futures
import hashlib
import json
import math
import os
import sys
import tempfile
import threading
import time
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "atlas"))

from benchmarks.blind_v1.oracle import fetch_ground_truth, grade_answer  # noqa: E402
from benchmarks.integrity import (  # noqa: E402
    is_excluded_pair_row,
    nearest_rank_percentile,
    parse_nonneg_int,
    preflight_check,
    validate_paired_rows,
)
from benchmarks.reproducibility import collect_reproducibility_metadata, hash_evidence_files  # noqa: E402
from compass.browser_use import run_browser_use_sync  # noqa: E402
from compass.engine import Compass  # noqa: E402
from compass.spend import SpendLedger  # noqa: E402

BLIND_DIR = Path(__file__).resolve().parent
DEFAULT_LEDGER = Path.home() / ".cu-optimisation" / "openai-spend-compass-v1.json"


def verify_manifest() -> dict[str, str]:
    manifest_path = BLIND_DIR / "MANIFEST.sha256"
    hashes: dict[str, str] = {}
    for line in manifest_path.read_text(encoding="utf-8").strip().splitlines():
        expected, fname = line.split()
        actual = hashlib.sha256((BLIND_DIR / fname).read_bytes()).hexdigest()
        if actual != expected:
            raise RuntimeError(f"MANIFEST MISMATCH for {fname}: expected {expected}, got {actual}")
        hashes[fname] = actual
    return hashes


def percentile(values: list[float], pct: float) -> float:
    return nearest_rank_percentile(values, pct / 100.0)


def _safe_nonneg_float(val: Any) -> float | None:
    if isinstance(val, bool) or val is None:
        return None
    try:
        x = float(val)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(x) or x < 0.0:
        return None
    return x


def _is_external_block(reason: str) -> bool:
    low = (reason or "").lower()
    return any(
        tok in low
        for tok in (
            "captcha",
            "verify you are human",
            "just a moment",
            "cf-chl",
            "cloudflare",
            "http 403",
            "403 forbidden",
            "http 429",
            "too many requests",
            "rate limit",
            "access denied",
        )
    )


def summarize_rows(rows: list[dict[str, Any]], *, arm: str) -> dict[str, Any]:
    """Compute honest benchmark metrics including ALL wall time/cost across failed attempts, fallback & learning."""
    sub_all = [r for r in rows if r.get("arm") == arm]
    blocked = [r for r in sub_all if r.get("grade") in ("oracle_error", "blocked_external")]
    sub = [r for r in sub_all if r.get("grade") not in ("oracle_error", "blocked_external")]
    n = len(sub)
    correct = [r for r in sub if r.get("grade") == "correct"]
    wrong = [r for r in sub if r.get("grade") == "wrong"]
    unsure = [r for r in sub if r.get("grade") == "unsure"]
    n_correct = len(correct)

    wall_vals = [v for r in sub if (v := _safe_nonneg_float(r.get("elapsed_s"))) is not None]
    wall_correct = [v for r in correct if (v := _safe_nonneg_float(r.get("elapsed_s"))) is not None]
    call_vals = [v for r in sub if (v := parse_nonneg_int(r.get("model_calls"))) is not None]
    usd_vals = [v for r in sub if (v := _safe_nonneg_float(r.get("usd"))) is not None]

    total_wall = sum(wall_vals)
    total_calls = sum(call_vals)
    total_usd = sum(usd_vals)

    # Mean wall time per verified correct completion INCLUDING all failed/unsure/fallback/learning overhead!
    mean_wall_per_verified = (total_wall / n_correct) if n_correct else 0.0
    mean_wall_all = (total_wall / n) if n else 0.0
    p90_wall_all = percentile(wall_vals, 90.0)
    p90_wall_correct = percentile(wall_correct, 90.0)
    median_wall_all = percentile(wall_vals, 50.0)

    reused = [r for r in sub if r.get("reused")]
    by_source: dict[str, int] = {}
    for r in sub:
        src = str(r.get("source") or arm)
        by_source[src] = by_source.get(src, 0) + 1

    return {
        "n": n,
        "total_attempted": len(sub_all),
        "blocked_external": len(blocked),
        "correct": n_correct,
        "wrong": len(wrong),
        "unsure": len(unsure),
        "accuracy_pct": round(100.0 * n_correct / n, 2) if n else 0.0,
        "total_wall_s": round(total_wall, 2),
        "mean_wall_s": round(mean_wall_all, 2),
        "mean_wall_per_verified_s": round(mean_wall_per_verified, 2),
        "median_wall_s": round(median_wall_all, 2),
        "p90_wall_s": round(p90_wall_all, 2),
        "p90_wall_correct_s": round(p90_wall_correct, 2),
        "model_calls": total_calls,
        "usd": round(total_usd, 6),
        "usd_per_verified": round(total_usd / n_correct, 6) if n_correct else 0.0,
        "reuse_hits": len(reused),
        "reuse_rate_pct": round(100.0 * len(reused) / n, 2) if n else 0.0,
        "by_source": by_source,
    }


def _run_site_replicate(
    site_id: str,
    site_tasks: list[dict[str, Any]],
    *,
    replicate: int,
    model: str,
    effort: str,
    ledger: SpendLedger,
    api_key: str | None,
    timeout_s: float,
    out_jsonl: Path,
    write_lock: threading.Lock,
) -> list[dict[str, Any]]:
    """Run all 10 tasks (5 learn -> 5 sibling) for one site in one replicate with paired BU comparison."""
    rows: list[dict[str, Any]] = []
    # Counterbalance starting order across sites & replicates so both arms see identical live conditions
    site_num = int(site_id.split("_")[0][1:]) if site_id[1:3].isdigit() else 0

    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as td:
        db_path = Path(td) / f"compass_r{replicate}_{site_id}.db"
        compass_eng = Compass(
            db_path=db_path,
            model=model,
            effort=effort,
            api_key=api_key,
            ledger=ledger,
            headless=True,
        )
        try:
            for idx, task in enumerate(site_tasks):
                compass_first = ((site_num + replicate + idx) % 2 == 0)
                arms_order = ("compass", "browser_use") if compass_first else ("browser_use", "compass")

                # Fetch live ground truth right at the paired run moment
                try:
                    truth = fetch_ground_truth(task["oracle"])
                except Exception as exc:  # noqa: BLE001
                    truth = {"expected": "", "match": "text", "oracle_error": f"{type(exc).__name__}: {exc}"}

                for arm in arms_order:
                    if arm == "compass":
                        res = compass_eng.run(
                            task["task"],
                            task["start_url"],
                            fallback=True,
                            learn=True,
                            max_time_s=timeout_s,
                        )
                        grade = (
                            "oracle_error"
                            if truth.get("oracle_error")
                            else grade_answer(res.answer, truth, status=res.status)
                        )
                        if grade == "unsure" and _is_external_block(res.reason or ""):
                            grade = "blocked_external"
                        row = {
                            "replicate": replicate,
                            "task_id": task["id"],
                            "site_id": task["site_id"],
                            "phase": task["phase"],
                            "kind": task["kind"],
                            "dynamic": task["dynamic"],
                            "arm": "compass",
                            "order": "first" if compass_first else "second",
                            "status": res.status,
                            "source": res.source,
                            "reused": res.reused,
                            "learned": res.learned,
                            "skill_id": res.skill_id or "",
                            "answer": res.answer,
                            "expected": truth.get("expected", ""),
                            "grade": grade,
                            "elapsed_s": round(res.elapsed_s, 3),
                            "model_calls": res.model_calls,
                            "usd": round(res.usd, 6),
                            "reason": res.reason or "",
                        }
                    else:
                        bu = run_browser_use_sync(
                            task["task"],
                            task["start_url"],
                            model=model,
                            effort=effort,
                            api_key=api_key,
                            ledger=ledger,
                            max_steps=30,
                            timeout_s=timeout_s,
                            headless=True,
                            tag="blind_v1_browser_use",
                        )
                        status = "completed" if bu.ok else "unsure"
                        grade = (
                            "oracle_error"
                            if truth.get("oracle_error")
                            else grade_answer(bu.answer, truth, status=status)
                        )
                        if grade == "unsure" and _is_external_block(bu.error or ""):
                            grade = "blocked_external"
                        row = {
                            "replicate": replicate,
                            "task_id": task["id"],
                            "site_id": task["site_id"],
                            "phase": task["phase"],
                            "kind": task["kind"],
                            "dynamic": task["dynamic"],
                            "arm": "browser_use",
                            "order": "second" if compass_first else "first",
                            "status": status,
                            "source": "browser_use",
                            "reused": False,
                            "learned": False,
                            "skill_id": "",
                            "answer": bu.answer,
                            "expected": truth.get("expected", ""),
                            "grade": grade,
                            "elapsed_s": round(bu.elapsed_s, 3),
                            "model_calls": bu.model_calls,
                            "usd": round(bu.usd, 6),
                            "reason": bu.error or "",
                        }
                    rows.append(row)
                    with write_lock:
                        with out_jsonl.open("a", encoding="utf-8") as fh:
                            fh.write(json.dumps(row, ensure_ascii=False) + "\n")
                        print(
                            f"[r{replicate}] {row['task_id']:22s} {row['arm']:11s} {row['grade']:7s} "
                            f"{row['elapsed_s']:5.1f}s calls={row['model_calls']:2d} ${row['usd']:.4f} "
                            f"src={row['source']}",
                            flush=True,
                        )
        finally:
            compass_eng.close()
    return rows


def build_report(
    rows: list[dict[str, Any]],
    *,
    manifest: dict[str, str],
    ledger_summary: dict[str, Any],
    reproducibility: dict[str, Any] | None = None,
    expected_task_keys: list[str] | None = None,
) -> dict[str, Any]:
    # Split cold (learn phase: task 1 of each site is strictly cold; tasks 2..5 may already reuse!)
    # We report BOTH:
    # 1. phase == "learn" vs phase == "sibling"
    # 2. strictly cold (learn_1 on each site) vs learned+sibling (learn_2..5 + sib_1..5) AND sibling-only (sib_1..5)
    c_all = [r for r in rows if r.get("arm") == "compass"]
    b_all = [r for r in rows if r.get("arm") == "browser_use"]
    validity = validate_paired_rows(
        c_all,
        b_all,
        treatment_arm="compass",
        baseline_arm="browser_use",
        expected_task_keys=expected_task_keys,
        baseline_expect_model_calls=True,
        treatment_expect_model_calls=False,
        require_treatment_call_telemetry=True,
        required_calls_field="model_calls",
        require_status=True,
        require_cost=True,
        required_timing_field="elapsed_s",
        require_grade=True,
        require_answer_field=True,
        reproducibility=reproducibility,
    )

    learn_rows = [r for r in rows if r["phase"] == "learn"]
    sib_rows = [r for r in rows if r["phase"] == "sibling"]
    cold_first_rows = [r for r in rows if r["task_id"].endswith("_learn_1")]
    learned_plus_sib_rows = [r for r in rows if not r["task_id"].endswith("_learn_1")]
    dynamic_rows = [r for r in rows if r["dynamic"]]

    def pair(subset: list[dict[str, Any]]) -> dict[str, Any]:
        c_by = {(r.get("replicate"), r.get("task_id")): r for r in subset if r.get("arm") == "compass"}
        b_by = {(r.get("replicate"), r.get("task_id")): r for r in subset if r.get("arm") == "browser_use"}
        shared = set(c_by) & set(b_by)
        eligible = {
            k for k in shared
            if not is_excluded_pair_row(c_by[k], arm_name="compass")
            and not is_excluded_pair_row(b_by[k], arm_name="browser_use")
        }
        eligible_subset = [
            r for r in subset
            if (r.get("replicate"), r.get("task_id")) in eligible
        ]
        c = summarize_rows(eligible_subset, arm="compass")
        b = summarize_rows(eligible_subset, arm="browser_use")
        c["total_attempted"] = len(c_by)
        b["total_attempted"] = len(b_by)
        c["blocked_external"] = len(c_by) - len(eligible)
        b["blocked_external"] = len(b_by) - len(eligible)
        lost = sum(b_by[k].get("grade") == "correct" and c_by[k].get("grade") != "correct" for k in eligible)
        recovered = sum(b_by[k].get("grade") != "correct" and c_by[k].get("grade") == "correct" for k in eligible)
        speedup = round(b["mean_wall_per_verified_s"] / c["mean_wall_per_verified_s"], 2) if c["mean_wall_per_verified_s"] > 0 else 0.0
        cost_ratio = round(b["usd_per_verified"] / c["usd_per_verified"], 2) if c["usd_per_verified"] > 0 else 0.0
        return {
            "compass": c,
            "browser_use": b,
            "added_wrong": c["wrong"] - b["wrong"],
            "baseline_successes_lost": lost,
            "baseline_failures_recovered": recovered,
            "speedup_mean_per_verified": speedup,
            "cost_savings_ratio": cost_ratio,
        }

    overall = pair(rows)
    sibling = pair(sib_rows)
    learned_all = pair(learned_plus_sib_rows)
    bars = {
        "valid_run": validity["valid"],
        "zero_added_wrong_overall": overall["compass"]["n"] > 0 and overall["compass"]["wrong"] <= overall["browser_use"]["wrong"],
        "zero_added_wrong_sibling": sibling["compass"]["n"] > 0 and sibling["compass"]["wrong"] <= sibling["browser_use"]["wrong"],
        "no_material_completion_loss": (
            overall["compass"]["n"] > 0
            and overall["browser_use"]["correct"] > 0
            and (overall["compass"]["accuracy_pct"] - overall["browser_use"]["accuracy_pct"]) >= -3.0
        ),
        "speedup_ge_3x_learned_plus_sibling": learned_all["compass"]["n"] > 0 and learned_all["speedup_mean_per_verified"] >= 3.0,
        "speedup_ge_3x_sibling_only": sibling["compass"]["n"] > 0 and sibling["speedup_mean_per_verified"] >= 3.0,
        "sibling_reuse_ge_60pct": sibling["compass"]["n"] > 0 and sibling["compass"]["reuse_rate_pct"] >= 60.0,
    }
    return {
        "completed": validity["completed"],
        "valid": validity["valid"],
        "publishable": validity["publishable"],
        "validity": validity,
        "reproducibility": reproducibility,
        "manifest": manifest,
        "ledger": ledger_summary,
        "overall": overall,
        "cold_first_per_site": pair(cold_first_rows),
        "learn_phase": pair(learn_rows),
        "learned_plus_sibling": learned_all,
        "sibling_phase": sibling,
        "dynamic_sites_only": pair(dynamic_rows),
        "bars": bars,
        "all_bars_passed": validity["valid"] and all(bars.values()),
    }


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description="Run paired Compass v1 vs Browser Use blind benchmark.")
    parser.add_argument("--replicates", type=int, default=2, help="Number of full paired replicates (default: 2)")
    parser.add_argument("--sites", default="", help="Optional comma-separated site_id subset (e.g. s01_npr,s05_rubygems)")
    parser.add_argument("--workers", type=int, default=3, help="Parallel site workers (default: 3)")
    parser.add_argument("--model", default="gpt-6.1-sol")
    parser.add_argument("--effort", default="medium")
    parser.add_argument("--timeout", type=float, default=120.0)
    parser.add_argument("--cap-usd", type=float, default=100.0)
    parser.add_argument("--ledger", default=str(DEFAULT_LEDGER))
    parser.add_argument("--out-dir", default=str(ROOT / "benchmarks" / "blind_v1" / "results"))
    args = parser.parse_args(argv)

    manifest = verify_manifest()
    tasks: list[dict[str, Any]] = json.loads((BLIND_DIR / "tasks.json").read_text(encoding="utf-8"))
    if args.sites:
        wanted = {s.strip() for s in args.sites.split(",") if s.strip()}
        tasks = [t for t in tasks if t["site_id"] in wanted]

    by_site: dict[str, list[dict[str, Any]]] = {}
    for t in tasks:
        by_site.setdefault(t["site_id"], []).append(t)

    out_dir = Path(args.out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    preflight_check(
        tasks_path=BLIND_DIR / "tasks.json",
        manifest_sha256_path=BLIND_DIR / "MANIFEST.sha256",
        outdir=out_dir,
        ledger_path=args.ledger,
        cap_usd=args.cap_usd,
        require_api_key=True,
        require_browser=True,
        require_browser_use=True,
        strict=True,
    )
    repro = collect_reproducibility_metadata(
        repo_root=ROOT,
        benchmark=BLIND_DIR.name,
        model=args.model,
        effort=args.effort,
        workload_path=BLIND_DIR / "tasks.json",
        grader_path=BLIND_DIR / "oracle.py",
        configuration={"replicates": args.replicates, "sites": args.sites, "workers": args.workers},
        execution_budgets={"timeout_s": args.timeout, "cap_usd": args.cap_usd, "max_steps": 30},
        detect_browser=True,
    )
    stamp = time.strftime("%Y%m%d_%H%M%S", time.gmtime())
    out_jsonl = out_dir / f"paired_{stamp}.jsonl"
    out_summary = out_dir / f"paired_{stamp}.summary.json"

    ledger = SpendLedger(args.ledger, cap_usd=args.cap_usd)
    os.environ["COMPASS_SPEND_LEDGER"] = str(ledger.path)
    os.environ["COMPASS_SPEND_CAP_USD"] = str(args.cap_usd)

    write_lock = threading.Lock()
    all_rows: list[dict[str, Any]] = []

    for rep in range(1, args.replicates + 1):
        print(f"=== Starting Replicate {rep}/{args.replicates} ({len(by_site)} sites, {len(tasks)} tasks) ===", flush=True)
        with concurrent.futures.ThreadPoolExecutor(max_workers=max(1, args.workers)) as pool:
            futs = [
                pool.submit(
                    _run_site_replicate,
                    sid,
                    stasks,
                    replicate=rep,
                    model=args.model,
                    effort=args.effort,
                    ledger=ledger,
                    api_key=None,
                    timeout_s=args.timeout,
                    out_jsonl=out_jsonl,
                    write_lock=write_lock,
                )
                for sid, stasks in sorted(by_site.items())
            ]
            for f in futs:
                all_rows.extend(f.result())

    repro["completed_rows"] = len(all_rows)
    repro["expected_task_count"] = 2 * args.replicates * len(tasks)
    repro["evidence_hashes"] = hash_evidence_files(None, extra_files=[out_jsonl])
    expected_keys = [f"r{rep}:{t['id']}" for rep in range(1, args.replicates + 1) for t in tasks]
    report = build_report(
        all_rows,
        manifest=manifest,
        ledger_summary=ledger.summary(),
        reproducibility=repro,
        expected_task_keys=expected_keys,
    )
    out_summary.write_text(json.dumps(report, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    print(f"\n=== SUMMARY ({out_summary}) ===")
    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    main()
