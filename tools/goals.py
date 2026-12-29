"""Print today's number for every measure in docs/GOALS.md, from the stored benchmark rows. Free: no model, no browser.

python tools/goals.py [--json]
"""
from __future__ import annotations

import argparse
import json
import math
import statistics as st
import sys
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "web")]
from benchmarks.integrity import validate_paired_rows  # noqa: E402
from build import HARD, SINCE, set_no, sums, task_pairs  # noqa: E402  the pooling the website uses, marks read by hand included


def _p90(vals: list[float]) -> float:
    if not vals:
        return 0.0
    s = sorted(vals)
    idx = min(len(s) - 1, max(0, math.ceil(0.90 * len(s)) - 1))
    return round(s[idx], 2)


def _pair_metrics(pairs: list[tuple[dict, dict]]) -> dict[str, Any]:
    if not pairs:
        return {"n": 0}
    x = sums(pairs)
    (c_ok, b_ok), (c_bad, b_bad), (c_s, b_s), (c_usd, b_usd) = x["right"], x["wrong"], x["s"], x["usd"]
    c_times = [float(p[0]["s"]) for p in pairs]
    b_times = [float(p[1]["s"]) for p in pairs]
    c_tot_s = sum(c_times)
    b_tot_s = sum(b_times)
    c_tot_usd = sum(float(p[0]["usd"]) for p in pairs)
    b_tot_usd = sum(float(p[1]["usd"]) for p in pairs)
    lost = sum(p[1]["grade"] == "correct" and p[0]["grade"] != "correct" for p in pairs)
    recovered = sum(p[1]["grade"] != "correct" and p[0]["grade"] == "correct" for p in pairs)
    no_model = [p for p in pairs if not (p[0].get("calls") or 0) and p[0].get("status") == "verified"]
    no_model_right = sum(p[0]["grade"] == "correct" for p in no_model)
    n = x["n"]
    return {
        "n": n,
        "compass_right": c_ok,
        "browser_use_right": b_ok,
        "relative_accuracy_pct": round(100.0 * c_ok / b_ok, 1) if b_ok else 0.0,
        "compass_wrong": c_bad,
        "browser_use_wrong": b_bad,
        "compass_mean_s": round(c_s, 2),
        "browser_use_mean_s": round(b_s, 2),
        "compass_median_s": round(st.median(c_times), 2),
        "browser_use_median_s": round(st.median(b_times), 2),
        "compass_p90_s": _p90(c_times),
        "browser_use_p90_s": _p90(b_times),
        "speed_ratio": round(b_s / c_s, 2) if c_s else 0.0,
        "cost_ratio": round(b_usd / c_usd, 2) if c_usd else 0.0,
        "compass_wall_s_per_verified": round(c_tot_s / c_ok, 2) if c_ok else None,
        "browser_use_wall_s_per_verified": round(b_tot_s / b_ok, 2) if b_ok else None,
        "compass_usd_per_verified": round(c_tot_usd / c_ok, 5) if c_ok else None,
        "browser_use_usd_per_verified": round(b_tot_usd / b_ok, 5) if b_ok else None,
        "baseline_successes_lost": lost,
        "baseline_failures_recovered": recovered,
        "no_model_coverage_pct": round(100.0 * len(no_model) / n, 1) if n else 0.0,
        "no_model_precision_pct": round(100.0 * no_model_right / len(no_model), 1) if no_model else None,
        "no_model_task_success_pct": round(100.0 * no_model_right / n, 1) if n else 0.0,
    }


def line(name: str, pairs: list) -> str:
    """Browser Use over Compass for time and cost, so higher is better for Compass."""
    if not pairs:
        return f"{name:<34} none"
    x = sums(pairs)
    (c_ok, b_ok), (c_bad, b_bad), (c_s, b_s), (c_usd, b_usd) = x["right"], x["wrong"], x["s"], x["usd"]
    return (f"{name:<34} n={x['n']:<4} right {c_ok}/{b_ok} ({c_ok / b_ok:.1%})  wrong {c_bad}/{b_bad}  "
            f"{c_s:.1f}s/{b_s:.1f}s = {b_s / c_s:.2f}x faster  {b_usd / c_usd:.2f}x cheaper")


def agent_rows(kind: str) -> dict[tuple[str, str], dict]:
    rows = {}
    for path in sorted((ROOT / "benchmarks/agent_v1/results").glob(f"blind*_{kind}_*/rows.jsonl")):
        for text in path.read_text(encoding="utf-8").splitlines():
            r = json.loads(text)
            rows[path.parent.name.split("_")[0], r["id"]] = r
    return rows


def _raw_set_parity(set_name: str) -> dict[str, Any] | None:
    """Check raw Compass vs Browser Use rows.jsonl files for unmatched tasks hidden by intersection."""
    res_dir = ROOT / "benchmarks" / "actions_v1" / "results"
    c_dirs = sorted(res_dir.glob(f"{set_name}_*_compass_*"))
    b_dirs = sorted(res_dir.glob(f"{set_name}_*_browser_use_*"))
    if not c_dirs or not b_dirs:
        return None
    c_ids: set[tuple[int, str]] = set()
    b_ids: set[tuple[int, str]] = set()
    for rep, d in enumerate(c_dirs):
        p = d / "rows.jsonl"
        if p.is_file():
            for raw in p.read_text(encoding="utf-8").splitlines():
                if raw.strip():
                    c_ids.add((rep, str(json.loads(raw)["id"])))
    for rep, d in enumerate(b_dirs):
        p = d / "rows.jsonl"
        if p.is_file():
            for raw in p.read_text(encoding="utf-8").splitlines():
                if raw.strip():
                    b_ids.add((rep, str(json.loads(raw)["id"])))
    only_c = sorted(f"r{rep}:{tid}" for rep, tid in c_ids - b_ids)
    only_b = sorted(f"r{rep}:{tid}" for rep, tid in b_ids - c_ids)
    return {
        "raw_completed": not only_c and not only_b and bool(c_ids),
        "raw_compass_rows": len(c_ids),
        "raw_browser_use_rows": len(b_ids),
        "raw_only_in_compass": only_c,
        "raw_only_in_browser_use": only_b,
    }


def collect_scoreboard() -> dict[str, Any]:
    raw_found = {k: p for k, p in task_pairs().items() if k[0].startswith("blind") and set_no(k[0]) >= SINCE}
    set_names = sorted({k[0] for k in raw_found}, key=set_no)
    set_validity: dict[str, dict[str, Any]] = {}
    valid_sets: set[str] = set()
    invalid_sets: dict[str, list[str]] = {}
    partial_sets: dict[str, dict[str, Any]] = {}

    for name in set_names:
        c_rows = [p[0] for k, p in raw_found.items() if k[0] == name]
        b_rows = [p[1] for k, p in raw_found.items() if k[0] == name]
        v = validate_paired_rows(
            c_rows,
            b_rows,
            treatment_arm="compass",
            baseline_arm="browser_use",
            baseline_expect_model_calls=True,
            treatment_expect_model_calls=False,
        )
        parity = _raw_set_parity(name)
        entry: dict[str, Any] = {
            "completed": v["completed"] and (parity["raw_completed"] if parity else True),
            "valid": v["valid"],
            "publishable": v["publishable"] and (parity["raw_completed"] if parity else True),
            "validity_reasons": v["validity_reasons"],
        }
        if parity is not None:
            entry.update(parity)
            if not parity["raw_completed"]:
                partial_sets[name] = {
                    "only_in_compass": len(parity["raw_only_in_compass"]),
                    "only_in_browser_use": len(parity["raw_only_in_browser_use"]),
                }
        set_validity[name] = entry
        if v["valid"]:
            valid_sets.add(name)
        else:
            invalid_sets[name] = v["validity_reasons"]

    found = {k: p for k, p in raw_found.items() if k[0] in valid_sets}
    pairs = [*found.values()]
    again = [p for p in pairs if p[0]["role"] != "learn"]
    first = [p for p in pairs if p[0]["role"] == "learn"]
    hard = [p for p in again if HARD.match(p[0]["id"])]
    newest = max(valid_sets, key=set_no) if valid_sets else ""

    per_set = {}
    for name in sorted(valid_sets, key=set_no):
        mine = [p for k, p in found.items() if k[0] == name and p[0]["role"] != "learn"]
        per_set[name] = _pair_metrics(mine)

    c, w = agent_rows("compass"), agent_rows("playwright")
    agent_sets: dict[str, Any] = {}
    for name in [*sorted({k[0] for k in c}), "all"]:
        keys = [k for k in c if k in w and (name == "all" or k[0] == name)]
        if not keys:
            continue
        right = [sum(arm[k]["grade"] == "correct" for k in keys) for arm in (c, w)]
        rep = [k for k in keys if c[k]["role"] != "learn"]
        cost, secs = ([st.mean(arm[k][f] for k in rep) for arm in (c, w)] for f in ("usd", "s"))
        agent_sets[name] = {
            "n": len(keys),
            "compass_right": right[0],
            "playwright_right": right[1],
            "repeat_cost_ratio": round(cost[0] / cost[1], 2),
            "repeat_time_ratio": round(secs[0] / secs[1], 2),
        }

    return {
        "since_set": SINCE,
        "valid_set_count": len(valid_sets),
        "total_set_count": len(set_names),
        "invalid_sets_excluded": invalid_sets,
        "partial_sets_warning": partial_sets,
        "set_validity": set_validity,
        "newest_set": newest,
        "all": _pair_metrics(pairs),
        "repeats": _pair_metrics(again),
        "hard_repeats": _pair_metrics(hard),
        "first_visits": _pair_metrics(first),
        "per_set_repeats": per_set,
        "agent_mcp": agent_sets,
        "_pairs": pairs,
        "_again": again,
        "_first": first,
        "_hard": hard,
        "_found": found,
    }


def main(argv: list[str] | None = None) -> None:
    ap = argparse.ArgumentParser(description="Print Compass canonical scoreboard from stored benchmark results.")
    ap.add_argument("--json", action="store_true", help="Print machine-readable JSON scoreboard.")
    args = ap.parse_args(argv)

    board = collect_scoreboard()
    if args.json:
        public = {k: v for k, v in board.items() if not k.startswith("_")}
        print(json.dumps(public, indent=2, ensure_ascii=False))
        return

    found = board["_found"]
    pairs = board["_pairs"]
    again = board["_again"]
    newest = board["newest_set"]
    free = [p for p in again if not p[0]["calls"] and p[0]["status"] == "verified"]

    print(f"Tasks, Compass/Browser Use, blind sets from {SINCE} on ({board['valid_set_count']} valid sets; {len(board['invalid_sets_excluded'])} invalid excluded)")
    if board["partial_sets_warning"]:
        parts = ", ".join(
            f"{k} (only_compass={v['only_in_compass']}, only_bu={v['only_in_browser_use']})"
            for k, v in sorted(board["partial_sets_warning"].items())
        )
        print(f"Raw parity warning (unmatched rows): {parts}")
    print(line("G1 all", pairs))
    print(line("G2 G3 repeats", again))
    print(line("G2 G3 hard repeats", board["_hard"]))
    print(line("G4 first visits", board["_first"]))
    print(f"{'G5 repeats without the model':<34} {len(free)}/{len(again)} = {len(free) / len(again):.0%}")

    all_m = board["all"]
    rep_m = board["repeats"]
    print(
        f"{'Scoreboard (verified & tails)':<34} "
        f"wall/ok {all_m['compass_wall_s_per_verified']}s/{all_m['browser_use_wall_s_per_verified']}s  "
        f"$/ok ${all_m['compass_usd_per_verified']:.4f}/${all_m['browser_use_usd_per_verified']:.4f}  "
        f"p90 {all_m['compass_p90_s']}s/{all_m['browser_use_p90_s']}s  "
        f"lost {all_m['baseline_successes_lost']}  recovered {all_m['baseline_failures_recovered']}"
    )
    print(
        f"{'Repeats no-model coverage/prec':<34} "
        f"coverage {rep_m['no_model_coverage_pct']:.1f}%  "
        f"precision {rep_m['no_model_precision_pct']:.1f}%  "
        f"task_success {rep_m['no_model_task_success_pct']:.1f}%"
    )

    print("Repeats, set by set (the pool can hide a trend)")
    for name in sorted({k[0] for k in found}, key=set_no):
        mine = [p for k, p in found.items() if k[0] == name and p[0]["role"] != "learn"]
        print("  " + line(name + (" (newest)" if name == newest else ""), mine)
              + f"  no model {sum(not p[0]['calls'] and p[0]['status'] == 'verified' for p in mine)}/{len(mine)}")
    c, w = agent_rows("compass"), agent_rows("playwright")
    print("Agent with Compass / with Playwright MCP")
    for name in [*sorted({k[0] for k in c}), ""]:
        keys = [k for k in c if k in w and (not name or k[0] == name)]
        right = [sum(arm[k]["grade"] == "correct" for k in keys) for arm in (c, w)]
        rep = [k for k in keys if c[k]["role"] != "learn"]
        cost, secs = ([st.mean(arm[k][f] for k in rep) for arm in (c, w)] for f in ("usd", "s"))
        print(f"  {'G6 ' + (name or 'all'):<32} n={len(keys):<4} right {right[0]}/{right[1]}  repeats {cost[0] / cost[1]:.2f}x the cost, {secs[0] / secs[1]:.2f}x the time")


if __name__ == "__main__":
    main()
