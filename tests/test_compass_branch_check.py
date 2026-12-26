"""A saved-run comparison must not turn partial coverage or offsetting mistakes into a win."""
import json
import sys

import pytest

from benchmarks.actions_v1.dev import branch_check


def row(key, role, answer="blue", **extra):
    return dict(id=key, family="shop", role=role, expected="blue", arm="compass", status="verified",
                answer=answer, grade="correct", s=2, usd=0.01, calls=1, **extra)


def saved(path, rows):
    path.mkdir()
    (path / "rows.jsonl").write_text("".join(json.dumps(r) + "\n" for r in rows), encoding="utf-8")
    return path


def test_same_score_can_hide_regression(tmp_path, monkeypatch, capsys):
    tasks = [row("cold", "learn", None), row("warm", "exact")]
    base = saved(tmp_path / "base", tasks)
    candidate = saved(tmp_path / "candidate", [row("cold", "learn"), row("warm", "exact", "red")])
    panel = tmp_path / "tasks.json"
    panel.write_text(json.dumps({"dev": tasks}), encoding="utf-8")
    monkeypatch.setattr(branch_check, "TASKS", panel)
    monkeypatch.setattr(sys, "argv", ["branch_check", str(base), str(candidate), "--aggregate"])
    assert branch_check.main() == 1
    text = capsys.readouterr().out
    assert all(key not in text for key in ("cold", "warm", "shop", "blue", "red"))
    result = json.loads(text)
    assert result["gains"] == result["losses"] == result["new_wrong"] == 1
    assert result["first_visit"]["base"]["usd_per_correct"] is None
    assert result["repeats"]["candidate"]["wrong"] == 1


@pytest.mark.parametrize("ids", [[0], [0, 0, 1], [1, 0]])
def test_even_identical_runs_must_match_full_family_in_order(tmp_path, ids):
    tasks = [row("a", "learn"), row("b", "exact")]
    folder = saved(tmp_path / "partial", [tasks[i] for i in ids])
    with pytest.raises(ValueError):
        branch_check.compare(folder, folder, tasks)


def test_excluded_pair_still_counts_spend_and_wrong_answer(tmp_path):
    tasks = [row("a", "learn", None, failure_class="external"), row("b", "exact")]
    base = saved(tmp_path / "base", tasks)
    candidate = saved(tmp_path / "candidate", [row("a", "learn", "red"), tasks[1]])
    result = branch_check.compare(base, candidate, tasks)
    assert result["pairs"] == 1
    assert result["excluded"] == result["new_wrong"] == ["a"]
    assert result["all"]["candidate"]["usd"] == 0.01
    assert result["recorded_usd_including_exclusions"]["candidate"] == 0.02
