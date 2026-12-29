"""Experiment reproducibility metadata capture for Compass benchmarks.

Records every artifact needed to reconstruct what produced a benchmark result, including a
content-based working-tree fingerprint so two runs at the same Git HEAD with different
uncommitted edits never masquerade as identical code.
"""
from __future__ import annotations

import hashlib
import importlib.metadata
import json
import os
import platform
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Mapping, Sequence

SCHEMA_VERSION = "1.0"

TRACKED_PACKAGES = (
    "compass-browser",
    "playwright",
    "browser-use",
    "httpx",
    "openai",
    "beautifulsoup4",
    "lxml",
    "pydantic",
    "mcp",
    "pytest",
)

_CODE_SUFFIXES = frozenset({
    ".py", ".js", ".ts", ".tsx", ".json", ".toml", ".yml", ".yaml", ".sh", ".sql", ".md",
})
_IGNORED_PARTS = frozenset({
    "__pycache__", ".venv", "venv", "node_modules", ".git", ".pytest_cache", ".ruff_cache",
    "results", "traces", "logs", "dist", ".next",
})


def file_sha256(path: Path | str | None) -> str | None:
    if path is None:
        return None
    p = Path(path)
    if not p.is_file():
        return None
    h = hashlib.sha256()
    with p.open("rb") as fh:
        for chunk in iter(lambda: fh.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def composite_files_sha256(paths: Sequence[Path | str], *, repo_root: Path | None = None) -> tuple[str | None, dict[str, str]]:
    """Compute a deterministic composite SHA-256 and per-file hash map across one or more grader/workload files."""
    per_file: dict[str, str] = {}
    for raw in paths:
        p = Path(raw).resolve()
        digest = file_sha256(p)
        if not digest:
            continue
        if repo_root is not None:
            try:
                key = p.relative_to(repo_root.resolve()).as_posix()
            except ValueError:
                key = p.as_posix()
        else:
            key = p.name
        per_file[key] = digest
    if not per_file:
        return None, {}
    if len(per_file) == 1:
        return next(iter(per_file.values())), per_file
    h = hashlib.sha256()
    for k in sorted(per_file):
        h.update(f"{k}:{per_file[k]}\n".encode("utf-8"))
    return h.hexdigest(), per_file


def _git(repo_root: Path, *args: str) -> tuple[int, bytes]:
    try:
        proc = subprocess.run(
            ["git", *args],
            cwd=str(repo_root),
            capture_output=True,
            timeout=15,
            check=False,
        )
        return proc.returncode, proc.stdout
    except Exception:  # noqa: BLE001
        return 1, b""


def working_tree_fingerprint(repo_root: Path | str) -> dict[str, Any]:
    """Compute a deterministic fingerprint of HEAD + tracked diffs + untracked code files."""
    root = Path(repo_root).resolve()
    rc_head, out_head = _git(root, "rev-parse", "HEAD")
    head_sha = out_head.decode("utf-8", "replace").strip() if rc_head == 0 else "unknown"

    rc_branch, out_branch = _git(root, "rev-parse", "--abbrev-ref", "HEAD")
    branch = out_branch.decode("utf-8", "replace").strip() if rc_branch == 0 else "unknown"

    rc_status, out_status = _git(root, "status", "--porcelain=v1", "-uall")
    dirty_tracked: list[str] = []
    untracked_code: list[str] = []

    if rc_status == 0:
        for line in out_status.decode("utf-8", "replace").splitlines():
            if len(line) < 4:
                continue
            code = line[:2]
            rel = line[3:].strip().strip('"')
            if " -> " in rel:
                rel = rel.split(" -> ", 1)[1].strip().strip('"')
            if code == "??":
                p = Path(rel)
                if p.suffix.lower() in _CODE_SUFFIXES and not any(part in _IGNORED_PARTS for part in p.parts):
                    untracked_code.append(rel.replace("\\", "/"))
            else:
                dirty_tracked.append(rel.replace("\\", "/"))

    dirty_tracked.sort()
    untracked_code.sort()

    hasher = hashlib.sha256()
    hasher.update(f"head:{head_sha}\n".encode("utf-8"))

    if dirty_tracked:
        _, diff_unstaged = _git(root, "diff", "--binary", "HEAD")
        hasher.update(b"diff_head:\n")
        hasher.update(diff_unstaged)
        hasher.update(b"\n")

    for rel in untracked_code:
        full = root / rel
        if full.is_file():
            digest = file_sha256(full) or ""
            hasher.update(f"untracked:{rel}:{digest}\n".encode("utf-8"))

    all_dirty = sorted(set(dirty_tracked) | set(untracked_code))
    return {
        "git_commit": head_sha,
        "git_branch": branch,
        "working_tree_dirty": bool(all_dirty),
        "working_tree_fingerprint": hasher.hexdigest(),
        "dirty_file_count": len(all_dirty),
        "dirty_files": all_dirty[:50],
    }


def installed_versions(packages: Sequence[str] = TRACKED_PACKAGES) -> dict[str, str | None]:
    out: dict[str, str | None] = {}
    for pkg in packages:
        try:
            out[pkg] = importlib.metadata.version(pkg)
        except importlib.metadata.PackageNotFoundError:
            out[pkg] = None
    return out


def detect_browser_version() -> str:
    """Best-effort offline Chromium version detection without launching a full page."""
    try:
        from playwright.sync_api import sync_playwright

        with sync_playwright() as p:
            exe = p.chromium.executable_path
            if exe and Path(exe).is_file():
                parent_names = [part for part in Path(exe).parts if "chromium" in part.lower()]
                if os.name != "nt":
                    proc = subprocess.run([exe, "--version"], capture_output=True, text=True, timeout=5, check=False)
                    if proc.returncode == 0 and proc.stdout.strip():
                        return proc.stdout.strip()
                if parent_names:
                    return parent_names[-1]
                return Path(exe).name
    except Exception:  # noqa: BLE001
        pass
    return "unavailable"


def hash_evidence_files(
    evidence_dir: Path | str | None,
    *,
    patterns: Sequence[str] = ("*.json", "*.jsonl", "*.html"),
    extra_files: Sequence[Path | str] = (),
    base_dir: Path | str | None = None,
) -> dict[str, Any]:
    """Hash saved traces/evidence/rows files deterministically for tamper-evident reproducibility.

    When ``base_dir`` is provided (e.g. a run's ``outdir``), file keys are recorded relative to ``base_dir``
    (e.g. ``traces/run1.json``, ``logs/t1.json``, ``rows.jsonl``) so verifiers resolve them unambiguously from
    the run root.
    """
    files: dict[str, str] = {}
    base = Path(base_dir).resolve() if base_dir is not None else None

    def _key_for(p: Path, fallback_root: Path | None) -> str:
        resolved = p.resolve()
        if base is not None:
            try:
                return resolved.relative_to(base).as_posix()
            except ValueError:
                pass
        if fallback_root is not None:
            try:
                return resolved.relative_to(fallback_root.resolve()).as_posix()
            except ValueError:
                pass
        return p.name

    if evidence_dir is not None:
        root = Path(evidence_dir)
        if root.is_dir():
            for pat in patterns:
                for p in sorted(root.rglob(pat)):
                    if p.is_file():
                        rel = _key_for(p, root)
                        digest = file_sha256(p)
                        if digest:
                            files[rel] = digest
    for extra in extra_files:
        p = Path(extra)
        if p.is_file():
            digest = file_sha256(p)
            if digest:
                files[_key_for(p, None)] = digest

    bundle = hashlib.sha256()
    for rel in sorted(files):
        bundle.update(f"{rel}:{files[rel]}\n".encode("utf-8"))
    return {
        "count": len(files),
        "bundle_sha256": bundle.hexdigest() if files else None,
        "files": files,
    }


def collect_reproducibility_metadata(
    *,
    repo_root: Path | str,
    benchmark: str,
    model: str | None = None,
    effort: str | None = None,
    workload_path: Path | str | None = None,
    grader_path: Path | str | None = None,
    grader_paths: Sequence[Path | str] | None = None,
    configuration: Mapping[str, Any] | None = None,
    execution_budgets: Mapping[str, Any] | None = None,
    evidence_dir: Path | str | None = None,
    extra_evidence_files: Sequence[Path | str] = (),
    detect_browser: bool = False,
) -> dict[str, Any]:
    """Collect the full reproducibility envelope for a benchmark run."""
    root = Path(repo_root).resolve()
    tree = working_tree_fingerprint(root)
    g_paths: list[Path | str] = list(grader_paths) if grader_paths else ([grader_path] if grader_path else [])
    grader_ver, grader_hashes = composite_files_sha256(g_paths, repo_root=root)

    return {
        "schema_version": SCHEMA_VERSION,
        "captured_utc": datetime.now(timezone.utc).isoformat(),
        "benchmark": benchmark,
        **tree,
        "dependency_versions": installed_versions(),
        "browser_version": detect_browser_version() if detect_browser else "not_probed",
        "model": model,
        "effort": effort,
        "workload_path": str(workload_path) if workload_path else None,
        "workload_hash": file_sha256(workload_path),
        "grader_path": str(grader_path) if grader_path else (str(g_paths[0]) if g_paths else None),
        "grader_paths": [str(p) for p in g_paths],
        "grader_version": grader_ver,
        "grader_hashes": grader_hashes,
        "configuration": dict(configuration or {}),
        "execution_budgets": dict(execution_budgets or {}),
        "environment": {
            "os": os.name,
            "platform": platform.platform(),
            "python_version": sys.version.split()[0],
            "cpu_count": os.cpu_count(),
        },
        "evidence_hashes": hash_evidence_files(evidence_dir, extra_files=extra_evidence_files),
    }


def write_run_metadata(path: Path | str, metadata: Mapping[str, Any]) -> Path:
    out = Path(path)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(metadata, indent=2, ensure_ascii=False, default=str) + "\n", encoding="utf-8")
    return out
