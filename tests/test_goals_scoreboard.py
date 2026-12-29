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


def test_goals_collect_scoreboard_validates_raw_sets_separates_eligible_and_agent_arms() -> None:
    """Round-1 Finding 4 & Round-2 Finding 4: missing-arm blind22 excluded, eligible vs inclusive separated, blind1 infra surfaced."""
    board = goals.collect_scoreboard()
    assert board["valid_set_count"] == 8
    assert "blind22" in board["invalid_sets_excluded"]
    assert "blind24" in board["partial_sets_warning"]
    assert "blind27" in board["partial_sets_warning"]
    assert board["partial_sets_warning"]["blind27"]["only_in_browser_use"] == 4
    assert board["set_validity"]["blind27"]["cap_stop_partial"] is True
    assert board["set_validity"]["blind27"]["raw_completed"] is False
    # Legacy stored sets without metadata.json are valid, NOT publishable.
    assert board["set_validity"]["blind26"]["valid"] is True
    assert board["set_validity"]["blind26"]["publishable"] is False

    # Historical inclusive pool matches docs/GOALS.md (451/474 = 95.1%, lost 26).
    all_m = board["all"]
    assert all_m["compass_right"] == 451
    assert all_m["browser_use_right"] == 474
    assert all_m["baseline_successes_lost"] == 26
    assert all_m["compass_wall_s_per_verified"] is not None
    assert all_m["browser_use_wall_s_per_verified"] is not None
    assert all_m["compass_usd_per_verified"] is not None
    assert all_m["compass_p90_s"] > 0

    # Preregistered eligible aggregate excludes the 13 external blocks (96.6%, lost 16).
    assert board["excluded_external_pairs"] == 13
    elig_m = board["registered_eligible_all"]
    assert elig_m["n"] == all_m["n"] - 13
    assert elig_m["relative_accuracy_pct"] == 96.6
    assert elig_m["baseline_successes_lost"] == 16

    rep_m = board["repeats"]
    assert 0.0 <= rep_m["no_model_coverage_pct"] <= 100.0
    assert rep_m["no_model_precision_pct"] is not None
    assert rep_m["no_model_task_success_pct"] <= rep_m["no_model_coverage_pct"]

    # G6 agent_v1 validation surfaces blind1's real PermissionError infrastructure failure.
    assert board["agent_valid_set_count"] == 4
    assert board["agent_infra_warnings"]["blind1"]["compass"] == 1
    assert board["agent_validity"]["blind1"]["publishable"] is False


def test_goals_rejects_conflicting_provenance_g6_duplicates_and_two_sided_cap_stop_drift(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Round-2 Findings 5 & 6 regression: goals.py enforces provenance, raw G6 duplicates, and strict one-sided cap stops."""
    # 1. Conflicting workload_hash on blind26 rejects blind26.
    real_actions = goals._raw_actions_sets()
    mutated_actions = {k: {**v, "meta": list(v["meta"]), "meta_errors": list(v["meta_errors"])} for k, v in real_actions.items()}
    mutated_actions["blind26"]["meta"] = [
        {"label": "c", "git_commit": "a" * 40, "working_tree_fingerprint": "f" * 64, "working_tree_dirty": False, "workload_hash": "w1", "grader_version": "g1"},
        {"label": "b", "git_commit": "a" * 40, "working_tree_fingerprint": "f" * 64, "working_tree_dirty": False, "workload_hash": "w2", "grader_version": "g1"},
    ]
    mutated_actions["blind26"]["dir_count"] = 2

    # 2. Mutating a matched ID in blind27 to create unmatched rows on BOTH sides fails even though blind27 is a cap-stop set!
    mutated_b27_c = [dict(r) for r in real_actions["blind27"]["compass"]]
    mutated_b27_c[0]["id"] = "unrelated_drifted_task_id"
    mutated_actions["blind27"]["compass"] = mutated_b27_c

    # 3. G6 duplicate row (0-turn followed by 4-turn duplicate) is preserved in raw list and rejected!
    fake_agent = {
        "blind1": {
            "compass": [
                {"id": "a1", "role": "exact", "server": "compass", "turns": 2, "s": 3.0, "usd": 0.01, "grade": "correct", "answer": "ok"},
            ],
            "playwright": [
                {"id": "a1", "role": "exact", "server": "playwright", "turns": 0, "s": 0.0, "usd": 0.0, "grade": "unsure", "answer": None},
                {"id": "a1", "role": "exact", "server": "playwright", "turns": 4, "s": 5.0, "usd": 0.02, "grade": "correct", "answer": "ok"},
            ],
            "meta": [],
            "meta_errors": [],
            "dir_count": 2,
        }
    }

    monkeypatch.setattr(goals, "_raw_actions_sets", lambda: mutated_actions)
    monkeypatch.setattr(goals, "_raw_agent_sets", lambda: fake_agent)

    board = goals.collect_scoreboard()
    assert "blind26" in board["invalid_sets_excluded"]
    assert any("workload_hash mismatch" in r for r in board["invalid_sets_excluded"]["blind26"])
    assert "blind27" in board["invalid_sets_excluded"]
    assert "blind1" in board["agent_invalid_sets_excluded"]
    assert any("duplicate" in r or "0 model calls" in r for r in board["agent_invalid_sets_excluded"]["blind1"])


def test_goals_handles_symmetric_truncation_missing_usd_and_removed_manual_mark_without_crashing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Round-3 Findings 1, 3, 4 regression: missing usd, null provenance, symmetric truncation, and removed manual-mark task all fail cleanly."""
    real_actions = goals._raw_actions_sets()
    mutated = {
        k: {
            "compass": [dict(r) for r in v["compass"]],
            "browser_use": [dict(r) for r in v["browser_use"]],
            "meta": list(v["meta"]),
            "meta_errors": list(v["meta_errors"]),
            "trunc_errors": list(v["trunc_errors"]),
            "dir_count": v["dir_count"],
        }
        for k, v in real_actions.items()
    }
    # 1. Remove `usd` from blind25 Compass -> excluded without KeyError.
    mutated["blind25"]["compass"][0].pop("usd", None)
    # 2. Symmetric truncation recorded against metadata on blind26 -> excluded.
    mutated["blind26"]["trunc_errors"].append("blind26_r1_compass: actual row count 59 != metadata completed_rows 60")
    # 3. Null workload_hash on blind23 -> excluded.
    mutated["blind23"]["meta"] = [
        {"label": "c", "git_commit": "a" * 40, "working_tree_fingerprint": "f" * 64, "working_tree_dirty": False, "workload_hash": "w1", "grader_version": "g1"},
        {"label": "b", "git_commit": "a" * 40, "working_tree_fingerprint": "f" * 64, "working_tree_dirty": False, "workload_hash": None, "grader_version": None},
    ]
    mutated["blind23"]["dir_count"] = 2
    # 4. Remove a manually marked task from blind20 on BOTH arms -> excluded without KeyError crash!
    hand_entries = json.loads((ROOT / "benchmarks" / "actions_v1" / "results" / "read_by_hand.json").read_text(encoding="utf-8"))
    b20_hand_id = next(x["id"] for x in hand_entries if x["set"] == "blind20")
    mutated["blind20"]["compass"] = [r for r in mutated["blind20"]["compass"] if r["id"] != b20_hand_id]
    mutated["blind20"]["browser_use"] = [r for r in mutated["blind20"]["browser_use"] if r["id"] != b20_hand_id]

    # Mutation 5 (Round-4 Finding 2): conflicting model_calls=5 & calls=0 on blind24 -> excluded (cannot inflate G5).
    for r in mutated["blind24"]["compass"]:
        r["model_calls"] = 5
        r["calls"] = 0

    # Mutation 6 (Round-4 Finding 3a): removing all Compass `answer` keys on blind21 -> excluded.
    for r in mutated["blind21"]["compass"]:
        r.pop("answer", None)

    # Mutation 7 (Round-4 Finding 3b): removing all baseline `grade` keys on blind19 -> excluded.
    for r in mutated["blind19"]["browser_use"]:
        r.pop("grade", None)

    # Mutation 8 (Round-5 P0): uppercasing baseline `grade` ("CORRECT") on blind27 -> excluded.
    for r in mutated["blind27"]["browser_use"]:
        if isinstance(r.get("grade"), str):
            r["grade"] = r["grade"].upper()

    monkeypatch.setattr(goals, "_raw_actions_sets", lambda: mutated)
    board = goals.collect_scoreboard()
    assert "blind25" in board["invalid_sets_excluded"]
    assert "blind26" in board["invalid_sets_excluded"]
    assert "blind23" in board["invalid_sets_excluded"]
    assert "blind20" in board["invalid_sets_excluded"]
    assert "blind24" in board["invalid_sets_excluded"]
    assert "blind21" in board["invalid_sets_excluded"]
    assert "blind19" in board["invalid_sets_excluded"]
    assert "blind27" in board["invalid_sets_excluded"]
    assert any("read_by_hand" in r for r in board["invalid_sets_excluded"]["blind20"])


def test_goals_excludes_invalid_sets_and_handles_zero_call_g6_and_zero_valid_sets(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """Invalid G6 baseline never causes ZeroDivisionError; 0 valid sets never crashes."""
    valid_c = {"id": "t1", "role": "exact", "arm": "compass", "status": "verified", "calls": 0, "reused": True, "s": 1.0, "usd": 0.0, "answer": "ok", "grade": "correct"}
    valid_b = {"id": "t1", "role": "exact", "arm": "browser_use", "status": "completed", "calls": 5, "steps": 4, "s": 10.0, "usd": 0.02, "answer": "ok", "grade": "correct"}
    bad_c = {"id": "t2", "role": "exact", "arm": "compass", "status": "verified", "calls": 1, "reused": False, "s": 2.0, "usd": 0.01, "answer": "ok", "grade": "correct"}
    bad_b = {"id": "t2", "role": "exact", "arm": "browser_use", "status": "unsure", "calls": 0, "steps": 0, "final_url": "about:blank", "s": 2.0, "usd": 0.0, "answer": None, "grade": "unsure"}

    fake_agent = {
        "blind1": {
            "compass": [{"id": "a1", "role": "exact", "server": "compass", "turns": 2, "s": 3.0, "usd": 0.01, "grade": "correct", "answer": "ok"}],
            "playwright": [{"id": "a1", "role": "exact", "server": "playwright", "turns": 0, "s": 0.0, "usd": 0.0, "grade": "unsure", "answer": None}],
            "meta": [],
            "meta_errors": [],
            "dir_count": 2,
        }
    }

    monkeypatch.setattr(goals, "_raw_actions_sets", lambda: {})
    monkeypatch.setattr(goals, "_raw_agent_sets", lambda: fake_agent)
    monkeypatch.setattr(goals, "task_pairs", lambda: {("blind90", "t1"): (valid_c, valid_b), ("blind91", "t2"): (bad_c, bad_b)})

    board = goals.collect_scoreboard()
    assert board["valid_set_count"] == 1
    assert "blind91" in board["invalid_sets_excluded"]
    assert board["agent_valid_set_count"] == 0
    assert "blind1" in board["agent_invalid_sets_excluded"]

    # Zero valid sets across BOTH G1-G5 and G6 must not crash in either text or JSON mode.
    monkeypatch.setattr(goals, "task_pairs", lambda: {("blind91", "t2"): (bad_c, bad_b)})
    goals.main([])
    txt_out = capsys.readouterr().out
    assert "No valid paired blind sets available." in txt_out
    goals.main(["--json"])
    json_out = json.loads(capsys.readouterr().out)
    assert json_out["valid_set_count"] == 0
    assert json_out["agent_valid_set_count"] == 0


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
    assert data["registered_eligible_all"]["relative_accuracy_pct"] == 96.6
    assert data["valid_set_count"] == 8
    assert "blind22" in data["invalid_sets_excluded"]

    proc_txt = subprocess.run(
        [sys.executable, str(ROOT / "tools" / "goals.py")],
        cwd=str(ROOT),
        env=env,
        capture_output=True,
        text=True,
        timeout=30,
        check=True,
    )
    assert "G1 registered eligible" in proc_txt.stdout
    assert "Scoreboard (registered eligible)" in proc_txt.stdout
    assert "Repeats no-model coverage/prec" in proc_txt.stdout
    assert "Agent infra warnings: blind1" in proc_txt.stdout
