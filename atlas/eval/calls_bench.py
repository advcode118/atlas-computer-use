"""Call-level speedups on dev3 (21 Nov): batch match, speculative overlap, parallel first writes.

  match   matching only, no browser: per-task _match vs match_batch grouped by site, on the B+C tasks that
          template_fill cannot fill, against the library phase A built (data/atlas_shape_eval.db, shapes whose
          example task is an A task). Agreement on (shape key, params), latency and $ per task.
  spec    end to end, solve_script(reuse=True) on B/C tasks, arms off vs ATLAS_SPEC=1 + ATLAS_SPEC_WRITE=1, each
          arm on its own copy of that A library; order alternates per task.
  writes  end to end on A tasks from an empty library, arms sequential vs ATLAS_WRITES_PARALLEL=2, each on its
          own fresh store copy; order alternates per task.
Rows: eval/results/calls_bench_<mode>.jsonl (resumable). Grade = the dev3 grader; false accept = verified but wrong.

python -m eval.calls_bench match|spec|writes [--tasks ids] [--max-usd 0.3]
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import statistics
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from atlas import llm, scriptgen as sg, store  # noqa: E402
from eval.shape_eval import tasks_for  # noqa: E402

DATA = ROOT / "data"
RESULTS = ROOT / "eval" / "results"
MODEL = "gpt-6.1-sol"
SPEC_TASKS = ["dev3_nav_ffmpeg_ffprobe__rw", "dev3_nav_mysql_json__rw", "dev3_value_colorhexa_websafe__rw",
              "dev3_search_archlinux_nginx__rw", "dev3_value_khronos_gl46__rw", "dev3_value_eso_vlt_at__rw",
              "dev3_value_mslearn_decimal__rw", "dev3_search_archlinux_nginx__nv", "dev3_search_fileformat_heart__nv",
              "dev3_nav_godot_gdscript__nv"]
# 4 that needed a repair in run 2 (where parallel writes can help) and 4 that did not
WRITE_TASKS = ["dev3_nav_mit_hamlet", "dev3_value_mysql_mediumint", "dev3_search_archlinux_nginx",
               "dev3_value_crummy_bs3", "dev3_nav_freedesktop_desktop_entry", "dev3_value_khronos_gl46",
               "dev3_nav_mslearn_keywords", "dev3_value_ffmpeg_codename"]
SWITCHES = ("ATLAS_SPEC", "ATLAS_SPEC_WRITE", "ATLAS_WRITES_PARALLEL", "ATLAS_MATCH_BATCH")


def a_library(dst: Path) -> None:
    """Copy of the shape eval store with only the shapes phase A verified (no task index, no HTTP replays)."""
    shutil.copyfile(DATA / "atlas_shape_eval.db", dst)
    store.DB = dst
    c = store.conn()
    a = [t["task"] for t in tasks_for("A", None)]
    c.execute(f"DELETE FROM shapes WHERE example_task NOT IN ({','.join('?' * len(a))})", a)
    for t in ("task_index", "compiled", "scripts"):
        c.execute(f"DELETE FROM {t}")
    c.commit()


def empty_library(dst: Path) -> None:
    shutil.copyfile(DATA / "atlas.db", dst)
    store.DB = dst
    c = store.conn()
    for t in ("scripts", "shapes", "task_index", "compiled"):
        c.execute(f"DELETE FROM {t}")
    c.commit()


def pct(xs, q):
    xs = sorted(xs)
    return xs[min(len(xs) - 1, round(q * (len(xs) - 1)))] if xs else float("nan")


def stats(xs) -> str:
    return f"{statistics.median(xs):.1f} / {statistics.mean(xs):.1f} / {pct(xs, 0.9):.1f}" if xs else "-"


# --- match ---------------------------------------------------------------------------------------------------------

def bench_match(a) -> None:
    db = DATA / "calls_match.db"
    a_library(db)
    base_task = {t["base_id"]: t["task"] for t in tasks_for("A", None)}
    groups: dict[str, list[dict]] = {}
    for ph in ("B", "C"):
        for t in tasks_for(ph, set(a.tasks.split(",")) if a.tasks else None):
            groups.setdefault(t["site"], []).append(t)
    rows, t0 = [], llm.spent()
    for gi, (site, ts) in enumerate(sorted(groups.items())):
        shapes = [s for s in store.shapes_for(site) if Path(s["path"]).exists()]
        ts = [t for t in ts if shapes and not sg.template_fill(t["task"], shapes)[0]]
        if not ts:
            continue
        if llm.spent() - t0 >= a.max_usd:
            print("STOP: budget")
            break
        def single():
            got = []
            for t in ts:
                calls = []
                h, p, why = sg._match(t, shapes, MODEL, lambda r, ph: calls.append(r))
                got.append((h and h["key"], p, why, calls[0]["usd"], calls[0]["latency_s"]))
            return got

        def batch():
            calls = []
            res = sg.match_batch(ts, shapes, MODEL, lambda r, ph: calls.append(r))
            n = len(ts)
            return [(h and h["key"], p, why, calls[0]["usd"] / n, calls[0]["latency_s"] / n) for h, p, why in res]
        order = (single, batch) if gi % 2 == 0 else (batch, single)
        out = {f.__name__: f() for f in order}
        for i, t in enumerate(ts):
            s1, b1 = out["single"][i], out["batch"][i]
            want = next((s["key"] for s in shapes if s["example_task"] == base_task.get(t["base_id"])), None)
            row = {"task_id": t["id"], "site": site, "n_batch": len(ts), "n_shapes": len(shapes),
                   "single_key": s1[0], "single_params": s1[1], "single_usd": s1[3], "single_s": round(s1[4], 3),
                   "batch_key": b1[0], "batch_params": b1[1], "batch_usd": b1[3], "batch_s": round(b1[4], 3),
                   "agree": (s1[0], s1[1]) == (b1[0], b1[1]), "base_shape": want,
                   "single_reason": s1[2], "batch_reason": b1[2], "first": order[0].__name__}
            rows.append(row)
            print(f"  {'=' if row['agree'] else 'X'} {t['id']:<44} single {s1[0]} {s1[1]}  batch {b1[0]} {b1[1]}")
    with (RESULTS / "calls_bench_match.jsonl").open("w", encoding="utf-8") as fh:
        fh.writelines(json.dumps(r, ensure_ascii=False) + "\n" for r in rows)
    n = len(rows)
    L = ["| arm | tasks | hits | picks the base task's shape | s per task (median / mean / p90) | $ per task |",
         "|---|---|---|---|---|---|"]
    for arm in ("single", "batch"):
        L.append(f"| {arm} | {n} | {sum(bool(r[arm + '_key']) for r in rows)} | "
                 f"{sum(r[arm + '_key'] == r['base_shape'] and r['base_shape'] is not None for r in rows)}"
                 f"/{sum(r['base_shape'] is not None for r in rows)} | {stats([r[arm + '_s'] for r in rows])} | "
                 f"{statistics.mean(r[arm + '_usd'] for r in rows):.5f} |")
    L.append(f"\nAgreement on (key, params): {sum(r['agree'] for r in rows)}/{n}; same key: "
             f"{sum(r['single_key'] == r['batch_key'] for r in rows)}/{n}; batches: "
             f"{len({r['site'] for r in rows})} sites, mean {n / max(1, len({r['site'] for r in rows})):.1f} tasks. "
             f"Spent ${llm.spent() - t0:.4f}.")
    print("\n".join(L))
    (RESULTS / "calls_bench_match.md").write_text("\n".join(L) + "\n", encoding="utf-8")


# --- end to end (spec / writes) ------------------------------------------------------------------------------------

def run_arm(task, arm, env, db) -> dict:
    from eval.dev3 import grade
    for k in SWITCHES:
        os.environ.pop(k, None)
    os.environ.update(env)
    store.DB = db
    t0 = time.perf_counter()
    try:
        r = sg.solve_script(task, MODEL, reuse=True, legacy=False)
    except llm.BudgetExceeded:
        raise
    except Exception as e:  # noqa: BLE001
        r = {"errors": [f"{type(e).__name__}: {e}"], "verified": False, "llm_calls": 0, "usd": 0.0, "timing_s": {}}
    wall = round(time.perf_counter() - t0, 2)
    sg.wait_background()  # ignored model calls land in the row's $ (not in its time)
    for k in SWITCHES:
        os.environ.pop(k, None)
    g = grade(task, r) if r.get("last_run") or r.get("answer") else {"pass": False, "verdict": "no_run"}
    return {"task_id": task["id"], "arm": arm, "path": r.get("reuse") or ("write" if r.get("shots") else "none"),
            "verified": bool(r.get("verified")), "correct": g.get("pass"),
            "false_accept": bool(r.get("verified")) and g.get("pass") is False, "answer": r.get("answer"),
            "llm_calls": r.get("llm_calls", 0), "shots": r.get("shots", 0), "usd": round(r.get("usd", 0.0), 6),
            "wasted_usd": r.get("wasted_usd", 0.0), "latency_s": wall, "timing_s": r.get("timing_s"),
            "spec": r.get("spec"), "match": r.get("match"), "parallel_writes": r.get("parallel_writes"),
            "errors": (r.get("errors") or [])[-3:], "grade_reason": g.get("reason"),
            "ts": time.strftime("%Y-%m-%dT%H:%M:%S")}


def bench_e2e(a, mode) -> None:
    if mode == "spec":
        ids = a.tasks.split(",") if a.tasks else SPEC_TASKS
        pool = {t["id"]: t for ph in ("B", "C") for t in tasks_for(ph, None)}
        arms = {"off": {}, "spec": {"ATLAS_SPEC": "1", "ATLAS_SPEC_WRITE": "1"}}
        make = a_library
    else:
        ids = a.tasks.split(",") if a.tasks else WRITE_TASKS
        pool = {t["id"]: t for t in tasks_for("A", None)}
        arms = {"seq": {}, "par2": {"ATLAS_WRITES_PARALLEL": "2"}}
        make = empty_library
    out = RESULTS / f"calls_bench_{mode}.jsonl"
    dbs = {arm: DATA / f"calls_{mode}_{arm}.db" for arm in arms}
    if a.fresh or not out.exists():
        out.unlink(missing_ok=True)
        for db in dbs.values():
            make(db)
    rows = [json.loads(line) for line in out.read_text(encoding="utf-8").splitlines() if line.strip()] if out.exists() else []
    done = {(r["task_id"], r["arm"]) for r in rows}
    t0 = llm.spent()
    print(f"spent before ${t0:.4f} (cap ${llm.CAP_USD}); run cap ${a.max_usd}", flush=True)
    for i, tid in enumerate(ids):
        order = list(arms) if i % 2 == 0 else list(arms)[::-1]
        for arm in order:
            if (tid, arm) in done:
                continue
            if llm.spent() - t0 >= a.max_usd:
                print(f"STOP: run spent ${llm.spent() - t0:.4f}", flush=True)
                return summarize(mode, rows)
            row = run_arm(pool[tid], arm, arms[arm], dbs[arm])
            rows.append(row)
            with out.open("a", encoding="utf-8") as fh:
                fh.write(json.dumps(row, ensure_ascii=False) + "\n")
            mark = {True: "OK ", False: "BAD", None: " --"}[row["correct"]] + (" FALSE-ACCEPT" if row["false_accept"] else "")
            print(f"  {arm:<5} {mark} {tid:<40} {row['path']:<6} {row['llm_calls']} calls ${row['usd']:.4f} "
                  f"{row['latency_s']}s spec={row['spec']} {str(row['answer'])[:30]!r}", flush=True)
    print(f"run spent ${llm.spent() - t0:.4f}")
    summarize(mode, rows)


def summarize(mode, rows) -> None:
    L = ["| arm | n | pass | false accepts | abstain | exact / shape / write | calls/task | $/task (of it wasted) | "
         "s median / mean / p90 |", "|---|---|---|---|---|---|---|---|---|"]
    paired = {r["task_id"] for r in rows if sum(x["task_id"] == r["task_id"] for x in rows) > 1}
    for arm in dict.fromkeys(r["arm"] for r in rows):
        rs = [r for r in rows if r["arm"] == arm and r["task_id"] in paired]
        if not rs:
            continue
        n = len(rs)
        L.append(f"| {arm} | {n} | {sum(r['correct'] is True for r in rs)}/{n} | {sum(r['false_accept'] for r in rs)} | "
                 f"{sum(not r['verified'] for r in rs)} | "
                 f"{' / '.join(str(sum(r['path'] == p for r in rs)) for p in ('exact', 'shape', 'write'))} | "
                 f"{statistics.mean(r['llm_calls'] for r in rs):.2f} | {statistics.mean(r['usd'] for r in rs):.4f} "
                 f"({statistics.mean(r['wasted_usd'] for r in rs):.4f}) | {stats([r['latency_s'] for r in rs])} |")
    L.append(f"\nPaired tasks: {len(paired)}. Total $ in rows: {sum(r['usd'] for r in rows):.4f}.")
    print("\n".join(L))
    (RESULTS / f"calls_bench_{mode}.md").write_text("\n".join(L) + "\n", encoding="utf-8")


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("mode", choices=["match", "spec", "writes"])
    ap.add_argument("--tasks", default="")
    ap.add_argument("--max-usd", type=float, default=0.3)
    ap.add_argument("--fresh", action="store_true")
    a = ap.parse_args()
    if a.mode == "match":
        bench_match(a)
    else:
        bench_e2e(a, a.mode)


if __name__ == "__main__":
    main()
