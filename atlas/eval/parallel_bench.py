"""Sequential vs concurrent (atlas/batch.py + ATLAS_WORKERS pool) on dev3.

  replay  $0: every indexed task's saved script as an exact replay (0 model calls; a call fails the row), as in
          eval/replay_bench.py, warm browser, HTTP replay off. Arm seq = one worker, one task after another;
          arm par = ATLAS_WORKERS=4, solve_batch(concurrency=4, per_site=2). Rounds alternate the arm order.
  paid    16 phase B/C tasks (4 sites x 2 reworded + 2 new value) on a copy of the run-2 shape store with these
          tasks' own task-index rows removed (else they would be 0-call exact replays), so each one goes through
          template fill / model match + verifier, or writes. Each arm gets a fresh copy of the same library.

python -m eval.parallel_bench replay [--rounds 2]
python -m eval.parallel_bench paid [--max-usd 0.8]
python -m eval.parallel_bench waves      empty library on 4 sites, 5 (original, new value) pairs of the same shape,
                                         interleaved: reuse-aware solve_batch vs naive (every task in wave 1)
"""
from __future__ import annotations

import argparse
import json
import os
import sqlite3
import statistics
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from atlas import batch, compiled, llm, runtime, store  # noqa: E402
from atlas import scriptgen as sg  # noqa: E402
from eval import replay_bench as rb  # noqa: E402

RESULTS = ROOT / "eval" / "results"
PAID_SITES = ("ffmpeg.org", "commonmark.org", "www.erlang.org", "learn.microsoft.com")  # fileformat, mysql: replays refused today in both arms


def fresh_pool(n: int) -> None:
    """Same start for every arm: no warm worker left over from the previous arm."""
    runtime.WORKER.kill()
    runtime.WORKER = runtime._Pool()
    os.environ["ATLAS_WORKERS"] = str(n)


def copy_db(src: Path, dst: Path) -> None:
    """sqlite backup (not a file copy): the WAL may still hold pages."""
    for f in (dst, dst.with_name(dst.name + "-wal"), dst.with_name(dst.name + "-shm")):
        f.unlink(missing_ok=True)
    s, d = sqlite3.connect(src), sqlite3.connect(dst)
    s.backup(d)
    s.close()
    d.close()


def run_arm(tasks: list[dict], arm: str, model: str, grade) -> tuple[list[dict], float]:
    fresh_pool(1 if arm == "seq" else 4)
    t0 = time.perf_counter()
    if arm == "seq":
        rs = []
        for t in tasks:
            s = time.perf_counter() - t0
            rs.append(_solve(t, model))
            rs[-1]["batch"] = {"start_s": round(s, 3), "end_s": round(time.perf_counter() - t0, 3), "role": "seq"}
    else:
        naive = {"reusable": lambda t: True} if arm == "naive" else {}  # everything in wave 1, nothing waits
        rs = batch.solve_batch(tasks, model, concurrency=4, per_site=2, solve=lambda t: _solve(t, model), **naive)
    wall = time.perf_counter() - t0
    rows = []
    for t, r in zip(tasks, rs):
        g = grade(t, r) if r.get("last_run") or r.get("answer") else {"pass": False}
        rows.append({"arm": arm, "task_id": t["id"], "site": t["site"], "variant": t.get("variant"),
                     "path": r.get("reuse") or ("write" if r.get("shots") else "none"),
                     "role": r["batch"].get("role"), "start_s": r["batch"]["start_s"], "end_s": r["batch"]["end_s"],
                     "latency_s": round(r["batch"]["end_s"] - r["batch"]["start_s"], 3),
                     "verified": bool(r.get("verified")), "correct": g.get("pass"),
                     "false_accept": bool(r.get("verified")) and g.get("pass") is False,
                     "needs_model": bool(r.get("needs_model")), "llm_calls": r.get("llm_calls", 0),
                     "usd": r.get("usd", 0.0), "answer": r.get("answer"),
                     "match_by": (r.get("match") or {}).get("by"), "spec": r.get("spec"), "errors": (r.get("errors") or [])[-2:]})
    return rows, wall


def _solve(t: dict, model: str) -> dict:
    try:
        return sg.solve_script(t, model, reuse=True, legacy=False)
    except rb.NoModel:
        return {"errors": ["needs a model call"], "verified": False, "needs_model": True}


def _p(xs, q):
    xs = sorted(xs)
    return xs[min(len(xs) - 1, round(q * (len(xs) - 1)))] if xs else float("nan")


def summarize(rows: list[dict], walls: dict) -> str:
    L = ["| arm | round | tasks | wall s (whole set) | per-task median s | mean s | p90 s | pass | false accepts | "
         "calls | $ | exact / shape / write |", "|---|---|---|---|---|---|---|---|---|---|---|---|"]
    for (arm, rnd), wall in walls.items():
        rs = [r for r in rows if r["arm"] == arm and r["round"] == rnd]
        lat = [r["latency_s"] for r in rs]
        paths = [sum(r["path"].startswith(p) for r in rs) for p in ("exact", "shape", "write")]
        L.append(f"| {arm} | {rnd} | {len(rs)} | {wall:.1f} | {statistics.median(lat):.2f} | {statistics.mean(lat):.2f} | "
                 f"{_p(lat, 0.9):.2f} | {sum(r['correct'] is True for r in rs)}/{len(rs)} | "
                 f"{sum(r['false_accept'] for r in rs)} | {sum(r['llm_calls'] for r in rs)} | "
                 f"{sum(r['usd'] for r in rs):.4f} | {' / '.join(map(str, paths))} |")
    seq = {(r["task_id"], r["round"]): r for r in rows if r["arm"] == "seq"}
    pairs = [(r, seq[(r["task_id"], r["round"])]) for r in rows if r["arm"] == "par" and (r["task_id"], r["round"]) in seq]
    if pairs:
        L += ["", f"par vs seq, same task and round: same answer {sum(compiled.same_answer(a['answer'], b['answer']) for a, b in pairs)}"
              f"/{len(pairs)}, same grade {sum(a['correct'] == b['correct'] for a, b in pairs)}/{len(pairs)}"]
    return "\n".join(L)


def replay(rounds: int) -> tuple[list[dict], dict]:
    from eval.dev3 import grade
    llm.call = rb._no_model
    sg.llm.call = rb._no_model
    os.environ.update({"ATLAS_WORKER": "1", "ATLAS_BLOCK_MEDIA": "1", "ATLAS_HTTP": "0"})
    tasks = rb.prepare()  # store copy at data/atlas_bench.db, scripts re-emitted with run_in_browser
    print(f"{len(tasks)} indexed tasks x {rounds} rounds", flush=True)
    rows, walls = [], {}
    for rnd in range(rounds):
        for arm in (("seq", "par") if rnd % 2 == 0 else ("par", "seq")):
            rs, wall = run_arm(tasks, arm, "none", grade)
            for r in rs:
                r["round"] = rnd
            rows += rs
            walls[(arm, rnd)] = wall
            print(f"  r{rnd} {arm}: {wall:.1f}s, pass {sum(r['correct'] is True for r in rs)}/{len(rs)}", flush=True)
    return rows, walls


def paid_tasks() -> list[dict]:
    from eval.shape_eval import tasks_for
    return [t for ph in ("B", "C") for t in tasks_for(ph, None) if t["site"] in PAID_SITES]


def paid(max_usd: float) -> tuple[list[dict], dict]:
    from eval.dev3 import grade
    tasks = paid_tasks()
    rb.prepare()  # re-emit the run-2 scripts with run_in_browser into a store copy (data/atlas_bench.db)
    lib = ROOT / "data" / "atlas_par_lib.db"
    copy_db(rb.BENCH_DB, lib)
    c = sqlite3.connect(lib)
    for t in tasks:  # these tasks' own exact-repeat rows (from run 2) would make them 0-call replays
        c.execute("DELETE FROM task_index WHERE site=? AND task_key=?", (sg.site_of(t), store._task_key(t["task"])))
    c.commit()
    c.close()
    sg.OUT = ROOT / "generated"  # new writes go to this worktree
    print(f"{len(tasks)} tasks on {PAID_SITES}", flush=True)
    rows, walls = [], {}
    for arm in ("par", "seq"):  # par first: any prompt-cache warmth from the earlier arm favours seq
        if 2 * sum(r["usd"] for r in rows) > max_usd:  # own rows only: the ledger is shared with other runs
            print("STOP: the second arm would pass the budget", flush=True)
            break
        db = ROOT / "data" / f"atlas_par_{arm}.db"
        copy_db(lib, db)
        store.DB = db
        rs, wall = run_arm(tasks, arm, "gpt-6.1-sol", grade)
        for r in rs:
            r["round"] = 0
        rows += rs
        walls[(arm, 0)] = wall
        print(f"  {arm}: {wall:.1f}s, pass {sum(r['correct'] is True for r in rs)}/{len(rs)}, "
              f"FA {sum(r['false_accept'] for r in rs)}, ${sum(r['usd'] for r in rs):.4f}", flush=True)
        for r in rs:
            print(f"    {r['task_id']:<40} {r['role']:<8} {r['path']:<6} {r['correct']} {r['llm_calls']}c "
                  f"{r['latency_s']:.1f}s [{r['start_s']:.0f}-{r['end_s']:.0f}] {str(r['answer'])[:40]!r}", flush=True)
    return rows, walls


WAVE_PAIRS = ("dev3_nav_commonmark_030", "dev3_value_commonmark_028", "dev3_nav_erlang_getting_started",
              "dev3_value_ffmpeg_codename", "dev3_value_exif_gpsaltref")  # A and C share a skeleton; both passed in run 2


def waves() -> tuple[list[dict], dict]:
    from eval.dev3 import grade
    from eval.shape_eval import tasks_for
    a = {t["id"]: t for t in tasks_for("A", None)}
    c = {t["base_id"]: t for t in tasks_for("C", None)}
    tasks = [x for b in WAVE_PAIRS for x in (a[b], c[b])]
    sites = sorted({t["site"] for t in tasks})
    rb.prepare()
    lib = ROOT / "data" / "atlas_par_wavelib.db"
    copy_db(rb.BENCH_DB, lib)
    con = sqlite3.connect(lib)
    for site in sites:  # empty script library on these sites (maps kept)
        for tb in ("shapes", "task_index", "compiled"):
            con.execute(f"DELETE FROM {tb} WHERE site=?", (site,))
    con.commit()
    con.close()
    sg.OUT = ROOT / "generated"
    print(f"{len(tasks)} tasks on {sites}", flush=True)
    rows, walls = [], {}
    for arm in ("par", "naive"):  # reuse-aware first: prompt-cache warmth from the earlier arm favours naive
        db = ROOT / "data" / f"atlas_par_w{arm}.db"
        copy_db(lib, db)
        store.DB = db
        rs, wall = run_arm(tasks, arm, "gpt-6.1-sol", grade)
        for r in rs:
            r["round"] = 0
        rows += rs
        walls[(arm, 0)] = wall
        print(f"  {arm}: {wall:.1f}s, pass {sum(r['correct'] is True for r in rs)}/{len(rs)}, "
              f"FA {sum(r['false_accept'] for r in rs)}, ${sum(r['usd'] for r in rs):.4f}", flush=True)
        for r in rs:
            print(f"    {r['task_id']:<40} {r['role']:<8} {r['path']:<6} {r['correct']} {r['llm_calls']}c "
                  f"{r['latency_s']:.1f}s [{r['start_s']:.0f}-{r['end_s']:.0f}] {str(r['answer'])[:40]!r}", flush=True)
    return rows, walls


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("mode", choices=["replay", "paid", "waves"])
    ap.add_argument("--rounds", type=int, default=2)
    ap.add_argument("--max-usd", type=float, default=0.8)
    a = ap.parse_args()
    rows, walls = replay(a.rounds) if a.mode == "replay" else paid(a.max_usd) if a.mode == "paid" else waves()
    out = RESULTS / f"parallel_bench_{a.mode}.jsonl"
    out.write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows), encoding="utf-8")
    md = summarize(rows, walls)
    out.with_suffix(".md").write_text(f"# parallel bench, {a.mode}\n\n{md}\n", encoding="utf-8")
    print(md)


if __name__ == "__main__":
    main()
