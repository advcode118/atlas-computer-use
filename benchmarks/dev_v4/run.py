"""Run the practice set: python benchmarks/dev_v4/run.py <label> [--arm browser_use] [--sites pypi,crates]"""
from __future__ import annotations

import argparse
import json
import statistics as st
import sys
import tempfile
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT), str(ROOT / "atlas")]

from benchmarks.blind_v2.oracle import grade_answer  # noqa: E402
from benchmarks.dev_v4.suite import build_tasks, fetch_ground_truth  # noqa: E402
from compass.browser_use import run_browser_use_sync  # noqa: E402
from compass.engine import Compass  # noqa: E402
from compass.spend import SpendLedger  # noqa: E402

LEDGER = Path.home() / ".cu-optimisation" / "openai-spend-compass-v1.json"
LOCK = threading.Lock()


def site_run(tasks: list[dict], arm: str, out: Path, ledger: SpendLedger) -> list[dict]:
    rows = []
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as td:
        eng = Compass(db_path=Path(td) / "c.sqlite", ledger=ledger)
        for t in tasks:
            truth = fetch_ground_truth(t["oracle"])
            if arm == "compass":
                r = eng.run(t["task"], t["start_url"], max_time_s=120)
                said = round(r.elapsed_s, 2)
                if hasattr(eng, "wait_learning"):
                    eng.wait_learning()
                ans, status, src, meta, usd = r.answer, r.status, r.source, r.metadata, r.usd
                reused, learned = r.reused, r.learned
            else:
                b = run_browser_use_sync(t["task"], t["start_url"], model="gpt-6.1-sol", effort="medium", ledger=ledger, max_steps=30, timeout_s=120, headless=True, tag="dev_v4_bu")
                ans, status, src, meta, usd, reused, learned, said = b.answer, "completed" if b.ok else "unsure", arm, {}, b.usd, False, False, round(b.elapsed_s, 2)
            row = {"id": t["id"], "site": t["site_id"], "kind": t["kind"], "grade": grade_answer(ans, truth, status=status), "s": said, "src": src, "reused": reused,
                   "learned": learned, "answer": ans, "expected": truth["expected"], "usd": round(usd, 5), "meta": meta}
            rows.append(row)
            with LOCK:
                with out.open("a", encoding="utf-8") as fh:
                    fh.write(json.dumps(row, ensure_ascii=False, default=str) + "\n")
                print(f"{row['id']:38s} {row['grade']:8s} {row['s']:6.1f}s ${row['usd']:.4f} {src}", flush=True)
        eng.close()
    return rows


def report(rows: list[dict]) -> None:
    def line(name, xs):
        if xs:
            s = sorted(x["s"] for x in xs)
            print(f"{name:16s} n={len(xs):3d} right={sum(x['grade'] == 'correct' for x in xs):3d} wrong={sum(x['grade'] == 'wrong' for x in xs)} "
                  f"mean={st.mean(s):5.2f} med={st.median(s):5.2f} p90={s[int(.9 * (len(s) - 1))]:5.1f} ${sum(x['usd'] for x in xs):.3f} reuse={sum(x['reused'] for x in xs)}")
    line("all", rows)
    line("after first", [x for x in rows if "_01_" not in x["id"][5:]])
    line("related", [x for x in rows if x["kind"] != "learn"])
    line("reused", [x for x in rows if x["reused"]])
    line("not reused", [x for x in rows if not x["reused"]])
    for x in rows:
        if x["grade"] != "correct":
            print("  ", x["id"], x["grade"], x["src"], repr(x["answer"])[:90], "| want", x["expected"][:60])


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("label")
    ap.add_argument("--arm", default="compass")
    ap.add_argument("--sites", default="")
    ap.add_argument("--workers", type=int, default=4)
    a = ap.parse_args()
    by: dict[str, list[dict]] = {}
    for t in build_tasks():
        if not a.sites or t["oracle"]["site"] in a.sites.split(","):
            by.setdefault(t["site_id"], []).append(t)
    out = ROOT / "benchmarks" / "dev_v4" / "results" / f"{a.label}_{time.strftime('%m%d_%H%M%S')}.jsonl"
    out.parent.mkdir(exist_ok=True)
    led = SpendLedger(LEDGER, cap_usd=100.0)
    with ThreadPoolExecutor(a.workers) as ex:
        rows = [r for rs in ex.map(lambda ts: site_run(ts, a.arm, out, led), by.values()) for r in rs]
    report(rows)
