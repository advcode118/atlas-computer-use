"""Print today's number for every measure in docs/GOALS.md, from the stored benchmark rows. Free: no model, no browser.

python tools/goals.py
"""
from __future__ import annotations

import json
import statistics as st
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "web")]
from build import HARD, SINCE, set_no, sums, task_pairs  # noqa: E402  the pooling the website uses, marks read by hand included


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


def main() -> None:
    found = {k: p for k, p in task_pairs().items() if k[0].startswith("blind") and set_no(k[0]) >= SINCE}
    pairs = [*found.values()]
    again = [p for p in pairs if p[0]["role"] != "learn"]
    newest = max({k[0] for k in found}, key=set_no)
    free = [p for p in again if not p[0]["calls"] and p[0]["status"] == "verified"]
    print(f"Tasks, Compass/Browser Use, blind sets from {SINCE} on ({len({k[0] for k in found})} sets)")
    print(line("G1 all", pairs))
    print(line("G2 G3 repeats", again))
    print(line("G2 G3 hard repeats", [p for p in again if HARD.match(p[0]["id"])]))
    print(line("G4 first visits", [p for p in pairs if p[0]["role"] == "learn"]))
    print(f"{'G5 repeats without the model':<34} {len(free)}/{len(again)} = {len(free) / len(again):.0%}")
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
