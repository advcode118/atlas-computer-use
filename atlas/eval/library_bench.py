"""Does a library built at mapping time (atlas/library.py) make first-seen tasks faster, at the same accuracy?

1. Copy the map store, drop every saved script (data/atlas_library.db).
2. Build the library for the chosen sites from their maps only (no task text). Cost and time are reported as
   one-time mapping cost.
3. Run those sites' dev3 tasks (original, then new_value) with reuse=True on that library.
4. Compare with Sol run 2 on the same tasks (eval/results/dev3_shape_gpt-6.1-sol.jsonl): phase A for originals
   (empty library: every task a first write) and phase C for new values.

python -m eval.library_bench --sites ffmpeg.org,dev.mysql.com,... [--k 5] [--max-usd 1.2]
"""
from __future__ import annotations

import argparse
import json
import shutil
import statistics
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from atlas import library, llm, store  # noqa: E402

DB = ROOT / "data" / "atlas_library.db"
RUN2 = ROOT / "eval" / "results" / "dev3_shape_gpt-6.1-sol.jsonl"
OUT = ROOT / "eval" / "results" / "library_bench.jsonl"


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--sites", required=True)
    ap.add_argument("--k", type=int, default=5)
    ap.add_argument("--model", default="gpt-6.1-sol")
    ap.add_argument("--max-usd", type=float, default=1.2)
    a = ap.parse_args()
    from eval.dev3 import load_tasks
    from eval.dev3_shape import load_shape_tasks
    from eval.shape_eval import run_one, summarize

    shutil.copyfile(ROOT / "data" / "atlas.db", DB)
    store.DB = DB
    c = store.conn()
    for t in ("scripts", "shapes", "task_index", "compiled"):
        c.execute(f"DELETE FROM {t}")
    c.commit()
    sites = a.sites.split(",")
    spent0 = llm.spent()
    OUT.unlink(missing_ok=True)
    builds = []
    for s in sites:
        rep = library.build(s, a.model, a.k)
        builds.append(rep)
        print(f"library {s}: proposed {rep.get('proposed')} filed {rep.get('filed')} in {rep.get('build_s')}s "
              f"${rep.get('usd')}", flush=True)
        for r in rep.get("rows", []):
            print(f"    {'OK ' if r['verified'] else 'no '} {r['reuse'] or 'write'} {r['s']}s  {r['task'][:90]}", flush=True)
        if llm.spent() - spent0 > a.max_usd * 0.6:  # keep 40% of the budget for the tasks
            print("STOP building: 60% of the budget is reserved-for-build limit", flush=True)
            break
    rows = []
    for phase, ts in (("A", [t | {"base_id": t["id"], "variant": "original"} for t in load_tasks()]),
                      ("C", load_shape_tasks("new_value"))):
        for t in ts:
            if t["site"] not in sites:
                continue
            if llm.spent() - spent0 > a.max_usd:
                print("STOP: budget", flush=True)
                break
            row = run_one(t, phase, a.model)
            rows.append(row)
            with OUT.open("a", encoding="utf-8") as fh:
                fh.write(json.dumps(row, ensure_ascii=False) + "\n")
            print(f"  {phase} {'OK ' if row['correct'] else 'BAD'}{' FALSE-ACCEPT' if row['false_accept'] else ''} "
                  f"{t['id']:<40} {row['path']:<6} {row['llm_calls']} calls {row['latency_s']}s", flush=True)
    run2 = [json.loads(l) for l in RUN2.read_text(encoding="utf-8").splitlines() if l.strip()]
    ids = {(r["phase"], r["task_id"]) for r in rows}
    before = [r for r in run2 if (r["phase"], r["task_id"]) in ids]
    lib_usd = round(sum(b.get("usd", 0) for b in builds), 4)
    lib_s = round(sum(b.get("build_s", 0) for b in builds), 1)
    md = ["# Library built at mapping time vs no library (same tasks, Sol)", "",
          f"Sites: {', '.join(sites)}. One-time library build: ${lib_usd}, {lib_s} s, "
          f"{sum(b.get('filed', 0) for b in builds)} scripts filed from {sum(b.get('proposed', 0) for b in builds)} proposals.", "",
          "## With the library", "", summarize(rows), "", "## Without (Sol run 2, same tasks)", "", summarize(before)]
    (OUT.with_suffix(".md")).write_text("\n".join(md) + "\n", encoding="utf-8")
    print("\n".join(md))
    print(f"spent ${llm.spent() - spent0:.4f}")


if __name__ == "__main__":
    main()
