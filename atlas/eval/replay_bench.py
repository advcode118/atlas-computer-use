"""Replay speed benchmark: same saved scripts, same tasks, four runtimes, rotated order. No model calls ($0).

Configs (env switches read by atlas.runtime / atlas.rt / atlas.scriptgen):
  cold_media  ATLAS_WORKER=0 ATLAS_BLOCK_MEDIA=0   a new Python + Chromium per run, images/fonts loaded (as before)
  cold        ATLAS_WORKER=0 ATLAS_BLOCK_MEDIA=1   images, media and fonts blocked
  warm        ATLAS_WORKER=1 ATLAS_BLOCK_MEDIA=1   one long-lived Chromium, fresh context per run
  warm_http   ATLAS_WORKER=1 ATLAS_HTTP=1          compiled HTTP replay where one exists, else warm browser
  warm_http_wide  ... ATLAS_HTTP_WIDE=1            also the wide compile rules (context piece, GET search)
Each round runs every config once per task, in a rotated order (round r starts at config r), so site speed drift
hits all configs alike. Every row goes through solve_script(reuse=True): the same reuse checks as production.
A model call would mean the row is not a pure replay; the fake model raises and the row is marked needs_model.

Source: a COPY of the shape-eval store (data/atlas_shape_eval.db -> data/atlas_bench.db). Scripts are re-emitted
with the current runtime helpers (eval/bench_scripts/) because the warm worker needs run_in_browser.

python -m eval.replay_bench [--rounds 2] [--tasks ids] [--configs cold_media,cold,warm,warm_http,warm_http_wide]
With warm_http_wide it also records why each task did / did not compile, with and without the wide rules.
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

from atlas import compiled, llm, store  # noqa: E402
from atlas import scriptgen as sg  # noqa: E402

SRC_DB = ROOT / "data" / "atlas_shape_eval.db"
BENCH_DB = ROOT / "data" / "atlas_bench.db"
SCRIPTS = ROOT / "eval" / "bench_scripts"
OUT = ROOT / "eval" / "results" / "replay_bench.jsonl"
CONFIGS = {
    "cold_media": {"ATLAS_WORKER": "0", "ATLAS_BLOCK_MEDIA": "0", "ATLAS_HTTP": "0", "ATLAS_HTTP_WIDE": "0"},
    "cold": {"ATLAS_WORKER": "0", "ATLAS_BLOCK_MEDIA": "1", "ATLAS_HTTP": "0", "ATLAS_HTTP_WIDE": "0"},
    "warm": {"ATLAS_WORKER": "1", "ATLAS_BLOCK_MEDIA": "1", "ATLAS_HTTP": "0", "ATLAS_HTTP_WIDE": "0"},
    "warm_http": {"ATLAS_WORKER": "1", "ATLAS_BLOCK_MEDIA": "1", "ATLAS_HTTP": "1", "ATLAS_HTTP_WIDE": "0"},
    "warm_http_wide": {"ATLAS_WORKER": "1", "ATLAS_BLOCK_MEDIA": "1", "ATLAS_HTTP": "1", "ATLAS_HTTP_WIDE": "1"},
}


class NoModel(Exception):
    pass


def _no_model(*a, **k):
    raise NoModel("a replay tried to call a model")


def all_tasks() -> dict[str, dict]:
    from eval.dev3 import load_tasks
    from eval.dev3_shape import load_shape_tasks
    by = {}
    for t in load_tasks() + load_shape_tasks():
        by[store._task_key(t["task"])] = t
    return by


def prepare() -> list[dict]:
    """Copy the store, re-emit every indexed script with the current helpers, point the copy at them."""
    shutil.copyfile(SRC_DB, BENCH_DB)
    store.DB = BENCH_DB
    c = store.conn()
    c.execute("DELETE FROM compiled")
    sg.OUT = SCRIPTS
    sg.RT = (ROOT / "atlas" / "rt.py").read_text(encoding="utf-8")
    moved = {}
    for site, key, path in c.execute("SELECT site, shape_key, path FROM shapes").fetchall():
        if Path(path).exists():
            moved[path] = str(sg.write_file(site, f"bench {key}", sg._code_of(path), 0))
            c.execute("UPDATE shapes SET path=? WHERE site=? AND shape_key=?", (moved[path], site, key))
    c.commit()
    by = all_tasks()
    rows = c.execute("SELECT site, task_key FROM task_index").fetchall()
    return [by[k] for _, k in rows if k in by]


def run_row(task: dict, cfg: str, rnd: int) -> dict:
    from eval.dev3 import grade
    os.environ.update(CONFIGS[cfg])
    t0 = time.perf_counter()
    try:
        r = sg.solve_script(task, "none", reuse=True, legacy=False)
        needs_model = False
    except NoModel:
        r, needs_model = {"errors": ["needs a model call"], "verified": False}, True
    wall = round(time.perf_counter() - t0, 3)
    g = grade(task, r) if r.get("last_run") else {"pass": False}
    return {"task_id": task["id"], "kind": task["kind"], "cfg": cfg, "round": rnd, "wall_s": wall,
            "path": r.get("reuse"), "correct": g.get("pass"), "needs_model": needs_model,
            "answer": r.get("answer"), "canary": r.get("canary"), "timing_s": r.get("timing_s"),
            "errors": (r.get("errors") or [])[-2:]}


def _p(xs, q):
    xs = sorted(xs)
    return xs[min(len(xs) - 1, round(q * (len(xs) - 1)))] if xs else float("nan")


def summarize(rows: list[dict]) -> str:
    L = ["| config | rows | pass | needs model | served by HTTP | median s | mean s | p90 s |", "|---|---|---|---|---|---|---|---|"]
    for cfg in CONFIGS:
        rs = [r for r in rows if r["cfg"] == cfg and not r["needs_model"]]
        if not rs:
            continue
        w = [r["wall_s"] for r in rs]
        L.append(f"| {cfg} | {len(rs)} | {sum(r['correct'] is True for r in rs)}/{len(rs)} | "
                 f"{sum(r['needs_model'] for r in rows if r['cfg'] == cfg)} | {sum(r['path'] == 'exact_http' for r in rs)} | "
                 f"{statistics.median(w):.2f} | {statistics.mean(w):.2f} | {_p(w, 0.9):.2f} |")
    # answer agreement: every config vs the browser baseline (cold_media, else warm) on the same task and round
    ref = "cold_media" if any(r["cfg"] == "cold_media" for r in rows) else "warm"
    base = {(r["task_id"], r["round"]): r for r in rows if r["cfg"] == ref}
    L += ["", f"| config | same answer as {ref} | same grade as {ref} |", "|---|---|---|"]
    for cfg in CONFIGS:
        pairs = [(r, base[(r["task_id"], r["round"])]) for r in rows if r["cfg"] == cfg and (r["task_id"], r["round"]) in base]
        if pairs:
            L.append(f"| {cfg} | {sum(compiled.same_answer(a['answer'], b['answer']) for a, b in pairs)}/{len(pairs)} | "
                     f"{sum(a['correct'] == b['correct'] for a, b in pairs)}/{len(pairs)} |")
    return "\n".join(L)


def wide_table(rows: list[dict], new_ids: set[str]) -> str:
    """Tasks only the wide rules compiled: HTTP answer vs warm browser answer, grade and time, per round."""
    by = {(r["task_id"], r["round"], r["cfg"]): r for r in rows}
    L = ["| task | round | served by | HTTP answer | browser answer | same | grade http/browser | http s | browser s |",
         "|---|---|---|---|---|---|---|---|---|"]
    hs, bs = [], []
    for (tid, rnd, cfg), h in sorted(by.items()):
        b = by.get((tid, rnd, "warm"))
        if cfg != "warm_http_wide" or tid not in new_ids or not b:
            continue
        L.append(f"| {tid} | {rnd} | {h['path']} | {h['answer']} | {b['answer']} | "
                 f"{compiled.same_answer(h['answer'], b['answer'])} | {h['correct']}/{b['correct']} | "
                 f"{h['wall_s']:.2f} | {b['wall_s']:.2f} |")
        if h["path"] == "exact_http":
            hs.append(h["wall_s"])
            bs.append(b["wall_s"])
    for name, w in (("HTTP, wide rows", hs), ("warm browser, same rows", bs)):
        if w:
            L.append(f"\n{name}: n={len(w)}, median {statistics.median(w):.2f} s, mean {statistics.mean(w):.2f} s, "
                     f"p90 {_p(w, 0.9):.2f} s")
    return "\n".join(L)


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--rounds", type=int, default=2)
    ap.add_argument("--tasks", default="")
    ap.add_argument("--configs", default=",".join(CONFIGS))
    ap.add_argument("--tag", default="")
    a = ap.parse_args()
    global OUT
    OUT = OUT.with_name(f"replay_bench{a.tag}.jsonl")
    llm.call = _no_model
    sg.llm.call = _no_model
    tasks = prepare()
    if a.tasks:
        want = set(a.tasks.split(","))
        tasks = [t for t in tasks if t["id"] in want]
    cfgs = a.configs.split(",")
    print(f"{len(tasks)} indexed tasks x {cfgs} x {a.rounds} rounds", flush=True)
    why = {}
    if {"warm_http", "warm_http_wide"} & set(cfgs):  # compile once from a warm browser run (as production does)
        os.environ.update(CONFIGS["warm_http_wide" if "warm_http_wide" in cfgs else "warm"])
        t0 = time.perf_counter()
        made = 0
        for t in tasks:
            site = sg.site_of(t)
            ix = store.indexed_task(site, t["task"])
            if not ix:
                continue
            res = sg.execute(Path(ix["path"]), key=site, params=ix["params"])
            res["answer"] = sg.clean_answer(res.get("answer"))
            if sg.reuse_check(res, site, store.get(site), ix, exact=True) is None:
                if "warm_http_wide" in cfgs:  # coverage before / after, with each refusal's reason
                    args = (sg._code_of(ix["path"]), res.get("final_url") or "", str(res.get("answer") or ""))
                    why[t["id"]] = {"narrow": compiled.build(*args, wide=False)[1],
                                    "wide": compiled.build(*args, requests=res.get("requests"),
                                                           params=ix["params"], wide=True)[1]}
                sg.maybe_compile(site, t["task"], ix["path"], res, wait=True, params=ix["params"])
                made += bool(store.compiled_for(site, t["task"]))
            elif "warm_http_wide" in cfgs:
                why[t["id"]] = {"narrow": "browser run failed the reuse checks", "wide": "browser run failed"}
        print(f"compiled {made}/{len(tasks)} HTTP replays in {time.perf_counter() - t0:.0f}s", flush=True)
        if why:
            OUT.with_name(OUT.stem + "_compile.json").write_text(json.dumps(why, indent=1), encoding="utf-8")
    OUT.unlink(missing_ok=True)
    rows = []
    for rnd in range(a.rounds):
        order = cfgs[rnd % len(cfgs):] + cfgs[:rnd % len(cfgs)]
        for t in tasks:
            for cfg in order:
                row = run_row(t, cfg, rnd)
                rows.append(row)
                with OUT.open("a", encoding="utf-8") as fh:
                    fh.write(json.dumps(row, ensure_ascii=False) + "\n")
            print(f"  r{rnd} {t['id']:<44} " + " ".join(f"{r['cfg']}={r['wall_s']:.2f}{'' if r['correct'] else '!'}"
                                                         for r in rows[-len(order):]), flush=True)
    md = OUT.with_suffix(".md")
    text = summarize(rows)
    if why:
        new = {k for k, v in why.items() if v["wide"] == "ok" and v["narrow"] != "ok"}
        text += (f"\n\nCompiled: {sum(v['narrow'] == 'ok' for v in why.values())}/{len(tasks)} without the wide "
                 f"rules, {sum(v['wide'] == 'ok' for v in why.values())}/{len(tasks)} with them.\n\n"
                 + wide_table(rows, new))
    md.write_text("# Replay speed, dev3 (0 model calls)\n\n" + text + "\n", encoding="utf-8")
    print(text)


if __name__ == "__main__":
    main()
