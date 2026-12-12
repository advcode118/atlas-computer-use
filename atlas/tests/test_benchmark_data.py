"""Offline checks for benchmark CSV aggregation over eval result JSONL files."""
import json

from eval import benchmark_data


def test_benchmark_data_excludes_bookkeeping_from_pass_counts_but_includes_spend(tmp_path, monkeypatch):
    """A batch_match_spend row has correct=None: it must never enter pass/fail aggregation or raise TypeError,
    while its real batch-match spend remains in the phase's cost numerator."""
    res = tmp_path / "results"
    res.mkdir()
    out = tmp_path / "benchmark"
    monkeypatch.setattr(benchmark_data, "RES", res)
    monkeypatch.setattr(benchmark_data, "OUT", out)

    task = {"phase": "A", "task_id": "t1", "kind": "nav", "model": "gpt-6.1-sol", "path": "write",
            "verified": True, "correct": True, "false_accept": False, "answer": "x", "llm_calls": 2,
            "usd": 0.010, "latency_s": 4.0, "timing_s": {}}
    book = {"phase": "A", "task_id": "t1__batch_match_spend__b0", "parent_task_id": "t1", "kind": "nav",
            "model": "gpt-6.1-sol", "path": "none", "verified": False, "correct": None, "false_accept": False,
            "answer": None, "llm_calls": 1, "usd": 0.002, "latency_s": 0.1,
            "record_type": "batch_match_spend", "bookkeeping": "batch_match_spend"}
    other_book = {**book, "task_id": "t2__batch_match_spend__b1", "parent_task_id": "t2"}
    baseline = {"phase": "baseline", "task_id": "t1", "kind": "nav", "model": "gpt-6.1-sol", "correct": True,
                "answer": "x", "llm_calls": 3, "usd": 0.02, "latency_s": 8.0}
    (res / "dev3_baseline.jsonl").write_text(json.dumps(baseline) + "\n", encoding="utf-8")
    (res / "dev3_shape_gpt-6.1-sol.jsonl").write_text(
        json.dumps(task) + "\n" + json.dumps(book) + "\n" + json.dumps(other_book) + "\n", encoding="utf-8")
    (res / "dev3_maps.jsonl").write_text(
        json.dumps({"site": "example.com", "cost_usd": 0, "wall_s": 1, "pages": 1}) + "\n", encoding="utf-8")

    benchmark_data.main([])

    arms = json.loads((out / "arms.json").read_text(encoding="utf-8"))["rows"]
    atlas_a = next(r for r in arms if r["id"] == "atlas_A")
    assert atlas_a["n"] == 1 and atlas_a["passed"] == 1 and atlas_a["pass_pct"] == 100.0
    assert atlas_a["usd_per_task"] == 0.014 and atlas_a["calls_per_task"] == 4
    matched = next(r for r in arms if r["id"] == "atlas_A_matched")
    assert matched["n"] == 1 and matched["usd_per_task"] == 0.012 and matched["calls_per_task"] == 3
    kinds = json.loads((out / "kinds.json").read_text(encoding="utf-8"))["rows"]
    assert sum(r["n"] for r in kinds if r["arm"] == "atlas_A") == 1
    nav = next(r for r in kinds if r["arm"] == "atlas_A" and r["kind"] == "nav")
    assert nav["n"] == 1 and nav["passed"] == 1


def test_benchmark_data_bookkeeping_only_export_has_no_index_error(tmp_path, monkeypatch):
    """A run with zero graded task rows still exports empty task/step tables cleanly."""
    res = tmp_path / "results"
    res.mkdir()
    out = tmp_path / "benchmark"
    monkeypatch.setattr(benchmark_data, "RES", res)
    monkeypatch.setattr(benchmark_data, "OUT", out)
    book = {"phase": "A", "task_id": "t1__batch_match_spend__b0", "parent_task_id": "t1", "kind": "nav",
            "model": "gpt-6.1-sol", "path": "none", "verified": False, "correct": None, "false_accept": False,
            "answer": None, "llm_calls": 1, "usd": 0.002, "latency_s": 0.1,
            "record_type": "batch_match_spend", "bookkeeping": "batch_match_spend"}
    (res / "dev3_shape_gpt-6.1-sol.jsonl").write_text(json.dumps(book) + "\n", encoding="utf-8")
    (res / "dev3_maps.jsonl").write_text(
        json.dumps({"site": "example.com", "cost_usd": 0, "wall_s": 1, "pages": 1}) + "\n", encoding="utf-8")

    benchmark_data.main([])

    assert json.loads((out / "tasks.json").read_text(encoding="utf-8"))["rows"] == []
    assert json.loads((out / "steps.json").read_text(encoding="utf-8"))["rows"] == []
    assert (out / "tasks.csv").read_text(encoding="utf-8").startswith("task_id,")
    assert (out / "steps.csv").read_text(encoding="utf-8").startswith("phase,")


def test_benchmark_data_treats_unmarked_correct_none_as_bookkeeping():
    assert benchmark_data.is_bookkeeping({"correct": None, "usd": 0.002})
    assert benchmark_data.is_bookkeeping({"correct": True, "record_type": "batch_match_spend"})
    assert not benchmark_data.is_bookkeeping({"correct": False})
