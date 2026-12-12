"""Export audited Atlas Bench 60 (240 jobs, 60 tasks, 9 categories) into data/bench60.json for Next.js."""
from __future__ import annotations

import json
import statistics
from collections import defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SUITE_PATH = ROOT / "atlas" / "eval" / "mega_bench" / "atlas_bench_60.json"
RESULTS_PATH = ROOT / "atlas" / "eval" / "results" / "atlas_bench_60_merged_graded.jsonl"
OUT_PATH = ROOT / "data" / "bench60.json"

COMPLEXITY = {
    "raw_specs": ("Standard", 1),
    "structured_tables": ("Standard", 2),
    "ecommerce_pagination": ("Moderate", 3),
    "multihop_docs": ("Moderate", 4),
    "live_search": ("Moderate", 5),
    "interactive_spa": ("Complex", 6),
    "safety_abstention": ("Complex", 7),
    "multisite_reasoning": ("Complex", 8),
    "frontier_hard": ("Frontier", 9),
}

ARM_MAP = {
    ("atlas_direct", "warm"): "atlas_warm",
    ("compass", "warm"): "atlas_warm",
    ("atlas_direct", "cold"): "atlas_cold",
    ("compass", "cold"): "atlas_cold",
    ("playwright_mcp", "cold"): "playwright_mcp",
    ("browser_use", "cold"): "browser_use",
}


def summarize(rows: list[dict]) -> dict:
    if not rows:
        return {
            "n": 0, "passed": 0, "fa": 0, "pass_pct": 0.0,
            "med_s": 0.0, "mean_s": 0.0, "p90_s": 0.0,
            "usd_total": 0.0, "usd_per_task": 0.0, "zero_cost_hits": 0,
        }
    n = len(rows)
    passed = sum(1 for r in rows if (r.get("grade") or {}).get("passed"))
    fa = sum(1 for r in rows if (r.get("grade") or {}).get("false_accept"))
    ws = sorted(float(r.get("wall_s") or 0.0) for r in rows)
    usd = sum(float(r.get("usd_total") or 0.0) for r in rows)
    zero_hits = sum(1 for r in rows if float(r.get("usd_total") or 0.0) == 0.0 and (r.get("grade") or {}).get("passed"))
    return {
        "n": n,
        "passed": passed,
        "fa": fa,
        "pass_pct": round(100.0 * passed / n, 1),
        "med_s": round(statistics.median(ws), 3),
        "mean_s": round(statistics.mean(ws), 2),
        "p90_s": round(ws[int(0.9 * (n - 1))], 2),
        "usd_total": round(usd, 4),
        "usd_per_task": round(usd / n, 5),
        "zero_cost_hits": zero_hits,
    }


def main() -> None:
    suite = json.loads(SUITE_PATH.read_text(encoding="utf-8"))
    all_tasks = list(suite["track1_tasks"]) + list(suite["track2_tasks"])
    task_meta = {t["id"]: t for t in all_tasks}
    rows = [json.loads(line) for line in RESULTS_PATH.read_text(encoding="utf-8").splitlines() if line.strip()]

    by_scope: dict[str, dict[str, list[dict]]] = {
        "all": defaultdict(list),
        "atlas_t1": defaultdict(list),
        "compass_t2": defaultdict(list),
    }
    by_cat: dict[str, dict[str, list[dict]]] = defaultdict(lambda: defaultdict(list))
    by_task: dict[str, dict[str, dict]] = defaultdict(dict)

    compass_cached_warm: list[dict] = []
    for r in rows:
        arm_id = ARM_MAP[(r["arm"], r["mode"])]
        tid = r["task_id"]
        meta = task_meta[tid]
        cat = meta["category"]
        by_scope["all"][arm_id].append(r)
        if r["track"] == 1:
            by_scope["atlas_t1"][arm_id].append(r)
        else:
            by_scope["compass_t2"][arm_id].append(r)
            if r["arm"] == "compass" and r["mode"] == "warm" and float(r.get("usd_total") or 0.0) == 0.0:
                compass_cached_warm.append(r)
        by_cat[cat][arm_id].append(r)
        by_task[tid][arm_id] = {
            "passed": bool((r.get("grade") or {}).get("passed")),
            "fa": bool((r.get("grade") or {}).get("false_accept")),
            "wall_s": round(float(r.get("wall_s") or 0.0), 2),
            "usd": round(float(r.get("usd_total") or 0.0), 4),
            "calls": int(r.get("llm_calls") or 0),
            "http": bool(r.get("http_replay")),
            "cache": bool(r.get("cache_hit") or r.get("plan_hit")),
        }

    scopes_out = {}
    for scope_key, arm_dict in by_scope.items():
        scopes_out[scope_key] = {aid: summarize(arm_dict[aid]) for aid in ("atlas_warm", "atlas_cold", "playwright_mcp", "browser_use")}

    cats_out = []
    for cat_id, cinfo in suite["categories"].items():
        tier, order = COMPLEXITY.get(cat_id, ("Moderate", 99))
        cat_tasks = [t for t in all_tasks if t["category"] == cat_id]
        tracks = sorted({int(t["track"]) for t in cat_tasks})
        cats_out.append({
            "id": cat_id,
            "label": cinfo["label"],
            "description": cinfo["description"],
            "complexity": tier,
            "order": order,
            "tracks": tracks,
            "product": "Atlas" if tracks == [1] else ("Compass" if tracks == [2] else "Atlas + Compass"),
            "task_count": len(cat_tasks),
            "arms": {aid: summarize(by_cat[cat_id][aid]) for aid in ("atlas_warm", "atlas_cold", "playwright_mcp", "browser_use")},
            "tasks": [
                {
                    "id": t["id"],
                    "track": t["track"],
                    "site": t.get("site") or ", ".join(t.get("hosts") or []),
                    "prompt": (t.get("task") or t.get("goal") or ""),
                    "expected": t.get("expected_status", "verified"),
                    "results": by_task.get(t["id"], {}),
                }
                for t in cat_tasks
            ],
        })
    cats_out.sort(key=lambda c: c["order"])

    out = {
        "suite_id": suite["suite_id"],
        "version": suite["version"],
        "total_tasks": len(all_tasks),
        "total_jobs": len(rows),
        "total_spend_usd": round(sum(float(r.get("usd_total") or 0.0) for r in rows), 2),
        "models": {
            "atlas": "Claude Sonnet 5.5 (writer) + Claude Haiku 5.5 (fast Shot-1 & verifier); $0 / 0 calls on warm replay",
            "compass": "Claude Sonnet 5.5 @ low effort (planner) + Atlas leaves; $0 / 0 calls on cached plan replay",
            "playwright_mcp": "Claude Sonnet 5.5 (same model family, stateless cold-only)",
            "browser_use": "Claude Sonnet 5.5 (same model family, stateless cold-only)",
        },
        "scopes": scopes_out,
        "compass_cached_plan_warm": summarize(compass_cached_warm),
        "categories": cats_out,
    }
    OUT_PATH.write_text(json.dumps(out, indent=2) + "\n", encoding="utf-8")
    print(f"Wrote {OUT_PATH} ({len(rows)} jobs, {len(all_tasks)} tasks, compass cached warm n={len(compass_cached_warm)} med={out['compass_cached_plan_warm']['med_s']}s)")


if __name__ == "__main__":
    main()
