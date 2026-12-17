"""Paired blind_v4 run: Compass v1.1 vs unmodified Browser Use, same protocol as blind_v2 and blind_v3.

Compass now answers first and writes the reusable skill in the background. `elapsed_s` is the time until the
caller has the answer. The runner then waits for the background work before anything else starts, so Browser Use
never competes with it, the next question can use the skill, and its model cost is inside `usd`. The background
seconds are logged per question in learning_<stamp>.jsonl.
"""
from __future__ import annotations

import json
import sys
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "atlas"))

import benchmarks.blind_v2.run_paired as base  # noqa: E402
from benchmarks.blind_v4.oracle import fetch_ground_truth  # noqa: E402

base.BLIND_DIR = Path(__file__).resolve().parent
base.fetch_ground_truth = fetch_ground_truth
_LOG = base.BLIND_DIR / "results" / f"learning_{time.strftime('%Y%m%d_%H%M%S', time.gmtime())}.jsonl"
_LOCK = threading.Lock()


class _WaitingCompass(base.Compass):
    def run(self, task, start_url="", **kw):
        res = super().run(task, start_url, **kw)
        self.wait_learning()
        keep = ("learn_s", "learn_usd", "learn_turns", "learn_failure", "learn_error", "quick", "fallback_s")
        row = {"task": task, "source": res.source, "elapsed_s": round(res.elapsed_s, 3), **{k: res.metadata[k] for k in keep if k in res.metadata}}
        with _LOCK:
            _LOG.parent.mkdir(exist_ok=True)
            with _LOG.open("a", encoding="utf-8") as fh:
                fh.write(json.dumps(row, ensure_ascii=False, default=str) + "\n")
        return res


base.Compass = _WaitingCompass

if __name__ == "__main__":
    base.main(["--out-dir", str(base.BLIND_DIR / "results"), *sys.argv[1:]])
