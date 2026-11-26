"""Atlas arm of the Atlas vs spider benchmark (see README.md). Run from atlas/ in the repo venv:

    OPENAI_API_KEY=... python -m eval.spider_bench.run_atlas [--model gpt-6.1-sol] [--cap-usd 1.0] [--repeats 3]

Fresh map store and ledger under --work; both sites mapped with the zero-model mapper; each task is solved once
(first write, model calls) and then repeated word for word (reuse, expected 0 calls). Rows go to results/atlas.jsonl.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
BOOKSHOP = "127.0.0.1:8910"


def norm(s) -> str:
    return " ".join(str(s).lower().replace("’", "'").split())


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--model", default="gpt-6.1-sol")
    ap.add_argument("--cap-usd", type=float, default=1.0)
    ap.add_argument("--repeats", type=int, default=3)
    ap.add_argument("--work", default="/tmp/atlas-vs-spider")
    args = ap.parse_args()
    work = Path(args.work)
    work.mkdir(parents=True, exist_ok=True)
    os.environ.update(ATLAS_DB=str(work / "atlas.db"), ATLAS_LEDGER=str(work / "ledger.json"),
                      ATLAS_CAP_USD=str(args.cap_usd), ATLAS_EXPORT=str(work / "maps"))
    sys.path.insert(0, str(ROOT))
    from atlas import llm, sites, store
    from atlas import scriptgen as sg
    from atlas.nollm_map import map_site_nollm

    llm._key = lambda: os.environ["OPENAI_API_KEY"]  # key from the environment, never written to disk
    sg.OUT = HERE / "results" / "atlas_scripts"
    out = HERE / "results" / "atlas.jsonl"
    out.parent.mkdir(exist_ok=True)
    rows = []

    def emit(row: dict) -> None:
        rows.append(row)
        print(json.dumps(row, ensure_ascii=False), flush=True)

    cfg = sites.auto_config(f"http://{BOOKSHOP}/", max_pages=25)
    cfg.update(allow=r"^http://127\.0\.0\.1:8910(/|$)", probe_terms=["harbour", "the"], delay_s=0.1)
    sites.SITES[BOOKSHOP] = cfg
    for site in (BOOKSHOP, "books.toscrape.com"):
        if store.get(site):
            continue
        t0 = time.perf_counter()
        r = map_site_nollm(site, log=lambda *a: None)
        emit({"kind": "map", "site": site, "wall_s": round(time.perf_counter() - t0, 2), "llm_calls": 0, "usd": 0.0,
              "active": r["active"], "templates": len(r["map"]["templates"])})

    tasks = json.loads((HERE / "tasks.json").read_text(encoding="utf-8"))
    for phase, n in (("first", 1), ("repeat", args.repeats)):
        for i in range(n):
            for t in tasks:
                t0 = time.perf_counter()
                try:
                    r = sg.solve_script({k: t[k] for k in ("id", "site", "start_url", "task")}, args.model,
                                        reuse=True, legacy=False)
                except llm.BudgetExceeded:
                    raise
                except Exception as e:  # noqa: BLE001 - a crashed row is recorded, the run goes on
                    r = {"errors": [f"{type(e).__name__}: {e}"]}
                ans = r.get("answer")
                emit({"kind": "task", "phase": phase, "round": i, "task_id": t["id"], "site": t["site"],
                      "answer": ans, "truth": t["truth"], "correct": norm(t["truth"]) in norm(ans),
                      "verified": bool(r.get("verified")), "path": r.get("reuse") or ("write" if r.get("shots") else "none"),
                      "llm_calls": r.get("llm_calls", 0), "usd": round(r.get("usd", 0.0), 5),
                      "wall_s": round(time.perf_counter() - t0, 3), "timing_s": r.get("timing_s"),
                      "errors": [str(e)[:300] for e in (r.get("errors") or [])[-2:]]})
        sg.wait_background()
    out.write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows), encoding="utf-8")
    print(json.dumps(llm.summary()))


if __name__ == "__main__":
    main()
