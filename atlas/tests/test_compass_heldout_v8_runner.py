"""Offline checks for the v8 baseline runner and the pre-registered scorecard (no network, no model calls)."""
from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path

import pytest

V8 = Path(__file__).resolve().parents[1] / "eval" / "compass_heldout_v8"


def _load(name):
    spec = importlib.util.spec_from_file_location(f"hv8_{name}", V8 / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


score = _load("score")


def _row(kind="pass", wall=10.0, usd=0.02):
    return {"passed": kind == "pass", "false_accept": kind == "wrong",
            "status": "abstained" if kind == "abstained" else "completed", "wall_s": wall, "usd": usd}


def _arm(cold, warm):
    return {i: {str(n): row for n, row in enumerate(rows)} for i, rows in enumerate((cold, warm))}


def test_outcomes_keep_abstentions_apart_from_wrong_and_unproven_answers():
    assert [score.outcome(_row(k)) for k in ("pass", "wrong", "abstained", "other")] == [
        "pass", "wrong", "abstained", "right_but_required_page_not_proven"]


def test_cold_win_needs_a_clear_paired_lead_and_no_more_wrong_answers():
    p, a, w = _row(), _row("abstained"), _row("wrong")
    warm = [p] * 8
    assert score.verdicts(_arm([p] * 6 + [a] * 2, warm), _arm([a] * 8, warm))["cold"]["compass_wins"]
    assert not score.verdicts(_arm([p] * 5 + [a] * 3, warm), _arm([a] * 8, warm))["cold"]["compass_wins"]
    assert not score.verdicts(_arm([p] * 6 + [w] * 2, warm), _arm([a] * 8, warm))["cold"]["compass_wins"]
    assert not score.verdicts(_arm([a] * 8, warm), _arm([p] * 6 + [a] * 2, warm))["cold"]["compass_wins"]


@pytest.mark.parametrize("warm, wins", [
    ([_row(wall=2, usd=0.001)] * 4, True),
    ([_row(wall=9, usd=0.001)] * 4, False),  # not clearly faster
    ([_row(wall=2, usd=0.019)] * 4, False),  # not clearly cheaper
    ([_row("wrong", wall=2, usd=0.001)] + [_row(wall=2, usd=0.001)] * 3, False),
    ([_row(wall=2, usd=0.001)] * 3 + [_row(wall=100, usd=0.001)], False),  # fast median, slow mean
])
def test_warm_win_needs_clearly_faster_and_cheaper_without_more_wrong_answers(warm, wins):
    assert score.verdicts(_arm([_row()] * 4, warm), _arm([_row()] * 4, [_row()] * 4))["warm"]["compass_wins"] is wins


def test_incomplete_pass_gives_no_verdict(tmp_path):
    out = tmp_path / "arm.jsonl"
    out.write_text(json.dumps({"task_id": "a", "pass_index": 0, **_row()}) + "\n", encoding="utf-8")
    with pytest.raises(SystemExit, match="pass 1 is incomplete"):
        score.load(str(out), ["a"])


def test_run_with_another_model_is_void(tmp_path):
    ledger = tmp_path / "ledger.json"
    ledger.write_text(json.dumps({"calls": [{"model": "gpt-6.1-sol"}, {"model": "gpt-6-luna"}]}), encoding="utf-8")
    with pytest.raises(SystemExit, match="void"):
        score.main(["c", "p", str(ledger)])


def test_baseline_runs_cold_then_repeat_charges_crashes_and_may_decline(tmp_path, monkeypatch):
    runner = _load("run_baselines")
    tasks = [{"id": "A", "tier": "small", "goal": "a"}, {"id": "B", "tier": "small", "goal": "b"}]
    monkeypatch.setattr(runner, "_load_locked_suite_and_grader", lambda: (
        {"tasks": tasks}, lambda task, ro: {"passed": ro["status"] == "completed", "false_accept": False}))
    monkeypatch.setattr(runner, "_load_openai_key", lambda: "test")
    monkeypatch.setattr(runner, "OpenAIClient", lambda **_kw: object())
    order = []

    async def fake(task, _client, spend, **_kw):
        order.append(task["id"])
        spend.record("playwright_mcp", task["id"], "gpt-6.1-sol", {"input_tokens": 1000, "output_tokens": 100})
        if task["id"] == "B":
            raise RuntimeError("browser died")
        return runner._build_run_output(task, final_text_reply='{"x": 1}', visited_urls=[], page_text="",
                                        requests_log=[], submitted_write=False), 0.0, 1

    monkeypatch.setattr(runner, "run_playwright_mcp_task", fake)
    out = tmp_path / "pmcp.jsonl"
    monkeypatch.setattr(sys, "argv", ["run", "--out", str(out), "--ledger", str(tmp_path / "l.json"), "--repeat", "1"])
    assert runner.main() == 0
    rows = [json.loads(line) for line in out.read_text(encoding="utf-8").splitlines()]
    assert order == ["A", "B", "A", "B"]
    assert [(r["task_id"], r["pass_index"], r["status"]) for r in rows] == [
        ("A", 0, "completed"), ("B", 0, "abstained"), ("A", 1, "completed"), ("B", 1, "abstained")]
    assert all(r["usd"] > 0 and r["llm_calls"] == 1 for r in rows)
    assert runner._detect_status(tasks[0], "CANNOT_ANSWER: page is empty", False)[0] == "abstained"


def test_picker_keeps_only_tasks_a_second_solver_got_right_from_the_wording():
    pick, runner = _load("pick"), _load("run_baselines")
    grade = pick._load("hv8_t_overlay", V8 / "heldout_grader.py").make_grade_run(
        pick._load("hv8_t_frozen", V8.parent / "compass" / "triager_grader.py").grade_run)
    task = {"id": "S01", "tier": "small", "goal": "Return JSON keys: n.", "expected_status": "completed",
            "sites": ["a.example"], "required_hosts": ["a.example"], "min_distinct_urls": 1,
            "required_url_patterns": [r"^a\.example/x$"], "evidence_tokens": ["Total"],
            "checks": {"n": {"type": "int_exact", "value": 7}}}
    good = {"result": {"n": 7}, "visited_urls": ["https://a.example/x"]}
    build = runner._build_run_output
    assert pick.qualifies(task, good, grade, build)
    assert not pick.qualifies(task, {**good, "ambiguous": True}, grade, build)
    assert not pick.qualifies(task, {**good, "result": {"n": 8}}, grade, build)
    assert not pick.qualifies(task, {**good, "visited_urls": ["https://a.example/y"]}, grade, build)
    assert not pick.qualifies(task, None, grade, build)
    with pytest.raises(SystemExit, match="not enough"):
        pick.pick([task], {"S01": good}, grade, build)
