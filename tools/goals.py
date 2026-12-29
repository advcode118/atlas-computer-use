"""Print today's number for every measure in docs/GOALS.md, from the stored benchmark rows. Free: no model, no browser.

python tools/goals.py [--json]
"""
from __future__ import annotations

import argparse
import json
import re
import statistics as st
import sys
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "web")]
from benchmarks.integrity import nearest_rank_percentile, validate_paired_rows  # noqa: E402
from build import HARD, SINCE, set_no, sums, task_pairs  # noqa: E402  the pooling the website uses, marks read by hand included

# Documented preregistered cap-stop sets where one arm stopped early at the spend cap.
# Raw rows are still audited in full, and unmatched rows are surfaced as partial warnings,
# while unexplained mismatches or missing arms (e.g. blind22) are rejected as invalid.
PREREGISTERED_CAP_STOPS = frozenset({"blind24", "blind27"})
_BLIND_SET_RE = re.compile(r"^(blind\d+)_")


def _p90(vals: list[float]) -> float:
    return round(nearest_rank_percentile(vals, 0.90), 2) if vals else 0.0


def _safe_div(num: float, den: float) -> float | None:
    if den <= 0.0:
        return None
    return num / den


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
    speed = _safe_div(b_s, c_s)
    cost = _safe_div(b_usd, c_usd)
    return {
        "n": n,
        "compass_right": c_ok,
        "browser_use_right": b_ok,
        "relative_accuracy_pct": round(100.0 * c_ok / b_ok, 1) if b_ok else None,
        "compass_wrong": c_bad,
        "browser_use_wrong": b_bad,
        "compass_mean_s": round(c_s, 2),
        "browser_use_mean_s": round(b_s, 2),
        "compass_median_s": round(st.median(c_times), 2),
        "browser_use_median_s": round(st.median(b_times), 2),
        "compass_p90_s": _p90(c_times),
        "browser_use_p90_s": _p90(b_times),
        "speed_ratio": round(speed, 2) if speed is not None else None,
        "cost_ratio": round(cost, 2) if cost is not None else None,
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
    acc_str = f"{c_ok / b_ok:.1%}" if b_ok else "n/a"
    spd_str = f"{b_s / c_s:.2f}x faster" if c_s > 0 else "n/a"
    cst_str = f"{b_usd / c_usd:.2f}x cheaper" if c_usd > 0 else "n/a"
    return (f"{name:<34} n={x['n']:<4} right {c_ok}/{b_ok} ({acc_str})  wrong {c_bad}/{b_bad}  "
            f"{c_s:.1f}s/{b_s:.1f}s = {spd_str}  {cst_str}")


def agent_rows(kind: str) -> dict[tuple[str, str], dict]:
    rows = {}
    for path in sorted((ROOT / "benchmarks/agent_v1/results").glob(f"blind*_{kind}_*/rows.jsonl")):
        for text in path.read_text(encoding="utf-8").splitlines():
            if not text.strip():
                continue
            r = json.loads(text)
            rows[path.parent.name.split("_")[0], r["id"]] = r
    return rows


def _raw_actions_sets() -> dict[str, tuple[list[dict[str, Any]], list[dict[str, Any]]]]:
    """Load raw un-intersected rows for every blind set >= SINCE, including single-arm sets (e.g. blind22)."""
    res_dir = ROOT / "benchmarks" / "actions_v1" / "results"
    sets: dict[str, tuple[list[dict[str, Any]], list[dict[str, Any]]]] = {}
    if not res_dir.is_dir():
        return sets
    for d in sorted(res_dir.iterdir()):
        if not d.is_dir():
            continue
        m = _BLIND_SET_RE.match(d.name)
        if not m:
            continue
        name = m.group(1)
        if set_no(name) < SINCE:
            continue
        rows_path = d / "rows.jsonl"
        if not rows_path.is_file():
            continue
        c_list, b_list = sets.setdefault(name, ([], []))
        is_compass = "_compass_" in d.name
        is_bu = "_browser_use_" in d.name
        if not is_compass and not is_bu:
            continue
        rep_m = re.search(r"_r(\d+)_", d.name)
        rep = int(rep_m.group(1)) if rep_m else 0
        for raw in rows_path.read_text(encoding="utf-8").splitlines():
            if not raw.strip():
                continue
            r = json.loads(raw)
            r.setdefault("replicate", rep)
            if is_compass:
                c_list.append(r)
            else:
                b_list.append(r)
    return sets


def collect_scoreboard() -> dict[str, Any]:
    raw_found = {k: p for k, p in task_pairs().items() if k[0].startswith("blind") and set_no(k[0]) >= SINCE}
    raw_dirs = _raw_actions_sets()
    all_set_names = sorted({*(k[0] for k in raw_found), *raw_dirs.keys()}, key=set_no)

    set_validity: dict[str, dict[str, Any]] = {}
    valid_sets: set[str] = set()
    invalid_sets: dict[str, list[str]] = {}
    partial_sets: dict[str, dict[str, Any]] = {}

    for name in all_set_names:
        in_found = any(k[0] == name for k in raw_found)
        # Prefer un-intersected raw rows when the set exists on disk (catches missing arms & unmatched invalid rows).
        if name in raw_dirs:
            c_rows, b_rows = raw_dirs[name]
        else:
            c_rows = [p[0] for k, p in raw_found.items() if k[0] == name]
            b_rows = [p[1] for k, p in raw_found.items() if k[0] == name]

        # If task_pairs() was monkeypatched in tests with synthetic rows not on disk, validate those rows directly.
        if in_found and name not in raw_dirs:
            allow_cap = False
        else:
            allow_cap = name in PREREGISTERED_CAP_STOPS

        v = validate_paired_rows(
            c_rows,
            b_rows,
            treatment_arm="compass",
            baseline_arm="browser_use",
            baseline_expect_model_calls=True,
            treatment_expect_model_calls=False,
            allow_partial_mismatch=allow_cap,
        )
        only_c = v["task_identity_check"]["only_in_compass"]
        only_b = v["task_identity_check"]["only_in_browser_use"]
        raw_completed = not only_c and not only_b and bool(c_rows) and bool(b_rows)

        entry: dict[str, Any] = {
            "completed": v["completed"],
            "valid": v["valid"],
            "publishable": v["publishable"],
            "cap_stop_partial": bool(allow_cap and not raw_completed),
            "validity_reasons": v["validity_reasons"],
            "raw_completed": raw_completed,
            "raw_compass_rows": len(c_rows),
            "raw_browser_use_rows": len(b_rows),
            "raw_only_in_compass": only_c,
            "raw_only_in_browser_use": only_b,
            "infrastructure_failures": {
                "compass": v["arms"]["compass"]["infrastructure_failures"],
                "browser_use": v["arms"]["browser_use"]["infrastructure_failures"],
            },
        }
        set_validity[name] = entry
        if not raw_completed and v["valid"]:
            partial_sets[name] = {
                "only_in_compass": len(only_c),
                "only_in_browser_use": len(only_b),
                "cap_stop": name in PREREGISTERED_CAP_STOPS,
            }
        if v["valid"] and in_found:
            valid_sets.add(name)
        elif not v["valid"]:
            invalid_sets[name] = v["validity_reasons"] or v["completion_reasons"]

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

    # Validate G6 (agent_v1: Compass MCP vs Playwright MCP) on BOTH arms.
    c_agent, w_agent = agent_rows("compass"), agent_rows("playwright")
    agent_set_names = sorted({*(k[0] for k in c_agent), *(k[0] for k in w_agent)})
    agent_validity: dict[str, dict[str, Any]] = {}
    valid_agent_sets: set[str] = set()
    invalid_agent_sets: dict[str, list[str]] = {}
    agent_infra_warnings: dict[str, dict[str, int]] = {}

    for name in agent_set_names:
        c_list = [r for k, r in c_agent.items() if k[0] == name]
        w_list = [r for k, r in w_agent.items() if k[0] == name]
        av = validate_paired_rows(
            c_list,
            w_list,
            treatment_arm="compass",
            baseline_arm="playwright",
            treatment_expect_model_calls=True,
            baseline_expect_model_calls=True,
        )
        c_infra = av["arms"]["compass"]["infrastructure_failures"]
        w_infra = av["arms"]["playwright"]["infrastructure_failures"]
        agent_validity[name] = {
            "completed": av["completed"],
            "valid": av["valid"],
            "publishable": av["publishable"],
            "validity_reasons": av["validity_reasons"],
            "infrastructure_failures": {"compass": c_infra, "playwright": w_infra},
        }
        if c_infra or w_infra:
            agent_infra_warnings[name] = {"compass": c_infra, "playwright": w_infra}
        if av["valid"]:
            valid_agent_sets.add(name)
        else:
            invalid_agent_sets[name] = av["validity_reasons"] or av["completion_reasons"]

    agent_sets: dict[str, Any] = {}
    for name in [*sorted(valid_agent_sets), "all"]:
        keys = [
            k for k in c_agent
            if k in w_agent and k[0] in valid_agent_sets and (name == "all" or k[0] == name)
        ]
        if not keys:
            continue
        right = [sum(arm[k]["grade"] == "correct" for k in keys) for arm in (c_agent, w_agent)]
        rep = [k for k in keys if c_agent[k]["role"] != "learn"]
        if rep:
            cost_means = [st.mean(float(arm[k].get("usd") or 0.0) for k in rep) for arm in (c_agent, w_agent)]
            sec_means = [st.mean(float(arm[k].get("s") or 0.0) for k in rep) for arm in (c_agent, w_agent)]
            cost_ratio = _safe_div(cost_means[0], cost_means[1])
            time_ratio = _safe_div(sec_means[0], sec_means[1])
        else:
            cost_ratio, time_ratio = None, None
        agent_sets[name] = {
            "n": len(keys),
            "compass_right": right[0],
            "playwright_right": right[1],
            "repeat_cost_ratio": round(cost_ratio, 2) if cost_ratio is not None else None,
            "repeat_time_ratio": round(time_ratio, 2) if time_ratio is not None else None,
        }

    return {
        "since_set": SINCE,
        "valid_set_count": len(valid_sets),
        "total_set_count": len(all_set_names),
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
        "agent_valid_set_count": len(valid_agent_sets),
        "agent_invalid_sets_excluded": invalid_agent_sets,
        "agent_infra_warnings": agent_infra_warnings,
        "agent_validity": agent_validity,
        "_pairs": pairs,
        "_again": again,
        "_first": first,
        "_hard": hard,
        "_found": found,
    }


def _fmt_opt(val: float | None, fmt: str) -> str:
    return fmt.format(val) if val is not None else "n/a"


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

    print(
        f"Tasks, Compass/Browser Use, blind sets from {SINCE} on "
        f"({board['valid_set_count']} valid sets; {len(board['invalid_sets_excluded'])} invalid excluded)"
    )
    if board["invalid_sets_excluded"]:
        inv = ", ".join(f"{k} ({'; '.join(v[:1])})" for k, v in sorted(board["invalid_sets_excluded"].items()))
        print(f"Excluded invalid sets: {inv}")
    if board["partial_sets_warning"]:
        parts = ", ".join(
            f"{k} (cap_stop={v['cap_stop']}, only_compass={v['only_in_compass']}, only_bu={v['only_in_browser_use']})"
            for k, v in sorted(board["partial_sets_warning"].items())
        )
        print(f"Raw parity warning (unmatched rows): {parts}")

    if not pairs:
        print("No valid paired blind sets available.")
    else:
        print(line("G1 all", pairs))
        print(line("G2 G3 repeats", again))
        print(line("G2 G3 hard repeats", board["_hard"]))
        print(line("G4 first visits", board["_first"]))
        g5_pct = f"{len(free) / len(again):.0%}" if again else "n/a"
        print(f"{'G5 repeats without the model':<34} {len(free)}/{len(again)} = {g5_pct}")

        all_m = board["all"]
        rep_m = board["repeats"]
        print(
            f"{'Scoreboard (verified & tails)':<34} "
            f"wall/ok {_fmt_opt(all_m.get('compass_wall_s_per_verified'), '{}s')}/"
            f"{_fmt_opt(all_m.get('browser_use_wall_s_per_verified'), '{}s')}  "
            f"$/ok {_fmt_opt(all_m.get('compass_usd_per_verified'), '${:.4f}')}/"
            f"{_fmt_opt(all_m.get('browser_use_usd_per_verified'), '${:.4f}')}  "
            f"p90 {all_m.get('compass_p90_s', 0.0)}s/{all_m.get('browser_use_p90_s', 0.0)}s  "
            f"lost {all_m.get('baseline_successes_lost', 0)}  recovered {all_m.get('baseline_failures_recovered', 0)}"
        )
        if rep_m.get("n"):
            print(
                f"{'Repeats no-model coverage/prec':<34} "
                f"coverage {rep_m['no_model_coverage_pct']:.1f}%  "
                f"precision {_fmt_opt(rep_m.get('no_model_precision_pct'), '{:.1f}%')}  "
                f"task_success {rep_m['no_model_task_success_pct']:.1f}%"
            )

        print("Repeats, set by set (the pool can hide a trend)")
        for name in sorted({k[0] for k in found}, key=set_no):
            mine = [p for k, p in found.items() if k[0] == name and p[0]["role"] != "learn"]
            print("  " + line(name + (" (newest)" if name == newest else ""), mine)
                  + f"  no model {sum(not p[0]['calls'] and p[0]['status'] == 'verified' for p in mine)}/{len(mine)}")

    print(
        f"Agent with Compass / with Playwright MCP "
        f"({board['agent_valid_set_count']} valid sets; {len(board['agent_invalid_sets_excluded'])} invalid excluded)"
    )
    if board["agent_infra_warnings"]:
        warn = ", ".join(
            f"{k} (compass={v['compass']}, playwright={v['playwright']})"
            for k, v in sorted(board["agent_infra_warnings"].items())
        )
        print(f"  Agent infra warnings: {warn}")
    if board["agent_invalid_sets_excluded"]:
        inv_a = ", ".join(f"{k} ({'; '.join(v[:1])})" for k, v in sorted(board["agent_invalid_sets_excluded"].items()))
        print(f"  Excluded invalid agent sets: {inv_a}")
    for name, m in board["agent_mcp"].items():
        c_str = _fmt_opt(m.get("repeat_cost_ratio"), "{:.2f}x")
        t_str = _fmt_opt(m.get("repeat_time_ratio"), "{:.2f}x")
        print(f"  {'G6 ' + name:<32} n={m['n']:<4} right {m['compass_right']}/{m['playwright_right']}  repeats {c_str} the cost, {t_str} the time")


if __name__ == "__main__":
    main()
