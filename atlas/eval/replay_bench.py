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

Each config gets its own copy of data/atlas_shape_eval.db and scripts re-emitted with the current runtime helpers
under eval/results/replay_bench{tag}/. Use --resume with the same inputs to reuse the config stores and skip rows
already recorded in the matching replay_bench{tag}.jsonl.

python -m eval.replay_bench [--rounds 2] [--tasks ids] [--configs cold_media,cold,warm,warm_http,warm_http_wide]
With warm_http_wide it also records why each task did / did not compile, with and without the wide rules.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
import sqlite3
import statistics
import subprocess
import sys
import time
from contextlib import closing
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from atlas import compiled, contract, llm, store  # noqa: E402
from atlas import scriptgen as sg  # noqa: E402

SRC_DB = ROOT / "data" / "atlas_shape_eval.db"
BENCH_DB = ROOT / "data" / "atlas_bench.db"
SCRIPTS = ROOT / "eval" / "bench_scripts"
OUT = ROOT / "eval" / "results" / "replay_bench.jsonl"
MODEL = "none"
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


def _source_db() -> sqlite3.Connection:
    return sqlite3.connect(SRC_DB.resolve().as_uri() + "?mode=ro", uri=True)


def _indexed_tasks(c: sqlite3.Connection) -> list[dict]:
    by = all_tasks()
    rows = c.execute("SELECT task_key FROM task_index ORDER BY site, task_key").fetchall()
    return [by[k] for (k,) in rows if k in by]


def prepare(db: Path | None = None, scripts: Path | None = None) -> list[dict]:
    """Copy the store, re-emit every stored DB script source with the current helpers, point the copy at them."""
    db = BENCH_DB if db is None else db
    scripts = SCRIPTS if scripts is None else scripts
    db.parent.mkdir(parents=True, exist_ok=True)
    with closing(_source_db()) as src, closing(sqlite3.connect(db)) as dst:
        src.backup(dst)
    store.DB = db
    sg.OUT = scripts
    sg.RT = (ROOT / "atlas" / "rt.py").read_text(encoding="utf-8")
    with closing(store.conn()) as c, c:
        valid: dict[tuple[str, str], list[str]] = {}
        rows = c.execute("SELECT t.site, t.task_key, t.shape_key, t.map_version, t.code_sha, "
                         "s.map_version, s.code, a.version FROM task_index t "
                         "JOIN shapes s ON s.site=t.site AND s.shape_key=t.shape_key "
                         "LEFT JOIN active a ON a.site=t.site").fetchall()
        for site, task_key, shape_key, task_mv, task_sha, shape_mv, shape_code, active_mv in rows:
            if store._index_binding_valid(shape_mv, shape_code, task_mv, task_sha, active_mv):
                valid.setdefault((site, shape_key), []).append(task_key)
        c.execute("DELETE FROM compiled")
        for site, key, code in c.execute("SELECT site, shape_key, code FROM shapes").fetchall():
            if not code:
                continue
            body = code.split("# --- end helpers ---")[-1].split("_OBS_JS =")[0].strip()
            emitted = sg.write_file(site, f"bench {key}", body, 0)
            emitted_code = emitted.read_text(encoding="utf-8")
            sha = hashlib.sha256(emitted_code.encode("utf-8")).hexdigest()
            c.execute("UPDATE shapes SET path=?, code=? WHERE site=? AND shape_key=?",
                      (str(emitted), emitted_code, site, key))
            for task_key in valid.get((site, key), []):  # only bindings already verified against the stored source
                c.execute("UPDATE task_index SET code_sha=? WHERE site=? AND task_key=?", (sha, site, task_key))
        return _indexed_tasks(c)


def _drain_compiles() -> None:
    for thread in sg.COMPILE_THREADS:
        thread.join()
    sg.COMPILE_THREADS.clear()


def _activate(db: Path, scripts: Path, cfg: str) -> None:
    _drain_compiles()
    store.DB = db
    sg.OUT = scripts
    os.environ.update(CONFIGS[cfg])


def run_row(task: dict, cfg: str, rnd: int) -> dict:
    from eval.dev3 import grade
    t0 = time.perf_counter()
    try:
        r = sg.solve_script(task, MODEL, reuse=True, legacy=False)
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


def _json_hash(value) -> str:
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def _grader_hash() -> str:
    from eval import dev3

    cu = dev3._cu()
    paths = {"dev3": Path(dev3.__file__), "probe": Path(cu["probe"].__file__).resolve(),
             "script_first": Path(cu["script_first"].__file__).resolve()}
    # The current CU probe delegates to grade.py; older CU checkouts grade in probe.py.
    frozen = paths["probe"].with_name("grade.py")
    if frozen.is_file():
        paths["grade"] = frozen
    return _json_hash({name: hashlib.sha256(path.read_bytes()).hexdigest() for name, path in paths.items()})


def _manifest(tasks: list[dict], cfgs: list[str], args, artifacts: tuple[Path, ...]) -> dict:
    repo = ROOT.parent
    exclusions = [f":(exclude,literal){path.resolve().relative_to(repo).as_posix()}"
                  for path in artifacts if path.resolve().is_relative_to(repo)]
    sha = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=repo, text=True).strip()
    dirty = bool(subprocess.check_output(["git", "status", "--porcelain", "--", ".", *exclusions], cwd=repo))
    return {"git_sha": sha, "git_dirty": dirty,
            "task_hash": _json_hash(sorted(tasks, key=lambda t: t["id"])), "grader_hash": _grader_hash(),
            "model": MODEL, "flags": {"rounds": args.rounds, "configs": cfgs, "tasks": args.tasks,
                                      "env": {cfg: CONFIGS[cfg] for cfg in cfgs}}}


def _precompile(tasks: list[dict], wide: bool) -> dict:
    why = {}
    t0 = time.perf_counter()
    made = 0
    for t in tasks:
        site = sg.site_of(t)
        contract_key = contract.output_contract_key(t)
        ix = store.indexed_task(site, t["task"], contract_key=contract_key)
        if not ix:
            continue
        res = sg.execute(Path(ix["path"]), key=site, params=ix["params"])
        res["answer"] = sg.clean_answer(res.get("answer"))
        if sg.reuse_check(res, site, store.get(site), ix, exact=True) is None:
            if wide:
                args = (sg._code_of(ix["path"]), res.get("final_url") or "", str(res.get("answer") or ""))
                why[t["id"]] = {"narrow": compiled.build(*args, wide=False)[1],
                                "wide": compiled.build(*args, requests=res.get("requests"),
                                                       params=ix["params"], wide=True)[1]}
            sg.maybe_compile(site, t["task"], ix["path"], res, wait=True, params=ix["params"],
                             code_sha=ix.get("shape_code_sha"), binding=sg.compile_binding(ix),
                             contract_key=contract_key, allowed_hosts=[site], effect_class="read_only")
            made += bool(store.compiled_for(site, t["task"], contract_key=contract_key))
        elif wide:
            why[t["id"]] = {"narrow": "browser run failed the reuse checks", "wide": "browser run failed"}
    print(f"compiled {made}/{len(tasks)} HTTP replays in {time.perf_counter() - t0:.0f}s", flush=True)
    return why


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--rounds", type=int, default=2)
    ap.add_argument("--tasks", default="")
    ap.add_argument("--configs", default=",".join(CONFIGS))
    ap.add_argument("--tag", default="")
    ap.add_argument("--resume", action="store_true")
    a = ap.parse_args()
    cfgs = a.configs.split(",")
    if len(set(cfgs)) != len(cfgs) or any(cfg not in CONFIGS for cfg in cfgs):
        ap.error("--configs must list distinct replay configs")
    out = OUT.with_name(f"replay_bench{a.tag}.jsonl")
    run_dir = out.with_suffix("")
    manifest_path = run_dir / "manifest.json"
    why_path = out.with_name(out.stem + "_compile.json")
    md = out.with_suffix(".md")
    if a.resume:
        try:
            saved = json.loads(manifest_path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            ap.error(f"cannot resume: missing manifest {manifest_path}")
        except (ValueError, OSError) as exc:
            ap.error(f"cannot resume: invalid manifest {manifest_path}: {exc}")
        if not isinstance(saved, dict):
            ap.error(f"cannot resume: invalid manifest {manifest_path}")
    try:
        with closing(_source_db()) as src:
            tasks = _indexed_tasks(src)
    except sqlite3.Error as exc:
        ap.error(f"cannot read source store {SRC_DB}: {exc}")
    if a.tasks:
        want = set(a.tasks.split(","))
        tasks = [t for t in tasks if t["id"] in want]
    manifest = _manifest(tasks, cfgs, a, (run_dir, out, why_path, md))
    arms = {cfg: (run_dir / f"{cfg}.db", run_dir / f"{cfg}_scripts") for cfg in cfgs}
    rows = []
    why = {}
    if a.resume:
        differing = sorted(key for key in saved.keys() | manifest.keys()
                           if key not in saved or key not in manifest or saved[key] != manifest[key])
        if differing:
            ap.error(f"cannot resume: manifest differs in {', '.join(differing)}")
        for db, scripts in arms.values():
            if not db.is_file() or not scripts.is_dir():
                ap.error(f"cannot resume: missing arm store or scripts for {db.stem}")
        if out.exists():
            rows = [json.loads(line) for line in out.read_text(encoding="utf-8").splitlines()]
        if why_path.exists():
            why = json.loads(why_path.read_text(encoding="utf-8"))
    done = {(row["task_id"], row["cfg"], row["round"]): row for row in rows}
    llm.call = _no_model
    print(f"{len(tasks)} indexed tasks x {cfgs} x {a.rounds} rounds", flush=True)
    try:
        if not a.resume:
            run_dir.mkdir(parents=True, exist_ok=True)
            manifest_path.unlink(missing_ok=True)
            out.unlink(missing_ok=True)
            why_path.unlink(missing_ok=True)
            for cfg, (db, scripts) in arms.items():
                _activate(db, scripts, cfg)
                if scripts.exists():
                    shutil.rmtree(scripts)
                scripts.mkdir()
                prepare(db, scripts)
                if CONFIGS[cfg]["ATLAS_HTTP"] == "1":
                    reasons = _precompile(tasks, wide=CONFIGS[cfg]["ATLAS_HTTP_WIDE"] == "1")
                    if reasons:
                        why = reasons
            if why:
                why_path.write_text(json.dumps(why, indent=1), encoding="utf-8")
            manifest_path.write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
        for rnd in range(a.rounds):
            order = cfgs[rnd % len(cfgs):] + cfgs[:rnd % len(cfgs)]
            for t in tasks:
                current = []
                for cfg in order:
                    key = (t["id"], cfg, rnd)
                    if key not in done:
                        _activate(*arms[cfg], cfg)
                        row = run_row(t, cfg, rnd)
                        rows.append(row)
                        done[key] = row
                        with out.open("a", encoding="utf-8") as fh:
                            fh.write(json.dumps(row, ensure_ascii=False) + "\n")
                    current.append(done[key])
                print(f"  r{rnd} {t['id']:<44} " + " ".join(
                    f"{r['cfg']}={r['wall_s']:.2f}{'' if r['correct'] else '!'}" for r in current), flush=True)
    finally:
        _drain_compiles()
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
