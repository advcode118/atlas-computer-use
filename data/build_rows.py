"""Build data/rows.json for the site from the Atlas run files.

Usage: python data/build_rows.py [--check]
Reads atlas/eval/results/*.jsonl (the runs named below) and writes compact per-task rows.
"""
import argparse
import hashlib
import json
import statistics
import sys
from pathlib import Path
from urllib.parse import urlparse

ROOT = Path(__file__).resolve().parent.parent
RES = ROOT / "atlas" / "eval" / "results"
OUT = ROOT / "data" / "rows.json"
RUNS = {
    "sol": "dev3_shape_gpt-6.1-sol_full_fixed.jsonl",  # 21 Nov, gpt-6.1-sol, all fixes, 151 rows
    "n15": "dev3_shape_claude-opus_new15.jsonl",  # 22 Nov, claude-opus, 15 new site types, 75 rows
}
BU = "browser_use_sol_dev3_20261121.jsonl"  # browser_use 1.0.3, 21 Nov, one cold pass
NOMAP = "dev3_baseline.jsonl"  # model writes one script with no map, 19 Nov, 2 reps
MAPPING = "dev3_maps.jsonl"
REPLAY = "replay_bench.jsonl"
PARALLEL = "parallel_bench.md"
PARALLEL_REPLAY = "parallel_bench_replay.jsonl"
PARALLEL_PAID = "parallel_bench_paid.jsonl"
FULL_BENCH = "full_bench_20261121.md"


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


def mapping_rows():
    latest = {}
    for r in load(MAPPING):
        latest[r["site"]] = r
    rows = []
    for site, r in sorted(latest.items(), key=lambda item: item[0].removeprefix("www.")):
        templates = r.get("templates") or 0
        rows.append([
            site.removeprefix("www."),
            templates,
            round(r.get("cost_usd") or 0, 5),
            round(r.get("wall_s") or 0, 1),
            templates == 0,
        ])
    return rows


def build_payload():
    out = {"source": RUNS.copy()}
    fails = []
    for key, name in RUNS.items():
        rows = load(name)
        out[key] = [row(r) for r in rows]
        fails += [failure(key, r) for r in rows if not r["correct"]]
    out["failures"] = fails

    out["source"].update({
        "bu": BU,
        "nomap": NOMAP,
        "mapping": MAPPING,
        "replay": REPLAY,
        "parallel": PARALLEL,
        "parallel_replay": PARALLEL_REPLAY,
        "parallel_paid": PARALLEL_PAID,
        "full_bench": FULL_BENCH,
    })

    bu = [r for r in load(BU) if "wall_ms" in r]  # the last line is the spend report, not a task
    out["bu"] = [
        [
            "BU",
            (urlparse(r["page_url"]).hostname or "").removeprefix("www."),
            round(r["wall_ms"] / 1000, 2),
            1 if r["success"] else 0,
            0,
            0,
            "browser_use",
            round(r["usd"], 5),
            r["steps"],
            0,
        ]
        for r in bu
    ]
    nomap = [r for r in load(NOMAP) if r["model"] == "gpt-6.1-sol" and r["ok_run"]]
    sol = load(RUNS["sol"])
    base = {}
    for ph in "AD":
        rs = [r for r in sol if r["phase"] == ph]
        base[ph] = rs
    out["baselines"] = [
        summary(
            "bu",
            "browser_use, Sol",
            [r["wall_ms"] / 1000 for r in bu],
            sum(bool(r["success"]) for r in bu),
            len(bu),
            [r["usd"] for r in bu],
            0,
            "1.0.3 default mode, 21 Nov. Its 3 misses: fileformat.info down (2), a metacpan CAPTCHA (1); it said so each time.",
        ),
        summary(
            "nomap",
            "one script, no map, Sol",
            [r["latency_s"] for r in nomap],
            sum(bool(r["correct"]) for r in nomap),
            len(nomap),
            [r["usd"] for r in nomap],
            sum(1 for r in nomap if not r["correct"]),
            "19 Nov, 2 reps. 66 of 80 runs completed across 33 of 40 unique tasks: all 4 SPA tasks and 3 of 4 title tasks have no completed run; 11 runs were skipped by the org spend limit and 3 hit runtime errors.",
        ),
        summary(
            "atlasA",
            "Atlas, first visit",
            [r["latency_s"] for r in base["A"]],
            sum(bool(r["correct"]) for r in base["A"]),
            len(base["A"]),
            [r["usd"] or 0 for r in base["A"]],
            sum(bool(r.get("false_accept")) for r in base["A"]),
            "21 Nov, all fixes, on pre-mapped sites. Misses: fileformat.info down (2), adaic.org and linux.die.net block headless Chromium (2).",
        ),
        summary(
            "atlasD",
            "Atlas, exact repeat",
            [r["latency_s"] for r in base["D"]],
            sum(bool(r["correct"]) for r in base["D"]),
            len(base["D"]),
            [r["usd"] or 0 for r in base["D"]],
            sum(bool(r.get("false_accept")) for r in base["D"]),
            "Same run. The one wrong answer (ESO) is fixed since.",
        ),
    ]
    out["mapping"] = mapping_rows()
    out["mappingTotals"] = {
        "sites": len(out["mapping"]),
        "usd": round(sum(r[2] for r in out["mapping"]), 4),
        "minutes": round(sum(r[3] for r in out["mapping"]) / 60, 1),
    }
    return out


def payload_text():
    return json.dumps(build_payload(), separators=(",", ":"))


def first_difference(a, b):
    for i, (ca, cb) in enumerate(zip(a, b)):
        if ca != cb:
            return i
    return min(len(a), len(b))


def check():
    want = payload_text().encode("ascii")
    if not OUT.exists():
        print("data/rows.json is missing; run python data/build_rows.py", file=sys.stderr)
        return 1
    have = OUT.read_bytes()
    if have == want:
        print("data/rows.json is up to date")
        return 0
    pos = first_difference(have, want)
    print("data/rows.json is stale; run python data/build_rows.py", file=sys.stderr)
    print(f"existing: {len(have)} bytes, sha256 {hashlib.sha256(have).hexdigest()}", file=sys.stderr)
    print(f"expected: {len(want)} bytes, sha256 {hashlib.sha256(want).hexdigest()}", file=sys.stderr)
    print(f"first difference at byte {pos}:", file=sys.stderr)
    print(f"existing …{have[max(0, pos - 80):pos + 160].decode('ascii', errors='replace')}…", file=sys.stderr)
    print(f"expected …{want[max(0, pos - 80):pos + 160].decode('ascii', errors='replace')}…", file=sys.stderr)
    return 1


def main(argv=None):
    parser = argparse.ArgumentParser(description="Build data/rows.json from the Atlas result files.")
    parser.add_argument("--check", action="store_true", help="exit 0 only if data/rows.json is byte-identical")
    args = parser.parse_args(argv)
    if args.check:
        return check()
    text = payload_text()
    OUT.write_bytes(text.encode("ascii"))
    out = json.loads(text)
    print(f"wrote data/rows.json: sol {len(out['sol'])}, n15 {len(out['n15'])}, failures {len(out['failures'])}, mapping {len(out['mapping'])}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
