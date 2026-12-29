"""Paired blind_v2 benchmark runner: Compass v1 vs unmodified Browser Use (1.0.12).

Identical protocol to blind_v1, running on the fresh pre-registered blind_v2 suite
(20 unseen public read-only sites x 10 tasks x 2 replicates = 400 paired tasks = 800 runs).
"""
from __future__ import annotations

import argparse
import concurrent.futures
import hashlib
import json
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

from benchmarks.blind_v1.run_paired import _is_external_block, build_report  # noqa: E402
from benchmarks.blind_v2.oracle import fetch_ground_truth, grade_answer  # noqa: E402
from benchmarks.integrity import preflight_check  # noqa: E402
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


def _run_site_replicate(
    site_id: str,
    site_tasks: list[dict[str, Any]],
    *,
    replicate: int,
    model: str,
    effort: str,
    ledger: SpendLedger,
    timeout_s: float,
    out_jsonl: Path,
    write_lock: threading.Lock,
) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    parts = site_id.split("_")
    site_num = int(parts[1]) if len(parts) > 1 and parts[1].isdigit() else 0

    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as td:
        db_path = Path(td) / f"compass_v2_r{replicate}_{site_id}.db"
        compass_eng = Compass(
            db_path=db_path,
            model=model,
            effort=effort,
            ledger=ledger,
            headless=True,
        )
        try:
            for idx, task in enumerate(site_tasks):
                compass_first = ((site_num + replicate + idx) % 2 == 0)
                arms_order = ("compass", "browser_use") if compass_first else ("browser_use", "compass")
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
                            ledger=ledger,
                            max_steps=30,
                            timeout_s=timeout_s,
                            headless=True,
                            tag="blind_v2_browser_use",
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
                            f"[r{replicate}] {row['task_id']:24s} {row['arm']:11s} {row['grade']:7s} "
                            f"{row['elapsed_s']:5.1f}s calls={row['model_calls']:2d} ${row['usd']:.4f} "
                            f"src={row['source']}",
                            flush=True,
                        )
        finally:
            compass_eng.close()
    return rows


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description="Run paired Compass v1 vs Browser Use blind_v2 benchmark.")
    parser.add_argument("--replicates", type=int, default=2)
    parser.add_argument("--sites", default="")
    parser.add_argument("--workers", type=int, default=4)
    parser.add_argument("--model", default="gpt-6.1-sol")
    parser.add_argument("--effort", default="medium")
    parser.add_argument("--timeout", type=float, default=120.0)
    parser.add_argument("--cap-usd", type=float, default=100.0)
    parser.add_argument("--ledger", default=str(DEFAULT_LEDGER))
    parser.add_argument("--out-dir", default=str(ROOT / "benchmarks" / "blind_v2" / "results"))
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
    # Include both the suite's oracle (fetch_ground_truth) and blind_v2/oracle.py (executing grade_answer for blind_v2..v4).
    grader_files = tuple(dict.fromkeys([str(BLIND_DIR / "oracle.py"), str(Path(__file__).resolve().with_name("oracle.py"))]))
    repro = collect_reproducibility_metadata(
        repo_root=ROOT,
        benchmark=BLIND_DIR.name,
        model=args.model,
        effort=args.effort,
        workload_path=BLIND_DIR / "tasks.json",
        grader_paths=grader_files,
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
        print(f"=== blind_v2 Replicate {rep}/{args.replicates} ({len(by_site)} sites, {len(tasks)} tasks) ===", flush=True)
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
    extra_ev = [out_jsonl, *sorted(out_dir.glob(f"learning_{stamp[:8]}*.jsonl"))]
    repro["evidence_hashes"] = hash_evidence_files(None, extra_files=extra_ev)
    expected_keys = [f"r{rep}:{t['id']}" for rep in range(1, args.replicates + 1) for t in tasks]
    report = build_report(
        all_rows,
        manifest=manifest,
        ledger_summary=ledger.summary(),
        reproducibility=repro,
        expected_task_keys=expected_keys,
    )
    out_summary.write_text(json.dumps(report, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    print(f"\n=== BLIND_V2 SUMMARY ({out_summary}) ===")
    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    main()
