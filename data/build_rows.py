"""Build data/rows.json for the site from the Atlas run files.

Usage: python data/build_rows.py
Reads atlas/eval/results/*.jsonl (the runs named below) and writes compact per-task rows.
"""
import json
import statistics
from urllib.parse import urlparse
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

# ── baselines on the same 40 dev3 tasks, gpt-6.1-sol medium ──
BU = "browser_use_sol_dev3_20261121.jsonl"  # browser_use 1.0.3, 21 Nov, one cold pass
NOMAP = "dev3_baseline.jsonl"  # model writes one script with no map, 19 Nov, 2 reps
out["source"]["bu"] = BU
out["source"]["nomap"] = NOMAP


def p90(xs):
    s = sorted(xs)
    return s[min(len(s) - 1, round(0.9 * (len(s) - 1)))]


def summary(arm, label, lat, passed, total, usd, wrong, note):
    return {
        "arm": arm,
        "label": label,
        "pass": passed,
        "total": total,
        "median": round(statistics.median(lat), 1),
        "mean": round(statistics.mean(lat), 1),
        "p90": round(p90(lat), 1),
        "usd": round(statistics.mean(usd), 4),
        "wrong": wrong,
        "note": note,
    }


bu = [r for r in load(BU) if "wall_ms" in r]  # the last line is the spend report, not a task
out["bu"] = [
    ["BU", urlparse(r["page_url"]).hostname.removeprefix("www."), round(r["wall_ms"] / 1000, 2),
     1 if r["success"] else 0, 0, 0, "browser_use", round(r["usd"], 5), r["steps"], 0]
    for r in bu
]
nomap = [r for r in load(NOMAP) if r["model"] == "gpt-6.1-sol" and r["ok_run"]]
sol = load(RUNS["sol"])
base = {}
for ph in "AD":
    rs = [r for r in sol if r["phase"] == ph]
    base[ph] = rs
out["baselines"] = [
    summary("bu", "browser_use, Sol", [r["wall_ms"] / 1000 for r in bu], sum(bool(r["success"]) for r in bu), len(bu),
            [r["usd"] for r in bu], 0, "1.0.3 default mode, 21 Nov. Its 3 misses: fileformat.info down (2), a metacpan CAPTCHA (1); it said so each time."),
    summary("nomap", "one script, no map, Sol", [r["latency_s"] for r in nomap], sum(bool(r["correct"]) for r in nomap), len(nomap),
            [r["usd"] for r in nomap], sum(1 for r in nomap if not r["correct"]), "19 Nov, 2 reps; 14 of 80 rows never ran (org spend limit), so the base is 66."),
    summary("atlasA", "Atlas, first visit", [r["latency_s"] for r in base["A"]], sum(bool(r["correct"]) for r in base["A"]), len(base["A"]),
            [r["usd"] or 0 for r in base["A"]], sum(bool(r.get("false_accept")) for r in base["A"]), "21 Nov, all fixes. Misses: fileformat.info down (2), adaic.org and linux.die.net block headless Chromium (2)."),
    summary("atlasD", "Atlas, exact repeat", [r["latency_s"] for r in base["D"]], sum(bool(r["correct"]) for r in base["D"]), len(base["D"]),
            [r["usd"] or 0 for r in base["D"]], sum(bool(r.get("false_accept")) for r in base["D"]), "Same run. The one wrong answer (ESO) is fixed since."),
]
(ROOT / "data" / "rows.json").write_text(json.dumps(out, separators=(",", ":")), encoding="utf-8")
print(f"wrote data/rows.json: sol {len(out['sol'])}, n15 {len(out['n15'])}, failures {len(fails)}")
