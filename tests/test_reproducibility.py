"""Offline tests for benchmarks/reproducibility.py ($0 spend)."""
from __future__ import annotations

import json
import subprocess
from pathlib import Path

from benchmarks.reproducibility import (
    SCHEMA_VERSION,
    collect_reproducibility_metadata,
    file_sha256,
    hash_evidence_files,
    installed_versions,
    working_tree_fingerprint,
    write_run_metadata,
)


def _init_temp_git_repo(tmp_path: Path) -> Path:
    repo = tmp_path / "repo"
    repo.mkdir()
    subprocess.run(["git", "init", "-q"], cwd=str(repo), check=True)
    subprocess.run(["git", "config", "user.email", "test@example.com"], cwd=str(repo), check=True)
    subprocess.run(["git", "config", "user.name", "Test User"], cwd=str(repo), check=True)
    (repo / "app.py").write_text("x = 1\n", encoding="utf-8")
    subprocess.run(["git", "add", "app.py"], cwd=str(repo), check=True)
    subprocess.run(["git", "commit", "-q", "-m", "init"], cwd=str(repo), check=True)
    return repo


def test_working_tree_fingerprint_distinguishes_uncommitted_edits_at_same_head(tmp_path: Path) -> None:
    repo = _init_temp_git_repo(tmp_path)
    clean = working_tree_fingerprint(repo)
    assert clean["working_tree_dirty"] is False
    assert clean["dirty_file_count"] == 0
    assert len(clean["git_commit"]) == 40

    # Edit tracked file without committing: same HEAD, different fingerprint.
    (repo / "app.py").write_text("x = 2\n", encoding="utf-8")
    dirty1 = working_tree_fingerprint(repo)
    assert dirty1["git_commit"] == clean["git_commit"]
    assert dirty1["working_tree_dirty"] is True
    assert dirty1["working_tree_fingerprint"] != clean["working_tree_fingerprint"]
    assert "app.py" in dirty1["dirty_files"]

    # Second different edit at same HEAD -> distinct fingerprint again.
    (repo / "app.py").write_text("x = 3\n", encoding="utf-8")
    dirty2 = working_tree_fingerprint(repo)
    assert dirty2["git_commit"] == clean["git_commit"]
    assert dirty2["working_tree_fingerprint"] != dirty1["working_tree_fingerprint"]

    # Untracked code file also changes fingerprint, while untracked results/ files are ignored.
    (repo / "extra.py").write_text("y = 9\n", encoding="utf-8")
    dirty3 = working_tree_fingerprint(repo)
    assert dirty3["working_tree_fingerprint"] != dirty2["working_tree_fingerprint"]
    assert "extra.py" in dirty3["dirty_files"]

    results_dir = repo / "results"
    results_dir.mkdir()
    (results_dir / "out.json").write_text("{}", encoding="utf-8")
    dirty4 = working_tree_fingerprint(repo)
    assert dirty4["working_tree_fingerprint"] == dirty3["working_tree_fingerprint"]


def test_collect_and_write_reproducibility_metadata(tmp_path: Path) -> None:
    repo = _init_temp_git_repo(tmp_path)
    workload = repo / "tasks.json"
    workload.write_text('{"tasks": [{"id": "t1"}]}', encoding="utf-8")
    grader = repo / "app.py"
    ev_dir = tmp_path / "traces"
    ev_dir.mkdir()
    (ev_dir / "t1.json").write_text('{"ok": true}', encoding="utf-8")

    meta = collect_reproducibility_metadata(
        repo_root=repo,
        benchmark="actions_v1",
        model="gpt-6.2-sol",
        effort="medium",
        workload_path=workload,
        grader_path=grader,
        configuration={"workers": 3},
        execution_budgets={"timeout_s": 180, "cap_usd": 2.0},
        evidence_dir=ev_dir,
        detect_browser=False,
    )
    assert meta["schema_version"] == SCHEMA_VERSION
    assert meta["benchmark"] == "actions_v1"
    assert meta["workload_hash"] == file_sha256(workload)
    assert meta["grader_version"] == file_sha256(grader)
    assert meta["model"] == "gpt-6.2-sol"
    assert meta["effort"] == "medium"
    assert meta["execution_budgets"]["cap_usd"] == 2.0
    assert meta["environment"]["python_version"]
    assert meta["evidence_hashes"]["count"] == 1
    assert meta["evidence_hashes"]["bundle_sha256"] is not None
    assert "pytest" in installed_versions(("pytest",))

    out_path = write_run_metadata(tmp_path / "run" / "metadata.json", meta)
    loaded = json.loads(out_path.read_text(encoding="utf-8"))
    assert loaded["working_tree_fingerprint"] == meta["working_tree_fingerprint"]
    assert loaded["evidence_hashes"]["files"]["t1.json"] == hash_evidence_files(ev_dir)["files"]["t1.json"]
