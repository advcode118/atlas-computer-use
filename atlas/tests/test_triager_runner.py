"""Offline tests for the locked triager eval runner."""
from __future__ import annotations

import json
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
from triager_grader import SuiteTamperedError, grade_run  # noqa: E402


def copy_locked_files(destination: Path) -> None:
    for name in ("triager_eval_v1.json", "triager_eval_v1.sha256", "triager_grader.py"):
        shutil.copy2(TRIAGER_DIR / name, destination / name)


def test_lock_check_refuses_tampered_copy(tmp_path: Path):
    copy_locked_files(tmp_path)
    assert runner.load_locked_suite(tmp_path)["suite_id"] == "triager_eval_v1"

    suite_path = tmp_path / "triager_eval_v1.json"
    suite_path.write_text(suite_path.read_text(encoding="utf-8") + "\n", encoding="utf-8")
    with pytest.raises(SuiteTamperedError):
        runner.load_locked_suite(tmp_path)


def test_seeding_uses_only_git_tracked_maps(tmp_path: Path):
    repo = tmp_path / "repo"
    source = runner.REPO_ROOT / "atlas" / "maps" / "books.toscrape.com" / "v1.json"
    tracked = repo / "atlas" / "maps" / "books.toscrape.com"
    tracked.mkdir(parents=True)
    shutil.copy2(source, tracked / "v1.json")
    subprocess.run(["git", "init", "-q"], cwd=repo, check=True)
    subprocess.run(["git", "add", "atlas/maps/books.toscrape.com/v1.json"], cwd=repo, check=True)
    untracked = repo / "atlas" / "maps" / "untracked.example"
    untracked.mkdir(parents=True)
    shutil.copy2(source, untracked / "v1.json")

    paths = runner.make_run_paths(tmp_path / "isolated")
    with runner.isolated_atlas_environment(paths, ledger=tmp_path / "ledger.json", cap_usd=25.0):
        info = runner.seed_isolated_store(repo)
        from atlas import store  # noqa: PLC0415

        assert info["sites"] == 1
        assert info["active"] == {"books.toscrape.com": 1}
        assert store.active_version("books.toscrape.com") == 1
        assert store.active_version("untracked.example") is None
        assert list(paths["script_cache"].iterdir()) == []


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
    assert set(correct) == {"status", "result", "receipts", "nav_log", "network_urls"}
    assert correct["result"]["price_diff_gbp"] == 1.97
    correct_grade = grade_run(task, correct)
    assert correct_grade["passed"], correct_grade["reasons"]

    wrong = runner.triager_result_to_run(correct_duck_result(task, wrong=True))
    wrong_grade = grade_run(task, wrong)
    assert not wrong_grade["passed"]
    assert wrong_grade["false_accept"]


def test_summary_time_stats_and_difficulty_breakdown():
    assert runner.time_stats([1.0, 2.0, 3.0, 4.0]) == {"median": 2.5, "mean": 2.5, "p90": 4.0}
    rows = [
        {"tier": "small", "passed": True, "wall_s": 1.0, "model_calls": 1, "usd": 0.1},
        {"tier": "small", "passed": False, "wall_s": 2.0, "false_accept": True, "model_calls": 2, "usd": 0.2},
        {"tier": "medium", "passed": True, "wall_s": 3.0, "abstained": True, "model_calls": 3, "usd": 0.3},
        {"tier": "large", "passed": False, "wall_s": 4.0, "external": True, "model_calls": 4, "usd": 0.4},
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


def parse_args(tmp_path: Path, tasks: str, *, resume: bool = False):
    argv = [
        "--dry-run",
        "--tasks", tasks,
        "--out", str(tmp_path / "results.jsonl"),
        "--work", str(tmp_path / "work"),
        "--ledger", str(tmp_path / "ledger.json"),
    ]
    if resume:
        argv.append("--resume")
    return runner.parser().parse_args(argv)


def test_resume_skips_completed_tasks_and_summary_includes_prior_rows(tmp_path: Path, monkeypatch):
    monkeypatch.setattr(
        runner,
        "seed_isolated_store",
        lambda repo_root: {"sites": 0, "versions": 0, "active": {}, "source": "test"},
    )
    first = runner.run_evaluation(parse_args(tmp_path, "S1_books_price_diff"))
    assert first["rows_written_this_invocation"] == 1

    second = runner.run_evaluation(parse_args(tmp_path, "S1_books_price_diff,S3_the_internet_dues_sum", resume=True))
    assert second["rows_written_this_invocation"] == 1

    lines = (tmp_path / "results.jsonl").read_text(encoding="utf-8").splitlines()
    rows = [json.loads(line) for line in lines]
    assert len(rows) == 2
    assert [row["task_id"] for row in rows] == ["S1_books_price_diff", "S3_the_internet_dues_sum"]
    model_summary = second["models"]["gpt-6.1-sol"]
    assert model_summary["tasks_completed"] == 2
    assert model_summary["tasks_passed"] == 2
    assert model_summary["pass_rate"] == 1.0


def test_task_crash_is_recorded_and_the_run_continues(tmp_path: Path, monkeypatch):
    monkeypatch.setattr(
        runner,
        "seed_isolated_store",
        lambda repo_root: {"sites": 0, "versions": 0, "active": {}, "source": "test"},
    )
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
    rows = [json.loads(line) for line in (tmp_path / "results.jsonl").read_text(encoding="utf-8").splitlines()]
    assert len(rows) == 2
    assert rows[0]["passed"] is False
    assert "boom" in rows[0]["reason"]
    assert rows[1]["passed"] is True
    assert summary["models"]["gpt-6.1-sol"]["tasks_completed"] == 2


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
