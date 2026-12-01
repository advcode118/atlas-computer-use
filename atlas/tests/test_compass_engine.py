import threading
import time

from atlas.contract import ExecutionReceipt
from atlas.compass import run as compass_run
from atlas.compass.engine import CompassEngine, triage


def receipt(spec, output=None, *, status="ok", verified=True, url=None, text=None, actions=None, errors=None):
    return ExecutionReceipt(
        task_id=spec.id,
        site=(spec.site or "") + ("#" + spec.auth_state if getattr(spec, "auth_state", None) and getattr(spec, "auth_state", None) != "anon" else ""),
        task_kind=spec.task_kind,
        effect_class=spec.effect_class,
        status=status,
        verified=verified,
        output=output if status == "ok" else None,
        output_type="dict" if isinstance(output, dict) else ("records" if isinstance(output, list) else ("str" if output is not None else "none")),
        final_url=url or spec.start_url,
        final_text=text if text is not None else (str(output) if output is not None else ""),
        session_id=spec.session_id,
        script_actions=list(actions or []),
        errors=list(errors or ([] if status == "ok" else ["leaf failed"])),
    )


def planner(responses):
    state = {"i": 0, "prompts": []}

    def complete(model, system, prompt, json_schema=None, timeout_s=180):
        state["prompts"].append(prompt)
        idx = min(state["i"], len(responses) - 1)
        state["i"] += 1
        return {"json": responses[idx], "text": "", "usd": 0.0, "latency_s": 0.0,
                "provider": "fake", "billing_mode": "test", "model": "fake"}

    complete.state = state
    return complete


def test_legacy_triager_names_and_model_keyword_remain_compatible():
    import atlas.triager as legacy  # noqa: PLC0415

    assert legacy.TriagerEngine is CompassEngine
    assert legacy.TriagerAction is not None
    assert legacy.TriagerResult is not None
    assert compass_run is triage
    engine = CompassEngine(
        triager_model="legacy-planner",
        complete=lambda *args, **kwargs: None,
        solve_step=lambda *args, **kwargs: None,
    )
    assert engine.compass_model == "legacy-planner"


def test_plan_execute_compute_finish_in_one_dependency_batch():
    plan = {"actions": [
        {"type": "run_step", "id": "read", "task": "read the two values", "site": "one.test",
         "start_url": "http://one.test/", "task_kind": "extract_value"},
        {"type": "compute", "id": "diff", "expression": "round(v['a'] - v['b'], 2)",
         "inputs": {"v": "@read.output"}, "depends_on": ["read"]},
        {"type": "finish", "id": "done", "result": {"diff": "@diff", "source": "@read.output"},
         "depends_on": ["diff"], "sources": ["read", "diff"]},
    ]}
    seen = []

    def solve(spec, model, **kwargs):
        seen.append((spec.id, spec.task))
        return receipt(spec, {"a": 5.5, "b": 2.25})

    result = triage("compute a difference", complete=planner([plan]), solve_step=solve, max_turns=2)
    assert result.status == "completed"
    assert result.result["diff"] == 3.25
    assert result.result["source"] == {"a": 5.5, "b": 2.25}
    assert [x[0] for x in seen] == ["read"]
    assert result.receipts[0]["ok"] is True
    assert result.receipts[0]["verified"] is True
    assert result.receipts[0]["final_url"] == "http://one.test/"


def test_dependent_step_receives_verified_output_in_next_planning_turn():
    first = {"actions": [{"type": "run_step", "id": "find", "task": "find the item",
                          "site": "one.test", "start_url": "http://one.test/"}]}
    second = {"actions": [{"type": "run_step", "id": "detail", "task": "open {{find.output}} and read it",
                           "site": "one.test", "start_url": "http://one.test/item", "depends_on": ["find"]}]}
    third = {"actions": [{"type": "finish", "id": "done", "result": {"answer": "@detail.output"},
                          "depends_on": ["detail"], "sources": ["detail"]}]}
    tasks = []

    def solve(spec, model, **kwargs):
        tasks.append(spec.task)
        return receipt(spec, "target-slug" if spec.id == "find" else "verified detail")

    result = triage("chain two lookups", complete=planner([first, second, third]), solve_step=solve, max_turns=4)
    assert result.status == "completed"
    assert result.result == {"answer": "verified detail"}
    assert tasks[1] == "open target-slug and read it"


def test_independent_read_only_steps_on_different_hosts_run_in_parallel():
    plan = {"actions": [
        {"type": "run_step", "id": "a", "task": "read a", "site": "a.test", "start_url": "http://a.test/"},
        {"type": "run_step", "id": "b", "task": "read b", "site": "b.test", "start_url": "http://b.test/"},
        {"type": "finish", "id": "done", "result": {"a": "@a.output", "b": "@b.output"},
         "depends_on": ["a", "b"], "sources": ["a", "b"]},
    ]}
    thread_names = []
    lock = threading.Lock()

    def solve(spec, model, **kwargs):
        with lock:
            thread_names.append(threading.current_thread().name)
        time.sleep(0.05)
        return receipt(spec, spec.id)

    result = triage("compare two sites", complete=planner([plan]), solve_step=solve, max_parallel=2)
    assert result.status == "completed"
    assert result.result == {"a": "a", "b": "b"}
    assert len(set(thread_names)) == 2


def test_finish_without_verified_receipt_is_converted_to_abstention():
    plan = {"actions": [{"type": "finish", "id": "done", "result": {"made_up": 1}}]}
    result = triage("answer something", complete=planner([plan]), solve_step=lambda s, m, **k: receipt(s, 1))
    assert result.status == "abstained"
    assert "no successful verified leaf receipt" in result.reason


def test_failed_leaf_then_planner_can_abstain_without_fabricating():
    first = {"actions": [{"type": "run_step", "id": "missing", "task": "find a nonexistent value",
                          "site": "one.test", "start_url": "http://one.test/"}]}
    second = {"actions": [{"type": "abstain", "id": "stop", "result": {"found": False},
                           "reason": "not found in verified evidence"}]}

    def solve(spec, model, **kwargs):
        return receipt(spec, status="abstained", verified=False, errors=["not found"])

    result = triage("find a nonexistent value", complete=planner([first, second]), solve_step=solve, max_turns=3)
    assert result.status == "not_found"
    assert result.result == {"found": False}
    assert result.receipts[0]["status"] == "abstained"


def test_goal_level_external_commit_requires_approval_before_any_planner_or_leaf_call():
    def forbidden_complete(*args, **kwargs):
        raise AssertionError("planner should not run")

    def forbidden_solve(*args, **kwargs):
        raise AssertionError("leaf should not run")

    result = triage("buy this item and submit the purchase", complete=forbidden_complete,
                    solve_step=forbidden_solve, commit_approved=False)
    assert result.status == "approval_required"
    assert "external-commit" in result.reason
    assert result.planner_calls == 0
    assert result.receipts == []


def test_step_level_external_commit_is_blocked_even_if_planner_mislabels_it():
    plan = {"actions": [{"type": "run_step", "id": "pay", "task": "submit the payment and complete the purchase",
                         "site": "shop.test", "start_url": "http://shop.test/",
                         "task_kind": "mutate", "effect_class": "read_only"}]}
    calls = []

    def solve(spec, model, **kwargs):
        calls.append(spec)
        return receipt(spec)

    result = triage("continue the neutral workflow", complete=planner([plan]), solve_step=solve)
    assert result.status == "approval_required"
    assert calls == []
    assert result.traces[0]["status"] == "blocked_policy"


def test_failed_mutation_triggers_action_free_reread_and_exact_repeat_is_refused():
    first = {"actions": [{"type": "run_step", "id": "mut", "task": "set the quantity to 2",
                          "site": "shop.test", "start_url": "http://shop.test/cart",
                          "task_kind": "mutate", "effect_class": "session_write", "session": "cart"}]}
    second = {"actions": [{"type": "run_step", "id": "mut-again", "task": "set the quantity to 2",
                           "site": "shop.test", "start_url": "http://shop.test/cart",
                           "task_kind": "mutate", "effect_class": "session_write", "session": "cart"}]}
    third = {"actions": [{"type": "abstain", "id": "stop", "result": {"found": False}, "reason": "mutation failed"}]}
    calls = []

    def solve(spec, model, **kwargs):
        calls.append(spec)
        if spec.id == "mut":
            return receipt(spec, status="failed", verified=False, errors=["write failed"])
        return receipt(spec, {"state": "quantity remains 1"}, actions=[])

    result = triage("change a cart value", complete=planner([first, second, third]), solve_step=solve, max_turns=4,
                    granted_hosts=["shop.test"])
    assert result.status in ("abstained", "not_found")
    ids = [s.id for s in calls]
    assert ids[0] == "mut"
    assert len(ids) == 2, "the exact failed mutation must not be blindly reissued; only the reread may run"
    assert "reread" in ids[1]
    assert calls[1].session_id == calls[0].session_id
    repeat = next(t for t in result.traces if t["action_id"] == "mut-again")
    assert repeat["status"] == "skipped"
    assert "single-shot" in repeat["error"]


def test_host_guard_rejects_offsite_start_url_before_leaf_execution():
    plan = {"actions": [{"type": "run_step", "id": "bad", "task": "read", "site": "one.test",
                         "start_url": "http://two.test/"}]}
    calls = []
    result = triage("read", complete=planner([plan]), solve_step=lambda s, m, **k: calls.append(s))
    assert result.status == "abstained"
    assert result.reason == "no progress"
    assert calls == []
    assert "does not match" in result.traces[0]["error"]


def test_compute_action_failure_is_visible_and_blocks_dependents():
    plan = {"actions": [
        {"type": "compute", "id": "bad", "expression": "__import__('os')", "inputs": {}},
        {"type": "compute", "id": "after", "expression": "1+1", "inputs": {}, "depends_on": ["bad"]},
    ]}
    result = triage("compute", complete=planner([plan]), solve_step=lambda s, m, **k: receipt(s, 1))
    assert result.status == "abstained"
    assert result.reason == "no progress"
    statuses = {t["action_id"]: t["status"] for t in result.traces}
    assert statuses["bad"] == "failed"
    assert statuses["after"] == "skipped"
