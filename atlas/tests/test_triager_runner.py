"""Offline tests for the locked triager eval runner."""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

TRIAGER_DIR = Path(__file__).resolve().parents[1] / "eval" / "triager"
if str(TRIAGER_DIR) not in sys.path:
    sys.path.insert(0, str(TRIAGER_DIR))

import run_triager_eval as runner  # noqa: E402
from triager_grader import canonical_sha256_file, grade_run  # noqa: E402


def copy_locked_files(destination: Path) -> None:
    for name in ("triager_eval_v1.json", "triager_eval_v1.sha256", "triager_grader.py"):
        shutil.copy2(TRIAGER_DIR / name, destination / name)


def test_lock_check_uses_independent_pins_and_refuses_tampered_copy(tmp_path: Path):
    assert runner.EXPECTED_SUITE_SHA256 == canonical_sha256_file(TRIAGER_DIR / "triager_eval_v1.json")
    assert runner.EXPECTED_GRADER_SHA256 == canonical_sha256_file(TRIAGER_DIR / "triager_grader.py")
    assert runner.EXPECTED_MANIFEST_SHA256 == canonical_sha256_file(TRIAGER_DIR / "triager_eval_v1.sha256")

    copy_locked_files(tmp_path)
    artifacts = runner.load_verified_artifacts(tmp_path)
    assert artifacts["suite"]["suite_id"] == "triager_eval_v1"
    assert artifacts["grader"].__name__ == "triager_grader_trusted"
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
    args = parse_args(tmp_path, "S1_books_price_diff", dry_run=False)
    args.suite_dir = str(tmp_path / "elsewhere")
    with pytest.raises(RuntimeError, match="live mode does not accept alternate"):
        runner.run_evaluation(args)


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


def test_seeding_uses_only_pinned_git_blobs(tmp_path: Path):
    repo = tmp_path / "repo"
    source = runner.REPO_ROOT / "atlas" / "maps" / "books.toscrape.com" / "v1.json"
    tracked = repo / "atlas" / "maps" / "books.toscrape.com"
    tracked.mkdir(parents=True)
    shutil.copy2(source, tracked / "v1.json")
    subprocess.run(["git", "init", "-q"], cwd=repo, check=True)
    subprocess.run(["git", "add", "atlas/maps/books.toscrape.com/v1.json"], cwd=repo, check=True)
    subprocess.run(
        ["git", "-c", "user.name=Triager Test", "-c", "user.email=triager@example.invalid", "commit", "-qm", "seed"],
        cwd=repo,
        check=True,
    )
    commit = git(repo, "rev-parse", "HEAD")

    tampered = json.loads((tracked / "v1.json").read_text(encoding="utf-8"))
    tampered["working_tree_sentinel"] = "must not seed"
    (tracked / "v1.json").write_text(json.dumps(tampered), encoding="utf-8")
    untracked = repo / "atlas" / "maps" / "untracked.example"
    untracked.mkdir(parents=True)
    shutil.copy2(source, untracked / "v1.json")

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
        assert info["active"] == {"books.toscrape.com": 1}
        assert store.active_version("books.toscrape.com") == 1
        assert store.active_version("untracked.example") is None
        assert "working_tree_sentinel" not in json.dumps(store.get("books.toscrape.com"))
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


def correct_duck_result(task: dict, *, wrong: bool = False) -> SimpleNamespace:
    payload = runner.fake_answer_payload(task)
    if wrong:
        payload["price_diff_gbp"] = 9.99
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
    suite = runner.load_locked_suite()
    task = next(item for item in suite["tasks"] if item["id"] == "S1_books_price_diff")

    correct = runner.triager_result_to_run(correct_duck_result(task))
    assert set(correct) == {"status", "result", "receipts", "nav_log", "network_urls", "traces"}
    assert correct["result"]["price_diff_gbp"] == 1.97
    assert correct["traces"][0]["receipt"]["ok"] is True
    correct_grade = grade_run(task, correct)
    assert correct_grade["passed"], correct_grade["reasons"]

    wrong = runner.triager_result_to_run(correct_duck_result(task, wrong=True))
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
    summary = runner.summarize_rows(rows, triager_model="m", leaf_model="leaf")
    assert summary["pass_rate"] == 0.5
    assert summary["pass_rate_excluding_external"] == pytest.approx(2 / 3)
    assert summary["false_accepts"] == 1
    assert summary["abstentions"] == 1
    assert summary["wall_s"] == {"median": 2.5, "mean": 2.5, "p90": 4.0}
    assert summary["model_calls"] == {"total": 10.0, "triager": 0.0, "leaf": 0.0}
    assert summary["usd"]["total"] == pytest.approx(1.0)
    assert summary["difficulty"]["small"]["tasks"] == 2
    assert summary["difficulty"]["small"]["pass_rate"] == 0.5

    mixed = [dict(rows[0], dry_run=True), dict(rows[1], dry_run=False)]
    with pytest.raises(ValueError, match="mixture of dry-run and live rows"):
        runner.summarize_rows(mixed, triager_model="m", leaf_model="leaf")
    with pytest.raises(ValueError, match="missing a boolean dry_run tag"):
        runner.summarize_rows([{"tier": "small", "passed": True}], triager_model="m", leaf_model="leaf")


def parse_args(
    tmp_path: Path,
    tasks: str,
    *,
    resume: bool = False,
    dry_run: bool = True,
    leaf_model: str | None = None,
    max_wall_s: float | None = None,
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
    return runner.parser().parse_args(argv)


def install_fake_seed(monkeypatch) -> list[tuple[str, str]]:
    calls: list[tuple[str, str]] = []

    def fake_seed(repo_root, baseline_commit):
        from atlas import store  # noqa: PLC0415

        Path(store.DB).touch()
        calls.append((str(repo_root), baseline_commit))
        return {"sites": 0, "versions": 0, "active": {}, "source": "test", "baseline_commit": baseline_commit}

    monkeypatch.setattr(runner, "seed_isolated_store", fake_seed)
    return calls


def read_jsonl(path: Path) -> list[dict]:
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


def test_resume_metadata_store_reuse_and_summary_includes_prior_rows(tmp_path: Path, monkeypatch):
    seed_calls = install_fake_seed(monkeypatch)
    first = runner.run_evaluation(parse_args(tmp_path, "S1_books_price_diff"))
    assert first["rows_written_this_invocation"] == 1
    assert first["triager_models"] == ["opus"]
    assert len(seed_calls) == 1

    first_lines = read_jsonl(tmp_path / "results.jsonl")
    assert first_lines[0]["row_type"] == runner.METADATA_ROW_TYPE
    assert first_lines[0]["dry_run"] is True
    assert first_lines[0]["triager_models"] == ["opus"]
    assert first_lines[0]["leaf_model"] == "gpt-6.1-sol"
    assert first_lines[0]["suite_sha256"] == runner.EXPECTED_SUITE_SHA256
    assert first_lines[0]["grader_sha256"] == runner.EXPECTED_GRADER_SHA256
    assert first_lines[0]["manifest_sha256"] == runner.EXPECTED_MANIFEST_SHA256
    assert first_lines[0]["baseline_commit"] == runner.BASELINE_COMMIT
    original_store_dir = first_lines[0]["store_dirs"]["opus"]
    assert first["store_dirs"]["opus"] == original_store_dir

    second = runner.run_evaluation(
        parse_args(tmp_path, "S1_books_price_diff,S3_the_internet_dues_sum", resume=True)
    )
    assert second["rows_written_this_invocation"] == 1
    assert len(seed_calls) == 1, "resume must reuse the original store rather than seeding a fresh one"
    assert second["store_dirs"]["opus"] == original_store_dir

    lines = read_jsonl(tmp_path / "results.jsonl")
    rows = [row for row in lines if row.get("row_type") != runner.METADATA_ROW_TYPE]
    assert len(lines) == 3
    assert len(rows) == 2
    assert [row["task_id"] for row in rows] == ["S1_books_price_diff", "S3_the_internet_dues_sum"]
    assert all(row["dry_run"] is True for row in rows)
    model_summary = second["models"]["opus"]
    assert model_summary["tasks_completed"] == 2
    assert model_summary["tasks_passed"] == 2
    assert model_summary["pass_rate"] == 1.0


def test_resume_refuses_dry_run_rows_for_live_score_and_missing_metadata(tmp_path: Path, monkeypatch):
    install_fake_seed(monkeypatch)
    runner.run_evaluation(parse_args(tmp_path, "S1_books_price_diff"))
    with pytest.raises(RuntimeError, match="run metadata mismatch"):
        runner.run_evaluation(parse_args(tmp_path, "S1_books_price_diff", resume=True, dry_run=False))

    legacy = tmp_path / "legacy.jsonl"
    legacy.write_text(json.dumps({"task_id": "S1_books_price_diff", "triager_model": "opus", "dry_run": True}) + "\n")
    args = parse_args(tmp_path, "S1_books_price_diff", resume=True)
    args.out = str(legacy)
    with pytest.raises(RuntimeError, match="missing trusted run metadata"):
        runner.run_evaluation(args)


def test_resume_refuses_tampered_metadata_fields(tmp_path: Path, monkeypatch):
    install_fake_seed(monkeypatch)
    runner.run_evaluation(parse_args(tmp_path, "S1_books_price_diff"))
    path = tmp_path / "results.jsonl"
    lines = read_jsonl(path)
    lines[0]["leaf_model"] = "tampered-leaf"
    path.write_text("".join(json.dumps(line, separators=(",", ":")) + "\n" for line in lines), encoding="utf-8")
    with pytest.raises(RuntimeError, match="leaf_model"):
        runner.run_evaluation(parse_args(tmp_path, "S1_books_price_diff", resume=True))


def test_task_crash_is_recorded_and_the_run_continues(tmp_path: Path, monkeypatch):
    install_fake_seed(monkeypatch)
    calls = []

    def flaky_triage(goal, *, triager_model, leaf_model, commit_approved=False, task=None):
        calls.append(task["id"])
        if len(calls) == 1:
            raise RuntimeError("boom")
        return runner.fake_triage(
            goal,
            triager_model=triager_model,
            leaf_model=leaf_model,
            commit_approved=commit_approved,
            task=task,
        )

    summary = runner.run_evaluation(
        parse_args(tmp_path, "S1_books_price_diff,S3_the_internet_dues_sum"),
        triage_fn=flaky_triage,
    )
    rows = runner.load_existing_rows(tmp_path / "results.jsonl")
    assert len(rows) == 2
    assert rows[0]["passed"] is False
    assert "boom" in rows[0]["reason"]
    assert rows[1]["passed"] is True
    assert summary["models"]["opus"]["tasks_completed"] == 2


def test_max_wall_budget_is_passed_when_triage_accepts_it(tmp_path: Path, monkeypatch):
    install_fake_seed(monkeypatch)
    budgets = []

    def budget_triage(goal, *, triager_model, leaf_model, commit_approved=False, task=None, max_time_s=None):
        budgets.append(max_time_s)
        return runner.fake_triage(
            goal,
            triager_model=triager_model,
            leaf_model=leaf_model,
            commit_approved=commit_approved,
            task=task,
        )

    runner.run_evaluation(
        parse_args(tmp_path, "S1_books_price_diff", max_wall_s=7.5),
        triage_fn=budget_triage,
    )
    assert budgets == [7.5]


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
            {"status": "ok", "ok": True, "final_url": "https://example.test/final"},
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


def test_model_compare_selection_uses_locked_ids_in_declared_order():
    suite = runner.load_locked_suite()
    selected = runner.select_tasks(suite, model_compare=True)
    assert [task["id"] for task in selected] == [
        "S2_quotes_author_age_gap",
        "S3_the_internet_dues_sum",
        "M1_books_branching_winner",
        "M4_rfc_obsolescence_chain",
        "L2_cross_site_ecommerce_audit",
        "L3_scrapethissite_oscar_hockey",
    ]
