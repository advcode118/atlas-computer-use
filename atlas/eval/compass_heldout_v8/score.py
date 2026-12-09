"""Pre-registered v8 scorecard: Compass vs Playwright MCP, cold and warm judged separately. No model calls.

python score.py compass.jsonl playwright_mcp.jsonl ledger.json [ledger.json ...]
Every locked task counts in every pass. The rules below are fixed before the first paid run.
"""
from __future__ import annotations

import json
import statistics
import sys
from math import comb
from pathlib import Path

HERE = Path(__file__).resolve().parent
CLEARLY = 0.75  # warm: "clearly" faster/cheaper = at most 75% of Playwright MCP's number
MODEL = "gpt-6.1-sol"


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
    for line in Path(path).read_text(encoding="utf-8").splitlines():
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


def stats(rows: dict[str, dict]) -> dict:
    walls = sorted(float(r["wall_s"]) for r in rows.values())
    kinds = [outcome(r) for r in rows.values()]
    return {
        "tasks": len(rows), "passed": kinds.count("pass"), "wrong": kinds.count("wrong"),
        "abstained": kinds.count("abstained"),
        "right_but_required_page_not_proven": kinds.count("right_but_required_page_not_proven"),
        "median_s": round(statistics.median(walls), 1), "mean_s": round(statistics.mean(walls), 1),
        "p90_s": round(walls[min(len(walls) - 1, int(0.9 * len(walls)))], 1),
        "usd": round(sum(float(r["usd"] or 0) for r in rows.values()), 4),
    }


def sign_test(wins: int, losses: int) -> float:
    n = wins + losses
    return min(1.0, 2 * sum(comb(n, k) for k in range(max(wins, losses), n + 1)) / 2 ** n) if n else 1.0


def verdicts(compass: dict, pmcp: dict) -> dict:
    cold_c, cold_p, warm_c, warm_p = stats(compass[0]), stats(pmcp[0]), stats(compass[1]), stats(pmcp[1])
    wins = sum(compass[0][t]["passed"] and not pmcp[0][t]["passed"] for t in compass[0])
    losses = sum(pmcp[0][t]["passed"] and not compass[0][t]["passed"] for t in compass[0])
    p = sign_test(wins, losses)
    return {
        "cold": {"compass": cold_c, "playwright_mcp": cold_p, "only_compass_passed": wins, "only_pmcp_passed": losses,
                 "p": round(p, 4),
                 "compass_wins": cold_c["wrong"] <= cold_p["wrong"] and wins > losses and p < 0.05},
        "warm": {"compass": warm_c, "playwright_mcp": warm_p,
                 "compass_wins": (warm_c["wrong"] <= warm_p["wrong"]
                                  and all(warm_c[k] <= CLEARLY * warm_p[k] for k in ("median_s", "mean_s", "usd")))},
    }


def main(argv: list[str]) -> int:
    for ledger in argv[2:]:
        models = {c.get("model") for c in json.loads(Path(ledger).read_text(encoding="utf-8"))["calls"]}
        if models != {MODEL}:
            raise SystemExit(f"{ledger}: run is void, models used: {sorted(map(str, models))}")
    ids = [t["id"] for t in json.loads((HERE / "compass_heldout_v8.json").read_text(encoding="utf-8"))["tasks"]]
    print(json.dumps(verdicts(load(argv[0], ids), load(argv[1], ids)), indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
