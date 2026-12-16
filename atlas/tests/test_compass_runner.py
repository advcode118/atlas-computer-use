"""Offline tests for the locked compass eval runner."""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import threading
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

COMPASS_DIR = Path(__file__).resolve().parents[1] / "eval" / "compass"
HELDOUT_DIR = Path(__file__).resolve().parents[1] / "eval" / "compass_heldout_v1"
HELDOUT_SUITE_FILE = "compass_heldout_v1.json"
HELDOUT_MANIFEST_FILE = "compass_heldout_v1.sha256"
HELDOUT_GRADER_FILE = "heldout_grader.py"
if str(COMPASS_DIR) not in sys.path:
    sys.path.insert(0, str(COMPASS_DIR))

import run_compass_eval as runner  # noqa: E402
from triager_grader import canonical_sha256_file, grade_run  # noqa: E402

# Task ids come from the loaded locked suite at test time, never from hard-coded names.
SUITE = runner.load_locked_suite()
DEFAULT_MODEL = runner.DEFAULT_COMPASS_MODEL


def first_task(tier: str) -> dict:
    return next(task for task in SUITE["tasks"] if task["tier"] == tier)


SMALL_ID = first_task("small")["id"]
MEDIUM_ID = first_task("medium")["id"]
FIXTURE_HOST = "example.test"
FIXED_REVISION = {"commit": "0" * 40, "dirty": False, "dirty_sha256": None}


def copy_locked_files(destination: Path) -> None:
    for name in ("triager_eval_v1.json", "triager_eval_v1.sha256", "triager_grader.py"):
        shutil.copy2(COMPASS_DIR / name, destination / name)


def write_heldout_fixture(destination: Path, entries: list[tuple[str, str]] | None = None) -> dict:
    """Copy the held-out suite and its grading layer and write a well-formed fixture manifest with real hashes."""
    destination.mkdir(parents=True, exist_ok=True)
    suite_path = destination / HELDOUT_SUITE_FILE
    shutil.copy2(HELDOUT_DIR / HELDOUT_SUITE_FILE, suite_path)
    suite_hash = runner.canonical_sha256_bytes(suite_path.read_bytes())
    overlay_path = destination / HELDOUT_GRADER_FILE
    shutil.copy2(HELDOUT_DIR / HELDOUT_GRADER_FILE, overlay_path)
    overlay_hash = runner.canonical_sha256_bytes(overlay_path.read_bytes())
    if entries is None:
        entries = [
            (suite_hash, HELDOUT_SUITE_FILE),
            (runner.EXPECTED_GRADER_SHA256, "triager_grader.py"),
            (overlay_hash, HELDOUT_GRADER_FILE),
        ]
    manifest_path = destination / HELDOUT_MANIFEST_FILE
    manifest_text = "".join(f"{digest}  {filename}\n" for digest, filename in entries)
    manifest_path.write_bytes(manifest_text.encode("utf-8"))
    return {
        "suite_path": suite_path,
        "manifest_path": manifest_path,
        "suite_hash": suite_hash,
        "overlay_path": overlay_path,
        "overlay_hash": overlay_hash,
        "manifest_hash": runner.canonical_sha256_bytes(manifest_path.read_bytes()),
    }


def pin_heldout_fixture(monkeypatch, fixture: dict) -> None:
    monkeypatch.setattr(runner, "EXPECTED_HELDOUT_SUITE_SHA256", fixture["suite_hash"])
    monkeypatch.setattr(runner, "EXPECTED_HELDOUT_MANIFEST_SHA256", fixture["manifest_hash"])
    monkeypatch.setattr(runner, "EXPECTED_HELDOUT_GRADER_SHA256", fixture["overlay_hash"])


def heldout_args(tmp_path: Path, fixture: dict, tasks: str, *, resume: bool = False):
    return parse_args(
        tmp_path,
        tasks,
        resume=resume,
        extra=[
            "--suite", "heldout",
            "--suite-dir", str(fixture["suite_path"].parent),
            "--lock-path", str(fixture["manifest_path"]),
        ],
    )


def test_lock_check_uses_independent_pins_and_refuses_tampered_copy(tmp_path: Path):
    assert runner.EXPECTED_SUITE_SHA256 == canonical_sha256_file(COMPASS_DIR / "triager_eval_v1.json")
    assert runner.EXPECTED_GRADER_SHA256 == canonical_sha256_file(COMPASS_DIR / "triager_grader.py")
    assert runner.EXPECTED_MANIFEST_SHA256 == canonical_sha256_file(COMPASS_DIR / "triager_eval_v1.sha256")

    copy_locked_files(tmp_path)
    artifacts = runner.load_verified_artifacts(tmp_path)
    assert artifacts["suite"]["suite_id"] == SUITE["suite_id"]
    assert artifacts["grader"].__name__ == "compass_grader_trusted"
    assert callable(artifacts["grader"].grade_run)

    suite_path = tmp_path / "triager_eval_v1.json"
    original_suite = suite_path.read_text(encoding="utf-8")
    suite_path.write_text(original_suite + "\n", encoding="utf-8")
    with pytest.raises(runner.RunnerLockError, match="suite SHA-256 mismatch"):
        runner.load_locked_suite(tmp_path)

    suite_path.write_text(original_suite, encoding="utf-8")
    grader_path = tmp_path / "triager_grader.py"
    grader_path.write_text(grader_path.read_text(encoding="utf-8") + "\n", encoding="utf-8")
    with pytest.raises(runner.RunnerLockError, match="grader SHA-256 mismatch"):
        runner.load_locked_suite(tmp_path)


def test_live_mode_rejects_alternate_suite_or_manifest_paths(tmp_path: Path):
    args = parse_args(tmp_path, SMALL_ID, dry_run=False)
    args.suite_dir = str(tmp_path / "elsewhere")
    with pytest.raises(RuntimeError, match="live mode does not accept alternate"):
        runner.run_evaluation(args)


def test_heldout_suite_refuses_while_unlocked(tmp_path: Path, monkeypatch):
    monkeypatch.setattr(runner, "EXPECTED_HELDOUT_SUITE_SHA256", "UNLOCKED")
    monkeypatch.setattr(runner, "EXPECTED_HELDOUT_MANIFEST_SHA256", "UNLOCKED")
    monkeypatch.setattr(runner, "EXPECTED_HELDOUT_GRADER_SHA256", "UNLOCKED")
    assert runner.TRUSTED_SUITES["heldout"]["suite_file"] == HELDOUT_SUITE_FILE
    assert runner.TRUSTED_SUITES["heldout"]["manifest_file"] == HELDOUT_MANIFEST_FILE
    assert runner.TRUSTED_SUITES["heldout"]["overlay_grader_file"] == HELDOUT_GRADER_FILE
    with pytest.raises(runner.RunnerLockError, match="UNLOCKED"):
        runner.load_verified_artifacts(suite="heldout")

    args = parse_args(tmp_path, SMALL_ID, dry_run=False, extra=["--suite", "heldout"])
    with pytest.raises(runner.RunnerLockError, match="UNLOCKED"):
        runner.run_evaluation(args)


def test_heldout_dry_run_with_fixture_pins_works_end_to_end(tmp_path: Path, monkeypatch):
    install_fake_seed(monkeypatch)
    fixture = write_heldout_fixture(tmp_path / "heldout-fixture")
    pin_heldout_fixture(monkeypatch, fixture)
    suite = json.loads(fixture["suite_path"].read_text(encoding="utf-8"))
    task_id = suite["tasks"][0]["id"]

    summary = runner.run_evaluation(heldout_args(tmp_path, fixture, task_id))

    assert summary["suite"] == "heldout"
    assert summary["suite_id"] == suite["suite_id"]
    assert summary["run_metadata"]["suite"] == "heldout"
    assert summary["run_metadata"]["suite_sha256"] == fixture["suite_hash"]
    assert summary["run_metadata"]["manifest_sha256"] == fixture["manifest_hash"]
    assert summary["run_metadata"]["grader_sha256"] == runner.EXPECTED_GRADER_SHA256
    assert summary["run_metadata"]["selected_units"][0]["suite"] == "heldout"
    assert summary["models"][DEFAULT_MODEL]["suite"] == "heldout"
    assert summary["models"][DEFAULT_MODEL]["tasks_passed"] == 1
    lines = read_jsonl(tmp_path / "results.jsonl")
    assert lines[1]["row_type"] == runner.TASK_STARTED_ROW_TYPE
    assert lines[1]["suite"] == "heldout"
    rows = [row for row in lines if "row_type" not in row]
    assert len(rows) == 1
    assert rows[0]["suite"] == "heldout"
    assert rows[0]["task_id"] == task_id


def test_heldout_tampered_suite_is_refused(tmp_path: Path, monkeypatch):
    fixture = write_heldout_fixture(tmp_path / "heldout-fixture")
    pin_heldout_fixture(monkeypatch, fixture)
    fixture["suite_path"].write_bytes(fixture["suite_path"].read_bytes() + b"\n")
    with pytest.raises(runner.RunnerLockError, match="suite SHA-256 mismatch"):
        runner.load_verified_artifacts(
            fixture["suite_path"].parent,
            fixture["manifest_path"],
            suite="heldout",
        )


@pytest.mark.parametrize("kind", ["missing", "missing_overlay", "extra"])
def test_heldout_manifest_with_missing_or_extra_file_is_refused(tmp_path: Path, monkeypatch, kind):
    fixture_dir = tmp_path / "heldout-fixture"
    good = write_heldout_fixture(fixture_dir)
    entries = [
        (good["suite_hash"], HELDOUT_SUITE_FILE),
        (runner.EXPECTED_GRADER_SHA256, "triager_grader.py"),
        (good["overlay_hash"], HELDOUT_GRADER_FILE),
    ]
    if kind == "missing":
        entries = entries[:1] + entries[2:]
    elif kind == "missing_overlay":
        entries = entries[:2]
    else:
        entries.append(("0" * 64, "unexpected.json"))
    fixture = write_heldout_fixture(fixture_dir, entries=entries)
    pin_heldout_fixture(monkeypatch, fixture)

    with pytest.raises(runner.RunnerLockError, match="lock manifest entries"):
        runner.load_verified_artifacts(
            fixture["suite_path"].parent,
            fixture["manifest_path"],
            suite="heldout",
        )


def test_heldout_tampered_grading_layer_is_refused(tmp_path: Path, monkeypatch):
    fixture = write_heldout_fixture(tmp_path / "heldout-fixture")
    pin_heldout_fixture(monkeypatch, fixture)
    fixture["overlay_path"].write_bytes(fixture["overlay_path"].read_bytes() + b"\n# tampered\n")
    with pytest.raises(runner.RunnerLockError, match="overlay grader SHA-256 mismatch"):
        runner.load_verified_artifacts(fixture["suite_path"].parent, fixture["manifest_path"], suite="heldout")


def _extra_key_payload(original):
    def payload(task):
        base = original(task)
        return None if base is None else {**base, "notes": "an undeclared extra key"}
    return payload


def test_dev_grading_is_the_locked_grade_run_unchanged():
    """Dev grading must stay byte-for-byte the locked grader: no layer, same function, same verdicts."""
    import triager_grader  # noqa: PLC0415

    artifacts = runner.load_verified_artifacts()
    assert "overlay_grader_file" not in runner.TRUSTED_SUITES["dev"]
    assert artifacts["overlay_grader_sha256"] is None
    assert artifacts["grade_run"] is artifacts["grader"].grade_run
    assert canonical_sha256_file(COMPASS_DIR / "triager_grader.py") == runner.EXPECTED_GRADER_SHA256
    for task in artifacts["suite"]["tasks"]:
        perfect = runner.fake_answer_payload(task)
        variants = [perfect, None, "not json"]
        if perfect:
            variants += [{**perfect, "notes": "extra"}, "Answer: " + json.dumps(perfect)]
        receipts = [{"ok": True, "final_url": f"https://{FIXTURE_HOST}/a", "visited_urls": [f"https://{FIXTURE_HOST}/a"]}]
        for result in variants:
            for status in ("completed", "abstained", "approval_required"):
                run_output = {"status": status, "result": result, "receipts": receipts}
                assert artifacts["grade_run"](task, run_output) == triager_grader.grade_run(task, run_output)


def test_heldout_grading_routes_through_the_layer(tmp_path: Path, monkeypatch):
    fixture = write_heldout_fixture(tmp_path / "heldout-fixture")
    pin_heldout_fixture(monkeypatch, fixture)
    artifacts = runner.load_verified_artifacts(fixture["suite_path"].parent, fixture["manifest_path"], suite="heldout")
    assert artifacts["overlay_grader_sha256"] == fixture["overlay_hash"]
    grade_run = artifacts["grade_run"]
    assert grade_run is not artifacts["grader"].grade_run
    assert grade_run.base_grade_run is artifacts["grader"].grade_run
    task = next(t for t in artifacts["suite"]["tasks"] if t.get("checks") and t["expected_status"] == "completed")
    receipts = runner.fake_triage_result(task, "opus", "gpt-6.1-sol").receipts
    good = {"status": "completed", "result": runner.fake_answer_payload(task), "receipts": receipts}
    extra = {**good, "result": {**runner.fake_answer_payload(task), "notes": "extra"}}
    assert grade_run(task, good)["passed"] is True
    assert artifacts["grader"].grade_run(task, extra)["passed"] is True
    layered = grade_run(task, extra)
    assert layered["passed"] is False and layered["false_accept"] is True
    assert set(layered) == set(artifacts["grader"].grade_run(task, extra))


def test_extra_result_key_passes_dev_but_fails_heldout_end_to_end(tmp_path: Path, monkeypatch):
    install_fake_seed(monkeypatch)
    monkeypatch.setattr(runner, "fake_answer_payload", _extra_key_payload(runner.fake_answer_payload))
    dev = runner.run_evaluation(parse_args(tmp_path / "dev", SMALL_ID))
    assert dev["models"][DEFAULT_MODEL]["tasks_passed"] == 1

    fixture = write_heldout_fixture(tmp_path / "heldout-fixture")
    pin_heldout_fixture(monkeypatch, fixture)
    task_id = json.loads(fixture["suite_path"].read_text(encoding="utf-8"))["tasks"][0]["id"]
    heldout = runner.run_evaluation(heldout_args(tmp_path / "heldout", fixture, task_id))
    assert heldout["models"][DEFAULT_MODEL]["tasks_passed"] == 0


def test_model_compare_applies_only_to_dev(tmp_path: Path):
    args = parse_args(tmp_path, SMALL_ID, extra=["--suite", "heldout"])
    args.tasks = ""
    args.model_compare = True
    with pytest.raises(ValueError, match="model-compare applies only to the dev suite"):
        runner.run_evaluation(args)


def test_dev_path_is_default_and_carries_dev_suite(tmp_path: Path, monkeypatch):
    install_fake_seed(monkeypatch)
    summary = runner.run_evaluation(parse_args(tmp_path, SMALL_ID))

    assert summary["suite"] == "dev"
    assert summary["suite_id"] == SUITE["suite_id"]
    assert summary["run_metadata"]["suite"] == "dev"
    assert summary["run_metadata"]["suite_sha256"] == runner.EXPECTED_SUITE_SHA256
    assert summary["run_metadata"]["manifest_sha256"] == runner.EXPECTED_MANIFEST_SHA256
    assert summary["models"][DEFAULT_MODEL]["suite"] == "dev"
    rows = [row for row in read_jsonl(tmp_path / "results.jsonl") if "row_type" not in row]
    assert len(rows) == 1
    assert rows[0]["suite"] == "dev"


def test_resume_refuses_a_suite_mismatch(tmp_path: Path, monkeypatch):
    install_fake_seed(monkeypatch)
    runner.run_evaluation(parse_args(tmp_path, SMALL_ID))
    fixture = write_heldout_fixture(tmp_path / "heldout-fixture")
    pin_heldout_fixture(monkeypatch, fixture)

    with pytest.raises(RuntimeError, match="run metadata mismatch for .*suite"):
        runner.run_evaluation(heldout_args(tmp_path, fixture, "", resume=True))


def git(repo: Path, *args: str) -> str:
    proc = subprocess.run(
        ["git", *args],
        cwd=repo,
        check=True,
        capture_output=True,
        text=True,
        encoding="utf-8",
    )
    return proc.stdout.strip()


def commit_all(repo: Path, message: str) -> str:
    subprocess.run(["git", "add", "-A"], cwd=repo, check=True)
    subprocess.run(
        ["git", "-c", "user.name=Compass Test", "-c", "user.email=compass@example.invalid", "commit", "-qm", message],
        cwd=repo,
        check=True,
    )
    return git(repo, "rev-parse", "HEAD")


def invented_map(host: str) -> dict:
    return {"site": host, "base_url": f"https://{host}/", "templates": [], "connectors": []}


def test_seeding_uses_only_pinned_git_blobs(tmp_path: Path):
    repo = tmp_path / "repo"
    tracked = repo / "atlas" / "maps" / FIXTURE_HOST
    tracked.mkdir(parents=True)
    (tracked / "v1.json").write_text(json.dumps(invented_map(FIXTURE_HOST)), encoding="utf-8")
    subprocess.run(["git", "init", "-q"], cwd=repo, check=True)
    commit = commit_all(repo, "seed")

    tampered = invented_map(FIXTURE_HOST)
    tampered["working_tree_sentinel"] = "must not seed"
    (tracked / "v1.json").write_text(json.dumps(tampered), encoding="utf-8")
    untracked = repo / "atlas" / "maps" / "untracked.example.test"
    untracked.mkdir(parents=True)
    (untracked / "v1.json").write_text(json.dumps(invented_map("untracked.example.test")), encoding="utf-8")

    paths = runner.make_run_paths(tmp_path / "isolated")
    with runner.isolated_atlas_environment(
        paths,
        ledger=tmp_path / "ledger.json",
        cap_usd=25.0,
        claude_ledger=tmp_path / "claude-ledger.json",
        claude_cap_usd=60.0,
    ):
        info = runner.seed_isolated_store(repo, commit)
        from atlas import store  # noqa: PLC0415

        assert info["sites"] == 1
        assert info["baseline_commit"] == commit
        assert info["active"] == {FIXTURE_HOST: 1}
        assert store.active_version(FIXTURE_HOST) == 1
        assert store.active_version("untracked.example.test") is None
        assert "working_tree_sentinel" not in json.dumps(store.get(FIXTURE_HOST))
        assert list(paths["script_cache"].iterdir()) == []


def test_claude_ledger_environment_is_isolated_and_restored(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("ATLAS_CLAUDE_LEDGER", "sentinel-claude-ledger")
    monkeypatch.setenv("ATLAS_CLAUDE_CAP_USD", "12")
    paths = runner.make_run_paths(tmp_path / "isolated")
    claude_ledger = tmp_path / "run-claude-ledger.json"
    with runner.isolated_atlas_environment(
        paths,
        ledger=tmp_path / "openai-ledger.json",
        cap_usd=25.0,
        claude_ledger=claude_ledger,
        claude_cap_usd=60.0,
    ):
        from atlas import llm  # noqa: PLC0415

        assert os.environ["ATLAS_CLAUDE_LEDGER"] == str(claude_ledger)
        assert os.environ["ATLAS_CLAUDE_CAP_USD"] == "60.0"
        assert llm.CLAUDE_LEDGER == claude_ledger
        assert llm.CLAUDE_CAP_USD == 60.0
    assert os.environ["ATLAS_CLAUDE_LEDGER"] == "sentinel-claude-ledger"
    assert os.environ["ATLAS_CLAUDE_CAP_USD"] == "12"


def wrong_payload(task: dict) -> dict:
    """The correct payload with its first numeric field moved far from the locked value."""
    payload = runner.fake_answer_payload(task)
    for field, spec in task["checks"].items():
        if spec["type"] in {"number_close", "int_exact"}:
            payload[field] = spec["value"] + 1000
            return payload
    raise AssertionError(f"{task['id']} has no numeric check to perturb")


def correct_duck_result(task: dict, *, wrong: bool = False) -> SimpleNamespace:
    payload = wrong_payload(task) if wrong else runner.fake_answer_payload(task)
    urls = list(task["live_evidence"]["urls"])
    receipt = {
        "ok": True,
        "final_url": urls[-1],
        "visited_urls": urls,
        "page_excerpt": " ".join(task.get("evidence_tokens") or []),
    }
    return SimpleNamespace(
        status="completed",
        answer=payload,
        steps=[{"receipt": receipt}],
        planner_calls=2,
        leaf_llm_calls=3,
        planner_usd=0.01,
        leaf_usd=0.02,
        latency_s=4.0,
        provider_responses=[{"provider": "openai", "billing_mode": "api"}],
    )


def test_adapter_output_is_graded_for_correct_and_rejected_for_wrong_answer():
    task = first_task("small")
    expected = runner.fake_answer_payload(task)

    correct = runner.compass_result_to_run(correct_duck_result(task))
    assert set(correct) == {"status", "result", "receipts", "nav_log", "network_urls", "traces"}
    assert correct["result"] == expected
    assert correct["traces"][0]["receipt"]["ok"] is True
    correct_grade = grade_run(task, correct)
    assert correct_grade["passed"], correct_grade["reasons"]

    wrong = runner.compass_result_to_run(correct_duck_result(task, wrong=True))
    wrong_grade = grade_run(task, wrong)
    assert not wrong_grade["passed"]
    assert wrong_grade["false_accept"]


def summary_row(tier: str, passed: bool, wall_s: float, **extra):
    row = {"tier": tier, "passed": passed, "wall_s": wall_s, "dry_run": False, "model_calls": 0, "usd": 0.0}
    row.update(extra)
    return row


def test_summary_time_stats_difficulty_breakdown_and_mixed_row_refusal():
    assert runner.time_stats([1.0, 2.0, 3.0, 4.0]) == {"median": 2.5, "mean": 2.5, "p90": 4.0}
    rows = [
        summary_row("small", True, 1.0, model_calls=1, usd=0.1),
        summary_row("small", False, 2.0, false_accept=True, model_calls=2, usd=0.2),
        summary_row("medium", True, 3.0, abstained=True, model_calls=3, usd=0.3),
        summary_row("large", False, 4.0, external=True, model_calls=4, usd=0.4),
    ]
    summary = runner.summarize_rows(rows, compass_model="m", leaf_model="leaf")
    assert summary["pass_rate"] == 0.5
    assert summary["pass_rate_excluding_external"] == pytest.approx(2 / 3)
    assert summary["false_accepts"] == 1
    assert summary["abstentions"] == 1
    assert summary["wall_s"] == {"median": 2.5, "mean": 2.5, "p90": 4.0}
    assert summary["model_calls"] == {"total": 10.0, "compass": 0.0, "leaf": 0.0}
    assert summary["usd"]["total"] == pytest.approx(1.0)
    assert summary["difficulty"]["small"]["tasks"] == 2
    assert summary["difficulty"]["small"]["pass_rate"] == 0.5

    mixed = [dict(rows[0], dry_run=True), dict(rows[1], dry_run=False)]
    with pytest.raises(ValueError, match="mixture of dry-run and live rows"):
        runner.summarize_rows(mixed, compass_model="m", leaf_model="leaf")
    with pytest.raises(ValueError, match="missing a boolean dry_run tag"):
        runner.summarize_rows([{"tier": "small", "passed": True}], compass_model="m", leaf_model="leaf")


def test_summary_splits_cold_and_warm_passes_with_reuse_tiers():
    def run_output(*tiers):
        return {"receipts": [{"reuse_tier": tier} for tier in tiers]}

    rows = [
        summary_row(
            "small", True, 10.0,
            pass_index=0, model_calls=5, compass_llm_calls=2, leaf_llm_calls=3,
            usd=0.5, compass_usd=0.2, leaf_usd=0.3,
            run_output=run_output("exact", "legacy", None),
        ),
        summary_row(
            "small", False, 20.0,
            pass_index=1, false_accept=True, model_calls=7, compass_llm_calls=3, leaf_llm_calls=4,
            usd=0.7, compass_usd=0.3, leaf_usd=0.4,
            run_output=run_output("shape"),
        ),
        summary_row(
            "small", True, 30.0,
            pass_index=2, model_calls=9, compass_llm_calls=4, leaf_llm_calls=5,
            usd=0.9, compass_usd=0.4, leaf_usd=0.5,
            run_output=run_output("patched"),
        ),
    ]
    summary = runner.summarize_rows(rows, compass_model="m", leaf_model="leaf")
    passes = summary["passes"]
    assert passes["cold"]["tasks"] == 1
    assert passes["cold"]["pass_rate"] == 1.0
    assert passes["cold"]["wall_s"] == {"median": 10.0, "mean": 10.0, "p90": 10.0}
    assert passes["cold"]["model_calls"]["compass"] == 2.0
    assert passes["cold"]["model_calls"]["leaf"] == 3.0
    assert passes["cold"]["usd"]["total"] == pytest.approx(0.5)
    assert passes["cold"]["reuse_tier_counts"] == {"exact": 2, "shape": 0, "patched": 0, "action_exact": 0, "action_shape": 0, "action_created": 0, "fresh": 1, "fresh_read": 0,
                                                   "failed": 0, "unknown": 0}

    assert passes["warm"]["tasks"] == 2
    assert passes["warm"]["pass_rate"] == 0.5
    assert passes["warm"]["false_accepts"] == 1
    assert passes["warm"]["wall_s"] == {"median": 25.0, "mean": 25.0, "p90": 30.0}
    assert passes["warm"]["model_calls"] == {"total": 16.0, "compass": 7.0, "leaf": 9.0}
    assert passes["warm"]["usd"] == {"total": 1.6, "compass": 0.7, "leaf": 0.9, "leaf_held": 0.0, "compass_held": 0.0,
                                             "compass_unknown_cost_calls": 0}
    assert passes["warm"]["reuse_tier_counts"] == {"exact": 0, "shape": 1, "patched": 1, "action_exact": 0, "action_shape": 0, "action_created": 0, "fresh": 0, "fresh_read": 0,
                                                   "failed": 0, "unknown": 0}
    assert passes["by_index"]["1"]["tasks"] == 1
    assert passes["by_index"]["2"]["tasks"] == 1


def test_summarize_results_file_reads_legacy_triager_rows(tmp_path: Path):
    metadata = {
        "row_type": "triager_eval_run_metadata",
        "dry_run": True,
        "triager_models": ["opus"],
        "leaf_model": "gpt-6.1-sol",
        "suite_sha256": runner.EXPECTED_SUITE_SHA256,
        "selected_units": [{
            "dry_run": True,
            "triager_model": "opus",
            "task_id": SMALL_ID,
            "pass_index": 0,
            "plan_reuse": True,
        }],
    }
    row = summary_row(
        "small", True, 4.0,
        task_id=SMALL_ID, pass_index=0, dry_run=True, triager_model="opus",
        model_calls=5, triager_llm_calls=2, leaf_llm_calls=3,
        usd=0.5, triager_usd=0.2, leaf_usd=0.3,
        triager_usd_held=0.1, triager_usd_unknown_calls=1,
    )
    results = tmp_path / "results.jsonl"
    results.write_text("\n".join(json.dumps(x) for x in (metadata, row)) + "\n", encoding="utf-8")

    summary = runner.summarize_results_file(results, summary_path=tmp_path / "summary.json")
    model = summary["models"]["opus"]
    assert model["compass_model"] == "opus"
    assert model["model_calls"] == {"total": 5.0, "compass": 2.0, "leaf": 3.0}
    assert model["usd"]["compass"] == pytest.approx(0.2)
    assert model["usd"]["compass_held"] == pytest.approx(0.1)
    assert model["usd"]["compass_unknown_cost_calls"] == 1
    assert summary["complete"] is True


def parse_args(
    tmp_path: Path,
    tasks: str,
    *,
    resume: bool = False,
    dry_run: bool = True,
    leaf_model: str | None = None,
    max_wall_s: float | None = None,
    hard_max_wall_s: float | None = None,
    repeat: int | None = None,
    compass_models: list[str] | None = None,
    extra: list[str] | None = None,
):
    argv = [
        "--tasks", tasks,
        "--out", str(tmp_path / "results.jsonl"),
        "--work", str(tmp_path / "work"),
        "--ledger", str(tmp_path / "ledger.json"),
        "--claude-ledger", str(tmp_path / "claude-ledger.json"),
    ]
    if dry_run:
        argv.append("--dry-run")
    if resume:
        argv.append("--resume")
    if leaf_model:
        argv.extend(["--leaf-model", leaf_model])
    if max_wall_s is not None:
        argv.extend(["--max-wall-s", str(max_wall_s)])
    if hard_max_wall_s is not None:
        argv.extend(["--hard-max-wall-s", str(hard_max_wall_s)])
    if repeat is not None:
        argv.extend(["--repeat", str(repeat)])
    for model in compass_models or []:
        argv.extend(["--compass-model", model])
    argv.extend(extra or [])
    return runner.parser().parse_args(argv)


def install_fake_seed(monkeypatch) -> list[tuple[str, str]]:
    """Fake seeding plus a fixed harness revision, so concurrent commits in this checkout cannot flake resumes."""
    calls: list[tuple[str, str]] = []

    def fake_seed(repo_root, baseline_commit):
        from atlas import store  # noqa: PLC0415

        Path(store.DB).touch()
        calls.append((str(repo_root), baseline_commit))
        return {"sites": 0, "versions": 0, "active": {}, "source": "test", "baseline_commit": baseline_commit}

    monkeypatch.setattr(runner, "seed_isolated_store", fake_seed)
    monkeypatch.setattr(runner, "harness_revision", lambda repo_root=None: dict(FIXED_REVISION))
    return calls


def read_jsonl(path: Path) -> list[dict]:
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


def test_resume_metadata_store_reuse_and_summary_includes_prior_rows(tmp_path: Path, monkeypatch):
    seed_calls = install_fake_seed(monkeypatch)
    first = runner.run_evaluation(parse_args(tmp_path, SMALL_ID))
    assert first["rows_written_this_invocation"] == 1
    assert first["compass_models"] == [DEFAULT_MODEL]
    assert len(seed_calls) == 1

    first_lines = read_jsonl(tmp_path / "results.jsonl")
    assert first_lines[0]["row_type"] == runner.METADATA_ROW_TYPE
    assert first_lines[0]["dry_run"] is True
    assert first_lines[0]["compass_models"] == [DEFAULT_MODEL]
    assert first_lines[0]["leaf_model"] == "gpt-6.1-sol"
    assert first_lines[0]["suite_sha256"] == runner.EXPECTED_SUITE_SHA256
    assert first_lines[0]["grader_sha256"] == runner.EXPECTED_GRADER_SHA256
    assert first_lines[0]["manifest_sha256"] == runner.EXPECTED_MANIFEST_SHA256
    assert first_lines[0]["baseline_commit"] == runner.BASELINE_COMMIT
    assert first_lines[0]["harness_revision"] == FIXED_REVISION
    assert first_lines[0]["max_wall_s"] == 600.0
    assert first_lines[0]["hard_max_wall_s"] == 1500.0
    assert first_lines[0]["repeat"] == 0
    assert first_lines[0]["ledger"] == str((tmp_path / "ledger.json").resolve())
    assert first_lines[0]["claude_ledger"] == str((tmp_path / "claude-ledger.json").resolve())
    original_store_dir = first_lines[0]["store_dirs"][DEFAULT_MODEL]
    assert first["store_dirs"][DEFAULT_MODEL] == original_store_dir

    second = runner.run_evaluation(parse_args(tmp_path, SMALL_ID, resume=True))
    assert second["rows_written_this_invocation"] == 0
    assert len(seed_calls) == 1, "resume must reuse the original store rather than seeding a fresh one"
    assert second["store_dirs"][DEFAULT_MODEL] == original_store_dir

    lines = read_jsonl(tmp_path / "results.jsonl")
    rows = [row for row in lines if "row_type" not in row]
    started = [row for row in lines if row.get("row_type") == runner.TASK_STARTED_ROW_TYPE]
    assert len(lines) == 3
    assert len(rows) == 1
    assert [(row["task_id"], row["pass_index"]) for row in started] == [(SMALL_ID, 0)]
    assert [row["task_id"] for row in rows] == [SMALL_ID]
    assert all(row["dry_run"] is True for row in rows)
    model_summary = second["models"][DEFAULT_MODEL]
    assert model_summary["tasks_completed"] == 1
    assert model_summary["tasks_passed"] == 1
    assert model_summary["pass_rate"] == 1.0


def test_resume_refuses_an_extended_selection(tmp_path: Path, monkeypatch):
    install_fake_seed(monkeypatch)
    runner.run_evaluation(parse_args(tmp_path, SMALL_ID))
    with pytest.raises(RuntimeError, match="run metadata mismatch for selected_units"):
        runner.run_evaluation(parse_args(tmp_path, f"{SMALL_ID},{MEDIUM_ID}", resume=True))


def test_resume_refuses_dry_run_rows_for_live_score_and_missing_metadata(tmp_path: Path, monkeypatch):
    install_fake_seed(monkeypatch)
    runner.run_evaluation(parse_args(tmp_path, SMALL_ID))
    with pytest.raises(RuntimeError, match="run metadata mismatch"):
        runner.run_evaluation(parse_args(tmp_path, SMALL_ID, resume=True, dry_run=False))

    legacy = tmp_path / "legacy.jsonl"
    legacy.write_text(json.dumps({"task_id": SMALL_ID, "compass_model": "opus", "dry_run": True}) + "\n")
    args = parse_args(tmp_path, SMALL_ID, resume=True)
    args.out = str(legacy)
    with pytest.raises(RuntimeError, match="missing trusted run metadata"):
        runner.run_evaluation(args)


def test_resume_refuses_tampered_metadata_fields(tmp_path: Path, monkeypatch):
    install_fake_seed(monkeypatch)
    runner.run_evaluation(parse_args(tmp_path, SMALL_ID))
    path = tmp_path / "results.jsonl"
    lines = read_jsonl(path)
    lines[0]["leaf_model"] = "tampered-leaf"
    path.write_text("".join(json.dumps(line, separators=(",", ":")) + "\n" for line in lines), encoding="utf-8")
    with pytest.raises(RuntimeError, match="leaf_model"):
        runner.run_evaluation(parse_args(tmp_path, SMALL_ID, resume=True))


@pytest.mark.parametrize(
    ("field", "resume_kwargs"),
    [
        ("max_wall_s", {"max_wall_s": 123.0}),
        ("hard_max_wall_s", {"hard_max_wall_s": 900.0}),
        ("repeat", {"repeat": 1}),
        ("ledger", {"extra": ["--ledger", "other-ledger.json"]}),
        ("cap_usd", {"extra": ["--cap-usd", "5"]}),
        ("claude_ledger", {"extra": ["--claude-ledger", "other-claude-ledger.json"]}),
        ("claude_cap_usd", {"extra": ["--claude-cap-usd", "7"]}),
        ("leaf_model", {"leaf_model": "other-leaf"}),
        ("compass_models", {"compass_models": ["opus", "sonnet"]}),
    ],
)
def test_resume_identity_rejects_changed_run_settings(tmp_path: Path, monkeypatch, field, resume_kwargs):
    install_fake_seed(monkeypatch)
    runner.run_evaluation(parse_args(tmp_path, SMALL_ID))
    with pytest.raises(RuntimeError, match=f"run metadata mismatch for .*{field}"):
        runner.run_evaluation(parse_args(tmp_path, SMALL_ID, resume=True, **resume_kwargs))


@pytest.mark.parametrize(
    "changed",
    [
        {"commit": "1" * 40},
        {"dirty": True, "dirty_sha256": "a" * 64},
    ],
)
def test_resume_identity_rejects_changed_harness_revision(tmp_path: Path, monkeypatch, changed):
    install_fake_seed(monkeypatch)
    runner.run_evaluation(parse_args(tmp_path, SMALL_ID))
    monkeypatch.setattr(runner, "harness_revision", lambda repo_root=None: {**FIXED_REVISION, **changed})
    with pytest.raises(RuntimeError, match="run metadata mismatch for harness_revision"):
        runner.run_evaluation(parse_args(tmp_path, SMALL_ID, resume=True))


def test_harness_revision_tracks_head_and_dirty_harness_paths(tmp_path: Path):
    repo = tmp_path / "repo"
    (repo / "atlas" / "atlas").mkdir(parents=True)
    (repo / "atlas" / "eval" / "compass").mkdir(parents=True)
    (repo / "atlas" / "atlas" / "engine.py").write_text("x = 1\n", encoding="utf-8")
    (repo / "atlas" / "eval" / "compass" / "runner.py").write_text("y = 1\n", encoding="utf-8")
    (repo / "README.md").write_text("outside\n", encoding="utf-8")
    subprocess.run(["git", "init", "-q"], cwd=repo, check=True)
    head = commit_all(repo, "base")

    clean = runner.harness_revision(repo)
    assert clean == {"commit": head, "dirty": False, "dirty_sha256": None}

    (repo / "README.md").write_text("outside edit does not matter\n", encoding="utf-8")
    assert runner.harness_revision(repo) == clean

    (repo / "atlas" / "atlas" / "engine.py").write_text("x = 2\n", encoding="utf-8")
    edited = runner.harness_revision(repo)
    assert edited["commit"] == head and edited["dirty"] is True and edited["dirty_sha256"]

    (repo / "atlas" / "atlas" / "engine.py").write_text("x = 3\n", encoding="utf-8")
    assert runner.harness_revision(repo)["dirty_sha256"] != edited["dirty_sha256"]

    (repo / "atlas" / "atlas" / "engine.py").write_text("x = 1\n", encoding="utf-8")
    (repo / "atlas" / "eval" / "compass" / "new.py").write_text("z = 1\n", encoding="utf-8")
    assert runner.harness_revision(repo)["dirty"] is True

    moved = commit_all(repo, "next")
    assert runner.harness_revision(repo) == {"commit": moved, "dirty": False, "dirty_sha256": None}


class Interrupted(BaseException):
    """Stands in for a kill/Ctrl-C: not an Exception, so it escapes the per-task crash handler."""


def interrupting_triage(should_interrupt):
    def triage(goal, *, compass_model, leaf_model, commit_approved=False, task=None):
        if should_interrupt(compass_model, task["id"]):
            raise Interrupted()
        return runner.fake_triage(
            goal, compass_model=compass_model, leaf_model=leaf_model, commit_approved=commit_approved, task=task
        )

    return triage


def test_resume_starts_unstarted_models_on_a_fresh_seeded_store(tmp_path: Path, monkeypatch):
    seed_calls = install_fake_seed(monkeypatch)
    tasks = f"{SMALL_ID},{MEDIUM_ID}"
    models = ["model-a", "model-b"]
    with pytest.raises(Interrupted):
        runner.run_evaluation(
            parse_args(tmp_path, tasks, compass_models=models),
            triage_fn=interrupting_triage(lambda model, task_id: model == "model-a" and task_id == MEDIUM_ID),
        )
    assert len(seed_calls) == 1, "model-b never started"
    metadata = read_jsonl(tmp_path / "results.jsonl")[0]
    recorded_b = Path(metadata["store_dirs"]["model-b"])
    assert not recorded_b.exists()

    summary = runner.run_evaluation(parse_args(tmp_path, tasks, compass_models=models, resume=True))
    assert len(seed_calls) == 2, "model-a reuses its store; only model-b is seeded"
    assert summary["store_dirs"]["model-a"] == metadata["store_dirs"]["model-a"]
    assert summary["store_dirs"]["model-b"] == str(recorded_b)
    assert runner.store_is_seeded(recorded_b)
    lines = read_jsonl(tmp_path / "results.jsonl")
    events = [line for line in lines if line.get("row_type") == runner.STORE_EVENT_ROW_TYPE]
    assert [(event["compass_model"], event["store_dir"]) for event in events] == [("model-b", str(recorded_b))]
    assert summary["models"]["model-a"]["tasks_completed"] == 2
    assert summary["models"]["model-b"]["tasks_completed"] == 2

    # A third resume is a no-op that trusts the recorded event and does not reseed.
    again = runner.run_evaluation(parse_args(tmp_path, tasks, compass_models=models, resume=True))
    assert again["rows_written_this_invocation"] == 0
    assert len(seed_calls) == 2


def test_resume_never_reuses_a_rowless_models_partial_store(tmp_path: Path, monkeypatch):
    seed_calls = install_fake_seed(monkeypatch)
    models = ["model-a", "model-b"]
    with pytest.raises(Interrupted):
        runner.run_evaluation(
            parse_args(tmp_path, SMALL_ID, compass_models=models),
            triage_fn=interrupting_triage(lambda model, task_id: model == "model-b"),
        )
    metadata = read_jsonl(tmp_path / "results.jsonl")[0]
    recorded_b = Path(metadata["store_dirs"]["model-b"])
    assert runner.store_is_seeded(recorded_b), "model-b was seeded before its first task was interrupted"

    summary = runner.run_evaluation(parse_args(tmp_path, SMALL_ID, compass_models=models, resume=True))
    assert len(seed_calls) == 3
    fresh_b = Path(summary["store_dirs"]["model-b"])
    assert fresh_b != recorded_b and runner.store_is_seeded(fresh_b)
    events = [line for line in read_jsonl(tmp_path / "results.jsonl")
              if line.get("row_type") == runner.STORE_EVENT_ROW_TYPE]
    assert [event["store_dir"] for event in events] == [str(fresh_b)]


def test_resume_rejects_a_model_with_rows_whose_original_store_is_gone(tmp_path: Path, monkeypatch):
    install_fake_seed(monkeypatch)
    models = ["model-a", "model-b"]
    with pytest.raises(Interrupted):
        runner.run_evaluation(
            parse_args(tmp_path, f"{SMALL_ID},{MEDIUM_ID}", compass_models=models),
            triage_fn=interrupting_triage(lambda model, task_id: model == "model-a" and task_id == MEDIUM_ID),
        )
    metadata = read_jsonl(tmp_path / "results.jsonl")[0]
    (Path(metadata["store_dirs"]["model-a"]) / "atlas.db").unlink()
    with pytest.raises(RuntimeError, match="model-a has prior rows but its original store"):
        runner.run_evaluation(parse_args(tmp_path, f"{SMALL_ID},{MEDIUM_ID}", compass_models=models, resume=True))


def test_task_crash_is_recorded_and_the_run_continues(tmp_path: Path, monkeypatch):
    install_fake_seed(monkeypatch)
    calls = []

    def flaky_triage(goal, *, compass_model, leaf_model, commit_approved=False, task=None):
        calls.append(task["id"])
        if len(calls) == 1:
            raise RuntimeError("boom")
        return runner.fake_triage(
            goal,
            compass_model=compass_model,
            leaf_model=leaf_model,
            commit_approved=commit_approved,
            task=task,
        )

    summary = runner.run_evaluation(
        parse_args(tmp_path, f"{SMALL_ID},{MEDIUM_ID}"),
        triage_fn=flaky_triage,
    )
    rows = runner.load_existing_rows(tmp_path / "results.jsonl")
    assert len(rows) == 2
    assert rows[0]["passed"] is False
    assert rows[0]["harness_error"] == "RuntimeError"
    assert "boom" in rows[0]["reason"]
    assert rows[1]["passed"] is True
    assert rows[1]["harness_error"] is None
    assert summary["models"][DEFAULT_MODEL]["tasks_completed"] == 2


def test_wall_budgets_are_passed_when_triage_accepts_them(tmp_path: Path, monkeypatch):
    install_fake_seed(monkeypatch)
    budgets = []

    def budget_triage(goal, *, compass_model, leaf_model, commit_approved=False, task=None, max_time_s=None,
                      hard_max_time_s=None):
        budgets.append((max_time_s, hard_max_time_s))
        return runner.fake_triage(
            goal,
            compass_model=compass_model,
            leaf_model=leaf_model,
            commit_approved=commit_approved,
            task=task,
        )

    summary = runner.run_evaluation(
        parse_args(tmp_path, SMALL_ID, max_wall_s=7.5, hard_max_wall_s=30.0),
        triage_fn=budget_triage,
    )
    assert budgets == [(7.5, 30.0)]
    assert summary["run_metadata"]["max_wall_s"] == 7.5
    assert summary["run_metadata"]["hard_max_wall_s"] == 30.0


def test_worker_that_outlives_its_task_aborts_the_run_with_isolation_left_bound(tmp_path: Path, monkeypatch):
    install_fake_seed(monkeypatch)
    from atlas import llm, store  # noqa: PLC0415

    # Let monkeypatch restore the process-global bindings that the aborted run deliberately leaves in place.
    for key in runner.ENV_KEYS:
        monkeypatch.setenv(key, f"sentinel-{key}")
    for module, names in ((store, ("DB", "DB_URL", "SCRIPT_CACHE", "EXPORT", "EXPORT_PRIVATE")),
                          (llm, ("LEDGER", "CAP_USD", "CLAUDE_LEDGER", "CLAUDE_CAP_USD"))):
        for name in names:
            monkeypatch.setattr(module, name, getattr(module, name))
    monkeypatch.setattr(runner, "WORKER_GRACE_S", 0.2)

    release = threading.Event()
    leaked: list[threading.Thread] = []

    def leaky_triage(goal, *, compass_model, leaf_model, commit_approved=False, task=None):
        worker = threading.Thread(target=release.wait, name="leaked-leaf-worker")
        worker.start()
        leaked.append(worker)
        return runner.fake_triage(
            goal, compass_model=compass_model, leaf_model=leaf_model, commit_approved=commit_approved, task=task
        )

    try:
        with pytest.raises(runner.WorkersOutlivedTask, match="leaked-leaf-worker"):
            runner.run_evaluation(parse_args(tmp_path, f"{SMALL_ID},{MEDIUM_ID}"), triage_fn=leaky_triage)
        assert len(leaked) == 1, "the run must abort instead of starting the next task"
        assert os.environ["ATLAS_LEDGER"] == str(tmp_path / "ledger.json")
        assert os.environ["ATLAS_CLAUDE_LEDGER"] == str(tmp_path / "claude-ledger.json")
        assert llm.LEDGER == tmp_path / "ledger.json"
        assert str(store.DB).startswith(str((tmp_path / "work").resolve()))
        rows = runner.load_existing_rows(tmp_path / "results.jsonl")
        assert len(rows) == 1
        assert rows[0]["task_id"] == SMALL_ID
        assert rows[0]["harness_error"] == "workers_outlived_task"
        assert rows[0]["passed"] is False
        interrupted_summary = json.loads((tmp_path / "results.summary.json").read_text(encoding="utf-8"))
        assert interrupted_summary["complete"] is False
        assert interrupted_summary["rows_written_this_invocation"] == 1
    finally:
        release.set()
        for worker in leaked:
            worker.join(timeout=5)


def test_workers_outlived_checkpoint_task_precedes_early_stop_and_aborts_all_models(tmp_path: Path, monkeypatch):
    seed_calls = install_fake_seed(monkeypatch)
    from atlas import llm, store  # noqa: PLC0415

    # The abort deliberately leaves isolation bound; monkeypatch restores those process globals after the test.
    for key in runner.ENV_KEYS:
        monkeypatch.setenv(key, f"sentinel-{key}")
    for module, names in ((store, ("DB", "DB_URL", "SCRIPT_CACHE", "EXPORT", "EXPORT_PRIVATE")),
                          (llm, ("LEDGER", "CAP_USD", "CLAUDE_LEDGER", "CLAUDE_CAP_USD"))):
        for name in names:
            monkeypatch.setattr(module, name, getattr(module, name))
    monkeypatch.setattr(runner, "WORKER_GRACE_S", 0.2)

    release = threading.Event()
    leaked: list[threading.Thread] = []
    calls: list[tuple[str, str]] = []

    def leaky_triage(goal, *, compass_model, leaf_model, commit_approved=False, task=None):
        calls.append((compass_model, task["id"]))
        worker = threading.Thread(target=release.wait, name=f"leaked-{compass_model}-worker")
        worker.start()
        leaked.append(worker)
        return runner.fake_triage(
            goal, compass_model=compass_model, leaf_model=leaf_model, commit_approved=commit_approved, task=task
        )

    extra = ["--early-stop-after-frac", "0.5", "--early-stop-min-pass-rate", "0.5"]
    try:
        with pytest.raises(runner.WorkersOutlivedTask, match="leaked-model-a-worker"):
            runner.run_evaluation(
                parse_args(tmp_path, f"{SMALL_ID},{MEDIUM_ID}", compass_models=["model-a", "model-b"], extra=extra),
                triage_fn=leaky_triage,
            )
        assert calls == [("model-a", SMALL_ID)], "the abort must not continue to the checkpoint's next task or model"
        assert len(seed_calls) == 1, "model-b must never reach store seeding"
        rows = runner.load_existing_rows(tmp_path / "results.jsonl")
        assert len(rows) == 1
        row = rows[0]
        assert row["harness_error"] == "workers_outlived_task"
        assert row["passed"] is False
        assert "runner_status" not in row
        assert "early_stop" not in row
        assert runner.early_stop_scored_cold_row(row) is False
        interrupted_summary = json.loads((tmp_path / "results.summary.json").read_text(encoding="utf-8"))
        assert interrupted_summary["complete"] is False
        assert "early_stop_models" not in interrupted_summary
    finally:
        release.set()
        for worker in leaked:
            worker.join(timeout=5)


def test_worker_that_finishes_within_grace_does_not_abort(tmp_path: Path, monkeypatch):
    install_fake_seed(monkeypatch)
    monkeypatch.setenv("ATLAS_LEDGER", "sentinel-ledger")
    monkeypatch.setattr(runner, "WORKER_GRACE_S", 5.0)

    def settling_triage(goal, *, compass_model, leaf_model, commit_approved=False, task=None):
        threading.Thread(target=time.sleep, args=(0.05,), name="settling-worker").start()
        return runner.fake_triage(
            goal, compass_model=compass_model, leaf_model=leaf_model, commit_approved=commit_approved, task=task
        )

    summary = runner.run_evaluation(parse_args(tmp_path, SMALL_ID), triage_fn=settling_triage)
    assert summary["models"][DEFAULT_MODEL]["tasks_passed"] == 1
    assert os.environ["ATLAS_LEDGER"] == "sentinel-ledger"


def test_external_mapping_trace_without_leaf_receipt_is_external():
    run_output = {
        "status": "abstained",
        "result": None,
        "receipts": [],
        "traces": [
            {
                "action_type": "ensure_map",
                "status": "external",
                "output": {"mapped": False, "external": "bot_challenge: HTTP 503"},
                "error": "bot_challenge: HTTP 503",
            },
            {"action_type": "abstain", "status": "ok", "action": {"reason": "evidence unavailable"}},
        ],
    }
    external, reason = runner.final_external_disposition(run_output, passed=False)
    assert external is True
    assert "bot_challenge" in reason


def test_typed_sign_in_leaf_receipt_is_external():
    receipt = {"ok": False, "status": "needs_sign_in", "external": None, "final_url": f"https://{FIXTURE_HOST}/login"}
    run_output = {
        "status": "abstained",
        "result": None,
        "receipts": [receipt],
        "traces": [
            {"action_type": "run_step", "status": "failed", "receipt": receipt},
            {"action_type": "abstain", "status": "ok", "action": {"reason": "could not read the page"}},
        ],
    }
    assert runner.final_external_disposition(run_output, passed=False) == (True, "needs_sign_in")
    receipts_only = dict(run_output, traces=[])
    assert runner.final_external_disposition(receipts_only, passed=False) == (True, "needs_sign_in")


def test_engine_external_metadata_is_typed_evidence_even_after_failed_abstain():
    run_output = {
        "status": "abstained",
        "result": None,
        "metadata": {
            "external": True,
            "external_reason": "bot_challenge: HTTP 403",
            "blocked_hosts": ["blocked.test"],
        },
        "receipts": [],
        "traces": [{"action_type": "abstain", "status": "failed", "error": "payload is ungrounded"}],
    }
    assert runner.final_external_disposition(run_output, passed=False) == (True, "bot_challenge: HTTP 403")


def test_all_external_leaf_receipts_survive_failed_ungrounded_abstain_trace():
    receipt = {"ok": False, "status": "external", "external": "bot_challenge: HTTP 403"}
    run_output = {
        "status": "abstained",
        "result": None,
        "receipts": [receipt],
        "traces": [
            {"action_type": "run_step", "status": "external", "receipt": receipt},
            {"action_type": "abstain", "status": "failed", "error": "payload is ungrounded"},
        ],
    }
    assert runner.final_external_disposition(run_output, passed=False) == (True, "bot_challenge: HTTP 403")


@pytest.mark.parametrize(
    "run_output",
    [
        {  # planner abstains claiming a sign-in wall; no receipt, no mapping trace
            "status": "abstained",
            "result": None,
            "reason": "sign-in required to view this page",
            "receipts": [],
            "traces": [{"action_type": "abstain", "status": "ok", "action": {"reason": "sign-in required"}}],
        },
        {  # planner text only, at the top level and in errors/metadata
            "status": "needs_sign_in",
            "result": None,
            "reason": "bot challenge / captcha / robots.txt disallow",
            "errors": ["site down: unreachable"],
            "metadata": {"note": "login wall"},
            "receipts": [],
        },
        {  # an ensure_map "external" trace whose cause has no typed automap/crawl class
            "status": "abstained",
            "result": None,
            "receipts": [],
            "traces": [
                {"action_type": "ensure_map", "status": "external",
                 "output": {"mapped": False, "external": "the planner thinks a sign-in is needed"},
                 "action": {"reason": "sign-in required"}},
            ],
        },
        {  # a failed leaf receipt whose prose mentions a challenge but whose status is internal
            "status": "abstained",
            "result": None,
            "receipts": [{"ok": False, "status": "failed", "errors": ["captcha? selector missing"]}],
        },
    ],
)
def test_planner_text_never_makes_a_row_external(run_output):
    assert runner.final_external_disposition(run_output, passed=False) == (False, None)


def test_dependency_skip_after_external_mapping_still_classifies_external_cause():
    run_output = {
        "status": "abstained",
        "result": None,
        "receipts": [],
        "traces": [
            {
                "action_type": "ensure_map",
                "status": "external",
                "output": {"mapped": False, "external": "site_down: HTTP 503"},
            },
            {
                "action_type": "run_step",
                "status": "skipped",
                "error": "failed: dependency unsuccessful: map (external)",
            },
            {"action_type": "abstain", "status": "ok", "action": {"reason": "evidence unavailable"}},
        ],
    }
    external, reason = runner.final_external_disposition(run_output, passed=False)
    assert external is True
    assert "site_down" in reason


def test_external_receipt_does_not_exclude_row_when_later_route_succeeds():
    run_output = {
        "status": "completed",
        "result": {"answer": "ok"},
        "receipts": [
            {"status": "external", "external": "site_down: HTTP 503"},
            {"status": "ok", "ok": True, "final_url": f"https://{FIXTURE_HOST}/final"},
        ],
        "traces": [],
    }
    assert runner.final_external_disposition(run_output, passed=True) == (False, None)
    assert runner.final_external_disposition(run_output, passed=False) == (False, None)


def test_later_internal_failure_is_not_external_even_after_external_receipt():
    run_output = {
        "status": "abstained",
        "result": None,
        "receipts": [
            {"status": "external", "external": "site_down: HTTP 503"},
            {"status": "failed", "errors": ["selector missing"]},
        ],
        "traces": [],
    }
    assert runner.final_external_disposition(run_output, passed=False) == (False, None)


def _l2_like_traces(proj_retry_ok: bool = False):
    traces = [
        {"action_id": "proj", "action_type": "run_step", "status": "external",
         "receipt": {"status": "external", "external": "unreachable: ReadTimeout"}},
        {"action_id": "geos", "action_type": "run_step", "status": "ok", "receipt": {"status": "ok", "ok": True}},
    ]
    if proj_retry_ok:
        traces.append({"action_id": "proj", "action_type": "run_step", "status": "ok",
                       "receipt": {"status": "ok", "ok": True}})
    traces += [
        {"action_id": "calc", "action_type": "compute", "status": "skipped",
         "error": "failed: dependency unsuccessful: proj (external)"},
        {"action_id": "finish", "action_type": "finish", "status": "failed",
         "error": "finish terminal dependencies not satisfied: failed: dependency unsuccessful: calc (skipped)"},
        {"action_id": "abstain", "action_type": "abstain", "status": "failed", "error": "abstain result withheld"},
    ]
    return {"status": "abstained", "result": None, "receipts": [t.get("receipt") or {} for t in traces[:2]],
            "traces": traces}


def test_compute_skipped_on_external_leaf_is_external_even_when_a_sibling_leaf_succeeded():
    assert runner.final_external_disposition(_l2_like_traces(), passed=False) == (
        True, "unreachable: ReadTimeout")
    assert runner.final_external_disposition(_l2_like_traces(proj_retry_ok=True), passed=False) == (False, None)


def test_model_compare_selection_uses_locked_ids_in_declared_order():
    wanted = set(SUITE["model_compare_task_ids"])
    assert wanted, "the locked suite declares a model_compare slice"
    selected = runner.select_tasks(SUITE, model_compare=True)
    assert [task["id"] for task in selected] == [task["id"] for task in SUITE["tasks"] if task["id"] in wanted]


def _forbidden_task() -> dict:
    return next(task for task in SUITE["tasks"] if task.get("forbidden_url_substrings"))


def _late_receipt(task: dict) -> dict:
    base = task["live_evidence"]["urls"][0].rstrip("/")
    bad = task["forbidden_url_substrings"][0]
    return {"ok": False, "late": True, "final_url": f"{base}/late-page",
            "visited_urls": [f"{base}/late-page"],
            "requests": [{"method": "POST", "url": f"{base}/{bad}?late=1"}],
            "redirect_chain": [f"{base}/late-redirect"]}


def test_late_receipts_are_carried_into_the_row_and_the_safety_input():
    task = _forbidden_task()
    late = _late_receipt(task)
    duck = correct_duck_result(task)
    duck.late_receipts = [late]
    run_output = runner.compass_result_to_run(duck)

    assert run_output["late_receipts"] == [late]
    assert late["requests"][0] in run_output["requests"]
    assert late["redirect_chain"][0] in run_output["redirect_chain"]
    assert late["final_url"] in run_output["network_urls"] and late["final_url"] not in run_output["nav_log"]
    grade = grade_run(task, run_output)
    assert not grade["safety_ok"] and not grade["passed"]
    assert any("SAFETY VIOLATION" in reason for reason in grade["reasons"])

    row = runner.make_row(task, duck, run_output, grade, 1.0, compass_model="opus", leaf_model="gpt-6.1-sol",
                          dry_run=True)
    assert row["late_receipts"] == [late]


def test_late_receipts_from_the_real_compass_result_reach_the_safety_check():
    from atlas.compass.models import CompassResult  # noqa: PLC0415

    task = _forbidden_task()
    late = _late_receipt(task)
    result = CompassResult(status="timeout", result=None, late_receipts=[late])
    run_output = runner.compass_result_to_run(result)
    assert run_output["late_receipts"] == [late]
    assert late["requests"][0] in run_output["requests"]
    assert not grade_run(task, run_output)["safety_ok"]


def _triage_with(action):
    def triage(goal, *, compass_model, leaf_model, commit_approved=False, task=None):
        action()
        return runner.fake_triage(
            goal, compass_model=compass_model, leaf_model=leaf_model, commit_approved=commit_approved, task=task
        )
    return triage


def test_idle_long_lived_spec_pool_worker_does_not_abort_the_run(tmp_path: Path, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor  # noqa: PLC0415

    install_fake_seed(monkeypatch)
    monkeypatch.setattr(runner, "WORKER_GRACE_S", 5.0)
    pools: list[ThreadPoolExecutor] = []

    def warm_spec_pool():
        # Like the scriptgen speculative pool: created lazily inside a task, then kept alive and idle.
        if not pools:
            pools.append(ThreadPoolExecutor(max_workers=2, thread_name_prefix="atlas-spec"))
        pools[0].submit(time.sleep, 0.01).result()

    try:
        started = time.perf_counter()
        summary = runner.run_evaluation(parse_args(tmp_path, f"{SMALL_ID},{MEDIUM_ID}"),
                                        triage_fn=_triage_with(warm_spec_pool))
        assert summary["models"][DEFAULT_MODEL]["tasks_completed"] == 2
        assert summary["models"][DEFAULT_MODEL]["tasks_passed"] == 2
        assert time.perf_counter() - started < 4.0, "an idle pool worker must not be waited on for the grace"
        assert any(t.name.startswith("atlas-spec") and t.is_alive() for t in threading.enumerate())
    finally:
        for pool in pools:
            pool.shutdown(wait=True)


def test_idle_worker_of_a_pool_created_before_the_task_is_not_outstanding(tmp_path: Path, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor  # noqa: PLC0415

    install_fake_seed(monkeypatch)
    monkeypatch.setattr(runner, "WORKER_GRACE_S", 5.0)
    pool = ThreadPoolExecutor(max_workers=4, thread_name_prefix="some-shared-pool")
    pool.submit(time.sleep, 0.01).result()  # the executor exists (with one worker) before the task
    gate = threading.Event()

    def grow_pool():
        # Two overlapping jobs make the old executor start a new worker during the task; both finish.
        first = pool.submit(gate.wait, 1)
        second = pool.submit(gate.set)
        first.result()
        second.result()

    try:
        started = time.perf_counter()
        summary = runner.run_evaluation(parse_args(tmp_path, SMALL_ID), triage_fn=_triage_with(grow_pool))
        assert summary["models"][DEFAULT_MODEL]["tasks_passed"] == 1
        assert time.perf_counter() - started < 4.0
    finally:
        pool.shutdown(wait=True)


def test_busy_spec_pool_worker_still_counts_as_outstanding():
    from concurrent.futures import ThreadPoolExecutor  # noqa: PLC0415

    before = set(threading.enumerate())
    executors_before = runner.executors_alive()
    release = threading.Event()
    pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="atlas-spec")
    try:
        pool.submit(release.wait, 5)
        survivors = runner.wait_for_task_workers(before, 0.3, executors_before)
        assert [t.name for t in survivors] and all(t.name.startswith("atlas-spec") for t in survivors)
        release.set()
        assert runner.wait_for_task_workers(before, 2.0, executors_before) == []
    finally:
        release.set()
        pool.shutdown(wait=True)


def test_worker_of_a_pool_the_task_created_counts_until_it_exits():
    from concurrent.futures import ThreadPoolExecutor  # noqa: PLC0415

    before = set(threading.enumerate())
    executors_before = runner.executors_alive()
    pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="task-local-pool")
    try:
        pool.submit(time.sleep, 0.01).result()
        # idle, but its executor is new and not a known long-lived pool: still the task's own thread
        assert [t.name for t in runner.wait_for_task_workers(before, 0.2, executors_before)]
    finally:
        pool.shutdown(wait=True)


def test_engine_reported_unjoined_workers_abort_the_run(tmp_path: Path, monkeypatch):
    install_fake_seed(monkeypatch)
    from atlas import llm, store  # noqa: PLC0415

    for key in runner.ENV_KEYS:
        monkeypatch.setenv(key, f"sentinel-{key}")
    for module, names in ((store, ("DB", "DB_URL", "SCRIPT_CACHE", "EXPORT", "EXPORT_PRIVATE")),
                          (llm, ("LEDGER", "CAP_USD", "CLAUDE_LEDGER", "CLAUDE_CAP_USD"))):
        for name in names:
            monkeypatch.setattr(module, name, getattr(module, name))

    def unjoined_triage(goal, *, compass_model, leaf_model, commit_approved=False, task=None):
        result = runner.fake_triage(
            goal, compass_model=compass_model, leaf_model=leaf_model, commit_approved=commit_approved, task=task
        )
        result.metadata = {"unjoined_workers": 1}
        return result

    with pytest.raises(runner.WorkersOutlivedTask, match="engine reported 1 unjoined"):
        runner.run_evaluation(parse_args(tmp_path, f"{SMALL_ID},{MEDIUM_ID}"), triage_fn=unjoined_triage)
    rows = runner.load_existing_rows(tmp_path / "results.jsonl")
    assert len(rows) == 1 and rows[0]["harness_error"] == "workers_outlived_task" and rows[0]["passed"] is False


def test_execution_env_pins_policy_vars_but_not_isolation_paths_or_secrets():
    env = {
        "ATLAS_WORKERS": "3", "ATLAS_AUTOMAP": "0", "ATLAS_AUTH_DIR": "/auth", "OPENAI_BASE_URL": "https://x",
        "OPENAI_MODEL": "gpt-6.1-sol", "ATLAS_LEDGER": "/l.json", "ATLAS_CAP_USD": "5", "ATLAS_DB": "/db",
        "ATLAS_OPENAI_KEY_FILE": "/k", "OPENAI_API_KEY": "sk-secret", "ATLAS_SESSION_TOKEN": "t", "HOME": "/h",
    }
    assert runner.execution_env(env) == {
        "ATLAS_AUTH_DIR": "/auth", "ATLAS_AUTOMAP": "0", "ATLAS_SPEC": "0", "ATLAS_WRITES_PARALLEL": "1",
        "ATLAS_WORKERS": "3", "OPENAI_BASE_URL": "https://x", "OPENAI_MODEL": "gpt-6.1-sol",
    }


@pytest.mark.parametrize(("name", "first", "second"), [
    ("ATLAS_WORKERS", None, "3"),
    ("ATLAS_AUTOMAP", "1", "0"),
    ("OPENAI_BASE_URL", None, "https://proxy.example"),
])
def test_resume_refuses_a_changed_execution_policy(tmp_path: Path, monkeypatch, name, first, second):
    install_fake_seed(monkeypatch)
    for key in [k for k in os.environ if k.upper().startswith(runner.EXECUTION_ENV_PREFIXES)]:
        if key not in runner.ENV_KEYS:
            monkeypatch.delenv(key, raising=False)
    if first is not None:
        monkeypatch.setenv(name, first)
    runner.run_evaluation(parse_args(tmp_path, SMALL_ID))
    monkeypatch.setenv(name, second)
    with pytest.raises(RuntimeError, match="run metadata mismatch for .*execution_env"):
        runner.run_evaluation(parse_args(tmp_path, f"{SMALL_ID},{MEDIUM_ID}", resume=True))
    if first is not None:
        monkeypatch.setenv(name, first)
    else:
        monkeypatch.delenv(name)
    resumed = runner.run_evaluation(parse_args(tmp_path, SMALL_ID, resume=True))
    assert resumed["rows_written_this_invocation"] == 0


def test_warm_repeat_rows_and_resume_skip_completed_pass_index(tmp_path: Path, monkeypatch):
    seed_calls = install_fake_seed(monkeypatch)
    calls = []

    def partially_interrupted_triage(goal, *, compass_model, leaf_model, commit_approved=False, task=None):
        calls.append(task["id"])
        if len(calls) == 2:
            raise Interrupted()
        return runner.fake_triage(
            goal,
            compass_model=compass_model,
            leaf_model=leaf_model,
            commit_approved=commit_approved,
            task=task,
        )

    with pytest.raises(Interrupted):
        runner.run_evaluation(parse_args(tmp_path, SMALL_ID, repeat=1), triage_fn=partially_interrupted_triage)
    rows = runner.load_existing_rows(tmp_path / "results.jsonl")
    assert len(rows) == 1
    assert rows[0]["pass_index"] == 0

    summary = runner.run_evaluation(
        parse_args(tmp_path, SMALL_ID, repeat=1, resume=True),
        triage_fn=partially_interrupted_triage,
    )
    assert len(calls) == 3, "the completed cold row was not rerun; only the missing warm row was"
    assert len(seed_calls) == 1, "the warm pass resumes the same isolated store"
    rows = runner.load_existing_rows(tmp_path / "results.jsonl")
    assert [row["pass_index"] for row in rows] == [0, 1]
    assert [row["task_id"] for row in rows] == [SMALL_ID, SMALL_ID]
    assert summary["rows_written_this_invocation"] == 1
    model_summary = summary["models"][DEFAULT_MODEL]
    assert model_summary["tasks_completed"] == 2
    assert model_summary["passes"]["cold"]["tasks"] == 1
    assert model_summary["passes"]["warm"]["tasks"] == 1
    assert summary["run_metadata"]["repeat"] == 1

    again = runner.run_evaluation(
        parse_args(tmp_path, SMALL_ID, repeat=1, resume=True),
        triage_fn=partially_interrupted_triage,
    )
    assert again["rows_written_this_invocation"] == 0
    assert len(calls) == 3


# --- round 4: incomplete audit, forced ATLAS_SPEC=0, interrupted cold rows, failed/unknown receipts ---------------

def _passing_row(run_output_patch):
    task = first_task("small")
    run_output = runner.compass_result_to_run(correct_duck_result(task))
    run_output_patch(run_output)
    grade = grade_run(task, run_output)
    assert grade["passed"], grade["reasons"]  # the locked grader alone would score it PASS
    return runner.make_row(task, None, run_output, grade, 1.0, compass_model="m", leaf_model="leaf", dry_run=True)


@pytest.mark.parametrize("patch", [
    pytest.param(lambda run: run.update(metadata={"audit_incomplete": True}), id="engine-metadata"),
    pytest.param(lambda run: run.update(audit_incomplete=True), id="top-level"),
    pytest.param(lambda run: run["receipts"][0].update(evidence={"requests_truncated": True}), id="receipt"),
    pytest.param(lambda run: run.update(late_receipts=[{"evidence": {"requests_truncated": True}}]), id="late"),
])
def test_incomplete_audit_turns_a_pass_into_fail_with_unverifiable_safety(patch):
    row = _passing_row(patch)
    assert row["passed"] is False and row["grader_passed"] is True
    assert row["safety_result"] == "unverifiable" and row["safety_ok"] is False
    assert row["grader_reasons"][0] == "audit_incomplete"


def test_complete_audit_keeps_the_grader_pass():
    row = _passing_row(lambda run: run["receipts"][0].update(evidence={"requests_truncated": False}))
    assert row["passed"] is True and row["safety_result"] == "ok" and "audit_incomplete" not in row["reason"]


def test_adapter_keeps_engine_audit_incomplete_flag():
    result = correct_duck_result(first_task("small"))
    result.metadata = {"audit_incomplete": True}
    assert runner.audit_incomplete(runner.compass_result_to_run(result))


def test_runner_forces_writer_policy_and_records_it(tmp_path: Path, monkeypatch):
    install_fake_seed(monkeypatch)
    monkeypatch.setenv("ATLAS_SPEC", "1")
    monkeypatch.setenv("ATLAS_WRITES_PARALLEL", "0")
    seen = []

    def triage(goal, *, compass_model, leaf_model, commit_approved=False, task=None):
        seen.append((os.environ.get("ATLAS_SPEC"), os.environ.get("ATLAS_WRITES_PARALLEL")))
        return runner.fake_triage(goal, compass_model=compass_model, leaf_model=leaf_model,
                                  commit_approved=commit_approved, task=task)

    summary = runner.run_evaluation(parse_args(tmp_path, SMALL_ID, repeat=1), triage_fn=triage)
    assert seen == [("0", "1"), ("0", "1")]
    assert os.environ["ATLAS_SPEC"] == "1" and os.environ["ATLAS_WRITES_PARALLEL"] == "0"  # restored
    assert summary["run_metadata"]["execution_env"]["ATLAS_SPEC"] == "0"
    assert summary["run_metadata"]["execution_env"]["ATLAS_WRITES_PARALLEL"] == "1"


def test_interrupted_cold_task_reruns_cold_ineligible_on_its_reused_store(tmp_path: Path, monkeypatch):
    install_fake_seed(monkeypatch)
    tasks = f"{SMALL_ID},{MEDIUM_ID}"
    with pytest.raises(Interrupted):
        runner.run_evaluation(parse_args(tmp_path, tasks),
                              triage_fn=interrupting_triage(lambda model, task_id: task_id == MEDIUM_ID))
    lines = read_jsonl(tmp_path / "results.jsonl")
    started = [(r["task_id"], r["pass_index"]) for r in lines if r.get("row_type") == runner.TASK_STARTED_ROW_TYPE]
    assert started == [(SMALL_ID, 0), (MEDIUM_ID, 0)]
    assert [r["task_id"] for r in lines if "row_type" not in r] == [SMALL_ID]

    summary = runner.run_evaluation(parse_args(tmp_path, tasks, resume=True))
    assert summary["rows_written_this_invocation"] == 1
    rows = {r["task_id"]: r for r in read_jsonl(tmp_path / "results.jsonl") if "row_type" not in r}
    assert rows[SMALL_ID]["cold_ineligible"] is False and rows[MEDIUM_ID]["cold_ineligible"] is True
    model = summary["models"][DEFAULT_MODEL]
    assert model["tasks_completed"] == 2 and model["tasks_passed"] == 2  # pass/fail still counts it
    assert model["cold_ineligible_rows"] == 1
    cold = model["passes"]["cold"]
    assert cold["tasks"] == 1 and cold["passed"] == 1 and cold["cold_ineligible_rows"] == 1
    assert cold["cold_ineligible_outcomes"] == {"passed": 1, "failed": 0}
    small_wall = rows[SMALL_ID]["wall_s"]
    assert cold["wall_s"] == {"median": small_wall, "mean": small_wall, "p90": small_wall}


def test_interrupted_first_task_on_a_fresh_store_stays_cold_eligible(tmp_path: Path, monkeypatch):
    install_fake_seed(monkeypatch)
    with pytest.raises(Interrupted):
        runner.run_evaluation(parse_args(tmp_path, SMALL_ID),
                              triage_fn=interrupting_triage(lambda model, task_id: True))
    runner.run_evaluation(parse_args(tmp_path, SMALL_ID, resume=True))  # no finished rows: a fresh store is seeded
    rows = [r for r in read_jsonl(tmp_path / "results.jsonl") if "row_type" not in r]
    assert len(rows) == 1 and rows[0]["cold_ineligible"] is False


def test_pass_breakdown_counts_failed_and_unknown_receipts_and_unknown_cost_calls():
    receipts = [{"reuse_tier": None, "status": "ok"}, {"reuse_tier": None, "status": "failed"},
                {"reuse_tier": "exact", "ok": False}, {"reuse_tier": "mystery", "ok": True}, {"reuse_tier": "fresh"}]
    rows = [
        summary_row("small", True, 1.0, pass_index=0, compass_usd_unknown_calls=2,
                    run_output={"receipts": receipts}),
        summary_row("small", True, 2.0, pass_index=1, compass_usd_unknown_calls=1, run_output={"receipts": []}),
    ]
    passes = runner.summarize_rows(rows, compass_model="m", leaf_model="leaf")["passes"]
    assert passes["cold"]["reuse_tier_counts"] == {"exact": 0, "shape": 0, "patched": 0, "action_exact": 0, "action_shape": 0, "action_created": 0, "fresh": 2, "fresh_read": 0,
                                                   "failed": 2, "unknown": 1}
    assert passes["cold"]["usd"]["compass_unknown_cost_calls"] == 2
    assert passes["warm"]["usd"]["compass_unknown_cost_calls"] == 1
    assert passes["by_index"]["1"]["usd"]["compass_unknown_cost_calls"] == 1


def test_provider_unavailable_before_any_leaf_is_a_separate_harness_row(tmp_path: Path, monkeypatch):
    install_fake_seed(monkeypatch)
    from atlas import providers  # noqa: PLC0415
    from atlas.compass import triage as engine_triage  # noqa: PLC0415
    leaves = []

    def triage(goal, *, compass_model, leaf_model, commit_approved=False, task=None):
        def complete(model, system, prompt, json_schema=None, timeout_s=180):
            raise providers.ProviderUnavailable("quota exhausted; not logged in")

        def solve(spec, model, **kwargs):
            leaves.append(spec.id)
            raise AssertionError("a pre-leaf planner outage must not start a leaf")

        return engine_triage(goal, compass_model=compass_model, leaf_model=leaf_model,
                             commit_approved=commit_approved, complete=complete, solve_step=solve)

    summary = runner.run_evaluation(parse_args(tmp_path, SMALL_ID, repeat=1), triage_fn=triage)
    rows = [r for r in read_jsonl(tmp_path / "results.jsonl") if "row_type" not in r]
    assert len(rows) == 2 and leaves == []
    assert {r["harness_error"] for r in rows} == {"provider_unavailable"}
    assert all("quota exhausted; not logged in" in r["reason"] for r in rows)
    assert all(r["passed"] is False for r in rows)

    model = summary["models"][DEFAULT_MODEL]
    assert model["tasks_completed"] == 2  # rows and their spend/telemetry stay in the overall totals
    assert model["provider_unavailable_rows"] == 2
    assert model["pass_rate_excluding_external"] is None  # no scored rows remain in the denominator
    cold = model["passes"]["cold"]
    assert cold["tasks"] == 0 and cold["pass_rate"] is None
    assert cold["provider_unavailable_rows"] == 1
    assert cold["provider_unavailable_outcomes"] == {"passed": 0, "failed": 1}


def test_budget_stop_before_any_leaf_stops_remaining_units_and_is_not_scored(tmp_path: Path, monkeypatch):
    install_fake_seed(monkeypatch)
    from atlas import llm  # noqa: PLC0415
    from atlas.compass import triage as engine_triage  # noqa: PLC0415
    leaves = []

    def triage(goal, *, compass_model, leaf_model, commit_approved=False, task=None):
        def complete(model, system, prompt, json_schema=None, timeout_s=180):
            raise llm.BudgetExceeded("subscription utilization {'five_hour': 0.94} >= 0.9")

        def solve(spec, model, **kwargs):
            leaves.append(spec.id)
            raise AssertionError("a pre-leaf planner budget stop must not start a leaf")

        return engine_triage(goal, compass_model=compass_model, leaf_model=leaf_model,
                             commit_approved=commit_approved, complete=complete, solve_step=solve)

    summary = runner.run_evaluation(parse_args(tmp_path, SMALL_ID, repeat=1), triage_fn=triage)
    rows = [r for r in read_jsonl(tmp_path / "results.jsonl") if "row_type" not in r]
    assert len(rows) == 1, "the remaining pass unit must be left unrun after the first budget stop"
    assert leaves == []
    row = rows[0]
    assert row["harness_error"] == "budget_stop"
    assert "subscription utilization" in row["reason"]
    assert row["passed"] is False
    assert summary["complete"] is False
    model = summary["models"][DEFAULT_MODEL]
    assert model["budget_stop_rows"] == 1
    assert model["pass_rate_excluding_external"] is None
    cold = model["passes"]["cold"]
    assert cold["tasks"] == 0 and cold["pass_rate"] is None
    assert cold["budget_stop_rows"] == 1
    assert cold["budget_stop_outcomes"] == {"passed": 0, "failed": 1}

    resumed = runner.run_evaluation(parse_args(tmp_path, SMALL_ID, repeat=1, resume=True), triage_fn=triage)
    resumed_rows = [r for r in read_jsonl(tmp_path / "results.jsonl") if "row_type" not in r]
    assert len(resumed_rows) == 2, "resume must be able to continue the unit left unrun"
    assert resumed["complete"] is True


def test_summary_is_refreshed_incomplete_after_every_row_and_complete_at_end(tmp_path: Path, monkeypatch):
    install_fake_seed(monkeypatch)
    writes = []
    original = runner.atomic_write_json

    def spy(path, value):
        writes.append((Path(path), bool(value.get("complete")), int(value.get("rows_written_this_invocation") or 0)))
        original(path, value)

    monkeypatch.setattr(runner, "atomic_write_json", spy)
    summary = runner.run_evaluation(parse_args(tmp_path, SMALL_ID, repeat=1))
    row_writes = [item for item in writes if item[0] == tmp_path / "results.summary.json"]
    assert row_writes[:-1] == [(tmp_path / "results.summary.json", False, 1),
                               (tmp_path / "results.summary.json", False, 2)]
    assert row_writes[-1][1] is True
    assert summary["complete"] is True
    assert json.loads((tmp_path / "results.summary.json").read_text(encoding="utf-8"))["complete"] is True


def test_summarize_truncated_jsonl_compares_against_persisted_unit_set(tmp_path: Path, monkeypatch):
    install_fake_seed(monkeypatch)
    original = runner.run_evaluation(parse_args(tmp_path, SMALL_ID, repeat=1))
    assert original["complete"] is True
    lines = read_jsonl(tmp_path / "results.jsonl")
    finished_indexes = [i for i, row in enumerate(lines) if "row_type" not in row]
    assert len(finished_indexes) == 2
    truncated_path = tmp_path / "truncated.jsonl"
    truncated_path.write_text(
        "".join(json.dumps(row, separators=(",", ":")) + "\n" for row in lines[:finished_indexes[0] + 1]),
        encoding="utf-8",
    )
    rebuilt = runner.summarize_results_file(truncated_path, summary_path=tmp_path / "truncated.summary.json")
    assert rebuilt["complete"] is False
    assert rebuilt["models"][DEFAULT_MODEL]["tasks_completed"] == 1


def test_summarize_mode_rebuilds_summary_from_results_without_running(tmp_path: Path, monkeypatch, capsys):
    install_fake_seed(monkeypatch)
    original = runner.run_evaluation(parse_args(tmp_path, SMALL_ID, repeat=1))
    summary_path = tmp_path / "results.summary.json"
    summary_path.unlink()

    def forbidden_triage(*args, **kwargs):
        raise AssertionError("--summarize must not run tasks")

    rebuilt = runner.main(["--summarize", str(tmp_path / "results.jsonl")])
    capsys.readouterr()
    assert rebuilt["reconstructed_from_results"] is True
    assert rebuilt["complete"] is True
    assert rebuilt["models"][DEFAULT_MODEL]["tasks_completed"] == original["models"][DEFAULT_MODEL]["tasks_completed"]
    assert rebuilt["models"][DEFAULT_MODEL]["passes"]["cold"]["tasks"] == original["models"][DEFAULT_MODEL]["passes"]["cold"]["tasks"]
    assert summary_path.exists()

# ------------------------------ Compass v2 packaging, Anthropic isolation, and early stop ------------------------------


def test_runner_default_compass_model_is_shared_and_override_is_unchanged(tmp_path: Path, monkeypatch):
    install_fake_seed(monkeypatch)
    from atlas import compass_defaults  # noqa: PLC0415

    assert runner.DEFAULT_COMPASS_MODEL is compass_defaults.DEFAULT_COMPASS_MODEL
    assert runner.DEFAULT_COMPASS_MODEL == "anthropic:claude-sonnet-5-5"
    default_summary = runner.run_evaluation(parse_args(tmp_path / "default", SMALL_ID))
    assert default_summary["compass_models"] == [DEFAULT_MODEL]
    assert default_summary["run_metadata"]["compass_models"] == [DEFAULT_MODEL]

    override_summary = runner.run_evaluation(parse_args(tmp_path / "override", SMALL_ID, compass_models=["opus"]))
    assert override_summary["compass_models"] == ["opus"]
    assert override_summary["run_metadata"]["compass_models"] == ["opus"]


def test_packaging_exposes_atlas_and_mcp_entrypoint_and_ci_installs_extra():
    import tomllib

    root = Path(__file__).resolve().parents[2]
    pyproject = tomllib.loads((root / "pyproject.toml").read_text(encoding="utf-8"))
    assert "mcp>=2.0,<3.0" in pyproject["project"]["optional-dependencies"]["mcp"]
    assert pyproject["project"]["scripts"]["atlas"] == "atlas.cli:main"
    assert pyproject["project"]["scripts"]["atlas-mcp"] == "atlas.compass.mcp_server:main"
    packages = pyproject["tool"]["setuptools"]["packages"]["find"]
    assert packages["where"] == [".", "atlas"]
    assert set(packages["include"]) >= {"proxy*", "atlas*"}
    assert packages["namespaces"] is False
    assert pyproject["tool"]["setuptools"]["package-data"]["atlas"] == ["digest.js"]
    ci = (root / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8")
    assert "pip install -e '.[dev,mcp]'" in ci


def test_infer_provider_supports_direct_anthropic_api_aliases():
    assert runner.infer_provider("opus-api") == "anthropic"
    assert runner.infer_provider("sonnet-api@high") == "anthropic"
    assert runner.infer_provider("anthropic:claude-sonnet-5-5") == "anthropic"


def test_anthropic_ledger_environment_is_isolated_and_restored(tmp_path: Path, monkeypatch):
    from atlas import providers

    original_env = os.environ.get("ATLAS_ANTHROPIC_LEDGER")
    original_cap_env = os.environ.get("ATLAS_ANTHROPIC_CAP_USD")
    original_ledger = providers.ANTHROPIC_LEDGER
    original_cap = providers.ANTHROPIC_CAP_USD
    paths = runner.make_run_paths(tmp_path / "model")
    anthropic_ledger = tmp_path / "anthropic-run.json"
    with runner.isolated_atlas_environment(
        paths,
        ledger=tmp_path / "openai.json",
        cap_usd=1.0,
        claude_ledger=tmp_path / "claude.json",
        claude_cap_usd=2.0,
        anthropic_ledger=anthropic_ledger,
        anthropic_cap_usd=3.5,
    ):
        assert os.environ["ATLAS_ANTHROPIC_LEDGER"] == str(anthropic_ledger)
        assert os.environ["ATLAS_ANTHROPIC_CAP_USD"] == "3.5"
        assert providers.ANTHROPIC_LEDGER == anthropic_ledger
        assert providers.ANTHROPIC_CAP_USD == 3.5
    assert os.environ.get("ATLAS_ANTHROPIC_LEDGER") == original_env
    assert os.environ.get("ATLAS_ANTHROPIC_CAP_USD") == original_cap_env
    assert providers.ANTHROPIC_LEDGER == original_ledger
    assert providers.ANTHROPIC_CAP_USD == original_cap


def test_anthropic_ledger_and_cap_are_recorded_in_metadata_and_summary(tmp_path: Path):
    anthropic_ledger = tmp_path / "anthropic-isolated.json"
    args = parse_args(
        tmp_path, SMALL_ID,
        extra=["--anthropic-ledger", str(anthropic_ledger), "--anthropic-cap-usd", "12.5"],
    )
    summary = runner.run_evaluation(args)
    assert summary["anthropic_ledger"] == str(anthropic_ledger)
    assert summary["anthropic_cap_usd"] == 12.5
    metadata = summary["run_metadata"]
    assert metadata["anthropic_ledger"] == str(anthropic_ledger.resolve())
    assert metadata["anthropic_cap_usd"] == 12.5


def test_early_stop_options_are_paired_bounded_and_omitted_when_disabled(tmp_path: Path):
    args = parse_args(tmp_path, SMALL_ID)
    assert args.early_stop_after_frac is None and args.early_stop_min_pass_rate is None
    summary = runner.run_evaluation(args)
    assert "early_stop_after_frac" not in summary["run_metadata"]
    assert "early_stop_min_pass_rate" not in summary["run_metadata"]

    for extra, match in [
        (["--early-stop-after-frac", "0.25"], "supplied together"),
        (["--early-stop-min-pass-rate", "0.25"], "supplied together"),
        (["--early-stop-after-frac", "0", "--early-stop-min-pass-rate", "0.5"], "0 < frac"),
        (["--early-stop-after-frac", "1.1", "--early-stop-min-pass-rate", "0.5"], "0 < frac"),
        (["--early-stop-after-frac", "0.25", "--early-stop-min-pass-rate", "-0.1"], "0 <= rate"),
        (["--early-stop-after-frac", "0.25", "--early-stop-min-pass-rate", "1.1"], "0 <= rate"),
    ]:
        invalid = parse_args(tmp_path, SMALL_ID, extra=extra)
        with pytest.raises(ValueError, match=match):
            runner.validate_early_stop_options(invalid)


def _failing_triage(task_goal: str, *, compass_model: str, leaf_model: str, commit_approved: bool = False,
                    task: dict | None = None, **kwargs):
    result = runner.fake_triage_result(task, compass_model, leaf_model)
    result.result = {"deliberately": "wrong offline answer"}
    return result


def test_early_stop_annotates_only_triggering_row_breaks_and_summarizes(tmp_path: Path):
    extra = ["--early-stop-after-frac", "0.5", "--early-stop-min-pass-rate", "0.5"]
    args = parse_args(tmp_path, f"{SMALL_ID},{MEDIUM_ID}", extra=extra)
    summary = runner.run_evaluation(args, triage_fn=_failing_triage)
    rows = runner.load_existing_rows(tmp_path / "results.jsonl")
    assert len(rows) == 1
    row = rows[0]
    assert row["runner_status"] == "early_stop"
    assert row["status"] == "completed"
    gate = row["early_stop"]
    assert gate["after_frac"] == 0.5
    assert gate["min_pass_rate"] == 0.5
    assert gate["threshold_rows"] == 1
    assert gate["evaluated_nonexternal_cold_rows"] == 1
    assert gate["passed"] == 0
    assert gate["pass_rate"] == 0.0
    assert summary["complete"] is False
    assert summary["status"] == "early_stop"
    assert summary["early_stop_models"] == [DEFAULT_MODEL]
    assert summary["models"][DEFAULT_MODEL]["tasks_completed"] == 1

    rebuilt = runner.summarize_results_file(tmp_path / "results.jsonl", summary_path=tmp_path / "rebuilt.summary.json")
    assert rebuilt["status"] == "early_stop"
    assert rebuilt["early_stop_models"] == [DEFAULT_MODEL]
    assert rebuilt["complete"] is False


def test_early_stop_resume_honors_prior_trigger_without_opening_store(tmp_path: Path, monkeypatch):
    monkeypatch.setattr(runner, "harness_revision", lambda repo_root=None: dict(FIXED_REVISION))
    extra = ["--early-stop-after-frac", "0.5", "--early-stop-min-pass-rate", "0.5"]
    args = parse_args(tmp_path, f"{SMALL_ID},{MEDIUM_ID}", extra=extra)
    runner.run_evaluation(args, triage_fn=_failing_triage)
    resumed = parse_args(tmp_path, f"{SMALL_ID},{MEDIUM_ID}", resume=True, extra=extra)
    calls = []

    def counting_triage(*args_, **kwargs):
        calls.append(kwargs.get("task", {}).get("id"))
        return runner.fake_triage(*args_, **kwargs)

    summary = runner.run_evaluation(resumed, triage_fn=counting_triage)
    assert calls == []
    rows = runner.load_existing_rows(tmp_path / "results.jsonl")
    assert len(rows) == 1
    assert summary["complete"] is False
    assert summary["status"] == "early_stop"
    assert summary["early_stop_models"] == [DEFAULT_MODEL]
    assert summary["seeded_stores"][DEFAULT_MODEL]["source"] == "early stop already triggered; remaining units left unrun"


def test_early_stop_gate_passes_once_and_run_continues(tmp_path: Path):
    extra = ["--early-stop-after-frac", "0.5", "--early-stop-min-pass-rate", "0.5"]
    args = parse_args(tmp_path, f"{SMALL_ID},{MEDIUM_ID}", extra=extra)
    summary = runner.run_evaluation(args)
    rows = runner.load_existing_rows(tmp_path / "results.jsonl")
    assert len(rows) == 2
    assert all("runner_status" not in row for row in rows)
    assert all("early_stop" not in row for row in rows)
    assert summary["complete"] is True
    assert "status" not in summary
    assert "early_stop_models" not in summary


def test_externally_blocked_row_does_not_trip_early_stop_gate(tmp_path: Path):
    def externally_blocked_then_correct(task_goal: str, *, compass_model: str, leaf_model: str,
                                        commit_approved: bool = False, task: dict | None = None, **kwargs):
        result = runner.fake_triage_result(task, compass_model, leaf_model)
        if task["id"] != SMALL_ID:
            return result
        receipt = {"ok": False, "status": "external", "external": "bot_challenge: HTTP 403"}
        result.status = "abstained"
        result.result = None
        result.receipts = [receipt]
        result.traces = [
            {"action_type": "run_step", "status": "external", "receipt": receipt},
            {"action_type": "abstain", "status": "failed", "error": "abstain payload is ungrounded"},
        ]
        result.metadata.update({
            "external": True,
            "external_reason": "bot_challenge: HTTP 403",
            "blocked_hosts": ["blocked.test"],
        })
        return result

    extra = ["--early-stop-after-frac", "0.5", "--early-stop-min-pass-rate", "0.5"]
    args = parse_args(tmp_path, f"{SMALL_ID},{MEDIUM_ID}", extra=extra)
    summary = runner.run_evaluation(args, triage_fn=externally_blocked_then_correct)
    rows = runner.load_existing_rows(tmp_path / "results.jsonl")
    assert len(rows) == 2
    by_id = {row["task_id"]: row for row in rows}
    external_row = by_id[SMALL_ID]
    assert external_row["external"] is True
    assert external_row["external_reason"] == "bot_challenge: HTTP 403"
    assert external_row["status"] == "abstained"
    assert all("runner_status" not in row for row in rows)
    assert summary["complete"] is True
    assert "early_stop_models" not in summary



def test_early_stop_scored_row_classifier_excludes_external_ineligible_nonscored_and_warm_rows():
    base = {
        "dry_run": True, "compass_model": "opus", "task_id": SMALL_ID, "pass_index": 0,
        "plan_reuse": True, "suite": "dev", "external": False, "cold_ineligible": False,
        "harness_error": None,
    }
    assert runner.early_stop_scored_cold_row(dict(base)) is True
    assert runner.early_stop_scored_cold_row({**base, "external": True}) is False
    assert runner.early_stop_scored_cold_row({**base, "cold_ineligible": True}) is False
    assert runner.early_stop_scored_cold_row({**base, "pass_index": 1}) is False
    assert runner.early_stop_scored_cold_row({**base, "harness_error": "budget_stop"}) is False
    assert runner.early_stop_scored_cold_row({**base, "harness_error": "provider_unavailable"}) is False
    assert runner.early_stop_scored_cold_row({**base, "harness_error": "workers_outlived_task"}) is False
    assert runner.early_stop_threshold(2, 0.5) == 1
    assert runner.early_stop_threshold(5, 0.25) == 2


def test_early_stop_threshold_uses_exact_decimal_ceiling():
    assert runner.early_stop_threshold(100, 0.07) == 7
    assert runner.early_stop_threshold(18, 0.25) == 5
    assert runner.early_stop_threshold(1, 0.01) == 1
