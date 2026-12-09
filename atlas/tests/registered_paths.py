"""Files that existed when a pre-registered suite was committed.

A suite's freshness is a fact about its registration commit. Later evals may visit the same hosts, and their
committed results must not make an old, already-run suite look contaminated after the fact.
"""
from __future__ import annotations

import subprocess
from pathlib import Path


def paths_at(root: Path, commit: str) -> set[str] | None:
    """Casefolded repo paths in `commit`, or None (scan everything) when that history is unavailable."""
    try:
        done = subprocess.run(["git", "ls-tree", "-r", "-z", "--name-only", "--full-tree", commit], cwd=root,
                              capture_output=True, text=True, encoding="utf-8", check=False)
    except OSError:
        return None
    if done.returncode:
        return None
    return {name.casefold() for name in done.stdout.split("\0") if name}
