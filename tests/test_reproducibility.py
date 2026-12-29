"""Offline tests for benchmarks/reproducibility.py ($0 spend)."""
from __future__ import annotations

import json
import subprocess
from pathlib import Path

from benchmarks.reproducibility import (
    SCHEMA_VERSION,
    collect_reproducibility_metadata,
    composite_files_sha256,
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

    (repo / "app.py").write_text("x = 2\n", encoding="utf-8")
    dirty1 = working_tree_fingerprint(repo)
    assert dirty1["git_commit"] == clean["git_commit"]
    assert dirty1["working_tree_dirty"] is True
    assert dirty1["working_tree_fingerprint"] != clean["working_tree_fingerprint"]
    assert "app.py" in dirty1["dirty_files"]

    (repo / "app.py").write_text("x = 3\n", encoding="utf-8")
    dirty2 = working_tree_fingerprint(repo)
    assert dirty2["git_commit"] == clean["git_commit"]
    assert dirty2["working_tree_fingerprint"] != dirty1["working_tree_fingerprint"]

    (repo / "extra.py").write_text("y = 9\n", encoding="utf-8")
    dirty3 = working_tree_fingerprint(repo)
    assert dirty3["working_tree_fingerprint"] != dirty2["working_tree_fingerprint"]
    assert "extra.py" in dirty3["dirty_files"]

    results_dir = repo / "results"
    results_dir.mkdir()
    (results_dir / "out.json").write_text("{}", encoding="utf-8")
    dirty4 = working_tree_fingerprint(repo)
    assert dirty4["working_tree_fingerprint"] == dirty3["working_tree_fingerprint"]


def test_composite_grader_paths_and_jsonl_evidence_hashing(tmp_path: Path) -> None:
    """Finding 6 regression: agent_v1 covers imported actions_v1 grader, and blind runners hash jsonl outputs."""
    repo = _init_temp_git_repo(tmp_path)
    g1 = repo / "agent_run.py"
    g2 = repo / "actions_run.py"
    g1.write_text("from actions_run import grade\n", encoding="utf-8")
    g2.write_text("def grade(a, e, s): return 'correct'\n", encoding="utf-8")

    h_before, map_before = composite_files_sha256((g1, g2), repo_root=repo)
    assert h_before is not None
    assert set(map_before) == {"agent_run.py", "actions_run.py"}

    # Editing the imported grader MUST change composite grader_version.
    g2.write_text("def grade(a, e, s): return 'wrong'\n", encoding="utf-8")
    h_after, _ = composite_files_sha256((g1, g2), repo_root=repo)
    assert h_after != h_before

    out_jsonl = tmp_path / "paired_20261229.jsonl"
    out_jsonl.write_text('{"id": "t1"}\n', encoding="utf-8")
    ev = hash_evidence_files(None, extra_files=[out_jsonl])
    assert ev["count"] == 1
    assert ev["files"]["paired_20261229.jsonl"] == file_sha256(out_jsonl)
    assert ev["bundle_sha256"] is not None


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
        effort="low",
        workload_path=workload,
        grader_path=grader,
        configuration={"workers": 3},
        execution_budgets={"timeout_s": 180, "cap_usd": 2.0, "max_turns": 12},
        evidence_dir=ev_dir,
        detect_browser=False,
    )
    assert meta["schema_version"] == SCHEMA_VERSION
    assert meta["benchmark"] == "actions_v1"
    assert meta["workload_hash"] == file_sha256(workload)
    assert meta["grader_version"] == file_sha256(grader)
    assert meta["model"] == "gpt-6.2-sol"
    assert meta["effort"] == "low"
    assert meta["execution_budgets"]["max_turns"] == 12
    assert meta["environment"]["python_version"]
    assert meta["evidence_hashes"]["count"] == 1
    assert meta["evidence_hashes"]["bundle_sha256"] is not None
    assert "pytest" in installed_versions(("pytest",))

    out_path = write_run_metadata(tmp_path / "run" / "metadata.json", meta)
    loaded = json.loads(out_path.read_text(encoding="utf-8"))
    assert loaded["working_tree_fingerprint"] == meta["working_tree_fingerprint"]
    assert loaded["evidence_hashes"]["files"]["t1.json"] == hash_evidence_files(ev_dir)["files"]["t1.json"]
