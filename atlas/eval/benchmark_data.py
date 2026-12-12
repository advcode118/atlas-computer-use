"""Collect every dev3 result on disk into the CSVs behind the Atlas benchmark page. No model calls, no browser.

Sources (all under eval/results/):
  dev3_baseline.jsonl          today's one-shot approach, no map, 1-3 shots, 2 reps (Luna and Sol)
  dev3_shape_<model>.jsonl     Atlas script arm by phase: A first write, B reworded, C new value, D exact repeat
  dev3_script_opus.jsonl       Atlas script arm on Opus (19 Nov), with dev3_script_opus_rerun.jsonl replacing rows
  dev3_replay_visit.jsonl      the Opus scripts replayed on a second visit, 0 model calls
  dev3_maps.jsonl              one-time mapping cost and time per site
  dev3_historical.md           CU-harness arms on Luna (13 Nov), copied as published there

Rows the provider refused (org spend limit) never ran and are dropped, not counted as failures (same rule as
atlas/evalrun_dev3.py). Atlas rows with no map (bot-blocked sites) count as failures.

python -X utf8 -m eval.benchmark_data [--model gpt-6.1-sol]   -> eval/results/benchmark/*.csv
"""
from __future__ import annotations

import argparse
import csv
import json
import statistics as st
import sys
from collections import defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from atlas.evalrun_dev3 import not_run  # noqa: E402

RES = ROOT / "eval" / "results"
OUT = RES / "benchmark"
KINDS = ["nav", "value", "search", "form", "title", "spa"]
STEPS = ["reuse_lookup", "match_llm", "map_context", "write_llm", "exec", "verify_llm", "store", "other"]
EMPTY_SCHEMAS = {
    "steps": ["phase", "path", "n", "step", "mean_s"],
    "tasks": ["task_id", "kind", "baseline_runs", "baseline_passed", "atlas_A", "atlas_A_s", "atlas_A_calls",
              "atlas_D", "atlas_D_s", "atlas_D_path"],
}


def jl(name: str) -> list[dict]:
    p = RES / name
    return [json.loads(line) for line in p.read_text(encoding="utf-8").splitlines() if line.strip()] if p.exists() else []


def q(xs, p):
    xs = sorted(xs)
    return round(xs[min(len(xs) - 1, int(p * len(xs)))], 1) if xs else None


def is_bookkeeping(row: dict) -> bool:
    """Spend-only rows are included in cost numerators, never in task pass/fail or latency aggregates."""
    return bool(row.get("bookkeeping") or row.get("record_type") == "batch_match_spend" or row.get("correct") is None)


def attributable_spend_rows(rows: list[dict], task_ids: set[str]) -> list[dict]:
    """Bookkeeping rows whose triggering task is in a comparison cohort."""
    out = []
    for row in rows:
        parent = row.get("parent_task_id")
        if parent is None:
            synthetic = str(row.get("task_id") or "")
            parent = synthetic.split("__batch_match_spend__", 1)[0] if "__batch_match_spend__" in synthetic else None
        if parent in task_ids:
            out.append(row)
    return out


def summary(rows: list[dict], *, verified: bool, spend_rows: list[dict] | None = None) -> dict:
    n = len(rows)
    spend_source = list(rows) + list(spend_rows or [])
    lat = [r["latency_s"] for r in rows if r.get("latency_s") is not None]
    out = {"n": n, "passed": sum(bool(r["correct"]) for r in rows),
           "median_s": round(st.median(lat), 1) if lat else None, "mean_s": round(st.mean(lat), 1) if lat else None,
           "p90_s": q(lat, 0.9),
           "calls_per_task": round(sum(r.get("llm_calls") or 0 for r in spend_source) / n, 2) if n else None,
           "usd_per_task": round(sum(r.get("usd") or 0 for r in spend_source) / n, 4) if n else None}
    out["pass_pct"] = round(100 * out["passed"] / n, 1) if n else None
    if verified:  # Atlas only answers when verified; a wrong verified answer is a false accept
        out["false_accepts"] = sum(bool(r.get("verified")) and not r["correct"] for r in rows)
        out["abstained"] = sum(not r.get("verified") for r in rows)
    else:  # the baseline has no self-check: any wrong answer it returned is a wrong answer shown to the user
        out["false_accepts"] = sum(bool(r.get("answer")) and not r["correct"] for r in rows)
        out["abstained"] = 0
    return out


def main(argv=None) -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--model", default="gpt-6.1-sol")
    a = ap.parse_args(argv)
    OUT.mkdir(parents=True, exist_ok=True)

    base = [r for r in jl("dev3_baseline.jsonl") if not not_run(r)]
    for r in base:
        r["correct"] = bool(r.get("correct"))
    shape_all = jl(f"dev3_shape_{a.model}.jsonl")
    shape = [r for r in shape_all if not is_bookkeeping(r)]
    spend_by_phase = defaultdict(list)
    for r in shape_all:
        if is_bookkeeping(r):
            spend_by_phase[r.get("phase")].append(r)
    by_phase = defaultdict(list)
    for r in shape:  # a resumed run may repeat a task: keep the last row per (phase, task)
        by_phase[r["phase"]].append(r)
    for ph, rs in by_phase.items():
        by_phase[ph] = list({r["task_id"]: r for r in rs}.values())
    opus = {r["task_id"]: r for r in jl("dev3_script_opus.jsonl")}
    opus.update({r["task_id"]: r for r in jl("dev3_script_opus_rerun.jsonl")})
    replay = jl("dev3_replay_visit.jsonl")
    for r in replay:
        r.setdefault("verified", r.get("grounding") is None and bool(r.get("answer")))
    kind = {r["task_id"]: r["kind"] for r in base} | {r["task_id"]: r["kind"] for r in opus.values()}

    sol_base = [r for r in base if r["model"] == a.model]
    measured = {r["task_id"] for r in sol_base}  # tasks the baseline actually ran (SPA and some title rows did not)

    arms = []

    def add(aid, arm, model, scope, rows, verified, like, src, spend_rows=None):
        arms.append({"id": aid, "arm": arm, "model": model, "scope": scope,
                     **summary(rows, verified=verified, spend_rows=spend_rows),
                     "like_for_like": like, "source": src})

    add("sol_baseline", "Today's one-shot script (no map, 1-3 shots)", a.model, f"{len(measured)} tasks x 2 reps",
        sol_base, False, "reference", "dev3_baseline.jsonl")
    add("luna_baseline", "Today's one-shot script (no map, 1-3 shots)", "gpt-6-luna",
        f"{len({r['task_id'] for r in base if r['model'] == 'gpt-6-luna'})} tasks x 2 reps",
        [r for r in base if r["model"] == "gpt-6-luna"], False, "weaker model, context only", "dev3_baseline.jsonl")
    labels = {"A": "Atlas, first visit (script written from the map)", "B": "Atlas, reworded task (reuse by shape)",
              "C": "Atlas, new value on a known shape", "D": "Atlas, exact repeat (saved script, 0 calls)"}
    for ph in "ABCD":
        rs = by_phase.get(ph, [])
        if not rs:
            continue
        add(f"atlas_{ph}", labels[ph], a.model, f"{len(rs)} tasks", rs, True, "same model as reference",
            f"dev3_shape_{a.model}.jsonl phase {ph}", spend_rows=spend_by_phase.get(ph, []))
        if ph == "D":  # only the repeats that ran a saved script (others were refused or had none, and were rewritten)
            ex = [r for r in rs if r.get("path") == "exact"]
            add("atlas_D_exact", "Atlas, exact repeat that ran its saved script", a.model, f"{len(ex)} tasks", ex, True,
                "same model as reference", f"dev3_shape_{a.model}.jsonl phase D, path exact")
        if ph in "AD":
            sub = [r for r in rs if r["task_id"] in measured]
            sub_spend = attributable_spend_rows(spend_by_phase.get(ph, []), {r["task_id"] for r in sub})
            add(f"atlas_{ph}_matched", labels[ph] + ", baseline's tasks only", a.model, f"{len(sub)} tasks", sub, True,
                "same model, same tasks as reference", f"dev3_shape_{a.model}.jsonl phase {ph}", spend_rows=sub_spend)
    add("opus_atlas_A", "Atlas, first visit (script written from the map)", "claude-opus", f"{len(opus)} tasks",
        list(opus.values()), True, "different (stronger) model", "dev3_script_opus.jsonl + _rerun")
    add("opus_atlas_D", "Atlas, second visit replay (0 calls)", "claude-opus", f"{len(replay)} tasks", replay, True,
        "different (stronger) model", "dev3_replay_visit.jsonl")
    hist = [  # copied from dev3_historical.md (CU harness, Luna, 13 Nov); no per-row data for the first one
        ("cu_sf_grounded", "CU script_first, grounded repair", 120, 92, 6.0, 7.7, None, None),
        ("cu_bu_ultrafast", "CU browser_use ultrafast", 80, 73, 14.8, 18.2, 30.2, 0.00109),
        ("cu_bu_default", "CU browser_use default", 80, 77, 15.6, 23.1, 41.4, 0.00160),
    ]
    for aid, arm, n, p, med, mean, p90, usd in hist:
        arms.append({"id": aid, "arm": arm, "model": "gpt-6-luna", "scope": f"40 tasks, {n // 40} runs", "n": n,
                     "passed": p, "pass_pct": round(100 * p / n, 1), "median_s": med, "mean_s": mean, "p90_s": p90,
                     "calls_per_task": None, "usd_per_task": usd, "false_accepts": None, "abstained": None,
                     "like_for_like": "weaker model, other harness, 13 Nov", "source": "dev3_historical.md"})

    kinds = []
    for aid, rows in [("sol_baseline", sol_base), ("atlas_A", by_phase.get("A", [])), ("atlas_D", by_phase.get("D", [])),
                      ("opus_atlas_A", list(opus.values()))]:
        for k in KINDS:
            rs = [r for r in rows if kind.get(r["task_id"], r.get("kind")) == k]
            kinds.append({"arm": aid, "kind": k, "n": len(rs), "passed": sum(r["correct"] for r in rs),
                          "pass_pct": round(100 * sum(r["correct"] for r in rs) / len(rs), 1) if rs else None})

    steps = []
    for ph in "ABCD":
        groups = defaultdict(list)
        for r in by_phase.get(ph, []):
            groups[r.get("path") or "none"].append(r)
        for path, rs in groups.items():
            for s in STEPS:
                vals = [float((r.get("timing_s") or {}).get(s) or 0) for r in rs]
                steps.append({"phase": ph, "path": path, "n": len(rs), "step": s, "mean_s": round(st.mean(vals), 2)})

    tasks = []
    for t in sorted(kind):
        b = [r for r in sol_base if r["task_id"] == t]
        rowA = next((r for r in by_phase.get("A", []) if r["task_id"] == t), None)
        rowD = next((r for r in by_phase.get("D", []) if r["task_id"] == t), None)
        tasks.append({"task_id": t, "kind": kind[t], "baseline_runs": len(b), "baseline_passed": sum(r["correct"] for r in b),
                      "atlas_A": None if not rowA else ("pass" if rowA["correct"] else ("false accept" if rowA.get("verified") else "abstain")),
                      "atlas_A_s": rowA and rowA["latency_s"], "atlas_A_calls": rowA and rowA["llm_calls"],
                      "atlas_D": None if not rowD else ("pass" if rowD["correct"] else ("false accept" if rowD.get("verified") else "abstain")),
                      "atlas_D_s": rowD and rowD["latency_s"], "atlas_D_path": rowD and rowD.get("path")})

    maps = [r for r in jl("dev3_maps.jsonl") if "cost_usd" in r]
    latest = {r["site"]: r for r in maps}
    walls = [r["wall_s"] for r in latest.values()]
    pages = [r["pages"] for r in latest.values()]
    mapping = {"sites": len(latest), "runs": len(maps), "usd_all_runs": round(sum(r["cost_usd"] or 0 for r in maps), 2),
               "wall_s_per_site_median": round(st.median(walls), 1) if walls else None,
               "pages_per_site_median": st.median(pages) if pages else None}

    code = Path(__file__).read_text(encoding="utf-8")  # shipped with the data so the page's readers can check it
    inputs = {"arms": "dev3_baseline.jsonl, dev3_shape_*.jsonl, dev3_script_opus*.jsonl, dev3_replay_visit.jsonl, "
                      "dev3_historical.md", "kinds": "dev3_baseline.jsonl, dev3_shape_*.jsonl, dev3_script_opus*.jsonl",
              "steps": "dev3_shape_*.jsonl (timing_s)", "tasks": "dev3_baseline.jsonl, dev3_shape_*.jsonl",
              "mapping": "dev3_maps.jsonl"}
    for name, rows in [("arms", arms), ("kinds", kinds), ("steps", steps), ("tasks", tasks), ("mapping", [mapping])]:
        with (OUT / f"{name}.csv").open("w", newline="", encoding="utf-8") as f:
            fieldnames = list(rows[0]) if rows else EMPTY_SCHEMAS.get(name, [])
            if fieldnames:
                w = csv.DictWriter(f, fieldnames=fieldnames)
                w.writeheader()
                w.writerows(rows)
        meta = [{"label": "benchmark_data.py", "value": code, "type": "code", "lang": "python"},
                {"label": "Input", "value": "atlas/eval/results/: " + inputs[name]}]
        (OUT / f"{name}.json").write_text(json.dumps({"rows": rows, "meta": meta}, ensure_ascii=False), encoding="utf-8")
    for r in arms:
        print(f"{r['id']:20} {r['passed']}/{r['n']} ({r['pass_pct']}%) FA={r['false_accepts']} med={r['median_s']}s "
              f"calls={r['calls_per_task']} $={r['usd_per_task']}")
    print("mapping", mapping)


if __name__ == "__main__":
    main()
