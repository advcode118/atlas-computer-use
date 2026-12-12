"""Offline tests for the reusable Compass shadow-mode harness."""
from __future__ import annotations

import asyncio
import importlib.util
import json
import os
import subprocess
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
MODULE_PATH = ROOT / "tools" / "compass_shadow.py"
MODULE_SPEC = importlib.util.spec_from_file_location("compass_shadow_under_test", MODULE_PATH)
assert MODULE_SPEC is not None and MODULE_SPEC.loader is not None
compass_shadow = importlib.util.module_from_spec(MODULE_SPEC)
sys.modules[MODULE_SPEC.name] = compass_shadow
MODULE_SPEC.loader.exec_module(compass_shadow)

from compass_shadow_under_test import (  # noqa: E402
    AGREEMENT,
    BOTH_ABSTAINED,
    COMPASS_ABSTAINED,
    COMPASS_ERROR,
    DISAGREEMENT,
    INVALID_NORMAL,
    INVALID_PAIR,
    MISSING_COMPASS,
    MISSING_NORMAL,
    NORMAL_ABSTAINED,
    AgentObservation,
    ShadowHarness,
    ShadowInputError,
    compare_jsonl,
    write_records_jsonl,
)


def run(coro):
    return asyncio.run(coro)


def result(answer, **extra):
    return {"status": "completed", "result": answer, **extra}


def test_agents_run_concurrently_and_invoke_returns_the_exact_normal_object():
    normal_object = result("same private answer", cost_usd=0.01)

    async def scenario():
        normal_started = asyncio.Event()
        compass_started = asyncio.Event()

        async def normal(task):
            assert task == {"opaque": "payload"}
            normal_started.set()
            await asyncio.wait_for(compass_started.wait(), timeout=1.0)
            await asyncio.sleep(0.03)
            return normal_object

        async def compass(task):
            assert task == {"opaque": "payload"}
            compass_started.set()
            await asyncio.wait_for(normal_started.wait(), timeout=1.0)
            await asyncio.sleep(0.03)
            return result("same private answer", cost_usd=0.02)

        harness = ShadowHarness(normal, compass)
        started = time.perf_counter()
        returned = await harness.invoke("case-001", {"opaque": "payload"})
        elapsed = time.perf_counter() - started
        await harness.flush()
        return returned, elapsed, harness.records[0]

    returned, elapsed, record = run(scenario())
    assert returned is normal_object
    assert elapsed < 0.21
    assert record["relationship"] == AGREEMENT
    assert record["wall_latency_s"] < 0.21
    assert record["normal"]["latency_s"] > 0
    assert record["compass"]["latency_s"] > 0


@pytest.mark.parametrize("blocked", ["compass", "judge"])
def test_normal_return_does_not_depend_on_shadow_or_judge(blocked):
    async def scenario():
        release = asyncio.Event()
        normal_result = result({"value": "correct"})
        original_task = {"row": ["first"]}

        async def compass(task):
            task["row"].clear()
            if blocked == "compass":
                await release.wait()
            return result("wrong")

        async def judge(pair):
            await release.wait()
            assert pair.task == {"row": ["first"]}
            assert pair.normal_answer == {"value": "correct"}
            return "normal"

        harness = ShadowHarness(lambda task: normal_result, compass, judge=judge)
        returned = await asyncio.wait_for(harness.invoke("case-bg", original_task), 1)
        assert returned is normal_result
        assert original_task == {"row": ["first"]}
        assert not harness.records
        returned["result"].clear()
        release.set()
        await harness.flush()
        assert harness.records[0]["judge"]["who_was_right"] == "normal"

    run(scenario())


@pytest.mark.parametrize("blocked", ["compass", "judge"])
def test_flush_bounds_slow_shadow_work_and_records_unknowns(blocked):
    async def scenario():
        async def slow(_):
            await asyncio.Event().wait()

        async def answer(_):
            return result("other")

        harness = ShadowHarness(lambda _: result("normal"), slow if blocked == "compass" else answer,
                                judge=slow, timeout_s=0.05)
        assert await harness.invoke("case-timeout") == result("normal")
        await asyncio.wait_for(harness.flush(), 1)
        record = harness.records[0]
        assert record[blocked]["error_type"] == "TimeoutError"
        if blocked == "judge":
            assert record["judge"]["who_was_right"] == "unknown"
        else:
            assert record["relationship"] == COMPASS_ERROR
            assert record["compass"]["cost_usd"] is None

    run(scenario())


def test_sync_comparator_does_not_delay_normal_calls_or_flush():
    async def scenario():
        loop = asyncio.get_running_loop()
        started = asyncio.Event()
        release, finished = threading.Event(), threading.Event()

        def compare(left, right):
            if left == "first":
                loop.call_soon_threadsafe(started.set)
                release.wait(2)
                finished.set()
            return left == right

        harness = ShadowHarness(result, result, answer_equivalence=compare, timeout_s=0.1)
        try:
            await harness.invoke("first", "first")
            await asyncio.wait_for(started.wait(), 1)
            assert await asyncio.wait_for(harness.invoke("second", "second"), 1) == result("second")
            await asyncio.wait_for(harness.flush(), 1)
            assert not finished.is_set()
            assert {r["case_id"]: r["relationship"] for r in harness.records} == {
                "first": INVALID_PAIR, "second": AGREEMENT,
            }
        finally:
            release.set()

    run(scenario())


def test_cancelled_comparator_records_invalid_pair_without_judging(tmp_path):
    def cancelled(left, right):
        raise asyncio.CancelledError

    def unexpected_judge(_):
        pytest.fail("a failed comparison cannot be judged")

    async def scenario():
        harness = ShadowHarness(result, result, answer_equivalence=cancelled, judge=unexpected_judge)
        assert await harness.invoke("case", "answer") == result("answer")
        await harness.flush()
        record, = harness.records
        assert record["relationship"] == INVALID_PAIR
        assert record["answers_agree"] is None and record["behavior_agrees"] is None
        path = tmp_path / "rows.jsonl"
        write_jsonl(path, [{"case_id": "case", "answer": "answer"}])
        report = await compare_jsonl(path, path, answer_equivalence=cancelled, judge=unexpected_judge)
        assert report["pairs"]["total"] == report["pairs"]["invalid"] == 1
        assert report["pairs"]["valid"] == report["pairs"]["comparable"] == 0
        assert report["pair_details"][0]["rejected"]["reason"]["pair"] == "comparison_failed"

    run(scenario())


def test_timed_out_sync_shadow_cannot_starve_next_normal_call():
    async def scenario():
        asyncio.get_running_loop().set_default_executor(ThreadPoolExecutor(max_workers=1))
        release = threading.Event()
        started = threading.Event()

        def compass(task):
            if task == 1:
                started.set()
                release.wait(5)
            return result(task)

        harness = ShadowHarness(result, compass, timeout_s=0.1)
        try:
            assert await harness.invoke("first", 1) == result(1)
            await harness.flush()
            assert started.is_set()
            assert harness.records[0]["compass"]["error_type"] == "TimeoutError"
            assert await asyncio.wait_for(harness.invoke("second", 2), 1) == result(2)
        finally:
            release.set()
            await harness.flush()

    run(scenario())


@pytest.mark.parametrize("source", ["compass", "normal_adapter", "compass_adapter", "judge"])
def test_callback_cancellation_preserves_one_record(source):
    async def scenario():
        async def cancelled(_):
            if source == "compass":
                asyncio.current_task().cancel()
                await asyncio.sleep(0)
            future = asyncio.get_running_loop().create_future()
            future.cancel()
            await future

        compass = cancelled if source == "compass" else lambda _: result("other")
        options = {} if source == "compass" else {source: cancelled}
        harness = ShadowHarness(lambda _: result("normal"), compass, **options)
        assert await harness.invoke("cancelled") == result("normal")
        await harness.flush()
        record, = harness.records
        side = source.removesuffix("_adapter")
        assert record[side]["status"] == "error"
        assert record[side]["error_type"] == "ShadowCallbackCancelled"

    run(scenario())


def test_cancelling_normal_call_still_propagates_and_stops_shadow():
    async def scenario():
        started, stopped = asyncio.Event(), asyncio.Event()

        async def compass(_):
            started.set()
            try:
                await asyncio.Event().wait()
            finally:
                stopped.set()

        async def normal(_):
            await asyncio.Event().wait()

        harness = ShadowHarness(normal, compass)
        call = asyncio.create_task(harness.invoke("cancel-call"))
        await asyncio.wait_for(started.wait(), 1)
        call.cancel()
        with pytest.raises(asyncio.CancelledError):
            await call
        await asyncio.wait_for(stopped.wait(), 1)

    run(scenario())


def test_compass_failure_is_recorded_and_never_changes_the_normal_result():
    normal_object = result("normal value")

    async def scenario():
        async def normal(task):
            return normal_object

        def compass(task):
            raise RuntimeError("compass secret failure detail")

        harness = ShadowHarness(normal, compass)
        returned = await harness.invoke("case-compass-fails", "task")
        await harness.flush()
        return returned, harness.records[0]

    returned, record = run(scenario())
    assert returned is normal_object
    assert record["relationship"] == COMPASS_ERROR
    assert record["compass"]["status"] == "error"
    assert record["compass"]["error_type"] == "RuntimeError"
    assert record["compass"]["cost_usd"] is None
    assert record["compass"]["cost_status"] == "unknown"
    serialized = json.dumps(record)
    assert "compass secret failure detail" not in serialized
    assert "normal value" not in serialized


def test_failing_adapter_is_background_only_and_cannot_mutate_normal_answer():
    async def scenario():
        release = asyncio.Event()
        original = result("unchanged")

        async def bad_adapter(data):
            data.clear()
            await release.wait()
            raise ValueError("private failure")

        harness = ShadowHarness(lambda _: original, lambda _: result("other"), normal_adapter=bad_adapter)
        assert await asyncio.wait_for(harness.invoke("case-adapter"), 1) is original
        release.set()
        await harness.flush()
        assert original == result("unchanged")
        assert harness.records[0]["relationship"] == "normal_error"
        assert "private failure" not in json.dumps(harness.records)

    run(scenario())


def test_normal_exception_is_rerecorded_and_reraised_as_the_same_exception():
    normal_error = RuntimeError("normal failed")

    async def scenario():
        def normal(task):
            raise normal_error

        def compass(task):
            return result("compass value")

        harness = ShadowHarness(normal, compass)
        with pytest.raises(RuntimeError) as caught:
            await harness.invoke("case-normal-fails", "task")
        await harness.flush()
        return caught.value, harness.records[0]

    raised, record = run(scenario())
    assert raised is normal_error
    assert record["normal"]["status"] == "error"
    assert record["normal"]["error_type"] == "RuntimeError"
    assert record["compass"]["status"] == "answered"
    assert record["relationship"] == "normal_error"


@pytest.mark.parametrize(
    ("normal_row", "compass_row", "expected", "judge_expected"),
    [
        (result("  Alpha\nanswer"), result("Alpha answer"), AGREEMENT, False),
        (result("2 MW"), result("2 mW"), DISAGREEMENT, True),
        (result(True), result(1), DISAGREEMENT, True),
        (result("normal answer"), {"status": "unsure"}, COMPASS_ABSTAINED, True),
        (result("normal answer"), {"status": "answer"}, COMPASS_ERROR, False),
        (result("normal answer"), result("compass answer"), DISAGREEMENT, True),
        ({"status": "abstained"}, result("compass answer"), NORMAL_ABSTAINED, True),
        (result("normal answer"), {"status": "abstained"}, COMPASS_ABSTAINED, True),
        ({"status": "abstained"}, {"status": "abstained"}, BOTH_ABSTAINED, False),
        ({"status": "error"}, result("compass answer"), "normal_error", False),
        (result("normal answer"), {"status": "error"}, COMPASS_ERROR, False),
        ({"status": "error"}, {"status": "error"}, "both_errors", False),
    ],
)
def test_relationship_matrix_and_when_the_judge_is_called(normal_row, compass_row, expected, judge_expected):
    async def scenario():
        judge_inputs = []

        def normal(task):
            return normal_row

        def compass(task):
            return compass_row

        def judge(judge_input):
            judge_inputs.append(judge_input)
            return "compass"

        harness = ShadowHarness(normal, compass, judge=judge)
        await harness.evaluate("case-relationship", "task")
        return harness.records[0], judge_inputs

    record, judge_inputs = run(scenario())
    assert record["relationship"] == expected
    assert bool(judge_inputs) is judge_expected
    if judge_expected:
        assert record["judge"]["status"] == "ok"
        assert record["judge"]["who_was_right"] == "compass"
    else:
        assert record["judge"]["status"] == "not_applicable"


def test_judge_receives_raw_values_only_in_memory_and_record_stays_sanitized():
    captured = []
    task_payload = {"question": "personal task text"}

    async def scenario():
        def normal(task):
            return result("normal raw answer")

        def compass(task):
            return result("compass raw answer")

        def judge(judge_input):
            captured.append(judge_input)
            return {"who_was_right": "neither", "rationale": "sensitive rationale"}

        harness = ShadowHarness(normal, compass, judge=judge)
        await harness.evaluate("case-judge", task_payload)
        return harness.records[0]

    record = run(scenario())
    assert len(captured) == 1
    judge_input = captured[0]
    assert judge_input.task == task_payload
    assert judge_input.task is not task_payload
    assert judge_input.normal_answer == "normal raw answer"
    assert judge_input.compass_answer == "compass raw answer"
    serialized = json.dumps(record)
    assert record["judge"]["who_was_right"] == "neither"
    assert "sensitive rationale" not in serialized
    assert "normal raw answer" not in serialized
    assert "compass raw answer" not in serialized
    assert "personal task text" not in serialized


@pytest.mark.parametrize("verdict", ["normal", "compass", "both", "neither", "unknown"])
def test_every_valid_independent_judge_verdict_is_recorded(verdict):
    async def scenario():
        harness = ShadowHarness(
            lambda task: result("left"),
            lambda task: result("right"),
            judge=lambda judge_input: verdict,
        )
        await harness.evaluate("case-verdict", "task")
        return harness.records[0]

    record = run(scenario())
    assert record["judge"]["status"] == "ok"
    assert record["judge"]["who_was_right"] == verdict


def test_invalid_or_failing_judge_does_not_change_the_normal_result():
    async def scenario():
        def judge(judge_input):
            raise LookupError("judge private failure")

        harness = ShadowHarness(lambda task: result("left"), lambda task: result("right"), judge=judge)
        returned = await harness.invoke("case-judge-error", "task")
        invalid_harness = ShadowHarness(
            lambda task: result("left"),
            lambda task: result("right"),
            judge=lambda judge_input: "definitely-not-a-verdict",
        )
        invalid_returned = await invalid_harness.invoke("case-judge-invalid", "task")
        await asyncio.gather(harness.flush(), invalid_harness.flush())
        return returned, harness.records[0], invalid_returned, invalid_harness.records[0]

    returned, record, invalid_returned, invalid_record = run(scenario())
    assert returned == result("left")
    assert invalid_returned == result("left")
    assert record["judge"]["status"] == "error"
    assert record["judge"]["who_was_right"] == "unknown"
    assert record["judge"]["error_type"] == "LookupError"
    assert invalid_record["judge"]["status"] == "invalid"
    assert invalid_record["judge"]["who_was_right"] == "unknown"


def test_missing_costs_stay_unknown_and_compass_unknown_calls_make_cost_partial():
    class CompassLike:
        status = "completed"
        result = "same"
        planner_usd = 0.1
        leaf_usd = 0.2
        usd_unknown_calls = 1

        @property
        def usd(self):
            return self.planner_usd + self.leaf_usd

    async def scenario():
        harness = ShadowHarness(
            lambda task: result("same", cost_usd=0.25, tokens=7, latency_s=2.0),
            lambda task: CompassLike(),
        )
        await harness.evaluate("case-cost", "task")
        return harness.records[0]

    record = run(scenario())
    assert record["normal"]["cost_usd"] == 0.25
    assert record["normal"]["cost_status"] == "known"
    assert record["normal"]["tokens"] == 7
    assert record["normal"]["reported_latency_s"] == 2.0
    assert record["compass"]["cost_usd"] == pytest.approx(0.3)
    assert record["compass"]["cost_status"] == "partial"
    assert record["compass"]["tokens"] is None

    async def missing_cost_scenario():
        harness = ShadowHarness(lambda task: result("same"), lambda task: result("same"))
        await harness.evaluate("case-cost-missing", "task")
        return harness.records[0]

    missing_record = run(missing_cost_scenario())
    assert missing_record["normal"]["cost_usd"] is None
    assert missing_record["normal"]["cost_status"] == "unknown"
    assert missing_record["compass"]["cost_usd"] is None
    assert missing_record["compass"]["cost_status"] == "unknown"


def test_explicit_observation_adapter_controls_answer_and_cost_interpretation():
    def normal_adapter(raw):
        return AgentObservation(status="answered", answer=raw["value"], cost_usd=0.125, cost_status="known")

    async def scenario():
        harness = ShadowHarness(
            lambda task: {"value": "same", "unrelated": "not the answer"},
            lambda task: {"status": "completed", "result": "same"},
            normal_adapter=normal_adapter,
        )
        await harness.evaluate("case-adapter", "task")
        return harness.records[0]

    record = run(scenario())
    assert record["relationship"] == AGREEMENT
    assert record["normal"]["cost_usd"] == 0.125
    assert "not the answer" not in json.dumps(record)


def test_default_records_are_privacy_preserving_and_writeable_jsonl(tmp_path: Path):
    secret_task = "personal question that must not be logged"
    secret_answer = "raw answer that must not be logged"

    async def scenario():
        harness = ShadowHarness(lambda task: result(secret_answer), lambda task: result(secret_answer))
        await harness.evaluate("case-private", secret_task)
        return harness.records

    records = run(scenario())
    serialized = json.dumps(records, ensure_ascii=False)
    assert secret_task not in serialized
    assert secret_answer not in serialized
    output = tmp_path / "records.jsonl"
    write_records_jsonl(records, output)
    written = output.read_text(encoding="utf-8")
    assert secret_answer not in written
    assert json.loads(written.splitlines()[0])["case_id"] == "case-private"


@pytest.mark.parametrize("bad_case_id", ["", "has spaces", "case/with/path", "case\nwith newline", "x" * 129])
def test_non_opaque_or_unsafe_case_ids_are_rejected(bad_case_id):
    harness = ShadowHarness(lambda task: result("x"), lambda task: result("x"))
    with pytest.raises(ShadowInputError):
        run(harness.evaluate(bad_case_id, "task"))


def write_jsonl(path: Path, rows) -> None:
    lines = []
    for row in rows:
        lines.append(row if isinstance(row, str) else json.dumps(row, ensure_ascii=False))
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def test_literal_unicode_separator_stays_inside_one_answer(tmp_path):
    normal, compass = tmp_path / "normal.jsonl", tmp_path / "compass.jsonl"
    write_jsonl(normal, [{"case_id": "units", "answer": "2\u2028MW"}])
    write_jsonl(compass, [{"case_id": "units", "answer": "2\u2028mW"}])
    report = run(compare_jsonl(normal, compass))
    assert report["pairs"]["total"] == report["outcomes"][DISAGREEMENT] == 1
    assert report["inputs"]["normal"]["rows_invalid"] == 0


def test_unknown_calls_override_explicit_known_zero_in_memory_and_files(tmp_path):
    row = {"case_id": "cost", "answer": "abc", "cost_status": "known", "cost_usd": 0, "usd_unknown_calls": 1}
    harness = ShadowHarness(lambda _: row, lambda _: row)
    assert run(harness.evaluate("cost")).record["compass"]["cost_status"] == "partial"
    path = tmp_path / "rows.jsonl"
    write_jsonl(path, [row])
    summary = run(compare_jsonl(path, path))["cost_usd"]["compass"]
    assert summary["total_usd"] is None and summary["total_is_unknown"]
    assert summary["known_and_partial_sum_usd"] == 0


def test_nested_json_task_types_must_match_before_judging(tmp_path):
    normal, compass = tmp_path / "normal.jsonl", tmp_path / "compass.jsonl"
    write_jsonl(normal, [{"case_id": "id", "task": {"x": [True]}, "answer": "a"}])
    write_jsonl(compass, [{"case_id": "id", "task": {"x": [1]}, "answer": "b"}])
    report = run(compare_jsonl(normal, compass, judge=lambda _: pytest.fail("unpaired tasks")))
    assert report["outcomes"][INVALID_PAIR] == 1
    assert report["judge"]["applicable_disagreements"] == 0


def test_compare_jsonl_valid_pairs_judges_disagreements_and_preserves_unknown_costs(tmp_path: Path):
    normal_path = tmp_path / "normal.jsonl"
    compass_path = tmp_path / "compass.jsonl"
    write_jsonl(normal_path, [
        {"case_id": "case-1", "status": "completed", "answer": "same", "cost_usd": 0.1, "latency_s": 1.0},
        {"case_id": "case-2", "status": "completed", "answer": "normal different", "latency_s": 2.0},
        {"case_id": "case-3", "status": "abstained", "cost_usd": 0.0, "latency_s": 3.0},
        {"case_id": "case-4", "status": "error", "error_type": "TimeoutError", "cost_usd": 0.1, "latency_s": 4.0},
    ])
    write_jsonl(compass_path, [
        {"case_id": "case-1", "status": "completed", "answer": "same", "cost_usd": 0.2, "latency_s": 1.5},
        {"case_id": "case-2", "status": "completed", "answer": "compass different", "cost_usd": 0.3, "latency_s": 2.5},
        {"case_id": "case-3", "status": "completed", "answer": "compass answer", "cost_usd": 0.4, "latency_s": 3.5},
        {"case_id": "case-4", "status": "error", "error_type": "RuntimeError", "cost_usd": 0.5, "latency_s": 4.5},
    ])
    judge_inputs = []

    def judge(judge_input):
        judge_inputs.append(judge_input)
        return "compass" if judge_input.case_id == "case-2" else "normal"

    report = run(compare_jsonl(normal_path, compass_path, judge=judge))
    assert report["pairs"] == {"total": 4, "valid": 4, "comparable": 3, "rejected": 0, "missing": 0, "invalid": 0}
    assert report["outcomes"][AGREEMENT] == 1
    assert report["outcomes"][DISAGREEMENT] == 1
    assert report["outcomes"][NORMAL_ABSTAINED] == 1
    assert report["outcomes"]["both_errors"] == 1
    assert report["judge"]["applicable_disagreements"] == 2
    assert report["judge"]["who_was_right"]["compass"] == 1
    assert report["judge"]["who_was_right"]["normal"] == 1
    assert report["judge"]["who_was_right"]["unknown"] == 0
    assert len(judge_inputs) == 2
    assert report["rates"]["agreement_among_valid_pairs"] == {"numerator": 1, "denominator": 4, "ratio": 0.25}
    assert report["rates"]["agreement_among_comparable_pairs"] == {"numerator": 1, "denominator": 3, "ratio": 1 / 3}
    assert report["cost_usd"]["normal"]["rows_unknown"] == 1
    assert report["cost_usd"]["normal"]["known_and_partial_sum_usd"] == pytest.approx(0.2)
    assert report["cost_usd"]["normal"]["total_usd"] is None
    assert report["cost_usd"]["normal"]["total_is_unknown"] is True
    assert report["cost_usd"]["normal"]["rows_in_denominator"] == 4
    assert report["cost_usd"]["compass"]["total_usd"] == pytest.approx(1.4)
    assert report["latency_s"]["normal"]["median"] == 2.5
    assert report["latency_s"]["normal"]["rows_in_denominator"] == 4
    serialized = json.dumps(report, ensure_ascii=False)
    assert "normal different" not in serialized
    assert "compass different" not in serialized
    assert "compass answer" not in serialized


def test_compare_jsonl_passes_pair_task_to_judge_in_memory_without_logging_it(tmp_path: Path):
    normal_path = tmp_path / "normal.jsonl"
    compass_path = tmp_path / "compass.jsonl"
    task_text = "private offline judge task"
    write_jsonl(normal_path, [
        {"case_id": "case-task", "task": task_text, "status": "completed", "answer": "left"},
    ])
    write_jsonl(compass_path, [
        {"case_id": "case-task", "task": task_text, "status": "completed", "answer": "right"},
    ])
    judge_inputs = []

    report = run(compare_jsonl(
        normal_path,
        compass_path,
        judge=lambda judge_input: judge_inputs.append(judge_input) or "unknown",
    ))
    assert len(judge_inputs) == 1
    assert judge_inputs[0].task == task_text
    assert report["judge"]["who_was_right"]["unknown"] == 1
    assert task_text not in json.dumps(report, ensure_ascii=False)


def test_compare_jsonl_rejects_pairs_whose_task_contexts_disagree(tmp_path: Path):
    normal_path = tmp_path / "normal.jsonl"
    compass_path = tmp_path / "compass.jsonl"
    write_jsonl(normal_path, [
        {"case_id": "case-task-mismatch", "task": "first task", "status": "completed", "answer": "same"},
    ])
    write_jsonl(compass_path, [
        {"case_id": "case-task-mismatch", "task": "second task", "status": "completed", "answer": "same"},
    ])

    report = run(compare_jsonl(normal_path, compass_path, judge=lambda judge_input: "both"))
    assert report["pairs"]["valid"] == 0
    assert report["pairs"]["invalid"] == 1
    assert report["outcomes"][INVALID_PAIR] == 1
    assert report["judge"]["applicable_disagreements"] == 0
    pair = report["pair_details"][0]
    assert pair["rejected"]["pair"] is True
    assert pair["rejected"]["reason"]["pair"] == "task_mismatch"
    assert "first task" not in json.dumps(report, ensure_ascii=False)
    assert "second task" not in json.dumps(report, ensure_ascii=False)


def test_compare_jsonl_rejects_missing_duplicate_and_invalid_pairs_without_dropping_denominators(tmp_path: Path):
    normal_path = tmp_path / "normal.jsonl"
    compass_path = tmp_path / "compass.jsonl"
    write_jsonl(normal_path, [
        {"case_id": "case-ok", "status": "completed", "answer": "same", "cost_usd": 0.1},
        {"case_id": "case-dup", "status": "completed", "answer": "first", "cost_usd": 0.1},
        {"case_id": "case-dup", "status": "completed", "answer": "second", "cost_usd": 0.1},
        {"case_id": "case-normal-only", "status": "completed", "answer": "normal only", "cost_usd": 0.1},
        {"case_id": "case-invalid", "status": "completed", "answer": "bad cost", "cost_usd": -0.1},
        {"status": "completed", "answer": "missing id"},
    ])
    write_jsonl(compass_path, [
        {"case_id": "case-ok", "status": "completed", "answer": "same", "cost_usd": 0.2},
        {"case_id": "case-dup", "status": "completed", "answer": "first", "cost_usd": 0.2},
        {"case_id": "case-invalid", "status": "completed", "answer": "bad cost", "cost_usd": 0.2},
        {"case_id": "case-compass-only", "status": "completed", "answer": "compass only", "cost_usd": 0.2},
        "this is not json",
    ])

    report = run(compare_jsonl(normal_path, compass_path))
    assert report["pairs"]["total"] == 5
    assert report["pairs"]["valid"] == 1
    assert report["pairs"]["rejected"] == 4
    assert report["pairs"]["missing"] == 2
    assert report["pairs"]["invalid"] == 2
    assert report["outcomes"][INVALID_NORMAL] == 2
    assert report["outcomes"][MISSING_NORMAL] == 1
    assert report["outcomes"][MISSING_COMPASS] == 1
    assert report["inputs"]["normal"]["duplicate_case_ids"] == 1
    assert report["inputs"]["normal"]["rows_in_duplicate_case_ids"] == 2
    assert report["inputs"]["normal"]["invalid_rows_without_pairable_case_id"] == 1
    assert report["inputs"]["compass"]["invalid_rows_without_pairable_case_id"] == 1
    normal_rejections = report["inputs"]["normal"]["rejected_rows"]
    assert {row["line_number"] for row in normal_rejections if row["reason"] == "duplicate_case_id"} == {2, 3}
    assert any(row["line_number"] == 6 and row["reason"] == "missing_case_id" for row in normal_rejections)
    assert report["inputs"]["compass"]["rejected_rows"][-1]["reason"] == "invalid_json"
    assert report["rates"]["agreement_among_valid_pairs"]["denominator"] == 1
    assert report["rates"]["agreement_among_all_pairs"]["denominator"] == 5
    assert report["rates"]["rejected_pairs_among_all_pairs"] == {"numerator": 4, "denominator": 5, "ratio": 0.8}
    pair_by_id = {pair["case_id"]: pair for pair in report["pair_details"]}
    assert pair_by_id["case-dup"]["rejected"]["reason"]["normal"] == "duplicate_case_id"
    assert pair_by_id["case-invalid"]["rejected"]["reason"]["normal"] == "invalid_observation"
    assert pair_by_id["case-compass-only"]["rejected"]["reason"]["normal"] == "missing"
    assert pair_by_id["case-normal-only"]["rejected"]["reason"]["compass"] == "missing"
    serialized = json.dumps(report, ensure_ascii=False)
    assert "normal only" not in serialized
    assert "compass only" not in serialized


def test_compare_jsonl_explicit_null_cost_and_latency_remain_unknown_not_zero(tmp_path: Path):
    normal_path = tmp_path / "normal.jsonl"
    compass_path = tmp_path / "compass.jsonl"
    write_jsonl(normal_path, [
        {"case_id": "case-nulls", "status": "completed", "answer": "same", "cost_usd": None, "latency_s": None},
    ])
    write_jsonl(compass_path, [
        {"case_id": "case-nulls", "status": "completed", "answer": "same", "cost_usd": None, "latency_s": None},
    ])

    report = run(compare_jsonl(normal_path, compass_path))
    assert report["pairs"]["valid"] == 1
    assert report["cost_usd"]["normal"]["rows_unknown"] == 1
    assert report["cost_usd"]["normal"]["known_and_partial_sum_usd"] is None
    assert report["cost_usd"]["normal"]["total_usd"] is None
    assert report["cost_usd"]["normal"]["total_is_unknown"] is True
    assert report["latency_s"]["normal"]["rows_missing_latency"] == 1
    assert report["latency_s"]["normal"]["mean"] is None
    pair = report["pair_details"][0]
    assert pair["normal"]["cost_usd"] is None
    assert pair["normal"]["latency_s"] is None


def test_compare_jsonl_preserves_declared_partial_cost_as_a_lower_bound(tmp_path: Path):
    normal_path = tmp_path / "normal.jsonl"
    compass_path = tmp_path / "compass.jsonl"
    write_jsonl(normal_path, [
        {"case_id": "case-partial", "status": "completed", "answer": "same", "cost_usd": 0.2, "cost_status": "partial"},
    ])
    write_jsonl(compass_path, [
        {"case_id": "case-partial", "status": "completed", "answer": "same", "cost_usd": 0.2, "cost_status": "partial"},
    ])

    report = run(compare_jsonl(normal_path, compass_path))
    assert report["cost_usd"]["normal"]["rows_partial"] == 1
    assert report["cost_usd"]["normal"]["partial_sum_is_lower_bound"] is True
    assert report["cost_usd"]["normal"]["known_and_partial_sum_usd"] == pytest.approx(0.2)
    assert report["cost_usd"]["normal"]["total_usd"] is None
    assert report["pair_details"][0]["normal"]["cost_status"] == "partial"


def test_cli_compare_writes_sanitized_report_and_strict_mode_rejects_bad_pairing(tmp_path: Path):
    normal_path = tmp_path / "normal.jsonl"
    compass_path = tmp_path / "compass.jsonl"
    output_path = tmp_path / "report.json"
    write_jsonl(normal_path, [
        {"case_id": "case-ok", "status": "completed", "answer": "sensitive normal", "cost_usd": 0.1},
        {"case_id": "case-extra", "status": "completed", "answer": "extra", "cost_usd": 0.1},
    ])
    write_jsonl(compass_path, [
        {"case_id": "case-ok", "status": "completed", "answer": "sensitive compass", "cost_usd": 0.2},
    ])
    command = [
        sys.executable,
        str(ROOT / "tools" / "compass_shadow.py"),
        "compare",
        "--normal",
        str(normal_path),
        "--compass",
        str(compass_path),
        "--output",
        str(output_path),
    ]
    completed = subprocess.run(command, cwd=ROOT, capture_output=True, text=True, check=False)
    assert completed.returncode == 0, completed.stderr
    report_text = output_path.read_text(encoding="utf-8")
    report = json.loads(report_text)
    assert report["schema"] == "compass-shadow-compare/v1"
    assert report["pairs"]["total"] == 2
    assert report["pairs"]["valid"] == 1
    assert report["outcomes"][DISAGREEMENT] == 1
    assert report["outcomes"][MISSING_COMPASS] == 1
    assert report["judge"]["statuses"]["missing"] == 1
    assert "sensitive normal" not in report_text
    assert "sensitive compass" not in report_text

    strict_completed = subprocess.run(command + ["--strict"], cwd=ROOT, capture_output=True, text=True, check=False)
    assert strict_completed.returncode == 2


def test_cli_judge_plugin_records_who_was_right_without_agents(tmp_path: Path):
    normal_path = tmp_path / "normal.jsonl"
    compass_path = tmp_path / "compass.jsonl"
    output_path = tmp_path / "report.json"
    judge_path = tmp_path / "shadow_test_judge.py"
    judge_path.write_text("def judge(judge_input):\n    return {'who_was_right': 'both'}\n", encoding="utf-8")
    write_jsonl(normal_path, [{"case_id": "case-judged", "status": "completed", "answer": "left"}])
    write_jsonl(compass_path, [{"case_id": "case-judged", "status": "completed", "answer": "right"}])
    env = os.environ.copy()
    env["PYTHONPATH"] = str(tmp_path) + os.pathsep + env.get("PYTHONPATH", "")
    completed = subprocess.run(
        [
            sys.executable,
            str(ROOT / "tools" / "compass_shadow.py"),
            "compare",
            "--normal",
            str(normal_path),
            "--compass",
            str(compass_path),
            "--output",
            str(output_path),
            "--judge",
            "shadow_test_judge:judge",
        ],
        cwd=ROOT,
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert completed.returncode == 0, completed.stderr
    report = json.loads(output_path.read_text(encoding="utf-8"))
    assert report["judge"]["applicable_disagreements"] == 1
    assert report["judge"]["statuses"]["ok"] == 1
    assert report["judge"]["who_was_right"]["both"] == 1
    assert report["pair_details"][0]["judge"]["who_was_right"] == "both"


def test_cli_custom_case_id_field_and_stdout_mode(tmp_path: Path):
    normal_path = tmp_path / "normal.jsonl"
    compass_path = tmp_path / "compass.jsonl"
    write_jsonl(normal_path, [{"opaque_id": "case-1", "answer": "same"}])
    write_jsonl(compass_path, [{"opaque_id": "case-1", "answer": "same"}])
    completed = subprocess.run(
        [
            sys.executable,
            str(ROOT / "tools" / "compass_shadow.py"),
            "compare",
            "--normal",
            str(normal_path),
            "--compass",
            str(compass_path),
            "--case-id-field",
            "opaque_id",
        ],
        cwd=ROOT,
        capture_output=True,
        text=True,
        check=False,
    )
    assert completed.returncode == 0, completed.stderr
    report = json.loads(completed.stdout)
    assert report["pairs"]["valid"] == 1
    assert report["outcomes"][AGREEMENT] == 1
