"""CLI runner for the two-track mega_bench_v2 development/comparative benchmark.

Examples:
  # Dry run (zero paid calls)
  python -m atlas.eval.mega_bench.run_mega_bench --dry-run

  # Track 1 (Atomic: Atlas Direct Cold/Warm/Shape vs Playwright MCP Cold vs Browser-Use Cold)
  python -m atlas.eval.mega_bench.run_mega_bench --track 1 --out results/track1.jsonl

  # Track 2 (Multi-Step: Compass Cold/Warm + CompassMCP Cold/Warm vs Playwright MCP Cold vs Browser-Use Cold)
  python -m atlas.eval.mega_bench.run_mega_bench --track 2 --out results/track2.jsonl
"""
from __future__ import annotations

import argparse
import json
import math
import sys
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

_HERE = Path(__file__).resolve().parent
_ATLAS_PKG_ROOT = _HERE.parents[1]
for _p in (str(_HERE), str(_ATLAS_PKG_ROOT)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import grader  # noqa: E402
import runners  # noqa: E402


def _write_row(out_path: Path, row: dict[str, Any]) -> None:
    out_path.parent.mkdir(parents=True, exist_ok=True)
    with out_path.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(row, ensure_ascii=False) + "\n")


def _print_row(row: dict[str, Any]) -> None:
    g = row.get("grade") or {}
    tag = "PASS" if g.get("passed") else ("EXT " if g.get("external_block") else ("FA! " if g.get("false_accept") else "FAIL"))
    replay = " [HTTP]" if row.get("http_replay") else (" [CACHE]" if row.get("cache_hit") or row.get("plan_hit") else "")
    print(
        f"  [{tag}] T{row['track']} {row['arm']:14s} {row['mode']:5s} {row['task_id']:24s} "
        f"{row['wall_s']:6.2f}s calls={row['llm_calls']:2d} ${row['usd_total']:.4f}{replay} | {g.get('reason', '')}",
        flush=True,
    )


def build_summary(rows: list[dict[str, Any]], *, suite: dict[str, Any], suite_sha: str) -> dict[str, Any]:
    groups: dict[str, list[dict[str, Any]]] = {}
    for r in rows:
        key = f"T{r['track']}:{r['arm']}:{r['mode']}"
        groups.setdefault(key, []).append(r)
    summary_groups = {k: grader.summarize_arm(v) for k, v in sorted(groups.items())}
    versions = sorted({str(r.get("playwright_mcp_version")) for r in rows if r.get("playwright_mcp_version")})
    return {
        "suite_id": suite["suite_id"],
        "suite_sha256": suite_sha,
        "claim_discipline": suite.get("claim_discipline") or {},
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "total_rows": len(rows),
        "total_usd": round(sum(float(r.get("usd_total") or 0.0) for r in rows), 6),
        "playwright_mcp_version": versions[0] if len(versions) == 1 else (versions or None),
        "groups": summary_groups,
    }


def _fresh_store_base(requested: Path | None, out_path: Path) -> Path:
    """Create a unique per-run store namespace, never reusing a populated --store-dir.

    A user-supplied directory is a parent namespace only.  Cold tasks inside this run may share
    their task-keyed child store with their paired warm run, but no prior benchmark run's maps,
    scripts, plan cache, failed-automap state, or compile artifacts can contaminate them.
    """
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    unique = f"run_{stamp}_{uuid.uuid4().hex[:10]}"
    if requested is not None:
        requested.mkdir(parents=True, exist_ok=True)
        base = requested / unique
    else:
        base = out_path.parent / f"stores_{unique}"
    base.mkdir(parents=False, exist_ok=False)
    return base


def _plan_jobs(suite: dict[str, Any], track_sel: str, arm_sel: list[str] | None, task_sel: set[str] | None) -> list[dict[str, Any]]:
    jobs: list[dict[str, Any]] = []
    if track_sel in ("1", "all"):
        t1_arms = arm_sel or ["atlas_direct", "playwright_mcp", "browser_use"]
        t1_tasks = [t for t in suite["track1_tasks"] if not task_sel or t["id"] in task_sel]
        for arm in t1_arms:
            if arm == "atlas_direct":
                for t in t1_tasks:
                    jobs.append({"track": 1, "arm": "atlas_direct", "mode": "cold", "task": t, "store_key": t["id"]})
                    jobs.append({"track": 1, "arm": "atlas_direct", "mode": "warm", "task": t, "store_key": t["id"]})
                    if t.get("shape_variant"):
                        jobs.append({
                            "track": 1,
                            "arm": "atlas_direct",
                            "mode": "mapped_new",
                            "task": t["shape_variant"],
                            "store_key": f"{t['id']}__mapped_only",
                            "clone_map_from": t["id"],
                            "parent_task_id": t["id"],
                        })
                        jobs.append({
                            "track": 1,
                            "arm": "atlas_direct",
                            "mode": "shape",
                            "task": t["shape_variant"],
                            "store_key": t["id"],
                            "parent_task_id": t["id"],
                        })
            elif arm in ("playwright_mcp", "browser_use"):
                for t in t1_tasks:
                    jobs.append({"track": 1, "arm": arm, "mode": "cold", "task": t})

    if track_sel in ("2", "all"):
        t2_arms = arm_sel or ["compass", "compass_mcp", "playwright_mcp", "browser_use"]
        t2_tasks = [t for t in suite["track2_tasks"] if not task_sel or t["id"] in task_sel]
        for arm in t2_arms:
            if arm in ("compass", "compass_mcp"):
                for t in t2_tasks:
                    jobs.append({"track": 2, "arm": arm, "mode": "cold", "task": t, "store_key": t["id"]})
                    jobs.append({"track": 2, "arm": arm, "mode": "warm", "task": t, "store_key": t["id"]})
            elif arm in ("playwright_mcp", "browser_use"):
                for t in t2_tasks:
                    jobs.append({"track": 2, "arm": arm, "mode": "cold", "task": t})
    return jobs


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Run mega_bench_v2 two-track development/comparative benchmark.")
    ap.add_argument("--suite", type=Path, default=None, help="Optional alternate suite JSON path (default: suite.json).")
    ap.add_argument("--track", choices=["1", "2", "all"], default="all")
    ap.add_argument("--arm", action="append", help="Filter to specific arm(s); repeatable.")
    ap.add_argument("--task", action="append", help="Filter to specific task ID(s); repeatable.")
    ap.add_argument("--out", type=Path, required=True, help="Output JSONL path.")
    ap.add_argument("--store-dir", type=Path, default=None, help="Base dir for isolated Atlas/Compass stores.")
    ap.add_argument("--max-usd", type=float, default=12.0, help="Hard cumulative USD stop cap for this run.")
    ap.add_argument("--dry-run", action="store_true", help="Print planned jobs and exit with 0 paid calls.")
    args = ap.parse_args(argv)

    suite_path = args.suite if args.suite is not None else grader.SUITE_PATH
    suite = grader.load_suite(suite_path)
    sha = grader.suite_sha256(suite_path)
    task_sel = set(args.task) if args.task else None
    jobs = _plan_jobs(suite, args.track, args.arm, task_sel)

    print(f"Suite: {suite['suite_id']} (sha256={sha[:12]}), planned_jobs={len(jobs)}", flush=True)
    if args.dry_run:
        for i, j in enumerate(jobs, 1):
            print(f"  {i:2d}. T{j['track']} {j['arm']:14s} {j['mode']:5s} {j['task']['id']}", flush=True)
        return 0

    store_base = _fresh_store_base(args.store_dir, args.out)
    browser_ledger_path = args.out.with_suffix(".anthropic-ledger.jsonl")
    rows: list[dict[str, Any]] = []
    cum_usd = 0.0

    for idx, job in enumerate(jobs, 1):
        if cum_usd >= args.max_usd:
            print(f"STOP: cumulative spend ${cum_usd:.4f} reached --max-usd ${args.max_usd:.2f}", flush=True)
            break

        track = job["track"]
        arm = job["arm"]
        mode = job["mode"]
        task = job["task"]
        print(f"[{idx}/{len(jobs)}] Running T{track} {arm} ({mode}) :: {task['id']} ...", flush=True)

        timeout_s = 120.0 if track == 1 else 150.0
        remaining_usd = max(0.0, float(args.max_usd) - cum_usd)
        store_key = str(job.get("store_key") or task["id"])
        if job.get("clone_map_from"):
            runners.clone_map_only_store(
                store_base / arm / str(job["clone_map_from"]),
                store_base / arm / store_key,
            )
        if arm == "atlas_direct":
            row = runners.run_atlas_direct(task, mode=mode, store_root=store_base / arm / store_key, timeout_s=timeout_s, remaining_usd=remaining_usd)
        elif arm == "compass":
            row = runners.run_compass_autonomous(task, mode=mode, store_root=store_base / arm / store_key, timeout_s=timeout_s, remaining_usd=remaining_usd)
        elif arm == "compass_mcp":
            row = runners.run_compass_mcp(task, mode=mode, store_root=store_base / arm / store_key, timeout_s=timeout_s, remaining_usd=remaining_usd)
        elif arm == "playwright_mcp":
            row = runners.run_playwright_mcp(task, track=track, timeout_s=timeout_s, remaining_usd=remaining_usd)
        elif arm == "browser_use":
            row = runners.run_browser_use(task, track=track, timeout_s=timeout_s, remaining_usd=remaining_usd, spend_ledger_path=browser_ledger_path)
        else:
            raise ValueError(f"Unknown arm: {arm}")

        row["suite_id"] = suite["suite_id"]
        row["suite_sha256"] = sha
        row["ts"] = datetime.now(timezone.utc).isoformat()
        row["grade"] = grader.grade_row(task, row)
        row_usd = float(row.get("usd_total") or 0.0)
        if not math.isfinite(row_usd) or row_usd < 0.0:
            raise RuntimeError(f"invalid usd_total {row_usd!r} on {arm}/{task['id']}; refusing to continue unaudited")
        cum_usd += row_usd

        rows.append(row)
        _write_row(args.out, row)
        _print_row(row)

    summary = build_summary(rows, suite=suite, suite_sha=sha)
    summary_path = args.out.with_suffix(".summary.json")
    summary_path.write_text(json.dumps(summary, indent=2), encoding="utf-8")
    print(f"\nSaved {len(rows)} rows to {args.out} and summary to {summary_path} (total=${summary['total_usd']:.4f})", flush=True)
    for k, g in summary["groups"].items():
        print(
            f"  {k:26s} pass={g['passed']}/{g['n_scored']} ({g['pass_rate']*100:5.1f}%) "
            f"FA={g['false_accepts']} med={g['wall_s_median']}s p90={g['wall_s_p90']}s "
            f"calls={g['llm_calls_mean']}/task ${g['usd_total']:.4f}",
            flush=True,
        )
    return 0


if __name__ == "__main__":
    sys.exit(main())
