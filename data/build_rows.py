"""Build data/rows.json for the site from the Atlas run files.

Usage: python data/build_rows.py
Reads atlas/eval/results/*.jsonl (the runs named below) and writes compact per-task rows.
"""
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
RES = ROOT / "atlas" / "eval" / "results"
RUNS = {
    "sol": "dev3_shape_gpt-6.1-sol_full_fixed.jsonl",  # 21 Nov, gpt-6.1-sol, all fixes, 151 rows
    "n15": "dev3_shape_claude-opus_new15.jsonl",  # 22 Nov, claude-opus, 15 new site types, 75 rows
}


def load(name):
    return [json.loads(line) for line in (RES / name).read_text(encoding="utf-8").splitlines() if line.strip()]


def row(r):
    # [phase, site, latency_s, correct, external, false_accept, path, usd, llm_calls, automap_s]
    return [
        r["phase"],
        r["site"].removeprefix("www."),
        round(r["latency_s"], 2),
        1 if r["correct"] else 0,
        1 if r.get("external") else 0,
        1 if r.get("false_accept") else 0,
        r["path"],
        round(r.get("usd") or 0, 5),
        r["llm_calls"],
        round((r.get("timing_s") or {}).get("automap", 0), 1),
    ]


def failure(run, r):
    ext = r.get("external")
    reason = str(ext if isinstance(ext, str) else r.get("grade_reason") or "")
    return {
        "run": run,
        "phase": r["phase"],
        "site": r["site"].removeprefix("www."),
        "external": bool(r.get("external")),
        "false_accept": bool(r.get("false_accept")),
        "reason": (reason.split(" (")[0] if ext else reason)[:140],
    }


out = {"source": RUNS}
fails = []
for key, name in RUNS.items():
    rows = load(name)
    out[key] = [row(r) for r in rows]
    fails += [failure(key, r) for r in rows if not r["correct"]]
out["failures"] = fails
(ROOT / "data" / "rows.json").write_text(json.dumps(out, separators=(",", ":")), encoding="utf-8")
print(f"wrote data/rows.json: sol {len(out['sol'])}, n15 {len(out['n15'])}, failures {len(fails)}")
