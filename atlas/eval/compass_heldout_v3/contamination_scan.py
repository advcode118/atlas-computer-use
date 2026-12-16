#!/usr/bin/env python3
"""Whole-repo contamination scan for compass_heldout_v3 (offline, git grep only).

Verifies that:
1. None of the 11 hostnames in compass_heldout_v3 appear in any prior eval suite,
   site map, or tracked file outside atlas/eval/compass_heldout_v3/.
2. Distinctive filenames, version tarballs, and derived answer tokens from
   compass_heldout_v3.json have ZERO hits outside atlas/eval/compass_heldout_v3/.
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
SUITE = json.loads((ROOT / "compass_heldout_v3.json").read_text(encoding="utf-8"))

DISTINCTIVE_TOKENS = [
    "busybox-1.30.0.tar.bz2",
    "busybox-1.33.0.tar.bz2",
    "busybox-1.35.0.tar.bz2",
    "busybox-99.0.0.tar.bz2",
    "cairo-1.12.0.tar.gz",
    "cairo-1.14.0.tar.xz",
    "cairo-1.16.0.tar.xz",
    "proj-6.0.0.tar.gz",
    "proj-7.0.0.tar.gz",
    "proj-8.0.0.tar.gz",
    "proj-9.0.0.tar.gz",
    "geos-3.8.0.tar.bz2",
    "geos-3.11.0.tar.bz2",
    "haproxy-2.4.0.tar.gz",
    "haproxy-2.6.0.tar.gz",
    "haproxy-2.8.0.tar.gz",
    "haproxy-2.8.10.tar.gz",
    "Python-3.8.0.tgz",
    "Python-3.9.0.tgz",
    "Python-3.10.0.tgz",
    "Python-3.11.0.tar.xz",
    "gnupg-2.2.0.tar.bz2",
    "libgcrypt-1.10.0.tar.bz2",
    "libgpg-error-1.47.tar.bz2",
    "version_1_81_0.html",
    "version_1_84_0.html",
    "version_1_85_0.html",
    "postfix-3.5.0",
    "postfix-3.8.0",
    "perl-5.28.0.tar.gz",
    "perl-5.36.0.tar.gz",
]

CANARIES = [
    "hello-99.0.0.tar.gz",
    "Linear B Syllabary",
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
