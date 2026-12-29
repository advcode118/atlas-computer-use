"""Offline tests for tools/goals.py canonical scoreboard and zero-spend hygiene ($0 spend)."""
from __future__ import annotations

import importlib.util
import json
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]


def _load_goals_module():
    spec = importlib.util.spec_from_file_location("root_tools_goals", ROOT / "tools" / "goals.py")
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


goals = _load_goals_module()


def test_goals_collect_scoreboard_validates_stored_sets_and_separates_coverage_precision() -> None:
    board = goals.collect_scoreboard()
    assert board["valid_set_count"] >= 8
    assert board["invalid_sets_excluded"] == {}
    # Raw parity check surfaces blind27's 4 unmatched Browser Use rows without altering the published pooled totals.
    assert "blind27" in board["partial_sets_warning"]
    assert board["partial_sets_warning"]["blind27"]["only_in_browser_use"] == 4
    assert board["set_validity"]["blind27"]["raw_completed"] is False

    all_m = board["all"]
    assert all_m["compass_right"] == 451
    assert all_m["browser_use_right"] == 474
    assert all_m["compass_wall_s_per_verified"] is not None
    assert all_m["browser_use_wall_s_per_verified"] is not None
    assert all_m["compass_usd_per_verified"] is not None
    assert all_m["compass_p90_s"] > 0
    assert all_m["baseline_successes_lost"] >= 0
    assert all_m["baseline_failures_recovered"] >= 0

    rep_m = board["repeats"]
    assert 0.0 <= rep_m["no_model_coverage_pct"] <= 100.0
    assert rep_m["no_model_precision_pct"] is not None
    assert rep_m["no_model_task_success_pct"] <= rep_m["no_model_coverage_pct"]


def test_goals_excludes_invalid_zero_call_set_from_aggregate(monkeypatch: pytest.MonkeyPatch) -> None:
    valid_c = {"id": "t1", "role": "exact", "arm": "compass", "status": "verified", "calls": 0, "reused": True, "s": 1.0, "usd": 0.0, "grade": "correct"}
    valid_b = {"id": "t1", "role": "exact", "arm": "browser_use", "status": "completed", "calls": 5, "steps": 4, "s": 10.0, "usd": 0.02, "grade": "correct"}
    bad_c = {"id": "t2", "role": "exact", "arm": "compass", "status": "verified", "calls": 1, "reused": False, "s": 2.0, "usd": 0.01, "grade": "correct"}
    bad_b = {"id": "t2", "role": "exact", "arm": "browser_use", "status": "unsure", "calls": 0, "steps": 0, "final_url": "about:blank", "s": 2.0, "usd": 0.0, "grade": "unsure"}

    fake_pairs = {
        ("blind90", "t1"): (valid_c, valid_b),
        ("blind91", "t2"): (bad_c, bad_b),
    }
    monkeypatch.setattr(goals, "task_pairs", lambda: fake_pairs)
    monkeypatch.setattr(goals, "agent_rows", lambda kind: {})

    board = goals.collect_scoreboard()
    assert board["valid_set_count"] == 1
    assert "blind91" in board["invalid_sets_excluded"]
    assert board["all"]["n"] == 1
    assert board["all"]["compass_right"] == 1
    assert board["all"]["browser_use_right"] == 1


def test_goals_cli_json_and_text_run_offline_without_api_keys() -> None:
    env = {"PATH": str(Path(sys.executable).parent), "OPENAI_API_KEY": "", "ANTHROPIC_API_KEY": "", "PYTHONUTF8": "1"}
    proc_json = subprocess.run(
        [sys.executable, str(ROOT / "tools" / "goals.py"), "--json"],
        cwd=str(ROOT),
        env=env,
        capture_output=True,
        text=True,
        timeout=30,
        check=True,
    )
    data = json.loads(proc_json.stdout)
    assert data["all"]["compass_right"] == 451
    assert data["all"]["browser_use_right"] == 474
    assert data["valid_set_count"] >= 8

    proc_txt = subprocess.run(
        [sys.executable, str(ROOT / "tools" / "goals.py")],
        cwd=str(ROOT),
        env=env,
        capture_output=True,
        text=True,
        timeout=30,
        check=True,
    )
    assert "Scoreboard (verified & tails)" in proc_txt.stdout
    assert "Repeats no-model coverage/prec" in proc_txt.stdout
