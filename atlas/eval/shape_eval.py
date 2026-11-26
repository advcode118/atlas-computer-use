"""Reuse by task shape on dev3: does a verified script answer later tasks of the same shape, safely and cheaply?

Phases, in this order, on a COPY of the map store (data/atlas_shape_eval.db; maps kept, every saved script dropped):
  A  original   the 40 dev3 tasks, empty script library: every task is a first write (Sol script-arm number)
  B  reworded   same question and answer, new wording (eval/tasks/dev3_shape.json): should reuse via the matcher
  C  new_value  same shape, different item and answer: should reuse with new slot values
  D  repeat     the A tasks again, word for word: exact replays, 0 model calls
Each row records the reuse path taken (exact / shape / write), grade, false accept (verified but wrong), model
calls, $, wall time and seconds per phase (solve_script timing_s). Rows append to a JSONL so a run can resume.

python -m eval.shape_eval --model gpt-6.1-sol [--phases A,B,C,D] [--tasks ids] [--max-usd 4] [--fresh]
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import statistics
import sys
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from atlas import llm, store  # noqa: E402

SRC_DB = ROOT / "data" / "atlas.db"
EVAL_DB = ROOT / "data" / "atlas_shape_eval.db"
RESULTS = ROOT / "eval" / "results"
PHASES = {"A": "original", "B": "reworded", "C": "new_value", "D": "repeat"}
BUNDLES: dict | None = None  # --bundles: {"dir", "run_id"}; failure bundles for rows that did not pass


def fresh_store() -> None:
    """Copy the map store and drop every saved script, so phase A starts from an empty library."""
    shutil.copyfile(SRC_DB, EVAL_DB)
    store.DB = EVAL_DB
    c = store.conn()
    for t in ("scripts", "shapes", "task_index"):
        c.execute(f"DELETE FROM {t}")
    c.commit()


def tasks_for(phase: str, ids: set[str] | None) -> list[dict]:
    from eval.dev3 import load_tasks
    if os.environ.get("ATLAS_SHAPE_TASKS"):
        # A non-dev3 set. With "original" rows (heldout5): A/D originals, B reworded, C new_value. Without (new15):
        # A/D run its __rw rows, C its __nv rows.
        from eval.dev3_shape import load_shape_tasks
        has_orig = bool(load_shape_tasks("original"))
        if phase == "C":
            ts = load_shape_tasks("new_value")
        elif phase == "B":
            ts = load_shape_tasks("reworded") if has_orig else []
        else:
            ts = load_shape_tasks("original" if has_orig else "reworded")
    elif phase in ("A", "D"):
        ts = [{**t, "base_id": t["id"], "variant": "original"} for t in load_tasks()]
    else:
        from eval.dev3_shape import load_shape_tasks
        ts = load_shape_tasks(PHASES[phase])
    return [t for t in ts if not ids or t["id"] in ids or t["base_id"] in ids]


def run_one(task: dict, phase: str, model: str) -> dict:
    from atlas.scriptgen import solve_script
    from eval.dev3 import grade
    t0, started = time.perf_counter(), time.time()
    cli0 = llm.claude_overhead_s()
    try:
        r = solve_script(task, model, reuse=True, legacy=False)
    except (llm.BudgetExceeded, llm.NotSubscription):
        raise  # a spend cap or a lost subscription login stops the run; it is not a failed row
    except Exception as e:  # noqa: BLE001 - a crashed row is recorded, the run goes on
        r = {"errors": [f"{type(e).__name__}: {e}"], "verified": False, "llm_calls": 0, "usd": 0.0, "timing_s": {}}
    g = grade(task, r) if r.get("last_run") or r.get("answer") else {"pass": False, "verdict": "no_run"}
    from eval.fault import fault_of
    fault, external = fault_of(task, r, g.get("pass"))
    if BUNDLES and g.get("pass") is not True:  # observe only: after grade and fault are decided
        from eval import bundles
        bundles.solve_bundle(BUNDLES["dir"], BUNDLES["run_id"], "shape_eval", {**task, "id": f"{phase}_{task['id']}"},
                             r, bundles.solve_status(r, g.get("pass")), started_at=bundles.iso(started),
                             finished_at=bundles.utc_now(), duration_s=round(time.perf_counter() - t0, 2),
                             phase=phase, grade_reason=g.get("reason"), fault=fault, model=model)
    return {"phase": phase, "variant": task["variant"], "task_id": task["id"], "base_id": task["base_id"],
            "kind": task["kind"], "site": task["site"], "model": model,
            "path": r.get("reuse") or ("write" if r.get("shots") else "none"),
            "verified": bool(r.get("verified")), "correct": g.get("pass"),
            "false_accept": bool(r.get("verified")) and g.get("pass") is False,
            "answer": r.get("answer"), "llm_calls": r.get("llm_calls", 0), "shots": r.get("shots", 0),
            "usd": r.get("usd", 0.0), "latency_s": round(time.perf_counter() - t0, 2), "timing_s": r.get("timing_s"),
            # CLI startup beyond the model's API time; exact only when tasks run one at a time (--batch 0).
            "cli_overhead_s": round(llm.claude_overhead_s() - cli0, 2),
            "shape_key": r.get("shape_key"), "shape": r.get("shape"), "params": r.get("params"),
            "match": r.get("match"), "match_batch_call": r.get("match_batch_call"),
            "shapes_seen": r.get("shapes_seen"), "errors": (r.get("errors") or [])[-4:],
            "grade_reason": g.get("reason"), "fault": fault, "external": external,
            "ts": time.strftime("%Y-%m-%dT%H:%M:%S")}


def batch_phase(todo: list[dict], ph: str, model: str, concurrency: int, record, settled) -> None:
    """One phase through solve_batch. Each row is written locally as it finishes (record(row, log=...)), so an
    interrupted phase resumes without rerunning finished tasks. With ATLAS_MATCH_BATCH=1 a batch match call's $ is
    only known once solve_batch has settled it: settled(rows) then gets the rows with their share."""
    from atlas import batch
    from atlas.scriptgen import MATCH_BATCH_ON
    defer = MATCH_BATCH_ON()
    rs = batch.solve_batch(todo, model, concurrency=concurrency, per_site=2,
                           solve=lambda t: record(run_one(t, ph, model), log=not defer))
    if defer:  # a crashed solve (spend cap, lost login) is not a row, as without batch matching
        settled([{k: v for k, v in r.items() if k != "batch"} for r in rs if "phase" in r])


def resettle(rows: list[dict], new: list[dict], out: Path) -> None:
    """Swaps settled rows in for their first write and rewrites the results file with them."""
    by = {(r["phase"], r["task_id"]): r for r in new}
    rows[:] = [by.get((r["phase"], r["task_id"]), r) for r in rows]
    tmp = out.with_suffix(out.suffix + ".tmp")
    tmp.write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows), encoding="utf-8")
    tmp.replace(out)


def _pct(xs, q):
    xs = sorted(xs)
    return xs[min(len(xs) - 1, round(q * (len(xs) - 1)))] if xs else None


def summarize(rows: list[dict]) -> str:
    from eval.fault import classify_rows
    classify_rows(rows)  # rows from before 21 Nov have no fault field: probe the site now
    L = ["Pass counts only tasks the site let us attempt: rows that failed because the site was down or challenged "
         "us (external) are left out of n. Every other failure is ours.", "",
         "| phase | n (ours) | pass | ours failed | external | false accepts | exact / shape / write | calls/task | "
         "$/task | median s | mean s | p90 s |", "|---|---|---|---|---|---|---|---|---|---|---|---|"]
    tim = {}
    for ph in PHASES:
        rs = [r for r in rows if r["phase"] == ph]
        if not rs:
            continue
        ext = sum(r.get("fault") == "external" for r in rs)
        n = len(rs) - ext
        lat = [r["latency_s"] for r in rs]
        paths = [sum(r["path"].startswith(p) for r in rs) for p in ("exact", "shape", "write")]
        L.append(f"| {ph} {PHASES[ph]} | {n} | {sum(r['correct'] is True for r in rs)}/{n} | "
                 f"{sum(r.get('fault') == 'ours' for r in rs)} | {ext} | {sum(r['false_accept'] for r in rs)} | "
                 f"{' / '.join(map(str, paths))} | {statistics.mean(r['llm_calls'] for r in rs):.2f} | "
                 f"{statistics.mean(r['usd'] for r in rs):.4f} | {statistics.median(lat):.1f} | "
                 f"{statistics.mean(lat):.1f} | {_pct(lat, 0.9):.1f} |")
        for r in rs:
            for k, v in (r.get("timing_s") or {}).items():
                tim.setdefault((ph, r["path"]), {}).setdefault(k, []).append(v)
    L += ["", "Mean seconds per process step, by phase and reuse path (exec = script process wall time, of which "
          "browser_run is time inside the browser):", ""]
    keys = ["reuse_lookup", "match_llm", "map_context", "write_llm", "exec", "browser_run", "verify_llm", "store",
            "other", "total"]
    L += ["| phase | path | n | " + " | ".join(keys) + " |", "|---|---|---|" + "---|" * len(keys)]
    for (ph, path), d in sorted(tim.items()):
        n = len(d.get("total", []))
        cells = [f"{statistics.mean(d[k]):.2f}" if d.get(k) else "-" for k in keys]
        L.append(f"| {ph} | {path} | {n} | " + " | ".join(cells) + " |")
    return "\n".join(L)


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--model", default="gpt-6.1-sol")
    ap.add_argument("--phases", default="A,B,C,D")
    ap.add_argument("--tasks", default="")
    ap.add_argument("--max-usd", type=float, default=4.0, help="stop when this run has spent this much")
    ap.add_argument("--fresh", action="store_true", help="new store copy and a new results file")
    ap.add_argument("--tag", default="")
    ap.add_argument("--batch", type=int, default=0, help="N > 0: each phase runs through atlas.batch.solve_batch "
                    "with concurrency N (set ATLAS_WORKERS to N too); 0 = one task after another")
    ap.add_argument("--db", default="", help="store copy for this run (default data/atlas_shape_eval.db)")
    ap.add_argument("--bundles", nargs="?", const=str(ROOT / "eval" / "bundles"), default=None, metavar="DIR",
                    help="write a failure bundle per non-passing row under DIR/<run-id>/ (default off)")
    ap.add_argument("--run-id", default=None, help="bundle run id (default UTC timestamp)")
    a = ap.parse_args()
    global EVAL_DB, BUNDLES
    if a.bundles:
        from eval import bundles
        BUNDLES = {"dir": a.bundles, "run_id": a.run_id or bundles.default_run_id()}
    if a.db:
        EVAL_DB = Path(a.db).resolve()
    out = RESULTS / f"dev3_shape_{a.model}{a.tag}.jsonl"
    if a.fresh or not EVAL_DB.exists():
        fresh_store()
        out.unlink(missing_ok=True)
    store.DB = EVAL_DB
    rows = [json.loads(l) for l in out.read_text(encoding="utf-8").splitlines() if l.strip()] if out.exists() else []
    done = {(r["phase"], r["task_id"]) for r in rows}
    ids = set(a.tasks.split(",")) if a.tasks else None
    spent = llm.claude_spent if a.model.startswith("claude-") else llm.spent
    if a.model.startswith("claude-"):
        llm.require_claude_subscription()
    start_spent = spent()
    t_run = time.perf_counter()
    cap = llm.CLAUDE_CAP_USD if a.model.startswith("claude-") else llm.CAP_USD
    print(f"spent before ${start_spent:.4f} (cap ${cap}); run cap ${a.max_usd}", flush=True)
    walls = {}
    lock = threading.Lock()

    def record(row, log=True):
        with lock:
            rows.append(row)
            with out.open("a", encoding="utf-8") as fh:
                fh.write(json.dumps(row, ensure_ascii=False) + "\n")
            if log:
                store.log_run_opt_in(row)
            mark = {True: "OK ", False: "BAD", None: " --"}[row["correct"]] + ("  FALSE-ACCEPT" if row["false_accept"] else "")
            print(f"  {row['phase']} {mark} {row['task_id']:<40} {row['path']:<6} {row['llm_calls']} calls "
                  f"${row['usd']:.4f} {row['latency_s']}s {str(row['answer'])[:40]!r}", flush=True)
        return row

    def settled(new):
        with lock:
            resettle(rows, new, out)
        for r in new:
            store.log_run_opt_in(r)

    for ph in (a.phases.split(",") if a.batch else []):
        todo = [t for t in tasks_for(ph, ids) if (ph, t["id"]) not in done]
        if spent() - start_spent >= a.max_usd:
            print(f"STOP: run spent ${spent() - start_spent:.4f} >= ${a.max_usd}", flush=True)
            break
        t_ph = time.perf_counter()
        batch_phase(todo, ph, a.model, a.batch, record, settled)
        walls[ph] = round(time.perf_counter() - t_ph, 1)
        print(f"phase {ph} done in {walls[ph]:.0f}s", flush=True)
    for ph in ([] if a.batch else a.phases.split(",")):
        t_ph = time.perf_counter()
        for t in tasks_for(ph, ids):
            if (ph, t["id"]) in done:
                continue
            if spent() - start_spent >= a.max_usd:
                print(f"STOP: run spent ${spent() - start_spent:.4f} >= ${a.max_usd}", flush=True)
                break
            row = run_one(t, ph, a.model)
            rows.append(row)
            with out.open("a", encoding="utf-8") as fh:
                fh.write(json.dumps(row, ensure_ascii=False) + "\n")
            store.log_run_opt_in(row)  # ATLAS_RUN_TAG=<tag>: also a row in the store's runs table
            mark ={True: "OK ", False: "BAD", None: " --"}[row["correct"]] + ("  FALSE-ACCEPT" if row["false_accept"] else "")
            print(f"  {ph} {mark} {t['id']:<40} {row['path']:<6} {row['llm_calls']} calls ${row['usd']:.4f} "
                  f"{row['latency_s']}s {str(row['answer'])[:40]!r}", flush=True)
        else:
            walls[ph] = round(time.perf_counter() - t_ph, 1)
            print(f"phase {ph} done in {walls[ph]:.0f}s", flush=True)
            continue
        break
    print(f"run wall {time.perf_counter() - t_run:.0f}s, spent ${spent() - start_spent:.4f}", flush=True)
    md = RESULTS / f"dev3_shape_{a.model}{a.tag}.md"
    wl = ", ".join(f"{k} {v:.0f} s" for k, v in walls.items())
    mode = f"batch {a.batch}" if a.batch else "sequential"
    md.write_text(f"# dev3 reuse by task shape, {a.model}\n\n{mode}; phase wall time (this invocation): {wl}\n\n"
                  f"{summarize(rows)}\n", encoding="utf-8")
    print(summarize(rows))


if __name__ == "__main__":
    main()
