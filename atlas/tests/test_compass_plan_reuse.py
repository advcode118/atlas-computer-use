"""Offline tests for goal-level plan reuse and round-7 safety fixes."""

import json
import threading
import time
from pathlib import Path

import pytest

from atlas import store
from atlas.contract import ExecutionReceipt, observed_side_effects, request_is_write_for_read_only
from atlas.compass.engine import CompassEngine, triage
from atlas.compass.models import GoalSpec, receipt_public_dict
from atlas.compass.site_registry import SiteReport


@pytest.fixture
def isolated_store(tmp_path, monkeypatch):
    monkeypatch.setattr(store, "DB", tmp_path / "atlas.db")
    monkeypatch.setattr(store, "DB_URL", None)
    return tmp_path


def make_receipt(spec, output=None, *, ok=True, effect_class=None):
    effect = effect_class or spec.effect_class
    return ExecutionReceipt(
        task_id=spec.id,
        site=(spec.site or "") + ("#" + spec.auth_state if getattr(spec, "auth_state", None) and getattr(spec, "auth_state", None) != "anon" else ""),
        task_kind=spec.task_kind,
        effect_class=effect,
        status="ok" if ok else "failed",
        verified=ok,
        output=output if ok else None,
        output_type="dict" if isinstance(output, dict) else ("str" if ok else "none"),
        final_url=spec.start_url,
        session_id=spec.session_id,
        final_text=str(output or ""),
        errors=[] if ok else ["boom"],
    )


def planner(responses):
    state = {"i": 0, "calls": 0}

    def complete(model, system, prompt, json_schema=None, timeout_s=180):
        state["calls"] += 1
        response = responses[min(state["i"], len(responses) - 1)]
        state["i"] += 1
        return {"json": response, "text": "", "usd": 0.0, "latency_s": 0.0, "attempts": 1}

    complete.state = state
    return complete


def read_plan(action_id="read", finish_id="done", task="read answer"):
    return {"actions": [
        {"type": "run_step", "id": action_id, "task": task, "site": "one.test", "start_url": "http://one.test/"},
        {"type": "finish", "id": finish_id, "result": {"answer": f"@{action_id}.output"},
         "depends_on": [action_id], "sources": [action_id]},
    ]}


def cache_files(root):
    cache_dir = Path(root) / "compass-plan-cache"
    return sorted(cache_dir.glob("*.json")) if cache_dir.exists() else []


def test_completed_read_only_goal_saves_a_plan(isolated_store):
    def solve(spec, model, **kw):
        return make_receipt(spec, "answer")

    result = triage("get answer", complete=planner([read_plan()]), solve_step=solve)

    assert result.status == "completed"
    assert result.metadata["plan_reuse"] == "miss"
    files = cache_files(isolated_store)
    assert len(files) == 1
    assert '"goal": "get answer"' in files[0].read_text()


def test_identical_goal_replays_with_zero_planner_calls_and_same_result(isolated_store):
    calls = []

    def solve(spec, model, **kw):
        calls.append((spec.id, spec.task))
        return make_receipt(spec, "answer")

    first = triage("get answer", complete=planner([read_plan()]), solve_step=solve)
    assert first.status == "completed"

    def forbidden_planner(*args, **kwargs):
        raise AssertionError("planner must not be called on a plan hit")

    second = triage("get answer", complete=forbidden_planner, solve_step=solve)
    assert second.status == "completed"
    assert second.result == first.result
    assert second.planner_calls == 0
    assert second.metadata["plan_reuse"] == "hit"
    assert second.metadata["plan_reuse_planner_calls_saved"] == first.planner_calls
    assert calls[-1][0].startswith("planreplay")


def test_plan_with_a_write_is_never_saved(isolated_store):
    write_then_finish = {"actions": [
        {"type": "run_step", "id": "buy", "task": "place the order", "site": "shop.test",
         "start_url": "http://shop.test/", "task_kind": "mutate", "effect_class": "external_commit"},
        {"type": "finish", "id": "done", "result": {"order": "@buy.output"}, "depends_on": ["buy"], "sources": ["buy"]},
    ]}

    def solve(spec, model, **kw):
        return make_receipt(spec, "order-1")

    result = triage("place one order", complete=planner([write_then_finish]), solve_step=solve, commit_approved=True, granted_hosts=["shop.test"])
    assert result.status == "completed"
    assert cache_files(isolated_store) == []


def seed_active_map(host="one.test"):
    version = store.save(host, {"host": host, "base_url": "http://" + host + "/", "templates": [], "connectors": [], "pages": []}, None, [], 0.0, status="candidate")
    store.activate(host, version, reason="test")
    return version


def test_changed_map_version_skips_replay_and_marks_record_stale(isolated_store):
    seed_active_map()

    def solve(spec, model, **kw):
        return make_receipt(spec, "answer")

    first = triage("get answer", complete=planner([read_plan()]), solve_step=solve)
    assert first.status == "completed"
    seed_active_map()  # active version is now newer than the version captured in the plan

    fallback_planner = planner([read_plan(action_id="fresh", finish_id="freshdone", task="read answer again")])
    second = triage("get answer", complete=fallback_planner, solve_step=solve)
    assert second.status == "completed"
    assert second.metadata["plan_reuse"] == "fallback"
    assert "map version changed" in second.metadata["plan_reuse_fallback_reason"]
    assert fallback_planner.state["calls"] == 1


def test_failed_replayed_step_falls_back_to_planning_and_completes(isolated_store):
    solve_calls = []

    def solve(spec, model, **kw):
        solve_calls.append((spec.id, spec.task))
        return make_receipt(spec, "answer", ok=not spec.id.startswith("planreplay"))

    first = triage("get answer", complete=planner([read_plan()]), solve_step=solve)
    assert first.status == "completed"

    fallback_plan = read_plan(action_id="fresh", finish_id="freshdone")
    fallback_planner = planner([fallback_plan])
    second = triage("get answer", complete=fallback_planner, solve_step=solve)
    assert second.status == "completed"
    assert second.result == {"answer": "answer"}
    assert second.planner_calls == 1
    assert second.metadata["plan_reuse"] == "fallback"
    assert "not verified/ok" in second.metadata["plan_reuse_fallback_reason"]
    assert solve_calls[-1] == ("fresh", "read answer")


def test_scope_difference_does_not_replay(isolated_store):
    def solve(spec, model, **kw):
        return make_receipt(spec, "answer")

    first = triage("get answer", complete=planner([read_plan()]), solve_step=solve, granted_hosts=["one.test"])
    assert first.status == "completed"
    second_planner = planner([read_plan(action_id="fresh", finish_id="freshdone")])
    second = triage("get answer", complete=second_planner, solve_step=solve, granted_hosts=["one.test", "other.test"])
    assert second.metadata["plan_reuse"] == "miss"
    assert second_planner.state["calls"] == 1


def test_changed_goal_text_does_not_replay(isolated_store):
    def solve(spec, model, **kw):
        return make_receipt(spec, "answer")

    first = triage("get answer", complete=planner([read_plan()]), solve_step=solve)
    assert first.status == "completed"
    second_planner = planner([read_plan(action_id="fresh", finish_id="freshdone")])
    second = triage("get answer!", complete=second_planner, solve_step=solve)
    assert second.metadata["plan_reuse"] == "miss"
    assert second_planner.state["calls"] == 1


def test_no_plan_reuse_disables_lookup_and_save(isolated_store):
    def solve(spec, model, **kw):
        return make_receipt(spec, "answer")

    first = triage("get answer", complete=planner([read_plan()]), solve_step=solve)
    assert first.status == "completed"
    comp = planner([read_plan(action_id="fresh", finish_id="freshdone")])
    second = triage("get answer", complete=comp, solve_step=solve, plan_reuse=False)
    assert second.metadata["plan_reuse"] == "disabled"
    assert second.metadata["plan_reuse_enabled"] is False
    assert comp.state["calls"] == 1
    assert len(cache_files(isolated_store)) == 1


class CostlyLeafFailure(RuntimeError):
    def __init__(self):
        super().__init__("provider failed")
        self.attempts = 2
        self.usd_settled = 0.25
        self.usd_reserved = 0.10


def test_failed_leaf_exception_preserves_attempts_and_costs(isolated_store):
    plan = {"actions": [
        {"type": "run_step", "id": "read", "task": "read answer", "site": "one.test", "start_url": "http://one.test/"},
        {"type": "finish", "id": "done", "result": {"answer": "@read.output"}, "depends_on": ["read"], "sources": ["read"]},
    ]}

    def solve(spec, model, **kw):
        raise CostlyLeafFailure()

    result = triage("get answer", complete=planner([plan]), solve_step=solve)
    assert result.status == "abstained"
    receipt = result.receipts[0]
    assert receipt["llm_calls"] == 2.0
    assert receipt["usd"] == 0.25
    assert receipt["usd_held"] == 0.10
    assert result.leaf_llm_calls == 2.0
    assert result.leaf_usd == 0.25
    assert result.leaf_usd_held == 0.10


def write_plan(second_task="place the order", second_id="buy2"):
    return {"actions": [
        {"type": "run_step", "id": "buy1", "task": "place the order", "site": "shop.test",
         "start_url": "http://shop.test/", "task_kind": "mutate", "effect_class": "external_commit"},
        {"type": "run_step", "id": second_id, "task": second_task, "site": "shop.test",
         "start_url": "http://shop.test/", "task_kind": "mutate", "effect_class": "external_commit"},
        {"type": "finish", "id": "done", "result": {"order": "@buy2.output"},
         "depends_on": ["buy1", "buy2"], "sources": ["buy2"]},
    ]}


def test_successful_identical_commit_is_reused_not_reexecuted(isolated_store):
    calls = []

    def solve(spec, model, **kw):
        calls.append(spec.id)
        return make_receipt(spec, "order-1")

    result = triage("place one order", complete=planner([write_plan()]), solve_step=solve, commit_approved=True, granted_hosts=["shop.test"])
    assert result.status == "completed"
    assert calls == ["buy1"]
    reused = next(t for t in result.traces if t["action_id"] == "buy2")
    assert reused["reused"] is True


def test_second_distinct_external_commit_requires_fresh_approval(isolated_store):
    calls = []

    def solve(spec, model, **kw):
        calls.append(spec.id)
        return make_receipt(spec, "order")

    plan = write_plan(second_task="place a different order")
    result = triage("place one order", complete=planner([plan]), solve_step=solve, commit_approved=True, granted_hosts=["shop.test"])
    assert result.status == "approval_required"
    assert calls == ["buy1"]
    blocked = next(t for t in result.traces if t["action_id"] == "buy2")
    assert blocked["status"] == "blocked_policy"
    assert "fresh approval" in blocked["error"]


def test_explicit_commit_count_permits_two_distinct_commits(isolated_store):
    calls = []

    def solve(spec, model, **kw):
        calls.append(spec.id)
        return make_receipt(spec, "order")

    plan = write_plan(second_task="place a different order")
    result = triage("place two orders", complete=planner([plan]), solve_step=solve,
                    commit_approved=True, approved_commit_count=2, granted_hosts=["shop.test"])
    assert result.status == "completed"
    assert calls == ["buy1", "buy2"]


def conditional_compute_plan(expression):
    return {"actions": [
        {"type": "run_step", "id": "left", "task": "read left", "site": "one.test", "start_url": "http://one.test/"},
        {"type": "run_step", "id": "right", "task": "read right", "site": "one.test", "start_url": "http://one.test/"},
        {"type": "compute", "id": "pick", "expression": expression,
         "inputs": {"x": "@left.output.n", "y": "@right.output.n"}, "depends_on": ["left", "right"]},
        {"type": "finish", "id": "done", "result": {"choice": "@pick.output"},
         "depends_on": ["pick"], "sources": ["pick"]},
    ]}


def run_conditional(expression, goal):
    outputs = {"read left": {"name": "Alpha", "n": 1}, "read right": {"name": "Beta", "n": 2}}

    def solve(spec, model, **kw):
        return make_receipt(spec, outputs[spec.task])

    return triage(goal, complete=planner([conditional_compute_plan(expression)]), solve_step=solve)


def test_goal_label_conditional_accepts_complete_candidates_and_distinct_evidence(isolated_store):
    result = run_conditional("'Alpha' if x < y else 'Beta'", "Choose Alpha or Beta")
    assert result.status == "completed"
    assert result.result == {"choice": "Alpha"}


@pytest.mark.parametrize("expression", [
    "'Alpha' if x == x else 'Beta'",
    "'Alpha' if x < x else 'Beta'",
])
def test_self_comparison_goal_label_is_ungrounded(isolated_store, expression):
    result = run_conditional(expression, "Choose Alpha or Beta")
    assert result.status == "abstained"


@pytest.mark.parametrize("expression", [
    "'Prime' if x < y else 'Other'",
    "'Alpha' if x < y else 'Beta'",
])
def test_partial_goal_label_is_ungrounded_when_candidates_are_longer(isolated_store, expression):
    result = run_conditional(expression, "Choose Alpha Prime or Beta Prime")
    assert result.status == "abstained"


def test_reworded_identical_reads_are_not_distinct_progress(isolated_store):
    responses = []
    for index in range(4):
        responses.append({"actions": [{
            "type": "run_step", "id": f"r{index}", "task": f"read answer wording {index}",
            "site": "one.test", "start_url": "http://one.test/",
        }]})

    def solve(spec, model, **kw):
        return make_receipt(spec, "same answer")

    result = triage("get answer", complete=planner(responses), solve_step=solve,
                    max_turns=4, no_progress_turns=2)
    assert result.reason == "no progress"
    assert result.planner_calls == 3


class FakeRegistry:
    def __init__(self):
        self.calls = []

    def inspect_site(self, host, refresh=False):
        return SiteReport(host=host, mapped=False, base_url=f"http://{host}/")

    def ensure_map(self, host, start_url=None, stale=False):
        self.calls.append(host)
        return {"site": host, "version": 1}, {"mapped": True, "cost": 0.0, "error": None, "external": None}


def test_newly_mapped_host_version_pairs_count_once_as_progress(isolated_store):
    registry = FakeRegistry()
    plan = {"actions": [
        {"type": "ensure_map", "id": "map1", "host": "one.test", "start_url": "http://one.test/"},
        {"type": "ensure_map", "id": "map2", "host": "one.test", "start_url": "http://one.test/"},
        {"type": "run_step", "id": "read", "task": "read answer", "site": "one.test", "start_url": "http://one.test/"},
        {"type": "finish", "id": "done", "result": {"answer": "@read.output"}, "depends_on": ["read"], "sources": ["read"]},
    ]}

    def solve(spec, model, **kw):
        return make_receipt(spec, "answer")

    engine = CompassEngine(complete=planner([plan]), solve_step=solve, registry=registry)
    result = engine.run(GoalSpec("map and read"))
    assert result.status == "completed"
    assert registry.calls == ["one.test", "one.test"]
    assert engine._progress_counters["mapping"] == 1


def test_explicit_turn_and_step_overrides_become_sanity_ceilings(isolated_store):
    def solve(spec, model, **kw):
        return make_receipt(spec, "answer")

    result = triage("get answer", complete=planner([read_plan()]), solve_step=solve, max_turns=7, max_steps=9)
    assert result.status == "completed"
    assert result.metadata["budgets"]["sanity_max_turns"] == 7
    assert result.metadata["budgets"]["sanity_max_actions"] == 9


def test_runner_summary_counts_plan_reuse():
    import sys
    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "eval" / "compass"))
    import run_compass_eval as runner

    rows = [
        {"run_output": {"metadata": {"plan_reuse": "hit"}}, "run_output_elapsed_s": 1.0},
        {"run_output": {"metadata": {"plan_reuse": "miss"}}, "run_output_elapsed_s": 1.0},
        {"run_output": {"metadata": {"plan_reuse": "fallback"}}, "run_output_elapsed_s": 1.0},
    ]
    assert runner.plan_reuse_counts(rows) == {"hit": 1, "miss": 1, "fallback": 1, "disabled": 0, "interrupted": 0, "unknown": 0}
    stats = runner.pass_stats(rows)
    assert stats["plan_reuse_counts"] == {"hit": 1, "miss": 1, "fallback": 1, "disabled": 0, "interrupted": 0, "unknown": 0}
    row = {"dry_run": True, "compass_model": "m", "task_id": "t", "pass_index": 0, "plan_reuse": True}
    assert runner.resume_key(row) != runner.resume_key({**row, "plan_reuse": False})



def test_passive_tracker_posts_and_browser_storage_do_not_block_plan_save_or_replay(isolated_store):
    def solve(spec, model, **kw):
        out = make_receipt(spec, "answer")
        out.evidence = {"requests": [
            {"method": "POST", "url": "https://app.termly.io/api/v1/snippets/websites/abc/statistics"},
            {"method": "POST", "url": "https://pagead2.googlesyndication.com/ccm/collect?x=1"},
            {"method": "POST", "url": "https://one.test/form", "kind": "form_navigation"},
        ]}
        out.side_effects = [
            {"kind": "http_write", "method": "POST", "url": "https://app.termly.io/api/v1/snippets/websites/abc/statistics"},
            {"kind": "cookie_write", "name": "termly"},
            {"kind": "storage_write", "area": "localStorage", "key": "consent"},
        ]
        return out

    first = triage("get passive answer", complete=planner([read_plan()]), solve_step=solve)
    assert first.status == "completed"
    assert first.metadata["plan_save"] == "saved"
    assert cache_files(isolated_store)

    def forbidden_planner(*args, **kwargs):
        raise AssertionError("planner must not be called on a passive-receipt plan hit")

    second = triage("get passive answer", complete=forbidden_planner, solve_step=solve)
    assert second.status == "completed", second.reason
    assert second.metadata["plan_reuse"] == "hit"


def test_same_site_json_write_still_prevents_plan_save(isolated_store):
    def solve(spec, model, **kw):
        out = make_receipt(spec, "answer")
        out.evidence = {"requests": [
            {"method": "POST", "url": "http://one.test/api/items", "kind": "xhr"},
        ]}
        return out

    result = triage("get write-guard answer", complete=planner([read_plan()]), solve_step=solve)
    assert result.status == "completed"
    assert result.metadata["plan_save"].startswith("ineligible:receipt_write_or_audit_unsafe")
    assert cache_files(isolated_store) == []


def test_replay_runs_independent_same_host_leaves_in_parallel_and_dependent_leaf_waits(isolated_store):
    plan = {"actions": [
        {"type": "run_step", "id": "a", "task": "read a", "site": "one.test", "start_url": "http://one.test/a"},
        {"type": "run_step", "id": "b", "task": "read b", "site": "one.test", "start_url": "http://one.test/b"},
        {"type": "run_step", "id": "dep", "task": "read dependent", "site": "one.test",
         "start_url": "http://one.test/dep", "depends_on": ["a", "b"]},
        {"type": "finish", "id": "done", "result": {"answer": "@dep.output"},
         "depends_on": ["dep"], "sources": ["a", "b", "dep"]},
    ]}
    events = {}
    lock = threading.Lock()

    def solve(spec, model, **kw):
        with lock:
            events[spec.id] = {"start": time.perf_counter(), "task": spec.task}
        time.sleep(0.12)
        with lock:
            events[spec.id]["end"] = time.perf_counter()
        if "dependent" in spec.task:
            return make_receipt(spec, "depout")
        return make_receipt(spec, "aval" if "read a" in spec.task else "bval")

    first = triage("parallel replay goal", complete=planner([plan]), solve_step=solve, max_parallel=3)
    assert first.status == "completed", first.reason
    assert first.metadata["plan_save"] == "saved"
    events.clear()

    def forbidden_planner(*args, **kwargs):
        raise AssertionError("planner must not be called on a replay hit")

    second = triage("parallel replay goal", complete=forbidden_planner, solve_step=solve, max_parallel=3)
    assert second.status == "completed", second.reason
    assert second.metadata["plan_reuse"] == "hit"
    by_task = {}
    for event in events.values():
        if event["task"] == "read a":
            by_task["a"] = event
        elif event["task"] == "read b":
            by_task["b"] = event
        elif event["task"] == "read dependent":
            by_task["dep"] = event
    assert set(by_task) == {"a", "b", "dep"}
    overlap = min(by_task["a"]["end"], by_task["b"]["end"]) - max(by_task["a"]["start"], by_task["b"]["start"])
    assert overlap > 0.05
    assert by_task["dep"]["start"] >= max(by_task["a"]["end"], by_task["b"]["end"]) - 0.01


def test_uncalled_create_action_is_saved_as_run_step_and_warm_replay_hits(isolated_store):
    seen = []

    def solve(spec, model, **kw):
        seen.append((spec.id, spec.task, spec.start_url))
        out = make_receipt(spec, "answer")
        out.evidence = {"requests": [
            {"method": "GET", "url": "http://example-shop.test/search/chair"},
            {"method": "POST", "url": "http://example-shop.test/search", "kind": "form_navigation"},
        ]}
        return out

    plan = {"actions": [
        {"type": "create_action", "id": "make", "site": "example-shop.test",
         "start_url": "http://example-shop.test/search/chair", "task": "read the results for chair",
         "task_kind": "extract_records", "params": {"query": "chair"}},
        {"type": "finish", "id": "done", "result": {"answer": "@make.output"},
         "depends_on": ["make"], "sources": ["make"]},
    ]}
    goal = "Use example-shop.test to read chair results and report them"
    registry = FakeRegistry()
    first = triage(goal, complete=planner([plan]), solve_step=solve, registry=registry)
    assert first.status == "completed", first.reason
    assert first.metadata["plan_save"] == "saved"
    files = cache_files(isolated_store)
    assert len(files) == 1
    payload = json.loads(files[0].read_text(encoding="utf-8"))
    stored = next(action for action in payload["actions"] if action["id"] == "make")
    assert stored["type"] == "run_step"
    assert stored["task"] == "read the results for chair"
    assert stored["task_kind"] == "extract_records"
    assert stored["params"] == {"query": "chair"}
    assert stored["fresh_read_replay"] is True
    assert stored["verified_final_url"] == "http://example-shop.test/search/chair"
    assert stored["verified_output"] == "answer"

    def forbidden_planner(*args, **kwargs):
        raise AssertionError("uncalled create_action chain must replay without planner calls")

    second = triage(goal, complete=forbidden_planner, solve_step=solve, registry=registry)
    assert second.status == "completed", second.reason
    assert second.result == {"answer": "answer"}
    assert second.planner_calls == 0
    assert second.metadata["plan_reuse"] == "hit"
    assert seen[-1][0].startswith("planreplay")
    assert seen[-1][1:] == ("read the results for chair", "http://example-shop.test/search/chair")


def test_skipped_first_finish_does_not_block_later_create_chain_plan_save(isolated_store):
    def solve(spec, model, **kw):
        return make_receipt(spec, "date answer")

    create = {"type": "create_action", "id": "make", "site": "example-docs.test",
              "start_url": "http://example-docs.test/item/8", "task": "read the date for item 8",
              "task_kind": "extract_value", "params": {"item": "8"}}
    first_turn = {"actions": [
        create,
        {"type": "finish", "id": "finish", "result": {"answer": "@make.output"},
         "depends_on": ["missing", "make"], "sources": ["make"]},
    ]}
    second_turn = {"actions": [
        {"type": "compute", "id": "calc", "expression": "x", "inputs": {"x": "@make.output"},
         "depends_on": ["make"]},
        {"type": "finish", "id": "finish-2", "result": {"answer": "@calc.output"},
         "depends_on": ["calc"], "sources": ["calc"]},
    ]}
    goal = "Use example-docs.test to report the item date"
    registry = FakeRegistry()
    first = triage(goal, complete=planner([first_turn, second_turn]), solve_step=solve, registry=registry)
    assert first.status == "completed", first.reason
    assert any(t["action_id"] == "finish" and t["status"] == "skipped" for t in first.traces)
    assert first.metadata["plan_save"] == "saved"

    def forbidden_planner(*args, **kwargs):
        raise AssertionError("later finish chain must replay without planner calls")

    second = triage(goal, complete=forbidden_planner, solve_step=solve, registry=registry)
    assert second.status == "completed", second.reason
    assert second.result == {"answer": "date answer"}
    assert second.planner_calls == 0
    assert second.metadata["plan_reuse"] == "hit"


def test_cross_site_fallback_after_failed_call_actions_saves_and_warm_hits(isolated_store):
    def solve(spec, model, **kw):
        value = 2 if "alpha" in spec.task else 3
        out = make_receipt(spec, value)
        if "alpha" in spec.task:
            tracker_requests = [
                {"method": "POST", "url": "https://www.google.com/rmkt/collect/123/?x=1"},
                {"method": "POST", "url": "https://www.google.com/ccm/collect?x=1"},
                {"method": "POST", "url": "https://www.facebook.com/tr/?x=1"},
            ]
            out.evidence = {"requests": [{"method": "GET", "url": spec.start_url}] + tracker_requests}
            out.side_effects = [
                {"kind": "http_write", "method": "POST", "url": "https://www.google.com/rmkt/collect/123/?x=1"},
                {"kind": "http_write", "method": "POST", "url": "https://www.facebook.com/tr/?x=1"},
            ]
        return out

    failed_calls = {"actions": [
        {"type": "call_action", "id": "bad-alpha", "action_id": "example-alpha.test:missing", "params": {}},
        {"type": "call_action", "id": "bad-beta", "action_id": "example-beta.test:missing", "params": {}},
    ]}
    fallback = {"actions": [
        {"type": "run_step", "id": "alpha", "task": "read alpha total", "site": "example-alpha.test",
         "start_url": "http://example-alpha.test/alpha"},
        {"type": "run_step", "id": "beta", "task": "read beta total", "site": "example-beta.test",
         "start_url": "http://example-beta.test/beta"},
        {"type": "compute", "id": "total", "expression": "a + b",
         "inputs": {"a": "@alpha.output", "b": "@beta.output"}, "depends_on": ["alpha", "beta"]},
        {"type": "finish", "id": "done", "result": {"total": "@total.output"},
         "depends_on": ["total"], "sources": ["total"]},
    ]}
    goal = "Compare example-alpha.test and example-beta.test totals"
    first = triage(goal, complete=planner([failed_calls, fallback]), solve_step=solve)
    assert first.status == "completed", first.reason
    assert first.metadata["plan_save"] == "saved"
    files = cache_files(isolated_store)
    assert len(files) == 1
    payload = json.loads(files[0].read_text(encoding="utf-8"))
    assert {action["id"] for action in payload["actions"]}.isdisjoint({"bad-alpha", "bad-beta"})

    def forbidden_planner(*args, **kwargs):
        raise AssertionError("cross-site fallback chain must replay without planner calls")

    second = triage(goal, complete=forbidden_planner, solve_step=solve)
    assert second.status == "completed", second.reason
    assert second.result == {"total": 5}
    assert second.planner_calls == 0
    assert second.metadata["plan_reuse"] == "hit"


def test_plan_save_reason_reaches_result_and_run_output_metadata(isolated_store):
    def solve(spec, model, **kw):
        return make_receipt(spec, "answer")

    result = triage("get answer", complete=planner([read_plan()]), solve_step=solve)
    assert result.status == "completed"
    assert result.metadata["plan_save"] == "saved"

    import sys
    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "eval" / "compass"))
    import run_compass_eval as runner
    converted = runner.compass_result_to_run(result)
    assert converted["metadata"]["plan_save"] == "saved"


def test_unverified_leaf_is_never_cached_even_in_a_completed_chain(isolated_store):
    def solve(spec, model, **kw):
        return make_receipt(spec, "answer")

    engine = CompassEngine(complete=planner([read_plan()]), solve_step=solve)
    result = engine.run(GoalSpec("get answer"))
    assert result.status == "completed"
    assert len(cache_files(isolated_store)) == 1

    engine._plan_reuse_key = dict(engine._plan_reuse_key or {}, goal="get answer with an unverified leaf")
    engine.values["read"]["verified"] = False
    trace = next(t for t in engine.traces if t.action_id == "read")
    trace.receipt["verified"] = False
    engine._maybe_save_plan_record()
    assert engine._plan_save_reason == "ineligible:unverified_leaf"
    assert len(cache_files(isolated_store)) == 1


def test_ungrounded_finish_is_never_cached(isolated_store):
    plan = {"actions": [
        {"type": "run_step", "id": "read", "task": "read answer", "site": "one.test", "start_url": "http://one.test/"},
        {"type": "finish", "id": "done", "result": {"answer": "copied literal"},
         "depends_on": ["read"], "sources": ["read"]},
    ]}

    def solve(spec, model, **kw):
        return make_receipt(spec, "answer")

    result = triage("get answer", complete=planner([plan]), solve_step=solve)
    assert result.status == "abstained"
    assert "ungrounded" in (result.reason or "")
    assert cache_files(isolated_store) == []


def test_fresh_read_replay_target_mismatch_falls_back_to_planning(isolated_store):
    registry = FakeRegistry()
    seen = []

    def solve(spec, model, **kw):
        seen.append(spec.id)
        out = make_receipt(spec, 11 if spec.id == "fresh" else 10)
        if spec.id == "make":
            out.final_url = "http://example-shop.test/items/17"
        elif spec.id.startswith("planreplay"):
            out.final_url = "http://example-shop.test/items/18"
        else:
            out.final_url = "http://example-shop.test/items/17"
        return out

    create_plan = {"actions": [
        {"type": "create_action", "id": "make", "site": "example-shop.test",
         "start_url": "http://example-shop.test/lookup/item-17", "task": "read the price for item 17",
         "task_kind": "extract_value", "params": {"item": "17"}},
        {"type": "finish", "id": "done", "result": {"answer": "@make.output"},
         "depends_on": ["make"], "sources": ["make"]},
    ]}
    fallback_plan = {"actions": [
        {"type": "run_step", "id": "fresh", "site": "example-shop.test",
         "start_url": "http://example-shop.test/lookup/item-17", "task": "read the current price for item 17"},
        {"type": "finish", "id": "done-fresh", "result": {"answer": "@fresh.output"},
         "depends_on": ["fresh"], "sources": ["fresh"]},
    ]}
    complete = planner([create_plan, fallback_plan])
    goal = "Use example-shop.test to report the current price for item 17"
    first = triage(goal, complete=complete, solve_step=solve, registry=registry)
    assert first.status == "completed", first.reason
    assert first.metadata["plan_save"] == "saved"
    payload = json.loads(cache_files(isolated_store)[0].read_text(encoding="utf-8"))
    stored = next(action for action in payload["actions"] if action["id"] == "make")
    assert stored["params"] == {"item": "17"}
    assert stored["verified_final_url"] == "http://example-shop.test/items/17"

    second = triage(goal, complete=complete, solve_step=solve, registry=registry)
    assert second.status == "completed", second.reason
    assert second.result == {"answer": 11}
    assert second.planner_calls == 1
    assert second.metadata["plan_reuse"] == "fallback"
    assert "different target" in second.metadata["plan_reuse_fallback_reason"]
    assert "fresh" in seen


def test_converted_fresh_read_does_not_reuse_first_receipt_on_stable_hit(isolated_store):
    registry = FakeRegistry()
    calls = []

    def solve(spec, model, **kw):
        calls.append(spec.id)
        return make_receipt(spec, 10)

    cold_plan = {"actions": [
        {"type": "run_step", "id": "first", "site": "example-shop.test",
         "start_url": "http://example-shop.test/price", "task": "read the current price"},
        {"type": "create_action", "id": "second", "site": "example-shop.test",
         "start_url": "http://example-shop.test/price", "task": "read the current price",
         "task_kind": "extract_value", "params": {"price_page": "price"}, "depends_on": ["first"]},
        {"type": "finish", "id": "done", "result": {"latest": "@second.output"},
         "depends_on": ["second"], "sources": ["first", "second"]},
    ]}
    goal = "Use example-shop.test to observe the stable price twice"
    first_run = triage(goal, complete=planner([cold_plan]), solve_step=solve, registry=registry)
    assert first_run.status == "completed", first_run.reason
    assert first_run.metadata["plan_save"] == "saved"
    calls.clear()

    def forbidden_planner(*args, **kwargs):
        raise AssertionError("stable repeated fresh read must replay without planner calls")

    second_run = triage(goal, complete=forbidden_planner, solve_step=solve, registry=registry)
    assert second_run.status == "completed", second_run.reason
    assert second_run.result == {"latest": 10}
    assert second_run.planner_calls == 0
    assert second_run.metadata["plan_reuse"] == "hit"
    assert calls == ["planreplay0", "planreplay1"]


def test_converted_fresh_read_rereads_changed_value_and_falls_back(isolated_store):
    registry = FakeRegistry()
    warm = {"enabled": False}

    def solve(spec, model, **kw):
        if not warm["enabled"]:
            return make_receipt(spec, 10)
        if spec.id == "planreplay0":
            return make_receipt(spec, 10)
        return make_receipt(spec, 11)

    cold_plan = {"actions": [
        {"type": "run_step", "id": "first", "site": "example-shop.test",
         "start_url": "http://example-shop.test/price", "task": "read the current price"},
        {"type": "create_action", "id": "second", "site": "example-shop.test",
         "start_url": "http://example-shop.test/price", "task": "read the current price",
         "task_kind": "extract_value", "params": {"price_page": "price"}, "depends_on": ["first"]},
        {"type": "finish", "id": "done", "result": {"latest": "@second.output"},
         "depends_on": ["second"], "sources": ["first", "second"]},
    ]}
    fallback_plan = {"actions": [
        {"type": "run_step", "id": "fresh", "site": "example-shop.test",
         "start_url": "http://example-shop.test/price", "task": "read the newest current price"},
        {"type": "finish", "id": "done-fresh", "result": {"latest": "@fresh.output"},
         "depends_on": ["fresh"], "sources": ["fresh"]},
    ]}
    complete = planner([cold_plan, fallback_plan])
    goal = "Use example-shop.test to observe the changing price twice"
    first_run = triage(goal, complete=complete, solve_step=solve, registry=registry)
    assert first_run.status == "completed", first_run.reason
    assert first_run.metadata["plan_save"] == "saved"

    warm["enabled"] = True
    second_run = triage(goal, complete=complete, solve_step=solve, registry=registry)
    assert second_run.status == "completed", second_run.reason
    assert second_run.result == {"latest": 11}
    assert second_run.planner_calls == 1
    assert second_run.metadata["plan_reuse"] == "fallback"
    assert "output changed" in second_run.metadata["plan_reuse_fallback_reason"]


def test_tracker_exceptions_require_exact_collector_host_path_and_third_party_registrable_domain():
    page = "http://example-shop.test/"
    assert request_is_write_for_read_only(
        {"method": "POST", "url": "https://script.google.com/macros/s/EXAMPLE/exec/ccm/collect"}, page,
    ) is True
    assert request_is_write_for_read_only(
        {"method": "POST", "url": "https://www.google.com/ccm/collect?x=1"}, "https://ads.google.com/page",
    ) is True
    assert request_is_write_for_read_only(
        {"method": "POST", "url": "https://www.google.com/rmkt/collect/123/?x=1"}, page,
    ) is False
    assert request_is_write_for_read_only(
        {"method": "POST", "url": "https://www.google.com/rmkt/collect?x=1"}, page,
    ) is True
    assert request_is_write_for_read_only(
        {"method": "POST", "url": "https://www.facebook.com/tr/?x=1"}, page,
    ) is False


def test_slot_carrying_tracker_post_stays_a_write_through_receipt_normalization(isolated_store):
    slot_request = {"method": "POST", "url": "https://www.facebook.com/tr/", "sends_slot": True}
    effects = observed_side_effects({"final_url": "http://one.test/", "requests": [slot_request]})
    assert effects[0]["sends_slot"] is True
    assert request_is_write_for_read_only(effects[0], "http://one.test/") is True
    assert request_is_write_for_read_only(
        {"method": "POST", "url": "https://www.facebook.com/tr/"}, "http://one.test/",
    ) is False

    def solve(spec, model, **kw):
        out = make_receipt(spec, "answer")
        out.evidence = {"requests": [dict(slot_request)]}
        # Simulate an older side-effect row that lost the flag: the preserved request evidence must
        # still be enough for Compass to recognize the slot-carrying write.
        out.side_effects = [{"kind": "http_write", "method": "POST", "url": "https://www.facebook.com/tr/"}]
        public = receipt_public_dict(out)
        assert public["requests"][0]["sends_slot"] is True
        assert CompassEngine._receipt_observed_write(public) is True
        return out

    result = triage("get slot-write answer", complete=planner([read_plan()]), solve_step=solve)
    assert result.status == "completed"
    assert result.metadata["plan_save"].startswith("ineligible:receipt_write_or_audit_unsafe")
    assert cache_files(isolated_store) == []


ITEM_GOAL = "Use example-shop.test to report the current price for item 17"


def item_create_plan(start_url="http://example-shop.test/lookup"):
    return {"actions": [
        {"type": "create_action", "id": "make", "site": "example-shop.test", "start_url": start_url,
         "task": "read the price for item 17", "task_kind": "extract_value", "params": {"item": "17"}},
        {"type": "finish", "id": "done", "result": {"answer": "@make.output"},
         "depends_on": ["make"], "sources": ["make"]},
    ]}


def item_fallback_plan():
    return {"actions": [
        {"type": "run_step", "id": "fresh", "site": "example-shop.test",
         "start_url": "http://example-shop.test/lookup", "task": "read the current price for item 17"},
        {"type": "finish", "id": "done-fresh", "result": {"answer": "@fresh.output"},
         "depends_on": ["fresh"], "sources": ["fresh"]},
    ]}


def bound(token, path):
    return {"identity_bound": True, "identity_target": token, "identity_path": path,
            "identity_bindings": [{"slot": "item", "target_token": token, "path": path}]}


def item_receipt(spec, output, final_url, text, evidence=None):
    out = make_receipt(spec, output)
    out.final_url = final_url
    out.final_text = text
    out.evidence = dict(evidence or {})
    return out


def no_planner(*args, **kwargs):
    raise AssertionError("a stable cached plan must replay without planner calls")


def test_stable_get_item_page_replays_with_zero_planner_calls(isolated_store):
    registry = FakeRegistry()

    def solve(spec, model, **kw):
        return item_receipt(spec, 10, "http://example-shop.test/items/17", "Item 17. Current price: 10")

    first = triage(ITEM_GOAL, complete=planner([item_create_plan("http://example-shop.test/items/17")]),
                   solve_step=solve, registry=registry)
    assert first.metadata["plan_save"] == "saved", first.metadata

    second = triage(ITEM_GOAL, complete=no_planner, solve_step=solve, registry=registry)
    assert second.status == "completed", second.reason
    assert second.result == {"answer": 10}
    assert second.planner_calls == 0
    assert second.metadata["plan_reuse"] == "hit"


def test_get_item_url_that_only_contains_the_target_as_a_substring_falls_back(isolated_store):
    """Astra R2 blocker 2: cold /items/17 -> 10; warm /items/117 -> 10 while item 17 is 11."""
    registry = FakeRegistry()
    warm = {"on": False}

    def solve(spec, model, **kw):
        if spec.id == "fresh":
            return item_receipt(spec, 11, "http://example-shop.test/items/17", "Item 17. Current price: 11")
        url = "http://example-shop.test/items/117" if warm["on"] else "http://example-shop.test/items/17"
        return item_receipt(spec, 10, url, "Current price: 10")

    complete = planner([item_create_plan("http://example-shop.test/items/17"), item_fallback_plan()])
    first = triage(ITEM_GOAL, complete=complete, solve_step=solve, registry=registry)
    assert first.metadata["plan_save"] == "saved", first.metadata

    warm["on"] = True
    second = triage(ITEM_GOAL, complete=complete, solve_step=solve, registry=registry)
    assert second.status == "completed", second.reason
    assert second.result == {"answer": 11}
    assert second.metadata["plan_reuse"] == "fallback"
    assert "different target" in second.metadata["plan_reuse_fallback_reason"]


def test_stable_post_result_with_structured_binding_replays_with_zero_planner_calls(isolated_store):
    """Astra R2 blocker 4: the leaf's binding of 17 at $.item.id must survive receipt normalization."""
    registry = FakeRegistry()

    def solve(spec, model, **kw):
        out = item_receipt(spec, 10, "http://example-shop.test/result", "Item 17. Current price: 10",
                           bound("17", "$.item.id"))
        public = receipt_public_dict(out)
        assert public["identity_evidence"] == {
            "bound": True, "bindings": [{"target_token": "17", "path": "$.item.id"}]}
        assert "identity_bound" not in public["evidence"]  # still not page provenance
        return out

    first = triage(ITEM_GOAL, complete=planner([item_create_plan()]), solve_step=solve, registry=registry)
    assert first.metadata["plan_save"] == "saved", first.metadata
    payload = json.loads(cache_files(isolated_store)[0].read_text(encoding="utf-8"))
    stored = next(action for action in payload["actions"] if action["id"] == "make")
    assert stored["verified_identity"]["bindings"] == [{"target_token": "17", "path": "$.item.id"}]

    second = triage(ITEM_GOAL, complete=no_planner, solve_step=solve, registry=registry)
    assert second.status == "completed", second.reason
    assert second.result == {"answer": 10}
    assert second.planner_calls == 0
    assert second.metadata["plan_reuse"] == "hit"


@pytest.mark.parametrize("warm_evidence", [
    None,                                    # only a free page-text mention of item 17
    bound("18", "$.item.id"),                # the record actually read is item 18
    bound("17", "$.recently_viewed[0].id"),  # 17 is bound, but to the sidebar record
], ids=["no-binding", "other-record", "other-path"])
def test_post_result_sidebar_mention_of_target_falls_back(isolated_store, warm_evidence):
    """Astra R2 blocker 1: warm /result shows item 18 at the unchanged price, with a sidebar mention of 17."""
    registry = FakeRegistry()
    warm = {"on": False}

    def solve(spec, model, **kw):
        if spec.id == "fresh":
            return item_receipt(spec, 11, "http://example-shop.test/result", "Item 17. Current price: 11",
                                bound("17", "$.item.id"))
        if not warm["on"]:
            return item_receipt(spec, 10, "http://example-shop.test/result", "Item 17. Current price: 10",
                                bound("17", "$.item.id"))
        return item_receipt(spec, 10, "http://example-shop.test/result",
                            "Item 18. Current price: 10; Recently viewed: item 17", warm_evidence)

    complete = planner([item_create_plan(), item_fallback_plan()])
    first = triage(ITEM_GOAL, complete=complete, solve_step=solve, registry=registry)
    assert first.metadata["plan_save"] == "saved", first.metadata

    warm["on"] = True
    second = triage(ITEM_GOAL, complete=complete, solve_step=solve, registry=registry)
    assert second.status == "completed", second.reason
    assert second.result == {"answer": 11}
    assert second.planner_calls == 1
    assert second.metadata["plan_reuse"] == "fallback"
    assert "different target" in second.metadata["plan_reuse_fallback_reason"]


def test_list_form_slot_carrying_post_stays_in_the_published_audit(isolated_store):
    """Astra R2 blocker 3: list-form capture rows are normalized like dict rows, sends_slot included."""
    tracker = "https://www.facebook.com/tr/"

    def solve(spec, model, **kw):
        out = make_receipt(spec, "answer")
        out.evidence = {"requests": [["POST", tracker, False, True]]}
        out.side_effects = [{"kind": "http_write", "method": "POST", "url": tracker}]  # legacy row, flag lost
        public = receipt_public_dict(out)
        assert public["requests"] == [{"method": "POST", "url": tracker, "sends_slot": True}]
        assert CompassEngine._receipt_observed_write(public) is True
        passive = make_receipt(spec, "answer")
        passive.evidence = {"requests": [["POST", tracker, False, False]]}
        passive_public = receipt_public_dict(passive)
        assert passive_public["requests"] == [{"method": "POST", "url": tracker}]
        assert CompassEngine._receipt_observed_write(passive_public) is False
        return out

    result = triage("get slot-write answer", complete=planner([read_plan()]), solve_step=solve)
    assert result.status == "completed"
    assert result.metadata["plan_save"].startswith("ineligible:receipt_write_or_audit_unsafe")
    assert cache_files(isolated_store) == []
