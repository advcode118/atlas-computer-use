"""CU benchmark dev3 set: map arm vs baseline, graded by the CU harness's own grader (eval/dev3.py).

python -m atlas.evalrun --set dev3 --arms baseline,map --models gpt-6-luna --reps 1 --tasks all|ids|kinds \
    --out eval/results/dev3_run1.jsonl     (--summary-only re-summarises; re-running the same --out appends)

Atlas sites are MAPPED BEFOREHAND (one-time, offline, per site). Per-task numbers for the map arm are "with a
pre-built map" and exclude mapping; the one-time mapping cost per site is read from eval/results/dev3_maps.jsonl
(later rows for a site supersede earlier ones) and reported separately, with an amortisation line.
"""
from __future__ import annotations

import importlib.util
import json
import statistics
import time
import traceback
from pathlib import Path

from . import llm, store

ROOT = Path(__file__).resolve().parents[1]
DEV3_MAPS = ROOT / "eval" / "results" / "dev3_maps.jsonl"
ARM_LABEL = {"baseline": "baseline (no map, 1-3 shots)", "map": "map (pre-mapped site)", "map+fallback": "map (pre-mapped) + fallback to baseline",
             "script": "model script (pre-mapped, verified)", "script+fallback": "model script (pre-mapped, verified) + fallback"}
KINDS = ("nav", "value", "search", "form", "title", "spa")
_dev3 = None


def dev3():
    """eval/dev3.py, loaded on first use (it imports the CU benchmark read-only)."""
    global _dev3
    if _dev3 is None:
        spec = importlib.util.spec_from_file_location("atlas_eval_dev3", ROOT / "eval" / "dev3.py")
        _dev3 = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(_dev3)
    return _dev3


def run_arm(arm: str, task: dict, model: str) -> dict:
    if arm == "baseline":  # dev3 rules: the final page is graded, demo forms may be submitted, POST forms in digest
        from .baseline import run_baseline
        return run_baseline(task, model, system=dev3().baseline_system(), all_forms=True)
    if arm == "map":
        from .runtime import solve
        return solve(task, model)
    if arm == "map+fallback":  # the product path: pre-built map first; if its script fails, today's one-shot driver
        from .baseline import run_baseline
        from .runtime import solve
        r = solve(task, model)
        if r.get("ok_run"):
            return {**r, "arm": "map+fallback", "fallback_used": False}
        b = run_baseline(task, model, system=dev3().baseline_system(), all_forms=True)
        return {**b, "arm": "map+fallback", "fallback_used": True, "map_errors": r.get("errors"),
                "llm_calls": r.get("llm_calls", 0) + b.get("llm_calls", 0), "usd": round(r.get("usd", 0) + b.get("usd", 0), 6),
                "latency_s": round(r.get("latency_s", 0) + b.get("latency_s", 0), 2), "map_latency_s": r.get("latency_s")}
    if arm in ("script", "script+fallback"):  # model writes the Playwright script from the pre-built map; verified
        from .baseline import run_baseline
        from .scriptgen import solve_script
        r = solve_script(task, model)
        if arm == "script" or r.get("verified"):
            return {**r, "arm": arm, "fallback_used": False}
        b = run_baseline(task, model, system=dev3().baseline_system(), all_forms=True)
        return {**b, "arm": arm, "fallback_used": True, "map_errors": r.get("errors"),
                "llm_calls": r.get("llm_calls", 0) + b.get("llm_calls", 0), "usd": round(r.get("usd", 0) + b.get("usd", 0), 6),
                "latency_s": round(r.get("latency_s", 0) + b.get("latency_s", 0), 2), "map_latency_s": r.get("latency_s")}
    raise ValueError(f"unknown arm {arm}")


def load_maps(path: Path = DEV3_MAPS) -> dict:
    """site -> latest mapping row."""
    out = {}
    if path.exists():
        for line in path.read_text(encoding="utf-8").splitlines():
            if line.strip():
                r = json.loads(line)
                out[r["site"]] = r
    return out


def _pct(xs, q):
    xs = sorted(xs)
    return xs[min(len(xs) - 1, max(0, round(q * (len(xs) - 1))))] if xs else None


def _acc(rs):
    g = [r for r in rs if r.get("correct") is not None]
    c = sum(bool(r["correct"]) for r in g)
    return f"{c}/{len(g)} ({100 * c / len(g):.0f}%)" if g else "-"


def _f(x, d=1):
    return "-" if x is None else f"{x:.{d}f}"


def not_run(r: dict) -> bool:
    """A row that never ran because the provider refused the call (org spend limit / quota): not a task failure."""
    t = json.dumps(r.get("errors") or []) + json.dumps(r.get("map_errors") or []) + str(r.get("arm_error") or "")
    return "spend limit" in t or "organization_spend_limit" in t or "insufficient_quota" in t


def summarize(rows: list[dict], maps: dict) -> str:
    skipped = [r for r in rows if not_run(r)]
    rows = [r for r in rows if not not_run(r)]
    groups = {}
    for r in rows:
        groups.setdefault((r["arm"], r["model"]), []).append(r)
    keys = sorted(groups)
    def label(k):
        return f"{ARM_LABEL.get(k[0], k[0])} | {k[1]}"
    L = ["Atlas sites are **mapped beforehand** (one-time, offline, per site). Rows for `map (pre-mapped site)` are "
         "per-task numbers *with a pre-built map* and exclude mapping; mapping is reported separately below. The map "
         "arm's planner prompt says the map was built in advance. Grader: the CU harness's own `grade_observation` "
         "(final URL + CU-style page text + answer; see eval/dev3.py). False accept = the script ran and returned an "
         "answer, but the grade failed.", "",
         *([f"**{len(skipped)} rows never ran** (the provider refused the call: org spend limit) and are left out "
            "of every number below, not counted as failures.", ""] if skipped else []),
         "## Per task, with a pre-built map for the map arm", "",
         "| arm | model | n | accuracy | ungraded (no_text) | false accepts | run errors | mean lat s | median lat s | "
         "p90 lat s | mean LLM calls | mean shots | total $ | $ / task |",
         "|---|---|---|---|---|---|---|---|---|---|---|---|---|---|"]
    stats = {}
    for k in keys:
        rs = groups[k]
        n = len(rs)
        lat = [r["latency_s"] for r in rs if r.get("latency_s") is not None]
        usd = sum(r.get("usd") or 0 for r in rs)
        stats[k] = {"usd_task": usd / n, "mean": statistics.mean(lat) if lat else None,
                    "median": statistics.median(lat) if lat else None}
        fa = sum(1 for r in rs if r.get("ok_run") and r.get("correct") is False)
        errs = sum(1 for r in rs if r.get("arm_error") or (r.get("grade") or {}).get("completed") is False)
        L.append(f"| {label(k)} | {n} | {_acc(rs)} | {sum(1 for r in rs if r.get('correct') is None)} | {fa} | {errs} | "
                 f"{_f(stats[k]['mean'])} | {_f(stats[k]['median'])} | {_f(_pct(lat, 0.9))} | "
                 f"{statistics.mean(r.get('llm_calls') or 0 for r in rs):.2f} | "
                 f"{statistics.mean(r.get('shots') or 0 for r in rs):.2f} | {usd:.4f} | {usd / n:.4f} |")

    kinds = [k for k in KINDS if any(r["kind"] == k for r in rows)]
    L += ["", "## Accuracy per kind", "", "| arm | model | " + " | ".join(kinds) + " |",
          "|---|---|" + "---|" * len(kinds)]
    for k in keys:
        L.append(f"| {label(k)} | " + " | ".join(_acc([r for r in groups[k] if r["kind"] == kd]) for kd in kinds) + " |")

    sites = sorted({r["site"] for r in rows})
    task_sites = {(r["task_id"], r["site"]) for r in rows}
    L += ["", "## One-time mapping (beforehand, not per task)", "",
          "Source: `eval/results/dev3_maps.jsonl` (latest row per site).", "",
          "| site | tasks here | mapped | cost $ | wall s | pages crawled | templates |", "|---|---|---|---|---|---|---|"]
    tot_usd = tot_s = 0.0
    for site in sites:
        m = maps.get(site) or {}
        ok = bool(m) and not m.get("error")
        if ok:
            tot_usd += m.get("cost_usd") or 0
            tot_s += m.get("wall_s") or 0
        state = "yes" if ok else (f"error: {str(m.get('error'))[:60]}" if m else "no")
        L.append(f"| {site} | {sum(1 for _t, s in task_sites if s == site)} | {state} | "
                 f"{_f(m.get('cost_usd'), 4) if ok else '-'} | {_f(m.get('wall_s')) if ok else '-'} | "
                 f"{m.get('pages', '-') if ok else '-'} | {m.get('templates', '-') if ok else '-'} |")
    L += ["", f"Total one-time mapping for the sites in this run: **${tot_usd:.4f}**, {tot_s / 60:.1f} min of crawling.",
          "", "## Amortisation", ""]
    for model in sorted({k[1] for k in keys}):
        b, m = stats.get(("baseline", model)), stats.get(("map", model))
        if not (b and m):
            L.append(f"- {model}: needs both arms in this file.")
            continue
        saved = b["usd_task"] - m["usd_task"]
        be = f"{tot_usd / saved:.0f} tasks" if saved > 0 else "never (the map arm is not cheaper per task)"
        def dl(x, y):
            return "-" if x is None or y is None else f"{x - y:.1f} s"
        L.append(f"- {model}: baseline ${b['usd_task']:.4f}/task vs map ${m['usd_task']:.4f}/task, saving "
                 f"${saved:.4f}/task. One-time mapping ${tot_usd:.4f} breaks even after **{be}** (all sites in this "
                 f"run). Latency saved per task: mean {dl(b['mean'], m['mean'])}, median {dl(b['median'], m['median'])}.")

    L += ["", "## Per task (correct / runs; reason of the last failure)", "",
          "| task | kind | " + " | ".join(f"{ARM_LABEL.get(a, a)} / {mo}" for a, mo in keys) + " |",
          "|---|---|" + "---|" * len(keys)]
    for tid in sorted({r["task_id"] for r in rows}):
        cells = []
        for k in keys:
            rs = [r for r in groups[k] if r["task_id"] == tid]
            bad = [r for r in rs if not r.get("correct")]
            why = ((bad[-1].get("grade") or {}).get("reason") or bad[-1].get("arm_error") or "")[:70] if bad else ""
            why = why.replace("|", "/")
            cells.append((f"{sum(bool(r.get('correct')) for r in rs)}/{len(rs)}" + (f" ({why})" if why else "")) if rs else "-")
        L.append(f"| {tid} | {next(r['kind'] for r in rows if r['task_id'] == tid)} | " + " | ".join(cells) + " |")
    return "\n".join(L)


def write_summary(out: Path) -> None:
    rows = [json.loads(x) for x in out.read_text(encoding="utf-8").splitlines() if x.strip()] if out.exists() else []
    s = (f"# {out.stem}\n\nCU dev3 set. Spend ledger: ${llm.spent():.4f} of ${llm.CAP_USD}\n\n"
         + summarize(rows, load_maps()) + "\n")
    out.with_suffix(".md").write_text(s, encoding="utf-8")
    print(s)


def main(a) -> None:
    """a: the parsed atlas.evalrun arguments (arms, models, reps, tasks, out, summary_only)."""
    out = Path(a.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    if not a.summary_only:
        d = dev3()
        tasks = d.load_tasks(None if a.tasks == "all" else a.tasks)
        arms, models = a.arms.split(","), a.models.split(",")
        print(f"dev3: {len(tasks)} tasks x {arms} x {models} x {a.reps} reps; spent so far ${llm.spent():.4f}", flush=True)
        combos = [(t, rep, arm, model) for t in tasks for rep in range(a.reps) for arm in arms for model in models]
        for t, rep, arm, model in combos:
            t0 = time.perf_counter()
            try:
                r = run_arm(arm, t, model)
            except llm.BudgetExceeded as e:
                print(f"BUDGET STOP: {e}", flush=True)
                break
            except Exception as e:
                r = {"arm": arm, "model": model, "answer": None, "ok_run": False, "usd": 0.0, "llm_calls": 0,
                     "shots": 0, "latency_s": round(time.perf_counter() - t0, 2),
                     "arm_error": f"{type(e).__name__}: {str(e)[:300]}", "errors": [traceback.format_exc()[-800:]]}
            g = d.grade(t, r)
            row = {"set": "dev3", "task_id": t["id"], "site": t["site"], "kind": t["kind"], "rep": rep, **r,
                   "expected": t["cu_task"]["expected_answer"], "grade": g, "correct": g["pass"],
                   "ts": time.strftime("%Y-%m-%dT%H:%M:%S")}
            with out.open("a", encoding="utf-8") as fh:
                fh.write(json.dumps(row, ensure_ascii=False) + "\n")
            store.log_run_opt_in(row)  # ATLAS_RUN_TAG=<tag>: also a row in the store's runs table
            mark ={True: "OK ", False: "BAD", None: "?? "}[g["pass"]]
            print(f"  {mark} {t['id']:<36} {arm:<8} {model:<12} {g['answer'][:40]!r:<44} {g['reason'][:60]!r} "
                  f"calls={r.get('llm_calls')} ${r.get('usd', 0):.4f} {r.get('latency_s')}s", flush=True)
    write_summary(out)
