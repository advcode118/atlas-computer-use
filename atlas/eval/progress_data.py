"""One table of every dev3 run we have: Atlas versions and the competitors, scored the same way.

Common set: the 38 dev3 tasks whose site was up on 21 Nov. Left out, for every arm and date: FileFormat.Info x2
(down for everyone, Cloudflare 521). A bot block that another agent gets through counts against the blocked agent
(adaic.org and linux.die.net block Atlas's browser but not browser-use's; metacpan showed browser-use a CAPTCHA).
The 2 left out are reported separately so nothing is hidden. Per arm and run: pass, wrong answers (an answer returned that the
grader rejects; Atlas abstains instead), median / mean / p90 seconds, $ per task.

python -m eval.progress_data <browser_use_sol.jsonl> > eval/results/progress_data.json
"""
from __future__ import annotations

import glob
import re
import json
import statistics
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
ATLAS_RES = Path("C:/Users/epicd/Projects/cuo-atlas/atlas/eval/results")
SPEED_RES = ROOT / "eval" / "results"
BU_LUNA = sorted(glob.glob("C:/Users/epicd/Projects/cuo-tip3/bench/runs/control_dev3/probe_20261113_2*.jsonl"))
SF_LUNA_BEST = "C:/Users/epicd/.t3/worktrees/computeruseoptimisation/t3-b354c643-ce79818f994ca1d6/bench/runs"
EXTERNAL = {"dev3_value_fileformat_snowman", "dev3_search_fileformat_heart"}
GAVE_UP = re.compile(r"(?i)unable to|could ?n.?t|cannot|can't|not completed|task failed|was blocked|captcha|"
                     r"no thank-you|did not (appear|load)")


def _load(p) -> list[dict]:
    return [json.loads(l) for l in Path(p).read_text(encoding="utf-8").splitlines() if l.strip()]


def _pct(xs, q):
    xs = sorted(xs)
    return xs[min(len(xs) - 1, round(q * (len(xs) - 1)))]


def summ(rows: list[dict], label: str, date: str, model: str, family: str, note: str = "", usd_known=True) -> dict:
    """rows: dicts with base (task id), ok (bool), wrong (bool), s (seconds), usd."""
    common = [r for r in rows if r["base"] not in EXTERNAL]
    ext = [r for r in rows if r["base"] in EXTERNAL]
    s = [r["s"] for r in common]
    return {"label": label, "date": date, "model": model, "family": family, "note": note,
            "n": len(common), "pass": sum(r["ok"] for r in common), "wrong": sum(r["wrong"] for r in common),
            "median_s": round(statistics.median(s), 1), "mean_s": round(statistics.mean(s), 1),
            "p90_s": round(_pct(s, 0.9), 1),
            "usd_task": round(statistics.mean(r["usd"] for r in common), 4) if usd_known else None,
            "external": {"n": len(ext), "pass": sum(r["ok"] for r in ext)}}


def atlas_rows(p, phase="A") -> list[dict]:
    return [{"base": r["base_id"], "ok": r["correct"] is True, "wrong": bool(r["false_accept"]), "s": r["latency_s"],
             "usd": r["usd"]} for r in _load(p) if r["phase"] == phase]


def probe_rows(p, arm: str | None = None) -> list[dict]:
    out = []
    for r in _load(p):
        if "task_id" not in r or "success" not in r or not str(r["task_id"]).startswith("dev3_"):
            continue
        if arm and r.get("arm") != arm:
            continue
        ans = str(r.get("claimed_answer") or "").strip()
        wrong = (not r["success"]) and bool(ans) and not GAVE_UP.search(ans)  # "I couldn't" is an abstention
        out.append({"base": r["task_id"], "ok": bool(r["success"]), "wrong": wrong,
                    "s": (r.get("wall_ms") or 0) / 1000, "usd": r.get("usd") or 0.0})
    return out


def baseline_rows(rep_model) -> list[dict]:
    rows = [r for r in _load(ATLAS_RES / "dev3_baseline.jsonl") if (r["model"], r["rep"]) == rep_model]
    ran = [r for r in rows if not any("spend limit" in e or "429" in e for e in r.get("errors") or [])]
    return [{"base": r["task_id"], "ok": r["correct"] is True,
             "wrong": r["correct"] is not True and bool(str(r.get("answer") or "").strip()),
             "s": r["latency_s"], "usd": r["usd"]} for r in ran]


def main(bu_sol: str | None) -> None:
    runs = []
    # Competitor: browser-use 1.0.3 (an agent that clicks step by step, no memory between tasks)
    for f, mode in (("220133", "ultrafast"), ("221737", "default"), ("224017", "ultrafast"), ("225151", "default")):
        p = next(x for x in BU_LUNA if f in x)  # bu_control.sh order; 223441 was a script_first control run
        runs.append(summ(probe_rows(p, "browser_use"), f"browser-use {mode}, Luna", "2026-11-13", "gpt-6-luna",
                         "browser-use", f"browser-use 1.0.3, mode {mode}"))
    if bu_sol:
        runs.append(summ(probe_rows(bu_sol, "browser_use"), "browser-use default, Sol", "2026-11-21", "gpt-6.1-sol", "browser-use"))
    # Plain one-shot script, no map (Atlas repo baseline arm); rows cut by the org spend limit are left out
    for rep in (0, 1):
        runs.append(summ(baseline_rows(("gpt-6.1-sol", rep)), f"one-shot script, Sol (rep {rep + 1})", "2026-11-19",
                         "gpt-6.1-sol", "one-shot", "rows stopped by the spend limit removed"))
    # Our earlier approach (main project script_first, Luna): best and typical days
    sf = sorted(glob.glob(SF_LUNA_BEST + "/**/probe_20261114_16*.jsonl", recursive=True))
    for p in sf[:3]:
        runs.append(summ(probe_rows(p, "script_first"), "script_first (earlier), Luna", "2026-11-14", "gpt-6-luna", "script_first"))
    # Atlas, first visit (phase A) over time
    opus = _load(ATLAS_RES / "dev3_script_opus.jsonl")
    runs.append(summ([{"base": r["task_id"], "ok": r["correct"] is True, "wrong": bool(r.get("verified")) and r["correct"] is not True,
                       "s": r["latency_s"], "usd": 0.0} for r in opus], "Atlas, Opus scripts", "2026-11-19", "claude-opus",
                     "atlas", "Opus via the Claude subscription: $ not comparable", usd_known=False))
    runs.append(summ(atlas_rows(ATLAS_RES / "dev3_shape_gpt-6.1-sol_run1.jsonl"), "Atlas, Sol run 1", "2026-11-20", "gpt-6.1-sol", "atlas"))
    runs.append(summ(atlas_rows(ATLAS_RES / "dev3_shape_gpt-6.1-sol.jsonl"), "Atlas, Sol run 2", "2026-11-20", "gpt-6.1-sol", "atlas"))
    runs.append(summ(atlas_rows(SPEED_RES / "dev3_shape_gpt-6.1-sol_full_seq.jsonl"), "Atlas speed branch, seq", "2026-11-21", "gpt-6.1-sol", "atlas"))
    runs.append(summ(atlas_rows(SPEED_RES / "dev3_shape_gpt-6.1-sol_full_fast.jsonl"), "Atlas speed branch, fast", "2026-11-21", "gpt-6.1-sol", "atlas"))
    runs.append(summ(atlas_rows(SPEED_RES / "dev3_shape_gpt-6.1-sol_full_fixed.jsonl"), "Atlas, all fixes (fast)", "2026-11-21", "gpt-6.1-sol", "atlas"))
    # Atlas later visits (only Atlas reuses work): reworded, new value, exact repeat, on the latest run
    reuse = []
    for ph, name in (("A", "first visit"), ("B", "reworded"), ("C", "new value"), ("D", "exact repeat")):
        reuse.append({**summ(atlas_rows(SPEED_RES / "dev3_shape_gpt-6.1-sol_full_fixed.jsonl", ph), name, "2026-11-21",
                             "gpt-6.1-sol", "atlas"), "phase": ph})
    walls = {"fast_fixed": {"A": 175, "B": 90, "C": 121, "D": 45}, "fast": {"A": 301, "B": 161, "C": 184, "D": 149},
             "seq": {"A": 1040, "B": 588, "C": 645, "D": 357}}
    json.dump({"common_set": 38, "external_tasks": sorted(EXTERNAL), "runs": runs, "atlas_reuse": reuse,
               "phase_wall_s": walls}, sys.stdout, indent=1)


if __name__ == "__main__":
    main(sys.argv[1] if len(sys.argv) > 1 else None)
