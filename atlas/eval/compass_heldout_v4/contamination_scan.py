#!/usr/bin/env python3
"""Whole-repo contamination scan for compass_heldout_v4 (offline, git grep only).

Verifies that:
1. None of the 9 hostnames in compass_heldout_v4 appear in any prior eval suite,
   site map, or tracked file outside atlas/eval/compass_heldout_v4/.
2. Distinctive filenames, version tarballs, and derived answer tokens from
   compass_heldout_v4.json have ZERO hits outside atlas/eval/compass_heldout_v4/.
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
SUITE = json.loads((ROOT / "compass_heldout_v4.json").read_text(encoding="utf-8"))

DISTINCTIVE_TOKENS = [
    "valgrind-3.15.0.tar.bz2",
    "valgrind-3.18.1.tar.bz2",
    "valgrind-3.20.0.tar.bz2",
    "valgrind-3.22.0.tar.bz2",
    "libffi-3.0.13.tar.gz",
    "libffi-3.2.1.tar.gz",
    "libffi-3.3.tar.gz",
    "libffi-3.4.3.tar.gz",
    "bzip2-1.0.8.tar.gz",
    "rsync-3.0.0.tar.gz",
    "rsync-3.1.0.tar.gz",
    "rsync-3.2.0.tar.gz",
    "rsync-3.3.0.tar.gz",
    "lighttpd-1.4.40.tar.xz",
    "lighttpd-1.4.50.tar.xz",
    "lighttpd-1.4.60.tar.xz",
    "lighttpd-1.4.70.tar.xz",
    "redis-99.0.0.tar.gz",
    "redis-6.2.0.tar.gz",
    "redis-7.0.0.tar.gz",
    "redis-7.2.0.tar.gz",
    "redis-7.4.0.tar.gz",
    "flac-1.3.4.tar.xz",
    "flac-1.4.0.tar.xz",
    "flac-1.4.3.tar.xz",
    "libogg-1.3.5.tar.xz",
    "libvorbis-1.3.7.tar.xz",
    "exim-4.94.tar.xz",
    "exim-4.95.tar.xz",
    "exim-4.96.tar.xz",
    "exim-4.97.tar.xz",
    "git-2.10.0.tar.xz",
    "git-2.20.0.tar.xz",
    "git-2.30.0.tar.xz",
    "git-2.40.0.tar.xz",
    "selenium_automation_practice.php",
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


def main() -> int:
    hosts = sorted({h.lower() for task in SUITE["tasks"] for h in task.get("sites") or []})
    failures: list[str] = []

    for host in hosts:
        hits = git_grep_outside(host)
        if hits:
            failures.append(f"HOST LEAK {host!r} found in {hits[:5]}")

    for tok in DISTINCTIVE_TOKENS:
        hits = git_grep_outside(tok)
        if hits:
            failures.append(f"TOKEN LEAK {tok!r} found in {hits[:5]}")

    for canary in CANARIES:
        hits = git_grep_outside(canary)
        if not hits:
            failures.append(f"CANARY MISSING {canary!r} — scanner lost sensitivity")

    if failures:
        for msg in failures:
            print("FAIL:", msg, file=sys.stderr)
        return 1
    print(f"PASS: 0 leaks across {len(hosts)} unseen hosts and {len(DISTINCTIVE_TOKENS)} distinctive tokens; {len(CANARIES)}/{len(CANARIES)} canaries detected")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
