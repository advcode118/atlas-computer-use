#!/usr/bin/env python3
"""Whole-repo contamination scan for compass_heldout_v6 (offline, no network).

Verifies that:
1. None of the 9 hostnames in compass_heldout_v6 appears in any tracked file outside
   atlas/eval/compass_heldout_v6/, or in the untracked data roots atlas/data,
   atlas/generated, and atlas/eval/results.
2. Distinctive task tokens have ZERO hits in those same places.
3. Known repo canary tokens (from earlier suites) ARE still detected so the scanner
   cannot silently lose sensitivity.
"""
from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
REPO = ROOT.parents[2]
SUITE_DIR = ROOT.relative_to(REPO).as_posix()
SUITE = json.loads((ROOT / "compass_heldout_v6.json").read_text(encoding="utf-8"))
DATA_ROOTS = [REPO / "atlas/data", REPO / "atlas/generated", REPO / "atlas/eval/results"]

DISTINCTIVE_TOKENS = [
    "Ailuropoda_melanoleuca",
    "Haliaeetus_leucocephalus",
    "SE2001-2100.html",
    "LE2001-2100.html",
    "KJFK/MODERN/comment",
    "Mozu-Furuichi Kofun Group",
    "world-bank-country-and-lending-groups",
    "season=2005&basin=atl",
    "population-by-country.htm",
    "Max VerstappenVER",
    "member-states",
]

CANARIES = [
    "busybox-99.0.0.tar.bz2",
    "hello-99.0.0.tar.gz",
    "practice.expandtesting.com",
]


def git_grep_outside(token: str) -> list[str]:
    proc = subprocess.run(
        ["git", "grep", "-i", "-F", "-l", "--", token],
        cwd=REPO,
        capture_output=True,
        text=True,
    )
    hits = []
    for line in proc.stdout.splitlines():
        rel = line.strip().replace("\\", "/")
        if not rel or rel.startswith(SUITE_DIR + "/"):
            continue
        hits.append(rel)
    return hits


def data_hits(token: str) -> list[str]:
    needle = token.lower().encode("utf-8")
    hits: list[str] = []
    for root in DATA_ROOTS:
        if not root.exists():
            continue
        for path in root.rglob("*"):
            if not path.is_file():
                continue
            try:
                if needle in path.read_bytes().lower():
                    hits.append(path.relative_to(REPO).as_posix())
                    if len(hits) >= 5:
                        return hits
            except OSError:
                continue
    return hits


def all_hits(token: str) -> list[str]:
    return sorted(set(git_grep_outside(token) + data_hits(token)))


def main() -> int:
    hosts = sorted({h.lower() for task in SUITE["tasks"] for h in task.get("sites") or []})
    failures: list[str] = []

    if len(hosts) != 9:
        failures.append(f"HOST COUNT {len(hosts)} != 9")

    for host in hosts:
        hits = all_hits(host)
        if hits:
            failures.append(f"HOST LEAK {host!r} found in {hits[:5]}")

    for tok in DISTINCTIVE_TOKENS:
        hits = all_hits(tok)
        if hits:
            failures.append(f"TOKEN LEAK {tok!r} found in {hits[:5]}")

    for canary in CANARIES:
        hits = all_hits(canary)
        if not hits:
            failures.append(f"CANARY MISSING {canary!r} — scanner lost sensitivity")

    if failures:
        for msg in failures:
            print("FAIL:", msg, file=sys.stderr)
        return 1
    print(
        f"PASS: 0 leaks across {len(hosts)} unseen hosts and {len(DISTINCTIVE_TOKENS)} "
        f"distinctive tokens in tracked files plus data roots; {len(CANARIES)}/{len(CANARIES)} canaries detected"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
