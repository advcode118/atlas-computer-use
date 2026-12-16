"""Paired blind_v3 run: Compass v1 vs unmodified Browser Use, same protocol as blind_v2.

Reuses the blind_v2 runner (counterbalanced arm order, fresh Compass DB per site and replicate,
live truth fetched just before each pair) and only swaps in the blind_v3 tasks and oracle.
"""
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "atlas"))

import benchmarks.blind_v2.run_paired as base  # noqa: E402
from benchmarks.blind_v3.oracle import fetch_ground_truth  # noqa: E402

base.BLIND_DIR = Path(__file__).resolve().parent
base.fetch_ground_truth = fetch_ground_truth

if __name__ == "__main__":
    base.main(["--out-dir", str(base.BLIND_DIR / "results"), *sys.argv[1:]])
