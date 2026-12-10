"""The pre-registered v11 scorecard. No model calls.   python score.py rows.jsonl ledger.json [ledger.json ...]"""
from __future__ import annotations

import json
import random
import statistics
import sys
from math import comb
from pathlib import Path

HERE = Path(__file__).resolve().parent
TIERS = ("cold", "exact", "reworded", "sibling")
ARMS = ("compass", "playwright_mcp", "browser_use")
CLEARLY = 0.75  # "clearly" faster or cheaper: at most 75% of the rival's number
MODEL = "gpt-6.1-sol"
WALL_S = 300.0


def outcome(row: dict) -> str:
    if row["passed"]:
        return "passed"
    if row["wrong"]:
        return "wrong"
    return "right_page_not_proven" if row["status"] == "completed" else "abstained"


def cause(row: dict) -> str:
    """First sorting of a failed row, by what the row itself shows. The report's reviewer reads every trace after that."""
    out = row.get("run_output") or {}
    said = f"{row.get('error') or ''} {out.get('reason') or ''} {out.get('reply') or ''}".lower()
    if row["passed"]:
        return ""
    if row["wrong"]:
        return "wrong answer"
    if row["wall_s"] >= WALL_S - 3 or "timeout" in said or "out of time" in said:
        return "timeout"
    if row.get("error"):
        return "runner"
    if any(s in (401, 403, 429) or s >= 500 for s in (out.get("error_pages") or {}).values()) or "403" in said or "captcha" in said:
        return "site blocked us"
    if "agree" in said:
        return "solver disagreement"
    return "required page not proven" if row["status"] == "completed" else "gave up"


def seconds(row: dict) -> float:
    """Time with the arm's own browser start taken off. Compass has none to take off: its start counts against it."""
    return max(0.0, float(row["wall_s"]) - float(row.get("startup_s") or 0))


def stats(rows: list[dict]) -> dict:
    kinds = [outcome(r) for r in rows]
    walls, usd = [float(r["wall_s"]) for r in rows], sum(float(r["usd"]) for r in rows)
    return {"tasks": len(rows), **{k: kinds.count(k) for k in ("passed", "wrong", "abstained", "right_page_not_proven")},
            "mean_s": round(statistics.mean(walls), 2), "median_s": round(statistics.median(walls), 2),
            "mean_s_no_startup": round(statistics.mean(map(seconds, rows)), 2),
            "median_s_no_startup": round(statistics.median(map(seconds, rows)), 2),
            "p90_s": round(sorted(walls)[min(len(walls) - 1, int(0.9 * len(walls)))], 2),
            "usd_per_task": round(usd / len(rows), 5), "median_usd": round(statistics.median(float(r["usd"]) for r in rows), 5),
            "usd": round(usd, 4)}


def sign_test(wins: int, losses: int) -> float:
    n = wins + losses
    return min(1.0, 2 * sum(comb(n, k) for k in range(max(wins, losses), n + 1)) / 2 ** n) if n else 1.0


def best_rival(tier: dict[str, dict]) -> str:
    """Most passed; then fewest wrong; then cheapest."""
    return min(ARMS[1:], key=lambda a: (-tier[a]["passed"], tier[a]["wrong"], tier[a]["usd"]))


def over(a: float, b: float) -> float | None:
    return round(a / b, 2) if b > 0 else None


def against(ours: list[dict], theirs: list[dict]) -> dict:
    """Rival over Compass, mean first. The interval resamples the tasks 10,000 times."""
    c, r = stats(ours), stats(theirs)
    by_id = {x["task_id"]: x for x in theirs}
    pairs = [(x, by_id[x["task_id"]]) for x in ours]
    rng = random.Random(11)

    def interval(value) -> list[float] | None:
        draws = []
        for _ in range(10_000):
            pick = [pairs[rng.randrange(len(pairs))] for _ in pairs]
            top, bottom = sum(value(b) for _, b in pick), sum(value(a) for a, _ in pick)
            if bottom > 0:
                draws.append(top / bottom)
        draws.sort()
        return [round(draws[int(0.025 * len(draws))], 2), round(draws[int(0.975 * len(draws)) - 1], 2)] if len(draws) > 9000 else None

    wins = sum(a["passed"] and not b["passed"] for a, b in pairs)
    losses = sum(b["passed"] and not a["passed"] for a, b in pairs)
    faster = c["mean_s"] <= CLEARLY * r["mean_s_no_startup"] and c["median_s"] <= CLEARLY * r["median_s_no_startup"]
    cheaper = c["usd"] <= CLEARLY * r["usd"]
    return {"speed_mean_x": over(r["mean_s"], c["mean_s"]), "speed_median_x": over(r["median_s"], c["median_s"]),
            "speed_mean_x_no_startup": over(r["mean_s_no_startup"], c["mean_s"]), "speed_mean_x_95": interval(seconds),
            "cost_mean_x": over(r["usd"], c["usd"]), "cost_median_x": over(r["median_usd"], c["median_usd"]),
            "cost_mean_x_95": interval(lambda row: float(row["usd"])),
            "only_compass_passed": wins, "only_rival_passed": losses, "p": round(sign_test(wins, losses), 4),
            "no_more_wrong": c["wrong"] <= r["wrong"], "clearly_faster": faster, "clearly_cheaper": cheaper,
            "rule_met": c["wrong"] <= r["wrong"] and faster and cheaper, "passed_at_least_as_many": c["passed"] >= r["passed"]}


def scorecard(rows: list[dict], ids: list[str]) -> dict:
    out: dict = {}
    for tier in TIERS:
        table = {arm: [r for r in rows if r["pass"] == tier and r["arm"] == arm] for arm in ARMS}
        if not any(table.values()):
            out[tier] = {"run": False}
            continue
        for arm, got in table.items():
            if sorted(r["task_id"] for r in got) != sorted(ids):
                raise SystemExit(f"{tier} {arm}: {len(got)} rows for {len(ids)} tasks; no verdict")
        numbers = {arm: stats(got) for arm, got in table.items()}
        best = best_rival(numbers)
        versus = {arm: against(table["compass"], table[arm]) for arm in ARMS[1:]}
        win = versus[best]["rule_met"]
        out[tier] = {
            "run": True, "arms": numbers, "best_rival": best, "versus": versus,
            "compass_wins": win,
            "compass_wins_outright": win and all(v["rule_met"] and v["passed_at_least_as_many"] for v in versus.values()),
            "by_kind": {kind: {arm: [sum(r["passed"] for r in got if r["kind"] == kind), sum(r["wrong"] for r in got if r["kind"] == kind),
                                     sum(r["kind"] == kind for r in got)] for arm, got in table.items()} for kind in ("hard", "plain", "absent")},
            "failures": {arm: {r["task_id"]: cause(r) for r in got if not r["passed"]} for arm, got in table.items()}}
        if tier != "cold":
            out[tier]["compass_replayed"] = sum((r["run_output"].get("metadata") or {}).get("plan_reuse") == "hit" for r in table["compass"])
    out["total_usd"] = {arm: round(sum(float(r["usd"]) for r in rows if r["arm"] == arm), 4) for arm in ARMS}
    return out


def main(argv: list[str]) -> int:
    for ledger in argv[1:]:
        models = {c.get("model") for c in json.loads(Path(ledger).read_text(encoding="utf-8"))["calls"]}
        if models - {MODEL}:
            raise SystemExit(f"{ledger}: run is void, models used: {sorted(map(str, models))}")
    rows = [json.loads(line) for line in Path(argv[0]).read_bytes().splitlines()]  # bytes: page text can hold other line breaks
    ids = [f["id"] for f in json.loads((HERE / "compass_heldout_v11.json").read_text(encoding="utf-8"))["families"]]
    print(json.dumps(scorecard(rows, ids), indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
