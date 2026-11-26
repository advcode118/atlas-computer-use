"""Eval runner: map arm vs one-shot baseline, graded against independent ground truth.

python -m atlas.evalrun --site books.toscrape.com --arms baseline,map --models gpt-6-luna,gpt-6.1-sol \
    --reps 1 --tasks all --out eval/results/run1.jsonl
Writes one JSON row per (task, arm, model, rep) and a markdown summary next to the .jsonl (also to stdout).
Tasks run sequentially (polite to the sites). Re-running with the same --out appends; use --summary-only to
re-summarise an existing file.
"""
from __future__ import annotations

import argparse
import importlib.util
import json
import statistics
import sys
import time
import traceback
from pathlib import Path

from . import llm

ROOT = Path(__file__).resolve().parents[1]
_spec = importlib.util.spec_from_file_location("atlas_eval_truth", ROOT / "eval" / "truth.py")
truth = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(truth)


def run_arm(arm: str, task: dict, model: str) -> dict:
    if arm == "baseline":
        from .baseline import run_baseline
        return run_baseline(task, model)
    if arm == "map":
        from .runtime import solve  # built by the lead; imported lazily so baseline-only runs work
        return solve(task, model)
    if arm == "script":  # model-written script grounded in the pre-built map, verified before answering
        from .scriptgen import solve_script
        return solve_script(task, model)
    raise ValueError(f"unknown arm {arm}")


def _pct(xs, q):
    xs = sorted(xs)
    if not xs:
        return None
    i = min(len(xs) - 1, max(0, round(q * (len(xs) - 1))))
    return xs[i]


def summarize(rows: list[dict]) -> str:
    groups = {}
    for r in rows:
        groups.setdefault((r["arm"], r["model"]), []).append(r)
    lines = ["| arm | model | n | accuracy | false accepts | run errors | mean lat s | median lat s | p90 lat s | "
             "mean LLM calls | mean shots | total $ | $ / task |",
             "|---|---|---|---|---|---|---|---|---|---|---|---|---|"]
    for (arm, model), rs in sorted(groups.items()):
        n = len(rs)
        lat = [r["latency_s"] for r in rs if r.get("latency_s") is not None]
        graded = [r for r in rs if r.get("correct") is not None]  # rows without a truth are not scored
        g = len(graded)
        correct = sum(bool(r["correct"]) for r in graded)
        fa = sum(1 for r in graded if r.get("ok_run") and not r["correct"])
        errs = sum(1 for r in rs if r.get("arm_error"))
        usd = sum(r.get("usd") or 0 for r in rs)
        def f(x):
            return "-" if x is None else f"{x:.1f}"
        lines.append(
            f"| {arm} | {model} | {n} | {correct}/{g} ({100 * correct / g if g else 0:.0f}%){'' if g == n else f' [{n - g} ungraded]'} | {fa} | {errs} | "
            f"{f(statistics.mean(lat) if lat else None)} | {f(statistics.median(lat) if lat else None)} | {f(_pct(lat, 0.9))} | "
            f"{statistics.mean(r.get('llm_calls') or 0 for r in rs):.2f} | {statistics.mean(r.get('shots') or 0 for r in rs):.2f} | "
            f"{usd:.4f} | {usd / n:.4f} |")
    lines.append("")
    lines.append("Per task (correct count / runs):")
    lines.append("")
    tasks = sorted({r["task_id"] for r in rows})
    keys = sorted(groups)
    lines.append("| task | " + " | ".join(f"{a}/{m}" for a, m in keys) + " |")
    lines.append("|---|" + "---|" * len(keys))
    for t in tasks:
        cells = []
        for k in keys:
            rs = [r for r in groups[k] if r["task_id"] == t]
            cells.append(f"{sum(bool(r.get('correct')) for r in rs)}/{len(rs)}" if rs else "-")
        lines.append(f"| {t} | " + " | ".join(cells) + " |")
    return "\n".join(lines)


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--site", default=None, help="books.toscrape.com | en.wikipedia.org (default: both)")
    ap.add_argument("--arms", default="baseline,map")
    ap.add_argument("--models", default="gpt-6-luna")
    ap.add_argument("--reps", type=int, default=1)
    ap.add_argument("--tasks", default="all")
    ap.add_argument("--out", required=True)
    ap.add_argument("--summary-only", action="store_true")
    ap.add_argument("--set", default="atlas", help="atlas (books/wiki, default) | dev3 (CU benchmark dev set, "
                                                   "see atlas/evalrun_dev3.py)")
    a = ap.parse_args(argv)
    if a.set == "dev3":
        from . import evalrun_dev3
        return evalrun_dev3.main(a)

    out = Path(a.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    md = out.with_suffix(".md")
    if not a.summary_only:
        tasks = truth.load_tasks(a.site)
        if a.tasks != "all":
            want = a.tasks.split(",")
            tasks = [t for t in tasks if t["id"] in want]
        arms, models = a.arms.split(","), a.models.split(",")
        print(f"{len(tasks)} tasks x {arms} x {models} x {a.reps} reps; spent so far ${llm.spent():.4f}", flush=True)
        combos = [(t, rep, arm, model) for t in tasks for rep in range(a.reps) for arm in arms for model in models]
        truths = {}
        for t, rep, arm, model in combos:
            if t["id"] not in truths:
                try:
                    truths[t["id"]] = truth.compute_truth(t)
                except Exception as e:
                    truths[t["id"]] = None
                    print(f"  ! truth for {t['id']} failed: {e}", flush=True)
            tr = truths[t["id"]]
            t0 = time.perf_counter()
            try:
                r = run_arm(arm, t, model)
            except llm.BudgetExceeded as e:
                print(f"BUDGET STOP: {e}", flush=True)
                break
            except Exception as e:
                r = {"arm": arm, "model": model, "answer": None, "ok_run": False, "usd": 0.0,
                     "llm_calls": 0, "shots": 0, "latency_s": round(time.perf_counter() - t0, 2),
                     "arm_error": f"{type(e).__name__}: {str(e)[:300]}",
                     "errors": [traceback.format_exc()[-800:]]}
            row = {"task_id": t["id"], "site": t["site"], "kind": t["kind"], "rep": rep, **r,
                   "truth": tr, "correct": truth.grade(r.get("answer"), tr) if tr else None,
                   "ts": time.strftime("%Y-%m-%dT%H:%M:%S")}
            with out.open("a", encoding="utf-8") as f:
                f.write(json.dumps(row, ensure_ascii=False) + "\n")
            mark = {True: "OK ", False: "BAD", None: "?? "}[row["correct"]]
            print(f"  {mark} {t['id']} {arm:<8} {model:<12} {str(r.get('answer'))[:50]!r:<54} "
                  f"truth={tr['value'] if tr else None!s:<22} calls={r.get('llm_calls')} "
                  f"${r.get('usd', 0):.4f} {r.get('latency_s')}s", flush=True)
    rows = [json.loads(x) for x in out.read_text(encoding="utf-8").splitlines() if x.strip()] if out.exists() else []
    rows = [r for r in rows if a.site is None or r["site"] == a.site]
    s = f"# {out.stem}\n\nSpend ledger: ${llm.spent():.4f} of ${llm.CAP_USD}\n\n" + summarize(rows) + "\n"
    md.write_text(s, encoding="utf-8")
    print(s)


if __name__ == "__main__":
    sys.exit(main())
