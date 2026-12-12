"""Pre-registered v10 scorecard: Compass vs Playwright MCP, cold and warm judged separately. No model calls.

python score.py compass.jsonl playwright_mcp.jsonl [--browser-use browser_use.jsonl] ledger.json [ledger.json ...]
Every locked task counts in every pass. The rules below are fixed before the first paid run.
The Playwright MCP comparison is primary; the optional Browser Use comparison is secondary.
"""
from __future__ import annotations

import argparse
import json
import statistics
import sys
from math import comb
from pathlib import Path

HERE = Path(__file__).resolve().parent
CLEARLY = 0.75  # warm: "clearly" faster/cheaper = at most 75% of Playwright MCP's number
MODEL = "gpt-6.1-sol"
DISTANCE_GOAL_X = 20.0


def outcome(row: dict) -> str:
    if row["passed"]:
        return "pass"
    if row["false_accept"]:
        return "wrong"
    if row["status"] == "completed":
        return "right_but_required_page_not_proven"
    return "abstained"  # no answer given: declined, timed out or failed


def load(path: str, task_ids: list[str]) -> dict[int, dict[str, dict]]:
    passes: dict[int, dict[str, dict]] = {0: {}, 1: {}}
    for line in Path(path).read_bytes().splitlines():  # bytes: page text can hold other line breaks than newline
        row = json.loads(line)
        # A model-provider outage or a budget stop is not an attempt; the resumed row for that task counts instead.
        if "passed" in row and row.get("harness_error") not in ("provider_unavailable", "budget_stop"):
            unit = passes[int(row.get("pass_index") or 0)]
            if row["task_id"] in unit:
                raise SystemExit(f"{path}: duplicate {row['task_id']}")
            unit[row["task_id"]] = row
    for index, rows in passes.items():
        if set(rows) != set(task_ids):
            raise SystemExit(f"{path}: pass {index} is incomplete ({len(rows)}/{len(task_ids)}); no verdict")
    return passes


def wall_ex_startup(row: dict) -> float:
    wall = float(row["wall_s"])
    startup = row.get("startup_s")
    if startup is None:
        return wall
    try:
        return max(0.0, wall - float(startup))
    except (TypeError, ValueError):
        return wall


def stats(rows: dict[str, dict]) -> dict:
    walls = sorted(float(r["wall_s"]) for r in rows.values())
    without_startup = sorted(wall_ex_startup(r) for r in rows.values())
    kinds = [outcome(r) for r in rows.values()]
    usd = sum(float(r["usd"] or 0) for r in rows.values())
    return {
        "tasks": len(rows), "passed": kinds.count("pass"), "wrong": kinds.count("wrong"),
        "abstained": kinds.count("abstained"),
        "right_but_required_page_not_proven": kinds.count("right_but_required_page_not_proven"),
        "median_s": round(statistics.median(walls), 2), "mean_s": round(statistics.mean(walls), 2),
        "median_s_ex_startup": round(statistics.median(without_startup), 2),
        "p90_s": round(walls[min(len(walls) - 1, int(0.9 * len(walls)))], 2),
        "usd": round(usd, 4),
        "usd_per_task": round(usd / len(rows), 6),
    }


def sign_test(wins: int, losses: int) -> float:
    n = wins + losses
    return min(1.0, 2 * sum(comb(n, k) for k in range(max(wins, losses), n + 1)) / 2 ** n) if n else 1.0


def ratio(numerator: float, denominator: float) -> float | None:
    return round(numerator / denominator, 3) if denominator > 0 else None


def paired_ratios(compass_rows: dict[str, dict], baseline_rows: dict[str, dict], field: str) -> dict:
    """Per-task baseline/Compass ratios, summarized by median and mean.

    A zero Compass denominator is undefined and counted, not silently treated as either
    infinite advantage or failure. For cost this is the explicit $0 Compass case.
    """
    values: list[float] = []
    undefined = 0
    for task_id, compass_row in compass_rows.items():
        denominator = float(compass_row.get(field) or 0.0)
        numerator = float(baseline_rows[task_id].get(field) or 0.0)
        if denominator <= 0:
            undefined += 1
            continue
        values.append(numerator / denominator)
    return {
        "median": round(statistics.median(values), 3) if values else None,
        "mean": round(statistics.mean(values), 3) if values else None,
        "undefined": undefined,
    }


def ratio_goal_met(block: dict) -> bool | None:
    if block["median"] is None or block["mean"] is None:
        return None
    return block["median"] >= DISTANCE_GOAL_X and block["mean"] >= DISTANCE_GOAL_X


def distance(compass: dict, pmcp: dict, browser_use: dict | None = None) -> dict:
    """How far the warm pass is from the product goals, plus the cold-time parity check."""
    cold_c, cold_p = stats(compass[0]), stats(pmcp[0])
    warm_c, warm_p = stats(compass[1]), stats(pmcp[1])
    speed = paired_ratios(compass[1], pmcp[1], "wall_s")
    cost = paired_ratios(compass[1], pmcp[1], "usd")
    speed["goal"] = DISTANCE_GOAL_X
    speed["met"] = ratio_goal_met(speed)
    cost["goal"] = DISTANCE_GOAL_X
    cost["met"] = ratio_goal_met(cost)
    cost["compass_usd"] = warm_c["usd"]
    cost["playwright_mcp_usd"] = warm_p["usd"]

    passed = {
        "compass": warm_c["passed"],
        "playwright_mcp": warm_p["passed"],
        "vs_playwright_mcp": warm_c["passed"] - warm_p["passed"],
    }
    if browser_use is not None:
        warm_b = stats(browser_use[1])
        passed["browser_use"] = warm_b["passed"]
        passed["vs_browser_use"] = warm_c["passed"] - warm_b["passed"]

    cold_median = ratio(cold_c["median_s"], cold_p["median_s"])
    cold_mean = ratio(cold_c["mean_s"], cold_p["mean_s"])
    return {
        "wrong_answers": {"value": warm_c["wrong"], "goal": 0, "met": warm_c["wrong"] == 0},
        "abstained": {"value": warm_c["abstained"], "goal": 2, "met": warm_c["abstained"] <= 2},
        "passed": passed,
        "warm_vs_playwright_mcp": {
            "speed_ratio": speed,
            # The plain reading, less flattering than averaging per-task ratios: their median over ours, their mean over ours.
            "speed_of_medians": ratio(warm_p["median_s"], warm_c["median_s"]),
            "speed_of_means": ratio(warm_p["mean_s"], warm_c["mean_s"]),
            "cost_ratio": cost,
        },
        "cold_time_ratio_vs_playwright_mcp": {
            "median": cold_median,
            "mean": cold_mean,
            "goal": 1.0,
            "met": cold_median is not None and cold_mean is not None and cold_median <= 1.0 and cold_mean <= 1.0,
        },
    }


def comparison(compass: dict, baseline: dict, baseline_name: str) -> dict:
    cold_c, cold_b = stats(compass[0]), stats(baseline[0])
    warm_c, warm_b = stats(compass[1]), stats(baseline[1])
    wins = sum(compass[0][t]["passed"] and not baseline[0][t]["passed"] for t in compass[0])
    losses = sum(baseline[0][t]["passed"] and not compass[0][t]["passed"] for t in compass[0])
    only_baseline_key = "only_pmcp_passed" if baseline_name == "playwright_mcp" else f"only_{baseline_name}_passed"
    p = sign_test(wins, losses)
    return {
        "cold": {"compass": cold_c, baseline_name: cold_b, "only_compass_passed": wins, only_baseline_key: losses,
                 "p": round(p, 4),
                 "compass_wins": cold_c["wrong"] <= cold_b["wrong"] and wins > losses and p < 0.05},
        "warm": {"compass": warm_c, baseline_name: warm_b,
                 "compass_wins": (warm_c["wrong"] <= warm_b["wrong"]
                                  and all(warm_c[k] <= CLEARLY * warm_b[k] for k in ("median_s", "mean_s", "usd")))},
    }


def verdicts(compass: dict, pmcp: dict, browser_use: dict | None = None) -> dict:
    primary = comparison(compass, pmcp, "playwright_mcp")
    out = {
        "cold": primary["cold"],
        "warm": primary["warm"],
        "distance": distance(compass, pmcp, browser_use),
    }
    if browser_use is not None:
        secondary = comparison(compass, browser_use, "browser_use")
        out["secondary"] = {
            "label": "secondary",
            "cold": secondary["cold"],
            "warm": secondary["warm"],
        }
    return out


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("compass")
    parser.add_argument("playwright_mcp")
    parser.add_argument("--browser-use", dest="browser_use")
    parser.add_argument("ledgers", nargs="+")
    args = parser.parse_intermixed_args(argv)

    for ledger in args.ledgers:
        models = {c.get("model") for c in json.loads(Path(ledger).read_text(encoding="utf-8"))["calls"]}
        if models != {MODEL}:
            raise SystemExit(f"{ledger}: run is void, models used: {sorted(map(str, models))}")
    ids = [t["id"] for t in json.loads((HERE / "compass_heldout_v10.json").read_text(encoding="utf-8"))["tasks"]]
    browser_rows = load(args.browser_use, ids) if args.browser_use else None
    print(json.dumps(verdicts(load(args.compass, ids), load(args.playwright_mcp, ids), browser_rows), indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
