"""progress_data.json -> runs.csv, visits.csv, walls.csv for the dashboard (Atlas vs browser agents).

python -m eval.progress_csv <progress_data.json> <out_dir>
"""
from __future__ import annotations

import csv
import json
import sys
from pathlib import Path

IDS = {  # label -> stable id and display order
    "browser-use ultrafast, Luna": ("bu_luna_fast", 10), "browser-use default, Luna": ("bu_luna", 12),
    "browser-use default, Sol": ("bu_sol", 14),
    "one-shot script, Sol (rep 1)": ("oneshot_sol_1", 20), "one-shot script, Sol (rep 2)": ("oneshot_sol_2", 21),
    "script_first (earlier), Luna": ("sf_luna", 30),
    "Atlas, Opus scripts": ("atlas_opus", 40), "Atlas, Sol run 1": ("atlas_sol1", 41), "Atlas, Sol run 2": ("atlas_sol2", 42),
    "Atlas speed branch, seq": ("atlas_seq", 43), "Atlas speed branch, fast": ("atlas_fast", 44),
    "Atlas, all fixes (fast)": ("atlas_fixed", 45),
}
COLS = ["id", "label", "family", "model", "date", "order", "n", "pass", "wrong", "median_s", "mean_s", "p90_s",
        "usd_task", "ext_n", "ext_pass"]


def main(src: str, out: str) -> None:
    d = json.loads(Path(src).read_text(encoding="utf-8"))
    o = Path(out)
    o.mkdir(parents=True, exist_ok=True)
    seen: dict[str, int] = {}
    with (o / "runs.csv").open("w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(COLS)
        for r in d["runs"]:
            base, order = IDS[r["label"]]
            k = seen[base] = seen.get(base, 0) + 1
            rid = base if k == 1 else f"{base}_{k}"
            label = r["label"] if k == 1 and not any(x["label"] == r["label"] for x in d["runs"] if x is not r) \
                else f"{r['label']} #{k}"
            w.writerow([rid, label, r["family"], r["model"], r["date"], order + k / 10, r["n"], r["pass"], r["wrong"],
                        r["median_s"], r["mean_s"], r["p90_s"], "" if r["usd_task"] is None else r["usd_task"],
                        r["external"]["n"], r["external"]["pass"]])
    with (o / "visits.csv").open("w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(["phase", "visit", "n", "pass", "wrong", "median_s", "mean_s", "p90_s", "usd_task"])
        for r in d["atlas_reuse"]:
            w.writerow([r["phase"], r["label"], r["n"], r["pass"], r["wrong"], r["median_s"], r["mean_s"], r["p90_s"], r["usd_task"]])
    with (o / "walls.csv").open("w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(["run", "label", "A", "B", "C", "D", "total_s"])
        for key, label in (("seq", "One at a time"), ("fast", "Four at once"), ("fast_fixed", "Four at once, fixes")):
            p = d["phase_wall_s"][key]
            w.writerow([key, label, p["A"], p["B"], p["C"], p["D"], sum(p.values())])


if __name__ == "__main__":
    main(sys.argv[1], sys.argv[2])
